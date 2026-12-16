"""Step-free travel (#15). The Downtowner feed is mocked at
transit.downtowner.urlopen with the next-buses page's stand-in, so no test
reaches the network, and our predictions are mocked."""

from io import StringIO
from unittest import mock
from urllib.error import URLError

from django.contrib.auth import get_user_model
from django.core.cache import cache
from django.core.exceptions import ValidationError
from django.test import TestCase
from django.urls import reverse

from transit.test_next_buses import ROUTES, feed

from . import demo
from .admin import AccessibleRouteForm
from .models import (
    AccessibleBus,
    AccessibleRoute,
    AccessibleVan,
    FilterChoice,
    bus_number,
)

# At Science Hill (stop 10): Blue (route 1) and Orange (route 2) are running.
# Bus names as the live feed writes them, "#" and all.
ETAS = {
    "etas": {"10": {"etas": [
        {"route": 1, "bus_id": 69725, "bus_name": "#41", "avg": 2},
        {"route": 1, "bus_id": 69729, "bus_name": "#42", "avg": 9},
        {"route": 1, "bus_id": 69732, "bus_name": "#43", "avg": 17},
        {"route": 2, "bus_id": 69735, "bus_name": "#44", "avg": 5},
    ]}},
}


def make_van(**fields):
    return AccessibleVan.objects.create(
        **{"name": "Test van", "summary": "Door to door.", "how_to_book": "Use the app.\nOr call.",
           "hours": "Weekdays", "phone": "203-555-0100", **fields}
    )


class BusNumberTests(TestCase):
    def test_the_feeds_name_and_what_an_admin_types_are_the_same_bus(self):
        self.assertEqual(bus_number("#301"), "301")
        self.assertEqual(bus_number(" # 301 "), "301")
        self.assertEqual(bus_number("301"), "301")

    def test_nothing_usable_is_no_bus(self):
        for name in ("", None, "#", "3 01", "<script>", "x" * 11):
            self.assertEqual(bus_number(name), "", name)

    def test_an_admin_typing_the_hash_saves_the_number(self):
        bus = AccessibleBus(number="#301")
        bus.full_clean()
        self.assertEqual(bus.number, "301")
        self.assertEqual(str(bus), "#301")

    def test_an_admin_typing_something_else_is_told_how(self):
        with self.assertRaisesMessage(ValidationError, "such as #301"):
            AccessibleBus(number="the blue one").full_clean()

    def test_a_van_phone_must_be_a_whole_number(self):
        with self.assertRaisesMessage(ValidationError, "10-digit"):
            make_van(phone="203-281-5470 prompt 1").full_clean()
        make_van(name="Other", phone="(203) 281-5470").full_clean()
        self.assertEqual(make_van(name="Third", phone="203-281-5470").phone_link, "2032815470")


