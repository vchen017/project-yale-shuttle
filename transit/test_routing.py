"""Choosing where to get off by time, not only by distance (faster_get_off).
The feed is mocked at transit.answer.downtowner.etas for the unit tests and at
transit.downtowner.urlopen for the page's, so no test reaches the network."""

import datetime as dt
import json
from unittest import mock
from urllib.parse import parse_qs, urlsplit

from django.core.cache import cache
from django.test import SimpleTestCase, TestCase
from django.urls import reverse

from . import answer as answers
from .downtowner import FeedUnavailable
from .next_buses import Board, Row
from .test_next_buses import ROUTES, STOPS
from .test_trips import GROVE, UNION
from .trips import Plan

NOW = dt.datetime(2026, 11, 19, 17, 0, tzinfo=dt.timezone.utc)
DESTINATION = (41.2975, -72.926)  # by Union Station
# A stop of the same route 300 m north of the destination: 4 min on foot.
GEORGE = {"id": 9, "name": "300 George St", "lat": 41.3002, "lon": -72.926, "routes": [1], "url": "/stops/9/"}
ELSEWHERE = {"id": 8, "name": "Other route's stop", "lat": 41.2976, "lon": -72.926, "routes": [2], "url": "/stops/8/"}
FAR = {"id": 7, "name": "Too far", "lat": 41.340, "lon": -72.926, "routes": [1], "url": "/stops/7/"}


def eta(minutes, bus_id=812, route_id=1):
    return {"route_id": route_id, "bus_id": bus_id, "bus_name": str(bus_id), "minutes": minutes}


def plan(walk_from=0):
    return Plan(board_at=GROVE, get_off_at=UNION, walk_to_stop=0, walk_from_stop=walk_from, walk_all_the_way=40)


def etas(**by_stop):
    """downtowner.etas answering per stop id: etas(grove=[...], union=[...], george=[...])."""
    ids = {"grove": GROVE["id"], "union": UNION["id"], "george": GEORGE["id"], "far": FAR["id"]}
    table = {ids[name]: arrivals for name, arrivals in by_stop.items()}

    def answer(stop_id):
        if table.get(stop_id) is FeedUnavailable:
            raise FeedUnavailable("down")
        return table.get(stop_id, [])

    return mock.patch("transit.answer.downtowner.etas", side_effect=answer)


STOPS_NEAR = [GROVE, UNION, GEORGE, ELSEWHERE, FAR]


class FasterGetOffTests(SimpleTestCase):
    def faster(self, plan_=None, stops=STOPS_NEAR):
        return answers.faster_get_off(plan_ or plan(), 1, DESTINATION, stops, NOW)

    def test_it_gets_off_before_a_long_wait_when_that_arrives_sooner(self):
        # The bus is at Grove in 5, at George St in 17 and, after its wait at Union Station, at Union in 35.
        with etas(grove=[eta(5)], union=[eta(35)], george=[eta(17)]):
            better, saved = self.faster()
        self.assertEqual(better.get_off_at["id"], GEORGE["id"])
        self.assertEqual(better.walk_from_stop, 4)
        self.assertEqual(saved, 30 - 16)  # the ride to Union (30) against the ride to George (12) plus the walk (4)

    def test_it_keeps_the_stop_when_the_gain_is_under_the_minimum(self):
        with etas(grove=[eta(5)], union=[eta(20)], george=[eta(13)]):  # ride 15 against 8 + 4 walk: 3 min gain, moves
            better, saved = self.faster()
        self.assertEqual((better.get_off_at["id"], saved), (GEORGE["id"], 3))
        with etas(grove=[eta(5)], union=[eta(17)], george=[eta(13)]):  # ride 12 against 8 + 4 walk: no gain, stays
            plan_, saved = self.faster()
        self.assertEqual((plan_.get_off_at["id"], saved), (UNION["id"], 0))

    def test_it_never_changes_the_plan_it_was_given(self):
        original = plan()
        with etas(grove=[eta(5)], union=[eta(35)], george=[eta(17)]):
            self.faster(original)
        self.assertEqual(original.get_off_at["id"], UNION["id"])

    def test_with_no_ride_time_for_the_planned_stop_there_is_nothing_to_compare(self):
        with etas(grove=[eta(5)], union=[], george=[eta(17)]):
            self.assertEqual(self.faster(), (plan(), 0))

    def test_a_stop_the_feed_does_not_show_the_bus_at_is_skipped(self):
        with etas(grove=[eta(5)], union=[eta(35)], george=[]):
            self.assertEqual(self.faster()[1], 0)

    def test_stops_of_other_routes_and_stops_farther_than_walking_all_the_way_are_left_out(self):
        with etas(grove=[eta(5)], union=[eta(35)], far=[eta(6)]):
            self.assertEqual(self.faster(stops=[GROVE, UNION, ELSEWHERE, FAR])[1], 0)

    def test_a_bus_that_cannot_be_named_or_reached_in_time_is_not_used(self):
        with etas(grove=[eta(5, bus_id=None)], union=[eta(35)], george=[eta(17)]):
            self.assertEqual(self.faster()[1], 0)
        late = Plan(board_at=GROVE, get_off_at=UNION, walk_to_stop=9, walk_from_stop=0, walk_all_the_way=40)
        with etas(grove=[eta(5)], union=[eta(35)], george=[eta(17)]):
            self.assertEqual(self.faster(late)[1], 0)

    def test_the_bus_is_followed_not_the_stop(self):
        # A later bus at George St (a different bus) must not be mistaken for this one.
        with etas(grove=[eta(5, 812)], union=[eta(35, 812)], george=[eta(17, 999)]):
            self.assertEqual(self.faster()[1], 0)

    def test_a_feed_that_goes_down_halfway_leaves_the_plan(self):
        with etas(grove=[eta(5)], union=[eta(35)], george=FeedUnavailable):
            self.assertEqual(self.faster(), (plan(), 0))

    def test_it_looks_at_no_more_than_the_nearest_few_stops(self):
        many = [dict(GEORGE, id=100 + i, lat=41.3002 + i * 0.00001) for i in range(30)]
        with etas(grove=[eta(5)], union=[eta(35)]) as feed:
            answers.faster_get_off(plan(), 1, DESTINATION, [GROVE, UNION, *many], NOW)
        self.assertLessEqual(feed.call_count, 2 + answers.MAX_ALTERNATIVES)


