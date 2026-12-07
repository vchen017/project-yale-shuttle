"""Find stops a route's buses pass that its official list leaves out (#54).

    python manage.py suggest_stop_corrections --since 2026-10-26
    python manage.py suggest_stop_corrections --since 2026-10-26 --save
    python manage.py suggest_stop_corrections --since 2026-10-26 --speed

Reads the recorded bus positions already imported into this database
(`import_history`) and today's routes and stops from the live feed. With
--save, each lead is stored as an unconfirmed "really serves" correction in
the admin, which riders never see until someone rides the bus and ticks
"confirmed". With --speed, prints how fast buses cover their routes' paths,
the figure `transit.corrections.SPEED_METERS_PER_MINUTE` is set from.
"""

import datetime as dt
import statistics
from collections import defaultdict
from zoneinfo import ZoneInfo

from django.core.management.base import BaseCommand, CommandError

from history.models import BusPosition
from transit import downtowner, suggestions
from transit.models import StopCorrection

EASTERN = ZoneInfo("America/New_York")


class Command(BaseCommand):
    help = "List the stops each route's buses pass that its official stop list leaves out."

    def add_arguments(self, parser):
        parser.add_argument("--since", required=True, help="First Eastern day to read (YYYY-MM-DD).")
        parser.add_argument("--until", help="Last Eastern day to read (YYYY-MM-DD); today by default.")
        parser.add_argument("--min-days", type=int, default=suggestions.MIN_DAYS, help="Fewest different days a route's buses must be seen at the stop.")
        parser.add_argument("--top", type=int, default=40, help="How many leads to list, strongest first.")
        parser.add_argument("--save", action="store_true", help="Store each lead as an unconfirmed correction.")
        parser.add_argument("--speed", action="store_true", help="Print the buses' speed along their paths.")

    def handle(self, *args, **options):
        try:
            since = dt.date.fromisoformat(options["since"])
            until = dt.date.fromisoformat(options["until"]) if options["until"] else dt.datetime.now(EASTERN).date()
        except ValueError as error:
            raise CommandError("Dates look like 2026-10-26.") from error
        start = dt.datetime.combine(since, dt.time.min, EASTERN)
        end = dt.datetime.combine(until + dt.timedelta(days=1), dt.time.min, EASTERN)
        try:
            routes = downtowner.routes()
            stops = [s for s in downtowner.stops() if s.get("lat") is not None and s.get("lon") is not None]
        except downtowner.FeedUnavailable as error:
            raise CommandError(f"The live feed is down: {error}") from error

        rows = BusPosition.objects.filter(polled_at__gte=start, polled_at__lt=end)
        if options["speed"]:
            self._speed(rows, routes)
            return
        listed = {route["id"]: set(route.get("stops") or []) for route in routes}
        route_names = {route["id"]: route["name"] for route in routes}
        positions = rows.values_list("route_id", "polled_at", "lat", "lon", "last_update").iterator(chunk_size=5000)
        found = suggestions.candidates(positions, stops, listed, min_days=options["min_days"])
        self.stdout.write(
            f"{since} to {until}: {len(found)} stops a route's buses pass that it doesn't list"
            + (f" (the strongest {options['top']} follow)" if len(found) > options["top"] else "")
        )
        for item in found[: options["top"]]:
            window = suggestions.hour_window(item["hours"])
            self.stdout.write(
                f"  {route_names.get(item['route_id'], item['route_id'])} (route {item['route_id']}) "
                f"passes {item['stop_name']} (stop {item['stop_id']}): {item['sightings']} sightings on "
                f"{item['days']} days, Eastern hours {window[0]}:00 to {window[1] % 24}:00"
            )
            if options["save"] and not StopCorrection.objects.filter(
                kind=StopCorrection.Kind.SERVES, stop_id=item["stop_id"], route_id=item["route_id"]
            ).exists():
                StopCorrection.objects.create(
                    kind=StopCorrection.Kind.SERVES,
                    stop_id=item["stop_id"],
                    stop_name=item["stop_name"],
                    route_id=item["route_id"],
                    from_time=dt.time(window[0]),
                    to_time=dt.time(window[1] % 24),
                    note=f"Found in the recorded history: {item['sightings']} sightings on {item['days']} days.",
                    starts_on=since,
                )
                self.stdout.write("    saved, unconfirmed: ride the bus, then tick “confirmed” in /admin/")

    def _speed(self, rows, routes):
        paths = {route["id"]: route.get("path") or [] for route in routes}
        by_bus = defaultdict(list)
        for route_id, bus_id, polled_at, lat, lon in rows.order_by("polled_at").values_list(
            "route_id", "bus_id", "polled_at", "lat", "lon"
        ).iterator(chunk_size=5000):
            by_bus[(route_id, bus_id)].append((polled_at, (lat, lon)))
        pairs_by_route = defaultdict(list)
        for (route_id, _), track in by_bus.items():
            for (t1, p1), (t2, p2) in zip(track, track[1:]):
                minutes = (t2 - t1).total_seconds() / 60
                if 0 < minutes <= 6 and route_id in paths:
                    pairs_by_route[route_id].append((paths[route_id], p1, p2, minutes))
        every = []
        for route_id, pairs in sorted(pairs_by_route.items()):
            speed = suggestions.speed_meters_per_minute(pairs)
            if speed:
                self.stdout.write(f"  route {route_id}: {speed:.0f} m/min from {len(pairs)} pairs of polls")
                every.append(speed)
        if every:
            self.stdout.write(f"Median of the routes' medians: {statistics.median(every):.0f} m/min")