@mock.patch("transit.next_buses.predict_minutes", return_value=3)
@mock.patch("transit.downtowner.urlopen")
class StepFreeFilterTests(TestCase):
    def setUp(self):
        cache.clear()
        self.rider = get_user_model().objects.create_user("rider@example.com", "rider@example.com", "pw")
        self.van = make_van()

    def get(self, **query):
        return self.client.get(reverse("stop", args=[10]), query)

    def turn(self, on, next_url="/stops/10/"):
        return self.client.post(reverse("step_free"), {"on": "1" if on else "0", "next": next_url})

    def rows(self, response):
        return {row.route_id: row for row in response.context["board"].rows}

    def test_off_it_shows_every_bus_and_offers_the_button(self, urlopen, predict):
        urlopen.side_effect = feed(etas=ETAS)
        AccessibleRoute.objects.create(route_id=1, route_name="Blue - Weekday Daytime")

        response = self.get()

        self.assertEqual(set(self.rows(response)), {1, 2})
        self.assertContains(response, "Step-free only")
        self.assertContains(response, 'aria-pressed="false"')
        self.assertNotContains(response, "step-free route")
        self.assertNotContains(response, "Test van")

    def test_a_logged_in_riders_choice_is_remembered(self, urlopen, predict):
        urlopen.side_effect = feed(etas=ETAS)
        AccessibleRoute.objects.create(route_id=1, route_name="Blue - Weekday Daytime")
        self.client.force_login(self.rider)

        response = self.turn(True, "/stops/10/?to=20")

        self.assertRedirects(response, "/stops/10/?to=20", fetch_redirect_response=False)
        self.assertTrue(FilterChoice.objects.get(user=self.rider).step_free_only)
        # A new log-in, as on another device, still has it on.
        self.client.logout()
        self.client.force_login(self.rider)
        response = self.get()
        self.assertEqual(set(self.rows(response)), {1})
        self.assertContains(response, 'aria-pressed="true"')
        self.assertContains(response, "step-free route")
        self.assertContains(response, "Hiding 1 route with no step-free bus on the way.")

        self.turn(False)
        self.assertFalse(FilterChoice.objects.get(user=self.rider).step_free_only)
        self.assertEqual(set(self.rows(self.get())), {1, 2})

    def test_an_off_site_next_sends_the_rider_to_the_stops_page(self, urlopen, predict):
        urlopen.side_effect = feed(etas=ETAS)
        AccessibleRoute.objects.create(route_id=1, route_name="Blue - Weekday Daytime")

        response = self.turn(True, "https://evil.example/stops/10/")

        self.assertRedirects(response, reverse("stops"), fetch_redirect_response=False)
        # An absolute address counts as off-site too, even on our own host:
        # the button's forms only ever post the page's own path.
        response = self.turn(False, "http://testserver/stops/10/")
        self.assertEqual(response["Location"], reverse("stops"))
        # And a protocol-relative one, which a browser would read as https://evil.example.
        response = self.turn(True, "//evil.example/stops/10/")
        self.assertEqual(response["Location"], reverse("stops"))

    def test_without_an_account_it_lasts_the_browser_session(self, urlopen, predict):
        urlopen.side_effect = feed(etas=ETAS)
        AccessibleRoute.objects.create(route_id=2, route_name="Orange")

        self.turn(True)

        self.assertEqual(set(self.rows(self.get())), {2})
        self.assertFalse(FilterChoice.objects.exists())

    def test_one_riders_choice_is_not_anothers(self, urlopen, predict):
        urlopen.side_effect = feed(etas=ETAS)
        AccessibleRoute.objects.create(route_id=2, route_name="Orange")
        FilterChoice.objects.create(user=self.rider, step_free_only=True)
        other = get_user_model().objects.create_user("other@example.com", "other@example.com", "pw")
        self.client.force_login(other)
        self.assertEqual(set(self.rows(self.get())), {1, 2})

    def test_a_step_free_bus_keeps_only_its_own_times(self, urlopen, predict):
        urlopen.side_effect = feed(etas=ETAS)
        AccessibleBus.objects.create(number="42")
        self.turn(True)

        response = self.get()

        blue = self.rows(response)[1]
        self.assertEqual(set(self.rows(response)), {1})
        self.assertEqual(blue.official, [9])
        self.assertEqual(blue.bus_names, ["#42"])
        self.assertEqual(blue.step_free, "bus")
        self.assertContains(response, "step-free bus only")
        # Our prediction is for #41, the route's soonest bus, which isn't step-free.
        self.assertIsNone(blue.ours)
        self.assertContains(response, "ours is for the route's next bus, which isn't step-free")

    def test_when_the_soonest_bus_is_step_free_our_prediction_stays(self, urlopen, predict):
        urlopen.side_effect = feed(etas=ETAS)
        AccessibleBus.objects.create(number="41")
        AccessibleBus.objects.create(number="43")
        self.turn(True)

        blue = self.rows(self.get())[1]

        self.assertEqual(blue.official, [2, 17])
        self.assertEqual(blue.ours, 3)
        self.assertFalse(blue.ours_for_other_bus)

    def test_the_van_shows_with_how_to_book_it(self, urlopen, predict):
        urlopen.side_effect = feed(etas=ETAS)
        AccessibleRoute.objects.create(route_id=1, route_name="Blue - Weekday Daytime")
        make_van(name="Hidden van", shown=False)
        self.turn(True)

        response = self.get()

        self.assertContains(response, "Test van")
        self.assertContains(response, "How to book")
        self.assertContains(response, "<li>Use the app.</li>", html=True)
        self.assertContains(response, 'href="tel:2035550100"')
        self.assertNotContains(response, "Hidden van")

    def test_with_no_step_free_bus_coming_it_says_so_and_offers_the_van(self, urlopen, predict):
        urlopen.side_effect = feed(etas=ETAS)
        AccessibleBus.objects.create(number="999")
        self.turn(True)

        response = self.get()

        self.assertEqual(self.rows(response), {})
        self.assertContains(response, "No step-free bus is on the way to Science Hill right now.")
        self.assertContains(response, "Test van")

    def test_before_admins_mark_anything_it_says_so_rather_than_no_bus(self, urlopen, predict):
        urlopen.side_effect = feed(etas=ETAS)
        self.turn(True)

        response = self.get()

        self.assertContains(response, "We haven't been told yet which routes or buses are step-free")
        self.assertNotContains(response, "No step-free bus is on the way")
        self.assertContains(response, "Test van")

    def test_late_at_night_it_says_no_shuttles_run_and_still_offers_the_van(self, urlopen, predict):
        urlopen.side_effect = feed(routes=[dict(route, active=False) for route in ROUTES], etas=ETAS)
        self.turn(True)

        response = self.get()

        self.assertContains(response, "No shuttles are running right now.")
        self.assertNotContains(response, "We haven't been told yet")
        self.assertContains(response, "Test van")

    def test_when_the_feed_is_down_the_van_still_shows(self, urlopen, predict):
        urlopen.side_effect = URLError("timed out")
        self.turn(True)

        response = self.get()

        self.assertContains(response, "Live shuttle times are unavailable right now.", status_code=503)
        self.assertContains(response, "Test van", status_code=503)

    def test_the_button_only_goes_back_to_our_own_pages(self, urlopen, predict):
        response = self.turn(True, "https://evil.example.com/")
        self.assertRedirects(response, reverse("stops"), fetch_redirect_response=False)
        # A protocol-relative address and a lookalike host are off-site too.
        for off_site in ("//evil.example.com/stops/10/", "https://testserver.evil.example.com/"):
            response = self.turn(True, off_site)
            self.assertRedirects(response, reverse("stops"), fetch_redirect_response=False)

    def test_the_button_needs_a_post(self, urlopen, predict):
        self.assertEqual(self.client.get(reverse("step_free"), {"on": "1"}).status_code, 405)


