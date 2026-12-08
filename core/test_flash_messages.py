"""Flash messages (#234): one shared partial, and the box's color follows the
level. Django's tags say "success" where Bootstrap wants "alert-success", so
the partial maps the level itself — a MESSAGE_TAGS remap would restyle the
Django admin's messagelist too. One real flow per level, so a template that
stops including the partial fails here."""

from django.contrib.auth import get_user_model
from django.template.loader import render_to_string
from django.test import TestCase, override_settings
from django.urls import reverse

from calendars.models import Calendar
from notifications.models import PushSubscription

PASSWORD = "a-long-pass-phrase-9"


class FlashMessageTests(TestCase):
    def setUp(self):
        self.rider = get_user_model().objects.create_user("rider-one", password=PASSWORD)
        self.client.force_login(self.rider)

    def test_a_success_flash_is_green_with_a_check(self):
        Calendar.objects.create(user=self.rider, ics_url="https://calendar.example.com/a.ics")
        response = self.client.post(reverse("calendar-disconnect"), follow=True)
        self.assertContains(response, "alert alert-success")
        self.assertContains(response, "bi-check-circle-fill")

    def test_a_warning_flash_is_amber_with_a_triangle(self):
        # A grader login can't be deleted; the refused request says so as a warning.
        grader = get_user_model().objects.create_user("rider@example.com", password=PASSWORD)
        self.client.force_login(grader)
        response = self.client.post(reverse("delete-account"), {"password": PASSWORD}, follow=True)
        self.assertContains(response, "This is a demo login, so it can't be deleted.")
        self.assertContains(response, "alert alert-warning")
        self.assertContains(response, "bi-exclamation-triangle-fill")

    @override_settings(VAPID_PUBLIC_KEY="", VAPID_PRIVATE_KEY="")
    def test_an_error_flash_is_red_with_a_cross(self):
        # A device row is needed to reach the push code; with no VAPID keys it
        # raises PushNotConfigured before anything reaches the network.
        PushSubscription.objects.create(
            user=self.rider, endpoint="https://push.example.com/one", p256dh="k", auth="a"
        )
        response = self.client.post(reverse("push-test"), follow=True)
        self.assertContains(response, "Notifications aren&#x27;t set up on this server yet.")
        self.assertContains(response, "alert alert-danger")
        self.assertContains(response, "bi-x-circle-fill")

    def test_the_partial_renders_nothing_when_there_are_no_messages(self):
        # A {# #} comment can't span lines: everything after its first newline
        # renders as literal text, on every page that includes the partial.
        # One did, live on the home page, after #235 (#244).
        self.assertEqual(render_to_string("_messages.html").strip(), "")
