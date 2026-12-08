"""Tests for the map's view of the shuttle network (#71). In their own file, so
they don't collide with the next-buses page's tests in transit/test_next_buses.py."""

import datetime as dt
from unittest import mock
from zoneinfo import ZoneInfo

from django.test import TestCase, override_settings
from django.urls import path

from transit import network
from transit.models import StopCorrection

# A URL list without the next-buses page, to check stops then link nowhere.
urlpatterns = [path("elsewhere/", lambda request: None, name="elsewhere")]

ROUTES = [
    {"id": 1, "name": "Blue - Weekday Daytime", "color": "4472C4", "active": True, "stops": [10, 11], "path": [41.3, -72.9, 41.31, -72.92]},
    {"id": 2, "name": "Orange", "color": "not a colour", "active": True, "stops": [11, 12], "path": []},
    {"id": 3, "name": "Night", "color": "000000", "active": False, "stops": [13], "path": [41.3, -72.9]},
]
STOPS = [
    {"id": 10, "name": "Science Hill", "lat": 41.316, "lon": -72.922},
    {"id": 11, "name": "Grove Street", "lat": 41.312, "lon": -72.925},
    {"id": 12, "name": "Broadway", "lat": 41.311, "lon": -72.931},
    {"id": 13, "name": "Night-only stop", "lat": 41.30, "lon": -72.93},
    {"id": 14, "name": "Served by nobody", "lat": 41.29, "lon": -72.94},
    {"id": 15, "name": "No coordinates", "lat": None, "lon": None},
]


@mock.patch("transit.downtowner.stops", return_value=STOPS)
class NetworkTests(TestCase):
    @mock.patch("transit.downtowner.routes", return_value=ROUTES)
    def test_only_the_routes_running_now_and_the_stops_they_serve(self, routes, stops):
        result = network.network()
        self.assertTrue(result["running"])
        self.assertEqual([route["id"] for route in result["routes"]], [1, 2])
        served = {stop["id"]: stop["routes"] for stop in result["stops"]}
        self.assertEqual(served, {10: [1], 11: [1, 2], 12: [2]})

    @mock.patch("transit.downtowner.routes", return_value=ROUTES)
    def test_route_colours_are_six_hex_digits(self, routes, stops):
        colours = {route["label"]: route["color"] for route in network.network()["routes"]}
        self.assertEqual(colours, {"Blue": "4472C4", "Orange": network.DEFAULT_COLOR})

    @mock.patch("transit.downtowner.routes", return_value=ROUTES)
    def test_chips_get_a_short_label(self, routes, stops):
        blue = network.network()["routes"][0]
        self.assertEqual((blue["name"], blue["label"]), ("Blue - Weekday Daytime", "Blue"))

    @mock.patch("transit.downtowner.routes", return_value=[dict(route, active=False) for route in ROUTES])
    def test_with_nothing_running_it_shows_every_route(self, routes, stops):
        result = network.network()
        self.assertFalse(result["running"])
        self.assertEqual(len(result["routes"]), 3)
        self.assertIn(13, [stop["id"] for stop in result["stops"]])

    @mock.patch("transit.downtowner.routes", return_value=ROUTES)
    def test_stops_link_to_their_next_buses_page(self, routes, stops):
        self.assertEqual(network.network()["stops"][0]["url"], "/stops/10/")
        with override_settings(ROOT_URLCONF="transit.test_network"):
            self.assertEqual({stop["url"] for stop in network.network()["stops"]}, {None})

    @mock.patch("transit.downtowner.routes", side_effect=network.downtowner.FeedUnavailable("down"))
    def test_an_unavailable_feed_raises(self, routes, stops):
        with self.assertRaises(network.downtowner.FeedUnavailable):
            network.network()


def et(hour, day=dt.date(2026, 12, 8)):
    return dt.datetime.combine(day, dt.time(hour), ZoneInfo("America/New_York"))


@mock.patch("transit.downtowner.stops", return_value=STOPS)
@mock.patch("transit.downtowner.routes", return_value=ROUTES)
class NetworkAtTests(TestCase):
    """network_at (#237): the network a trip planned for a later hour rides
    on, with the stop corrections in force at that hour. The live network()
    keeps reading them at now: the next-buses page and the map are live."""

    def night_stop(self):
        # The daytime Blue (1) really serves Broadway (12) after 10 PM, though
        # only the Orange lists it.
        return StopCorrection.objects.create(
            kind=StopCorrection.Kind.SERVES, stop_id=12, stop_name="Broadway", route_id=1,
            starts_on=dt.date(2026, 12, 1), from_time=dt.time(22), to_time=dt.time(2), confirmed=True,
        )

    def served(self, net):
        return {stop["id"]: (stop["routes"], stop.get("unofficial_routes")) for stop in net["stops"]}

    def test_the_routes_asked_for_even_when_the_feed_has_them_not_running_now(self, routes, stops):
        result = network.network_at(et(23), {3})
        self.assertTrue(result["running"])
        self.assertEqual([route["id"] for route in result["routes"]], [3])
        self.assertEqual(self.served(result), {13: ([3], None)})
        self.assertEqual(result["stops"][0]["url"], "/stops/13/")

    def test_routes_not_asked_for_or_not_in_the_feed_are_left_out(self, routes, stops):
        result = network.network_at(et(23), {1, 99})
        self.assertEqual([route["id"] for route in result["routes"]], [1])
        self.assertEqual(self.served(result), {10: ([1], None), 11: ([1], None)})

    def test_a_correction_in_force_at_that_hour_is_applied_and_one_in_force_only_now_is_not(self, routes, stops):
        self.night_stop()
        self.assertEqual(self.served(network.network_at(et(23), {1}))[12], ([1], [1]))
        self.assertNotIn(12, self.served(network.network_at(et(14), {1})))
        with mock.patch("django.utils.timezone.now", return_value=et(23)):
            # Checked at 11 PM for an event at 2 PM tomorrow: the night stop is
            # in force now, but not when the rider rides.
            self.assertNotIn(12, self.served(network.network_at(et(14, dt.date(2026, 12, 9)), {1})))

    def test_the_live_network_reads_the_corrections_in_force_now(self, routes, stops):
        self.night_stop()
        with mock.patch("django.utils.timezone.now", return_value=et(14)):
            self.assertEqual(self.served(network.network())[12], ([2], None))
        with mock.patch("django.utils.timezone.now", return_value=et(23)):
            self.assertEqual(self.served(network.network())[12], ([2, 1], [1]))

    def test_an_unavailable_feed_raises(self, routes, stops):
        routes.side_effect = network.downtowner.FeedUnavailable("down")
        with self.assertRaises(network.downtowner.FeedUnavailable):
            network.network_at(et(23), {3})
