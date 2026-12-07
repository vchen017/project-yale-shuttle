"""Stop corrections (#54): the table, what is in force, how it changes the
network, the next-buses page and the estimate for a stop the feed leaves out,
and the leads found in the recorded history. The feed is mocked; nothing here
reaches the network."""

import datetime as dt
from io import StringIO
from unittest import mock
from zoneinfo import ZoneInfo

from django.core.cache import cache
from django.core.exceptions import ValidationError
from django.core.management import call_command
from django.test import SimpleTestCase, TestCase
from django.urls import reverse
from django.utils import timezone

from history.models import BusPosition, Poll
from transit import corrections, demo, suggestions
from transit.models import StopCorrection
from transit.test_next_buses import feed

ET = ZoneInfo("America/New_York")
Kind = StopCorrection.Kind

# A square route, A -> B -> C -> D and back to A, the way the feed draws a loop.
PATH = [41.300, -72.930, 41.300, -72.920, 41.310, -72.920, 41.310, -72.925, 41.310, -72.930]
NIGHT = {"id": 13, "name": "Blue - Night", "short_name": "BN", "color": "4472C4", "active": True,
         "stops": [10, 20], "path": PATH}
DAY = {"id": 1, "name": "Blue - Weekday Daytime", "short_name": "BD", "color": "4472C4", "active": False,
       "stops": [10, 20, 30], "path": PATH}
STOPS = [
    {"id": 10, "name": "Start", "lat": 41.300, "lon": -72.930, "description": ""},
    {"id": 20, "name": "Corner", "lat": 41.300, "lon": -72.920, "description": ""},
    {"id": 30, "name": "North Loop", "lat": 41.310, "lon": -72.925, "description": ""},
]


def at(hour, minute=0, day=dt.date(2026, 12, 7)):
    return dt.datetime.combine(day, dt.time(hour, minute), ET)


def make(kind=Kind.SERVES, stop_id=30, route_id=13, **fields):
    defaults = {"stop_name": "North Loop", "starts_on": dt.date(2026, 12, 1), "confirmed": kind == Kind.SERVES}
    return StopCorrection.objects.create(kind=kind, stop_id=stop_id, route_id=route_id, **{**defaults, **fields})


class ValidationTests(SimpleTestCase):
    def check(self, **fields):
        base = {"kind": Kind.SERVES, "stop_id": 30, "stop_name": "N", "route_id": 13, "starts_on": dt.date(2026, 12, 1)}
        StopCorrection(**{**base, **fields}).full_clean(exclude=["created_at"])

    def test_a_good_one_passes(self):
        self.check()
        self.check(kind=Kind.MOVED, route_id=None, note="Wait at the garage", new_lat=41.3, new_lon=-72.9, confirmed=False)

    def test_a_serves_correction_names_its_route(self):
        with self.assertRaises(ValidationError) as caught:
            self.check(route_id=None)
        self.assertIn("route_id", caught.exception.message_dict)

    def test_a_moved_stop_needs_a_note_and_both_coordinates_or_neither(self):
        for fields in ({"note": ""}, {"note": "x", "new_lat": 41.3}):
            with self.assertRaises(ValidationError, msg=fields):
                self.check(kind=Kind.MOVED, route_id=None, confirmed=False, **fields)

    def test_coordinates_off_the_earth_are_refused(self):
        with self.assertRaises(ValidationError):
            self.check(kind=Kind.MOVED, route_id=None, confirmed=False, note="x", new_lat=141.3, new_lon=-72.9)

    def test_times_and_a_confirmation_are_only_for_a_stop_a_route_serves(self):
        with self.assertRaises(ValidationError):
            self.check(kind=Kind.CLOSED, route_id=None, confirmed=False, from_time=dt.time(9), to_time=dt.time(10))
        with self.assertRaises(ValidationError):
            self.check(kind=Kind.CLOSED, route_id=None, confirmed=True)

    def test_both_times_or_neither_and_the_end_not_before_the_start(self):
        with self.assertRaises(ValidationError):
            self.check(from_time=dt.time(9))
        with self.assertRaises(ValidationError):
            self.check(ends_on=dt.date(2026, 11, 30))


