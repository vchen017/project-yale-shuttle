"""Stops a route's buses really pass that its official list leaves out (#54).

From the recorded bus positions (#22): a position counts as at a stop when it
is within NEAR_METERS of it. A route that has such positions at a stop its
stop list doesn't name, on at least MIN_DAYS different days, is a candidate,
with the hours of the day the positions fall in. A candidate is only a lead:
before riders see it, one of us rides the bus to confirm it picks people up
there (the correction's `confirmed` box).

The recorded polls are five minutes apart, so a bus rarely lands within 75 m
of a stop it passes; the days threshold, not the count, is what separates a
route that really goes by from a bus that happened to be near once.
"""

import statistics
from collections import defaultdict
from zoneinfo import ZoneInfo

from . import corrections

EASTERN = ZoneInfo("America/New_York")
NEAR_METERS = 75  # the same distance the issue used to say a bus is on a path
MIN_DAYS = 3  # different Eastern days a route's buses must be seen at the stop
MIN_SIGHTINGS = 3
FRESH_SECONDS = 180  # a position older than this at the poll says nothing about where the bus was


def candidates(positions, stops, listed_by_route, min_days=MIN_DAYS):
    """Stops each route's buses pass but the route doesn't list.

    `positions` yields (route_id, polled_at, lat, lon, last_update) — the
    last two may be None — with aware datetimes; `stops` is a list of dicts
    with id, name, lat, lon; `listed_by_route` maps a route id to the stop ids
    its official list names. Routes without a list are left alone, since
    nothing says what's missing. Returns dicts with route_id, stop_id,
    stop_name, sightings, days and hours (Eastern hour of day -> sightings),
    most sightings first. A bus passing a stop on a street its route shares
    with another counts too, so the strongest leads are often roads two routes
    share: a bus that passes isn't a bus that stops, which is why riding it
    comes next."""
    found = defaultdict(lambda: {"sightings": 0, "days": set(), "hours": defaultdict(int)})
    for route_id, polled_at, lat, lon, last_update in positions:
        listed = listed_by_route.get(route_id)
        if listed is None:
            continue
        if last_update is not None and (polled_at - last_update).total_seconds() > FRESH_SECONDS:
            continue
        local = polled_at.astimezone(EASTERN)
        for stop in stops:
            if stop["id"] in listed:
                continue
            if abs(stop["lat"] - lat) > 0.0015 or abs(stop["lon"] - lon) > 0.002:
                continue  # about 170 m: too far to bother measuring
            if corrections.meters((lat, lon), (stop["lat"], stop["lon"])) <= NEAR_METERS:
                entry = found[(route_id, stop["id"])]
                entry["sightings"] += 1
                entry["days"].add(local.date())
                entry["hours"][local.hour] += 1
    names = {stop["id"]: stop["name"] for stop in stops}
    result = [
        {
            "route_id": route_id,
            "stop_id": stop_id,
            "stop_name": names[stop_id],
            "sightings": entry["sightings"],
            "days": len(entry["days"]),
            "hours": dict(sorted(entry["hours"].items())),
        }
        for (route_id, stop_id), entry in found.items()
        if len(entry["days"]) >= min_days and entry["sightings"] >= MIN_SIGHTINGS
    ]
    return sorted(result, key=lambda item: (-item["sightings"], item["route_id"], item["stop_id"]))


def hour_window(hours):
    """The Eastern hours a stop was seen in, as (first hour, hour after the
    last): the shortest stretch of the clock holding them all, which may run
    past midnight (22 to 2). (0, 24) when they spread over the whole day."""
    seen = sorted(set(hours))
    if not seen:
        return None
    # The biggest empty stretch between neighbouring hours (wrapping at midnight) is outside the window.
    gaps = [(seen[(i + 1) % len(seen)] - seen[i]) % 24 or 24 for i in range(len(seen))]
    widest = max(range(len(seen)), key=lambda i: gaps[i])
    start, end = seen[(widest + 1) % len(seen)], (seen[widest] + 1) % 24
    return (0, 24) if len(seen) == 24 or gaps[widest] <= 1 else (start, end if end else 24)


def speed_meters_per_minute(pairs):
    """The median speed over a route's path, in meters a minute, from pairs of
    one bus's consecutive polls: (path, (lat, lon), (lat, lon), minutes
    between them). Only pairs where both positions are on the path and the
    bus moved forward a plausible stretch count, so a bus parked at the
    garage doesn't drag the figure down. None with no usable pair."""
    speeds = []
    for path, first, second, minutes in pairs:
        corners = corrections._corners(path)
        if len(corners) < 2 or minutes <= 0:
            continue
        along = corrections._cumulative(corners)
        loop = along[-1] + corrections.meters(corners[-1], corners[0])
        a, b = corrections._nearest(corners, first), corrections._nearest(corners, second)
        if corrections.meters(first, corners[a]) > corrections.OFF_PATH_METERS:
            continue
        if corrections.meters(second, corners[b]) > corrections.OFF_PATH_METERS:
            continue
        distance = (along[b] - along[a]) % loop
        if 0 < distance < 0.5 * loop and distance / minutes < 600:
            speeds.append(distance / minutes)
    return statistics.median(speeds) if speeds else None
