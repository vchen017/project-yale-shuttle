"""Applying the stop corrections (#54) to the network the pages read.

`apply(net)` takes what `transit.network.network()` built from the feed and
returns it corrected, so every page that reads the network — the map, the
next-buses page (#24), trip plans (#26), the AI's tools — sees the same
stops. Corrections that aren't in force today (Eastern), or a route's stop
the rider hasn't been shown yet (a "really serves" stop nobody has confirmed
by riding), change nothing.

`estimate_minutes` is our time for a bus at a stop its route doesn't list:
the feed gives no arrival time there, so it is read off the bus's position.
"""

import logging
import math

from django.db import DatabaseError, transaction
from django.utils import timezone

from .models import StopCorrection

logger = logging.getLogger(__name__)

FRESH_FIX_SECONDS = 180  # a position older than this says nothing about where the bus is now
OFF_PATH_METERS = 200  # a bus farther than this from the drawn path can't be placed on it
# How fast a bus covers its route's path, in meters a minute: the median of
# the routes' medians over the recorded polls Oct 26 to Dec 1
# (`manage.py suggest_stop_corrections --since 2026-10-26 --speed`: 240).
# Against the feed's own recorded countdowns at official stops 3 to 15
# minutes out, this reads about right on average (mean error under a minute
# on Blue, Blue-Night and Red) and is off by 3 to 5 minutes either way; 190
# ran 2 to 3 minutes late on average, which would send riders out too late.
SPEED_METERS_PER_MINUTE = 240


def active(at=None):
    """The corrections in force at `at` (default now): started, not ended, and
    for a "really serves" stop, confirmed and inside its hours."""
    local = timezone.localtime(at or timezone.now())
    today, clock = local.date(), local.time()
    found = []
    try:
        with transaction.atomic():
            stored = list(StopCorrection.objects.filter(starts_on__lte=today).exclude(ends_on__lt=today))
    except DatabaseError:
        # The map and the next-buses page come from the feed first: without
        # the table (a deploy that hasn't migrated yet) they still answer.
        logger.warning("The stop corrections couldn't be read", exc_info=True)
        return []
    for correction in stored:
        if correction.kind == StopCorrection.Kind.SERVES:
            if not correction.confirmed or not _in_hours(correction, clock):
                continue
        found.append(correction)
    return found


def _in_hours(correction, clock):
    start, end = correction.from_time, correction.to_time
    if start is None or end is None:
        return True
    if start <= end:
        return start <= clock < end
    return clock >= start or clock < end  # a stretch past midnight


def apply(net, known_stops=None, at=None):
    """`net` corrected. `known_stops` is every stop the feed lists, by id (the
    network only holds stops a running route lists, and a stop only the
    daytime Blue lists is exactly where the night Blue also goes). Adds to each stop `unofficial_routes` (routes we know
    serve it that the feed doesn't list) and, for a moved stop, `note` and
    `moved`. A closed stop leaves the list, or just the routes it names. The
    dict it's given is not changed."""
    corrections = active(at)
    if not corrections:
        return net
    shown = {route["id"] for route in net["routes"]}
    stops = {stop["id"]: {**stop, "routes": list(stop["routes"])} for stop in net["stops"]}
    for correction in corrections:
        stop = stops.get(correction.stop_id)
        if correction.kind == StopCorrection.Kind.SERVES:
            if correction.route_id not in shown:
                continue
            if stop is None and correction.stop_id in (known_stops or {}):
                known = known_stops[correction.stop_id]
                stop = stops[correction.stop_id] = {
                    "id": known["id"], "name": known["name"], "lat": known["lat"], "lon": known["lon"], "routes": []
                }
            if stop is not None and correction.route_id not in stop["routes"]:
                stop["routes"].append(correction.route_id)
                stop.setdefault("unofficial_routes", []).append(correction.route_id)
        elif correction.kind == StopCorrection.Kind.MOVED:
            if stop is not None:
                if correction.new_lat is not None:
                    stop["lat"], stop["lon"] = correction.new_lat, correction.new_lon
                stop["moved"] = True
                stop["note"] = correction.note
        elif correction.kind == StopCorrection.Kind.CLOSED:
            if stop is not None and correction.route_id is None:
                stops.pop(correction.stop_id)
            elif stop is not None and correction.route_id in stop["routes"]:
                stop["routes"].remove(correction.route_id)
    kept = [stop for stop in stops.values() if stop["routes"]]
    return {**net, "stops": kept}


def closed_note(stop_id, at=None):
    """The note riders read for a stop closed to every route, or None."""
    for correction in active(at):
        if (
            correction.kind == StopCorrection.Kind.CLOSED
            and correction.stop_id == stop_id
            and correction.route_id is None
        ):
            return correction.note or "This stop is closed."
    return None


def estimate_minutes(path, stop, buses, route_id, now=None):
    """Whole minutes until the soonest bus on the route reaches the stop, from
    where the buses are now; None when none can be placed.

    `path` is the route's drawn path (the feed's flat [lat, lon, ...] list, in
    the bus's direction of travel and looping back to its start), `stop` a
    dict with lat and lon, `buses` the feed's buses. A bus counts when its
    position is fresh and within OFF_PATH_METERS of the path; its distance is
    the path's length from the bus's nearest corner on to the stop's, going
    round the loop when the stop is behind it."""
    corners = _corners(path)
    if len(corners) < 2:
        return None
    now_ts = (now or timezone.now()).timestamp()
    along = _cumulative(corners)
    at_stop = _nearest(corners, (stop["lat"], stop["lon"]))
    best = None
    for bus in buses if isinstance(buses, list) else []:
        try:
            if int(bus["route"]) != route_id or now_ts - float(bus["lastUpdate"]) > FRESH_FIX_SECONDS:
                continue
            point = (float(bus["lat"]), float(bus["lon"]))
        except (KeyError, TypeError, ValueError):
            continue
        index = _nearest(corners, point)
        if meters(point, corners[index]) > OFF_PATH_METERS:
            continue
        distance = along[at_stop] - along[index]
        if distance < 0:
            distance += along[-1] + meters(corners[-1], corners[0])
        best = distance if best is None else min(best, distance)
    return None if best is None else round(best / SPEED_METERS_PER_MINUTE)


def _corners(path):
    try:
        return [(float(path[i]), float(path[i + 1])) for i in range(0, len(path) - 1, 2)]
    except (TypeError, ValueError):
        return []


def _cumulative(corners):
    total, out = 0.0, [0.0]
    for a, b in zip(corners, corners[1:]):
        total += meters(a, b)
        out.append(total)
    return out


def _nearest(corners, point):
    return min(range(len(corners)), key=lambda i: meters(point, corners[i]))


def meters(a, b):
    """The distance between two (latitude, longitude) points, in meters."""
    rad = math.pi / 180
    h = (
        math.sin((b[0] - a[0]) * rad / 2) ** 2
        + math.cos(a[0] * rad) * math.cos(b[0] * rad) * math.sin((b[1] - a[1]) * rad / 2) ** 2
    )
    return 2 * 6371000 * math.asin(math.sqrt(h))