class ActiveTests(TestCase):
    def test_only_what_has_started_and_not_ended(self):
        started = make(Kind.CLOSED, route_id=None, starts_on=dt.date(2026, 12, 7))
        make(Kind.CLOSED, stop_id=31, route_id=None, starts_on=dt.date(2026, 12, 8))  # tomorrow
        make(Kind.CLOSED, stop_id=32, route_id=None, starts_on=dt.date(2026, 11, 1), ends_on=dt.date(2026, 12, 6))
        last_day = make(Kind.CLOSED, stop_id=33, route_id=None, starts_on=dt.date(2026, 11, 1), ends_on=dt.date(2026, 12, 7))
        self.assertCountEqual(corrections.active(at(12)), [started, last_day])

    def test_a_serves_stop_nobody_has_ridden_to_confirm_is_never_in_force(self):
        make(confirmed=False)
        self.assertEqual(corrections.active(at(20)), [])

    def test_the_eastern_date_decides_not_the_utc_one(self):
        make(Kind.CLOSED, route_id=None, starts_on=dt.date(2026, 12, 7))
        # 9 PM Eastern on Dec 6 is already Dec 7 in UTC: still before the start.
        self.assertEqual(corrections.active(at(21, day=dt.date(2026, 12, 6))), [])
        self.assertEqual(len(corrections.active(at(0, 30))), 1)

    def test_hours_of_the_day_including_a_stretch_past_midnight(self):
        make(from_time=dt.time(18), to_time=dt.time(23))
        self.assertEqual(corrections.active(at(17, 59)), [])
        self.assertEqual(len(corrections.active(at(18))), 1)
        self.assertEqual(corrections.active(at(23)), [])
        StopCorrection.objects.all().update(from_time=dt.time(22), to_time=dt.time(2))
        self.assertEqual(len(corrections.active(at(23))), 1)
        self.assertEqual(len(corrections.active(at(1))), 1)
        self.assertEqual(corrections.active(at(12)), [])


NET = {
    "running": True,
    "routes": [{"id": 13, "name": "Blue - Night", "label": "Blue", "color": "4472C4", "path": PATH}],
    "stops": [
        {"id": 10, "name": "Start", "lat": 41.300, "lon": -72.930, "routes": [13], "url": "/stops/10/"},
        {"id": 20, "name": "Corner", "lat": 41.300, "lon": -72.920, "routes": [13], "url": "/stops/20/"},
        {"id": 30, "name": "North Loop", "lat": 41.310, "lon": -72.925, "routes": [], "url": "/stops/30/"},
    ],
}
NET["stops"] = [stop for stop in NET["stops"] if stop["routes"]]  # no running route lists stop 30
KNOWN = {stop["id"]: stop for stop in STOPS}


class ApplyTests(TestCase):
    def apply(self):
        return corrections.apply(NET, KNOWN, at(20))

    def stops(self, net):
        return {stop["id"]: stop for stop in net["stops"]}

    def test_with_no_corrections_nothing_changes(self):
        self.assertIs(self.apply(), NET)

    def test_a_confirmed_stop_a_route_really_serves_is_added_and_marked(self):
        # The feed's stop list has stop 30 for the daytime Blue, so it is in the network
        # with no running route; the correction gives it the night route.
        net = {**NET, "stops": [*NET["stops"], {"id": 30, "name": "North Loop", "lat": 41.31, "lon": -72.925, "routes": [99], "url": "/stops/30/"}]}
        make()
        result = corrections.apply(net, KNOWN, at(20))
        self.assertEqual(self.stops(result)[30]["routes"], [99, 13])
        self.assertEqual(self.stops(result)[30]["unofficial_routes"], [13])

    def test_a_stop_only_a_route_that_is_not_running_lists_is_added_from_the_feeds_stops(self):
        make()
        stop = self.stops(corrections.apply(NET, KNOWN, at(20)))[30]
        self.assertEqual((stop["routes"], stop["unofficial_routes"], stop["name"]), ([13], [13], "North Loop"))
        self.assertEqual([s["id"] for s in NET["stops"]], [10, 20], "the feed's own answer is left alone")

    def test_a_stop_the_route_lists_already_is_not_marked(self):
        make(stop_id=10)
        self.assertNotIn("unofficial_routes", self.stops(self.apply())[10])

    def test_a_route_that_is_not_running_is_not_added(self):
        make(stop_id=10, route_id=7)
        self.assertEqual(self.stops(self.apply())[10]["routes"], [13])

    def test_a_moved_stop_shows_at_its_temporary_place_with_the_note(self):
        make(Kind.MOVED, stop_id=10, route_id=None, new_lat=41.305, new_lon=-72.9, note="Wait by the garage")
        stop = self.stops(self.apply())[10]
        self.assertEqual((stop["lat"], stop["lon"], stop["note"], stop["moved"]), (41.305, -72.9, "Wait by the garage", True))
        self.assertEqual(NET["stops"][0]["lat"], 41.300, "the feed's own answer is left alone")

    def test_a_moved_stop_without_a_new_place_keeps_its_spot_and_gets_the_note(self):
        make(Kind.MOVED, stop_id=10, route_id=None, note="Moved here from Chapel and Union")
        stop = self.stops(self.apply())[10]
        self.assertEqual((stop["lat"], stop["lon"]), (41.300, -72.930))
        self.assertEqual(stop["note"], "Moved here from Chapel and Union")

    def test_a_closed_stop_leaves_the_list_or_just_the_route_named(self):
        make(Kind.CLOSED, stop_id=10, route_id=None)
        make(Kind.CLOSED, stop_id=20, route_id=13)
        self.assertEqual(self.stops(self.apply()), {})

    def test_a_correction_for_a_stop_the_feed_dropped_is_ignored(self):
        make(Kind.MOVED, stop_id=777, route_id=None, note="Gone")
        make(stop_id=778)
        self.assertEqual(len(self.apply()["stops"]), 2)

    def test_the_closed_note_is_for_a_stop_closed_to_every_route(self):
        make(Kind.CLOSED, stop_id=10, route_id=None, note="Construction")
        make(Kind.CLOSED, stop_id=20, route_id=13, note="Not shown")
        self.assertEqual(corrections.closed_note(10, at(12)), "Construction")
        self.assertIsNone(corrections.closed_note(20, at(12)))