class WithFasterGetOffTests(SimpleTestCase):
    BOARD = Board(running=True, rows=[Row(1, "Blue", "Blue", "4472C4", official=[5])])

    def run_it(self, **feed):
        with etas(**feed):
            current = answers.answer(plan(), self.BOARD, 40, NOW)
            return answers.with_faster_get_off(plan(), self.BOARD, current, DESTINATION, STOPS_NEAR, 40, NOW) + (current,)

    def test_the_answer_is_rebuilt_for_the_new_stop_and_says_what_it_saves(self):
        plan_, result, before = self.run_it(grove=[eta(5)], union=[eta(35)], george=[eta(17)])
        self.assertEqual(plan_.get_off_at["id"], GEORGE["id"])
        self.assertEqual((result.instead_of, result.minutes_saved), ("Union Station", 14))
        self.assertEqual(before.ride_minutes, 30)
        self.assertEqual(result.ride_minutes, 12)
        self.assertEqual(before.arrive_at - result.arrive_at, dt.timedelta(minutes=14))

    def test_walking_is_no_longer_called_quicker_when_the_earlier_stop_beats_it(self):
        plan_, result, before = self.run_it(grove=[eta(5)], union=[eta(35)], george=[eta(17)])
        # Walking from now arrives 40 min out. The bus to Union gets there 35 min out and the earlier stop 21 min out.
        self.assertEqual(before.walk_arrive_at - before.arrive_at, dt.timedelta(minutes=5))
        self.assertEqual(result.walk_arrive_at - result.arrive_at, dt.timedelta(minutes=19))

    def test_with_nothing_better_both_come_back_untouched(self):
        plan_, result, before = self.run_it(grove=[eta(5)], union=[eta(20)], george=[])
        self.assertEqual(plan_.get_off_at["id"], UNION["id"])
        self.assertIs(result, before)
        self.assertEqual(result.instead_of, "")

    def test_no_bus_to_catch_means_nothing_to_move(self):
        no_ride = answers.Answer(answers.NO_BUS, 40)
        self.assertEqual(answers.with_faster_get_off(plan(), self.BOARD, no_ride, DESTINATION, STOPS_NEAR, 40, NOW), (plan(), no_ride))


@mock.patch("transit.downtowner.urlopen")
class TripPageTests(TestCase):
    """SOM-like trip on the page: the bus waits a long time before the stop nearest the destination."""

    def setUp(self):
        cache.clear()

    def feed(self, urlopen_arrivals):
        def urlopen(request, timeout):
            parts = urlsplit(request.full_url)
            stop = parse_qs(parts.query).get("stop", [""])[0]
            body = {
                "/routes_routes.php": ROUTES,
                "/routes_stops.php": STOPS,
                "/routes_buses.php": [],
                "/routes_eta.php": {"etas": {stop: {"etas": urlopen_arrivals.get(stop, [])}}},
            }[parts.path]
            response = mock.MagicMock()
            response.__enter__.return_value = response
            response.read.return_value = json.dumps(body).encode()
            return response

        return urlopen

    def test_the_page_gets_off_early_and_says_why(self, urlopen):
        # Stop 10 (Science Hill) to Union Station (30), route 1 (stops 10, 20, 30): the bus is at Science Hill in 5,
        # at Grove Street (20) in 15 and, after a wait, at Union Station in 50. Grove is 1.8 km from Union: a 23 min walk.
        bus = lambda minutes: {"route": 1, "bus_id": 812, "bus_name": "812", "avg": minutes}  # noqa: E731
        urlopen.side_effect = self.feed({"10": [bus(5)], "20": [bus(15)], "30": [bus(50)]})
        response = self.client.get(
            reverse("trip"),
            {"from": "Science Hill", "from_at": "41.316,-72.922", "to": "Union Station", "to_at": "41.297,-72.926"},
        )
        plan_ = response.context["plan"]
        self.assertEqual((plan_.board_at["id"], plan_.get_off_at["id"]), (10, 20))
        self.assertContains(response, "Getting off here instead of at Union Station")
        self.assertEqual(response.context["answer"].instead_of, "Union Station")

    def test_without_a_faster_stop_the_page_is_as_before(self, urlopen):
        bus = lambda minutes: {"route": 1, "bus_id": 812, "bus_name": "812", "avg": minutes}  # noqa: E731
        urlopen.side_effect = self.feed({"10": [bus(5)], "20": [bus(15)], "30": [bus(20)]})
        response = self.client.get(
            reverse("trip"),
            {"from": "Science Hill", "from_at": "41.316,-72.922", "to": "Union Station", "to_at": "41.297,-72.926"},
        )
        self.assertEqual(response.context["plan"].get_off_at["id"], 30)
        self.assertNotContains(response, "Getting off here instead")