@mock.patch("transit.downtowner.urlopen")
class AccessibleRouteAdminTests(TestCase):
    def setUp(self):
        cache.clear()

    def test_admins_pick_a_route_from_the_feed_by_its_id(self, urlopen):
        urlopen.side_effect = feed()
        form = AccessibleRouteForm({"route_id": "3", "note": "Confirmed by Yale Transit"})

        self.assertIn((3, "Red (route 3)"), form.fields["route_id"].choices)  # not running, still listed
        self.assertTrue(form.is_valid(), form.errors)
        route = form.save()
        self.assertEqual((route.route_id, route.route_name), (3, "Red"))

    def test_while_the_feed_is_down_admins_type_the_id_and_name(self, urlopen):
        urlopen.side_effect = URLError("down")

        self.assertFalse(AccessibleRouteForm({"route_id": "3"}).is_valid())
        form = AccessibleRouteForm({"route_id": "3", "route_name": "Red"})
        self.assertTrue(form.is_valid(), form.errors)

    def test_a_route_the_feed_dropped_can_still_be_edited(self, urlopen):
        urlopen.side_effect = feed()
        gone = AccessibleRoute.objects.create(route_id=77, route_name="Old route")

        form = AccessibleRouteForm({"route_id": "77", "note": "check"}, instance=gone)

        self.assertTrue(form.is_valid(), form.errors)
        self.assertEqual(form.save().route_name, "Old route")

    def test_the_admin_pages_open(self, urlopen):
        urlopen.side_effect = feed()
        admin = get_user_model().objects.create_superuser("admin@example.com", "admin@example.com", "pw")
        self.client.force_login(admin)
        for name in ("accessibleroute", "accessiblebus", "accessiblevan"):
            self.assertEqual(self.client.get(reverse(f"admin:accessibility_{name}_add")).status_code, 200, name)
        # Riders' choices hint at their health: not in the admin.
        self.assertEqual(self.client.get("/admin/accessibility/filterchoice/").status_code, 404)


class DemoTests(TestCase):
    def test_seed_adds_yales_van_once_and_keeps_an_admins_edits(self):
        demo.seed({}, StringIO())
        van = AccessibleVan.objects.get()
        van.full_clean()  # what the seed writes fits PostgreSQL's limits
        self.assertEqual(van.phone_link, "2032815470")
        van.shown = False
        van.hours = "Changed"
        van.save()

        demo.seed({}, StringIO())

        van = AccessibleVan.objects.get()
        self.assertEqual((van.shown, van.hours), (False, "Changed"))