class EstimateTests(SimpleTestCase):
    NOW = at(20)

    def bus(self, lat, lon, age=30, route=13):
        return {"id": 1, "route": route, "lat": lat, "lon": lon, "lastUpdate": self.NOW.timestamp() - age}

    def along(self, *points):
        return sum(corrections.meters(a, b) for a, b in zip(points, points[1:]))

    def test_the_distance_along_the_path_over_the_measured_speed(self):
        stop = STOPS[2]
        meters = self.along((41.300, -72.930), (41.300, -72.920), (41.310, -72.920), (41.310, -72.925))  # the path's own corners
        expected = round(meters / corrections.SPEED_METERS_PER_MINUTE)
        self.assertEqual(corrections.estimate_minutes(PATH, stop, [self.bus(41.300, -72.930)], 13, self.NOW), expected)

    def test_a_bus_already_past_the_stop_goes_round_the_loop(self):
        stop = STOPS[2]
        near = corrections.estimate_minutes(PATH, stop, [self.bus(41.310, -72.9201)], 13, self.NOW)
        far = corrections.estimate_minutes(PATH, stop, [self.bus(41.310, -72.9299)], 13, self.NOW)
        self.assertLess(near, 3)
        self.assertGreater(far, 12)  # just past the stop: nearly the whole loop

    def test_the_soonest_bus_counts_and_other_routes_buses_do_not(self):
        buses = [self.bus(41.300, -72.930), self.bus(41.310, -72.920), self.bus(41.310, -72.926, route=1)]
        self.assertLessEqual(corrections.estimate_minutes(PATH, STOPS[2], buses, 13, self.NOW), 3)

    def test_a_stale_or_off_the_path_or_malformed_bus_says_nothing(self):
        stale = self.bus(41.310, -72.920, age=600)
        off = self.bus(41.330, -72.900)
        junk = [{"route": 13}, {"route": "x", "lat": 1, "lon": 1, "lastUpdate": 0}, None, "bus"]
        self.assertIsNone(corrections.estimate_minutes(PATH, STOPS[2], [stale, off, *junk], 13, self.NOW))

    def test_no_buses_or_no_path_or_a_broken_answer_is_none(self):
        self.assertIsNone(corrections.estimate_minutes(PATH, STOPS[2], [], 13, self.NOW))
        self.assertIsNone(corrections.estimate_minutes(PATH, STOPS[2], None, 13, self.NOW))
        self.assertIsNone(corrections.estimate_minutes([], STOPS[2], [self.bus(41.3, -72.93)], 13, self.NOW))
        self.assertIsNone(corrections.estimate_minutes(["a", "b", "c", "d"], STOPS[2], [self.bus(41.3, -72.93)], 13, self.NOW))


