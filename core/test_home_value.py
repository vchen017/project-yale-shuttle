"""The home page says what we add to the official shuttle app (#274): the same live feed, plus four
things. Visitors read it under the headline; logged-in riders find it at the foot of the page, after
their trip, alerts and search. In its own file, so it doesn't collide with other pull requests that add
to core/tests.py."""

from django.contrib.auth import get_user_model
from django.test import TestCase
from django.urls import reverse

TITLE = 'id="add-title">What we add to the official shuttle app</h2>'


class WhatWeAddTests(TestCase):
    def page(self):
        response = self.client.get("/")
        self.assertEqual(response.status_code, 200)
        return response.content.decode()

    def test_a_visitor_reads_it_right_under_the_headline(self):
        page = self.page()
        self.assertEqual(page.count(TITLE), 1)
        order = [page.index(marker) for marker in ("Never miss the Yale shuttle again.", TITLE, 'id="trip-title"')]
        self.assertEqual(order, sorted(order))  # after the headline, before Find your bus

    def test_it_names_four_additions_and_where_each_one_is(self):
        page = self.page()
        self.assertIn("The same live buses, plus:", page)  # nothing claimed about the official app beyond that
        for title, href in (
            ("When to leave", reverse("when-to-leave")),
            ("Our own prediction", reverse("stops")),
            ("Ask the AI", reverse("when-to-leave") + "#ask"),
            ("What the feed misses", "#stops"),
        ):
            with self.subTest(title):
                tile = page[page.rindex('<a class="add-tile"', 0, page.index(f'class="add-title">{title}<')):]
                self.assertTrue(tile.startswith(f'<a class="add-tile" href="{href}">'), tile[:80])
        self.assertIn('title="On recorded buses, riders who left when we said">92% made their bus</span>', page)
        self.assertEqual(page.count('class="add-tile"'), 4)
        # and how to set up the nudge, and report a missed bus, as "What you can do" did
        self.assertIn(f'<a href="{reverse("calendar")}">Connect your calendar</a> and', page)
        self.assertIn(f'<a href="{reverse("reliability")}">Tell us</a>', page)

    def test_a_logged_in_rider_finds_it_at_the_foot_after_the_map(self):
        self.client.force_login(get_user_model().objects.create_user("rider-274@example.com"))
        page = self.page()
        self.assertEqual(page.count(TITLE), 1)
        order = [page.index(marker) for marker in ('id="trip-title"', 'id="map-title"', TITLE)]
        self.assertEqual(order, sorted(order))

    def test_what_you_can_do_is_gone(self):
        self.assertNotIn("What you can do", self.page())