ORIGIN = (GROVE["lat"], GROVE["lon"])
# A stop of another route 200 m north of the start: 3 min on foot. Both routes end at Union Station.
ORANGE = {"id": 6, "name": "Orange St", "lat": 41.3148, "lon": -72.925, "routes": [2], "url": "/stops/6/"}
UNION_BOTH = {**UNION, "routes": [1, 2]}
BOARD_STOPS = [GROVE, ORANGE, UNION_BOTH]


def by_stop(table):
    def answer(stop_id):
        arrivals = table.get(stop_id, [])
        if arrivals is FeedUnavailable:
            raise FeedUnavailable("down")
        return arrivals

    return mock.patch("transit.answer.downtowner.etas", side_effect=answer)


class FasterBoardingTests(SimpleTestCase):
    def plan(self):
        return Plan(board_at=GROVE, get_off_at=UNION_BOTH, walk_to_stop=0, walk_from_stop=0, walk_all_the_way=40)

    def faster(self, table):
        with by_stop(table):
            return answers.faster_boarding(self.plan(), ORIGIN, (UNION["lat"], UNION["lon"]), BOARD_STOPS, NOW)

    def test_it_boards_at_the_stop_whose_bus_gets_there_sooner(self):
        # Route 1 is at Grove in 12 and at Union in 20; route 2 is at Orange St in 4 and at Union in 12.
        better, saved = self.faster(
            {
                GROVE["id"]: [eta(12, bus_id=1, route_id=1)],
                ORANGE["id"]: [eta(4, bus_id=2, route_id=2)],
                UNION["id"]: [eta(20, bus_id=1, route_id=1), eta(12, bus_id=2, route_id=2)],
            }
        )
        self.assertEqual(better.board_at["id"], ORANGE["id"])
        self.assertEqual(better.walk_to_stop, 3)
        self.assertEqual(saved, 8)

    def test_it_keeps_the_plan_when_the_gain_is_under_the_minimum(self):
        plan = self.plan()
        with by_stop(
            {
                GROVE["id"]: [eta(5, bus_id=1, route_id=1)],
                ORANGE["id"]: [eta(4, bus_id=2, route_id=2)],
                UNION["id"]: [eta(13, bus_id=1, route_id=1), eta(12, bus_id=2, route_id=2)],
            }
        ):
            same, saved = answers.faster_boarding(plan, ORIGIN, (UNION["lat"], UNION["lon"]), BOARD_STOPS, NOW)
        self.assertIs(same, plan)
        self.assertEqual(saved, 0)

    def test_a_bus_the_rider_cannot_walk_to_in_time_is_not_used(self):
        # Route 2's bus is at Orange St in 2, but the walk there is 3.
        plan = self.plan()
        with by_stop(
            {
                GROVE["id"]: [eta(12, bus_id=1, route_id=1)],
                ORANGE["id"]: [eta(2, bus_id=2, route_id=2)],
                UNION["id"]: [eta(20, bus_id=1, route_id=1), eta(10, bus_id=2, route_id=2)],
            }
        ):
            same, _ = answers.faster_boarding(plan, ORIGIN, (UNION["lat"], UNION["lon"]), BOARD_STOPS, NOW)
        self.assertIs(same, plan)

    def test_with_no_ride_time_for_the_planned_trip_the_plan_stays(self):
        plan = self.plan()
        with by_stop({GROVE["id"]: [eta(12, bus_id=1, route_id=1)], ORANGE["id"]: [eta(4, bus_id=2, route_id=2)],
                      UNION["id"]: [eta(12, bus_id=2, route_id=2)]}):
            same, _ = answers.faster_boarding(plan, ORIGIN, (UNION["lat"], UNION["lon"]), BOARD_STOPS, NOW)
        self.assertIs(same, plan)

    def test_a_feed_that_goes_down_leaves_the_plan(self):
        plan = self.plan()
        with by_stop({GROVE["id"]: [eta(12, bus_id=1, route_id=1)], ORANGE["id"]: FeedUnavailable}):
            same, _ = answers.faster_boarding(plan, ORIGIN, (UNION["lat"], UNION["lon"]), BOARD_STOPS, NOW)
        self.assertIs(same, plan)