@mock.patch("transit.downtowner.urlopen")
class PagesTests(TestCase):
    def setUp(self):
        cache.clear()

    def bus(self, lat, lon):
        return {"id": 5, "name": "305", "route": 13, "lat": lat, "lon": lon, "lastUpdate": timezone.now().timestamp() - 20}

    def test_the_next_buses_page_lists_the_bus_marked_not_on_the_official_route_with_our_estimate(self, urlopen):
        urlopen.side_effect = feed(routes=[NIGHT], stops=STOPS, etas={"etas": {}}, buses=[self.bus(41.300, -72.920)])
        make(starts_on=dt.date(2026, 1, 1))
        response = self.client.get(reverse("stop", args=[30]))
        self.assertContains(response, "not on the official route")
        self.assertContains(response, "Our estimate, from the bus")
        row = response.context["board"].rows[0]
        self.assertTrue(row.unofficial)
        self.assertEqual(row.official, [])
        self.assertIsNotNone(row.ours)

    def test_without_a_confirmation_riders_never_see_the_stop_served(self, urlopen):
        urlopen.side_effect = feed(routes=[NIGHT], stops=STOPS, etas={"etas": {}}, buses=[self.bus(41.300, -72.920)])
        make(confirmed=False, starts_on=dt.date(2026, 1, 1))
        response = self.client.get(reverse("stop", args=[30]))
        self.assertNotContains(response, "not on the official route")
        self.assertEqual(response.context["board"].rows, [])

    def test_with_the_buses_feed_down_the_row_still_shows_without_a_time(self, urlopen):
        urlopen.side_effect = feed(routes=[NIGHT], stops=STOPS, etas={"etas": {}}, buses=None)
        make(starts_on=dt.date(2026, 1, 1))
        row = self.client.get(reverse("stop", args=[30])).context["board"].rows[0]
        self.assertTrue(row.unofficial)
        self.assertIsNone(row.ours)

    def test_a_listed_stop_is_not_marked_and_keeps_our_usual_prediction(self, urlopen):
        urlopen.side_effect = feed(routes=[NIGHT], stops=STOPS, etas={"etas": {}}, buses=[])
        make(starts_on=dt.date(2026, 1, 1))
        row = self.client.get(reverse("stop", args=[10])).context["board"].rows[0]
        self.assertFalse(row.unofficial)

    def test_a_moved_stop_shows_its_note_on_its_page(self, urlopen):
        urlopen.side_effect = feed(routes=[NIGHT], stops=STOPS, etas={"etas": {}}, buses=[])
        make(Kind.MOVED, stop_id=10, route_id=None, note="Wait at the garage door", starts_on=dt.date(2026, 1, 1))
        self.assertContains(self.client.get(reverse("stop", args=[10])), "Wait at the garage door")

    def test_a_closed_stop_still_has_a_page_that_says_so(self, urlopen):
        urlopen.side_effect = feed(routes=[NIGHT], stops=STOPS, etas={"etas": {}}, buses=[])
        make(Kind.CLOSED, stop_id=10, route_id=None, note="Closed for construction", starts_on=dt.date(2026, 1, 1))
        self.assertContains(self.client.get(reverse("stop", args=[10])), "Closed for construction")

    def test_a_moved_stop_is_where_the_trip_plan_walks_to(self, urlopen):
        urlopen.side_effect = feed(routes=[NIGHT], stops=STOPS, etas={"etas": {}}, buses=[])
        make(Kind.MOVED, stop_id=20, route_id=None, new_lat=41.30001, new_lon=-72.92999, note="Temporary stop", starts_on=dt.date(2026, 1, 1))
        response = self.client.get(reverse("trip"), {"from": "Start", "from_at": "41.3001,-72.9299", "to": "Far", "to_at": "41.3099,-72.9249"})
        plan = response.context["plan"]
        self.assertEqual((plan.board_at["id"], plan.board_at["note"]), (20, "Temporary stop"))
        self.assertEqual((plan.board_at["lat"], plan.board_at["lon"]), (41.30001, -72.92999))
        self.assertContains(response, "Temporary stop")


