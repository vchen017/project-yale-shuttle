"""The home page's way to the AI (#266): a logged-in rider whose next trip the AI can be asked about
(an event in the next two hours, at a Yale building we know, with a Home to ride from) gets a strip
linking to its box on When to leave. It reads only the database: the feed is mocked to fail if read.
In its own file, so it doesn't collide with other pull requests that add to core/tests.py."""

import datetime as dt
from io import StringIO
from unittest import mock

from django.contrib.auth import get_user_model
from django.test import TestCase
from django.utils import dateformat, timezone

from calendars import demo
from calendars.models import Calendar, Event
from places.models import Place

STRIP = 'class="home-ask mb-4" href="/when-to-leave/#ask"'


def shown(when):
    return dateformat.format(timezone.localtime(when), "g:i A")


class HomeAskTests(TestCase):
    def setUp(self):
        self.rider = get_user_model().objects.create_user("rider-266@example.com")
        Place.objects.create(user=self.rider, name="Home", is_home=True, lat=41.30589, lon=-72.93105)
        self.calendar = Calendar.objects.create(user=self.rider, ics_url="https://calendar.example.com/266.ics")
        self.client.force_login(self.rider)

    def event(self, minutes, title="MGT 656 lecture", location="Watson Center, 60 Sachem Street"):
        start = (timezone.now() + dt.timedelta(minutes=minutes)).replace(second=0, microsecond=0)
        return Event.objects.create(
            calendar=self.calendar, uid=f"{minutes}@266", title=title, location=location, start=start
        )

    def home(self):
        with mock.patch("transit.downtowner._get", side_effect=AssertionError("the home page read the feed")):
            response = self.client.get("/")
        self.assertEqual(response.status_code, 200)
        return response

    def test_a_trip_in_the_next_two_hours_links_to_the_ai(self):
        lecture = self.event(50)
        response = self.home()
        self.assertContains(response, STRIP, count=1)
        self.assertContains(
            response, f"Ask about your trip to <strong>MGT 656 lecture</strong> at {shown(lecture.start)}"
        )

    def test_it_names_the_next_one_at_a_building_we_know(self):
        self.event(20, title="Pick-up basketball", location="")  # no location: nothing to ride to
        self.event(35, title="Dinner", location="986 Chapel St, New Haven, CT 06510, USA")  # an address alone
        seminar = self.event(70, title="Seminar")
        response = self.home()
        self.assertContains(response, f"<strong>Seminar</strong> at {shown(seminar.start)}")
        self.assertNotContains(response, "Pick-up basketball")
        self.assertNotContains(response, "Dinner")

    def test_a_trip_further_off_than_two_hours_gets_nothing(self):
        self.event(150)
        self.assertNotContains(self.home(), "home-ask")

    def test_without_a_home_there_s_nothing_to_ride_from(self):
        self.event(50)
        Place.objects.filter(user=self.rider).delete()
        self.assertNotContains(self.home(), "home-ask")

    def test_visitors_don_t_see_it(self):
        self.event(50)
        self.client.logout()
        self.assertNotContains(self.home(), "home-ask")

    def test_the_title_is_the_rider_s_words_escaped(self):
        self.event(50, title="Review <script>alert(1)</script>")
        response = self.home()
        self.assertContains(response, "Review &lt;script&gt;alert(1)&lt;/script&gt;")
        self.assertNotContains(response, "<script>alert(1)")

    def test_the_demo_rider_always_has_one(self):
        # The seed's office hours sit 25 to 45 minutes ahead, so graders always see the strip.
        rider = get_user_model().objects.create_user("demo-rider-266@example.com")
        demo.seed({"rider": rider}, StringIO())
        self.client.force_login(rider)
        self.assertContains(self.home(), "Ask about your trip to <strong>Office hours</strong> at ")
