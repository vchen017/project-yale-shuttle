"""The shuttle network for the home page's map: the routes running now and the
stops they serve, from the live feed (#71).

    network() -> {"running": True, "routes": [...], "stops": [...]}

network_at() is the same network for a later hour, the one a trip planned for
tonight's event rides on (#237).

Each stop links to its next-buses page (#24) once that page exists.
"""

import re
from collections import defaultdict

from django.urls import NoReverseMatch, reverse

from . import corrections, downtowner

DEFAULT_COLOR = "00356b"  # Yale blue, for a route the feed gives no usable colour
_HEX_COLOR = re.compile(r"^[0-9A-Fa-f]{6}$")


def network():
    """The routes running now, and the stops they serve.

    Corrections we hold (transit.corrections, #54) are applied: stops a route
    really serves though the feed doesn't list them, stops moved or closed.

    Late at night, when no route runs, it returns every route and its stops,
    with `running` False, so the map still shows where the shuttles go.
    Raises downtowner.FeedUnavailable when the feed is down.
    """
    every_route = downtowner.routes()
    running = [route for route in every_route if route.get("active")]
    return _network(running or every_route, running=bool(running))


def network_at(at, route_ids):
    """The network at a later time `at`, for a trip planned ahead (#237): the
    routes in `route_ids`, the ones the recorded polls say run then
    (calendars.plans.routes_running_at), whether or not the feed has them
    running now, and the stops they serve, with the corrections in force at
    `at` instead of now. In the afternoon the feed has no night Blue running,
    so network() has neither it nor a stop it really serves only at night,
    and a plan for tonight's event needs both. A route the feed no longer
    lists is left out. Raises downtowner.FeedUnavailable when the feed is
    down."""
    shown = [route for route in downtowner.routes() if route["id"] in route_ids]
    return _network(shown, running=bool(shown), at=at)


def _network(shown, running, at=None):
    """The network of the routes in `shown` (the feed's route dicts): their
    stops, with the corrections in force at `at` (default now) applied.
    `running` is what the answer says about whether any route runs."""
    routes_at = defaultdict(list)  # stop id -> ids of the shown routes that serve it
    for route in shown:
        for stop_id in route.get("stops") or []:
            routes_at[stop_id].append(route["id"])

    feed_stops = [stop for stop in downtowner.stops() if stop.get("lat") is not None and stop.get("lon") is not None]
    stops = [
        {
            "id": stop["id"],
            "name": stop["name"],
            "lat": stop["lat"],
            "lon": stop["lon"],
            "routes": routes_at[stop["id"]],
            "url": stop_url(stop["id"]),
        }
        for stop in feed_stops
        if stop["id"] in routes_at
    ]
    net = corrections.apply({
        "running": running,
        "routes": [
            {
                "id": route["id"],
                "name": route["name"],
                # "Blue - Weekday Daytime" -> "Blue": short enough for a chip
                "label": route["name"].split(" - ")[0],
                "color": _color(route.get("color")),
                "path": route.get("path") or [],
            }
            for route in shown
        ],
        "stops": stops,
    }, {stop["id"]: stop for stop in feed_stops}, at=at)
    for stop in net["stops"]:
        stop.setdefault("url", stop_url(stop["id"]))  # a stop a correction added
    return net


def stop_url(stop_id):
    """The stop's next-buses page (#24, the URL named "stop"), or None until it exists."""
    try:
        return reverse("stop", args=[stop_id])
    except NoReverseMatch:
        return None


def text_color(color):
    """Text that reads on a route colour (six hex digits): dark on a light
    colour, white on a dark one."""
    r, g, b = (int(color[i : i + 2], 16) / 255 for i in (0, 2, 4))
    return "#212529" if 0.2126 * r + 0.7152 * g + 0.0722 * b > 0.6 else "#fff"


def _color(value):
    """The route's colour as six hex digits; the map puts it in a style."""
    return value if isinstance(value, str) and _HEX_COLOR.match(value) else DEFAULT_COLOR