class SuggestionTests(SimpleTestCase):
    def sightings(self, route_id, stop, days, hour=20, spare=0.0):
        return [
            (route_id, at(hour, 5, dt.date(2026, 11, day)).astimezone(dt.timezone.utc), stop["lat"] + spare, stop["lon"], None)
            for day in days
        ]

    def test_a_stop_a_route_passes_on_enough_days_but_does_not_list_is_a_lead(self):
        found = suggestions.candidates(self.sightings(13, STOPS[2], [2, 3, 4]), STOPS, {13: {10, 20}})
        self.assertEqual([(item["route_id"], item["stop_id"], item["days"]) for item in found], [(13, 30, 3)])
        self.assertEqual(found[0]["hours"], {20: 3})

    def test_a_listed_stop_two_days_one_bus_or_far_away_is_not(self):
        listed = suggestions.candidates(self.sightings(13, STOPS[2], [2, 3, 4]), STOPS, {13: {30}})
        two_days = suggestions.candidates(self.sightings(13, STOPS[2], [2, 3]), STOPS, {13: {10}})
        far = suggestions.candidates(self.sightings(13, STOPS[2], [2, 3, 4], spare=0.0012), STOPS, {13: {10}})
        self.assertEqual((listed, two_days, far), ([], [], []))

    def test_a_route_with_no_stop_list_is_left_alone(self):
        self.assertEqual(suggestions.candidates(self.sightings(13, STOPS[2], [2, 3, 4]), STOPS, {}), [])

    def test_a_stale_gps_fix_is_not_a_sighting(self):
        old = [(r, t, lat, lon, t - dt.timedelta(minutes=10)) for r, t, lat, lon, _ in self.sightings(13, STOPS[2], [2, 3, 4])]
        self.assertEqual(suggestions.candidates(old, STOPS, {13: {10}}), [])

    def test_the_hour_window_is_the_shortest_stretch_even_past_midnight(self):
        self.assertEqual(suggestions.hour_window([18, 19, 21]), (18, 22))
        self.assertEqual(suggestions.hour_window([22, 23, 0, 1]), (22, 2))
        self.assertIsNone(suggestions.hour_window([]))
        self.assertEqual(suggestions.hour_window(range(24)), (0, 24))

    def test_the_speed_is_the_median_over_pairs_on_the_path_and_ignores_the_rest(self):
        first = (41.300, -72.930)
        one_minute_on = corrections.meters(first, (41.300, -72.920)) / 4  # 4 minutes for the first leg's 836 m, so 209 m a minute
        pairs = [(PATH, first, (41.300, -72.920), 4), (PATH, first, (41.330, -72.900), 4), (PATH, first, first, 4), (["x"], first, first, 4)]
        self.assertAlmostEqual(suggestions.speed_meters_per_minute(pairs), one_minute_on, places=3)
        self.assertIsNone(suggestions.speed_meters_per_minute(pairs[1:]))


@mock.patch("transit.downtowner.stops", return_value=STOPS)
@mock.patch("transit.downtowner.routes", return_value=[NIGHT])
class CommandTests(TestCase):
    def record(self, day):
        poll = Poll.objects.create(polled_at=at(20, 5, dt.date(2026, 11, day)))
        BusPosition.objects.create(
            poll=poll, polled_at=poll.polled_at, bus_id=5, bus_name="305", route_id=13, route_name="Blue - Night",
            lat=41.310, lon=-72.925,
        )

    def test_it_lists_the_leads_and_saves_them_unconfirmed_once(self, routes, stops):
        for day in (2, 3, 4):
            self.record(day)
        out = StringIO()
        call_command("suggest_stop_corrections", "--since", "2026-11-01", "--until", "2026-11-30", "--save", stdout=out)
        call_command("suggest_stop_corrections", "--since", "2026-11-01", "--until", "2026-11-30", "--save", stdout=StringIO())
        self.assertIn("Blue - Night (route 13) passes North Loop (stop 30): 3 sightings on 3 days", out.getvalue())
        saved = StopCorrection.objects.get()
        self.assertEqual((saved.stop_id, saved.route_id, saved.confirmed), (30, 13, False))
        self.assertEqual((saved.from_time, saved.to_time), (dt.time(20), dt.time(21)))
        self.assertEqual(corrections.active(at(20, 30)), [], "an unconfirmed lead is never shown")

    def test_without_history_it_finds_nothing(self, routes, stops):
        out = StringIO()
        call_command("suggest_stop_corrections", "--since", "2026-11-01", stdout=out)
        self.assertIn("0 stops", out.getvalue())

    def test_the_speed_option_runs(self, routes, stops):
        out = StringIO()
        call_command("suggest_stop_corrections", "--since", "2026-11-01", "--speed", stdout=out)
        self.assertNotIn("Traceback", out.getvalue())


class DemoTests(TestCase):
    def test_the_state_st_note_is_created_once_and_an_admins_edit_is_kept(self):
        demo.seed({}, StringIO())
        correction = StopCorrection.objects.get()
        self.assertEqual((correction.kind, correction.stop_id, correction.route_id), (Kind.MOVED, 115, None))
        self.assertEqual(correction.starts_on, dt.date(2026, 11, 1))
        correction.note, correction.ends_on = "Edited by an admin", dt.date(2026, 12, 20)
        correction.save()
        demo.seed({}, StringIO())
        correction.refresh_from_db()
        self.assertEqual((StopCorrection.objects.count(), correction.note, correction.ends_on), (1, "Edited by an admin", dt.date(2026, 12, 20)))
