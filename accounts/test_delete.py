"""Settings and deleting an account (#9). The deletion test builds a row in
every table that points at a rider, so one missed cascade fails here."""


from django.contrib.auth import get_user_model
from django.db import models
from django.test import TestCase
from django.urls import reverse
from django.utils import timezone

from accessibility.models import FilterChoice
from calendars.models import Calendar, Event
from crowding.models import CrowdReport, ReportBlock
from history.models import RiderReport
from notifications.models import AgentAnswer, PushSubscription, TripNotification
from places.models import Place
from sharing.models import TripShare

User = get_user_model()
PASSWORD = "a-long-pass-phrase-9"


def give_rows(user, moderator=None):
    """One row of everything a rider can own, plus the ones that hang off the calendar."""
    now = timezone.now()
    calendar = Calendar.objects.create(user=user, ics_url="https://calendar.example.com/a.ics")
    Event.objects.create(calendar=calendar, uid="e1", title="Lecture", start=now)
    TripNotification.objects.create(
        user=user, calendar=calendar, event_uid="e1", event_start=now, event_title="Lecture",
        leave_by=now, message="Leave now", sent_at=now,
    )
    AgentAnswer.objects.create(user=user, calendar=calendar, event_uid="e1", event_start=now, asked_at=now)
    PushSubscription.objects.create(user=user, endpoint=f"https://push.example.com/{user.pk}", p256dh="k", auth="a")
    Place.objects.create(user=user, name="Home", lat=41.3, lon=-72.9, is_home=True)
    CrowdReport.objects.create(user=user, route_id=1, route_name="Blue", level=1, removed_by=moderator)
    ReportBlock.objects.create(user=user, reason="spam", blocked_by=moderator)
    RiderReport.objects.create(user=user, route_id=1, route_name="Blue", stop_id=2, stop_name="Stop", kind="never_came")
    TripShare.objects.create(
        user=user, route_id=1, route_name="Blue", board_stop_id=2, board_stop_name="A",
        get_off_stop_id=3, get_off_stop_name="B",
    )
    FilterChoice.objects.create(user=user, step_free_only=True)


def rows_for(user):
    """Every row anywhere that refers to the user, found from the models, not a hand-kept list."""
    found = []
    for relation in User._meta.related_objects:
        if relation.related_model._meta.app_label in ("admin", "auth"):
            continue
        found += list(relation.related_model.objects.filter(**{relation.field.name: user}))
    return found


class SettingsTests(TestCase):
    def setUp(self):
        self.rider = User.objects.create_user("rider-one", password=PASSWORD)
        self.client.force_login(self.rider)

    def test_the_settings_page_needs_a_login(self):
        self.client.logout()
        self.assertEqual(self.client.get(reverse("settings")).status_code, 302)

    def test_it_offers_to_disconnect_a_connected_calendar(self):
        Calendar.objects.create(user=self.rider, ics_url="https://calendar.example.com/a.ics")
        response = self.client.get(reverse("settings"))
        self.assertContains(response, "Disconnect calendar")
        self.assertContains(response, "https://calendar.example.com/a.ics")
        self.assertContains(response, reverse("delete-account"))

    def test_it_does_not_offer_to_disconnect_when_nothing_is_connected(self):
        self.assertNotContains(self.client.get(reverse("settings")), "Disconnect calendar")

    def test_disconnecting_from_settings_removes_the_events_and_returns_there(self):
        give_rows(self.rider)
        response = self.client.post(reverse("calendar-disconnect"), {"next": "settings"})
        self.assertRedirects(response, reverse("settings"))
        self.assertFalse(Calendar.objects.filter(user=self.rider).exists())
        self.assertFalse(Event.objects.exists())
        self.assertTrue(Place.objects.filter(user=self.rider).exists(), "only the calendar goes")

    def test_the_me_page_links_to_settings(self):
        self.assertContains(self.client.get(reverse("me")), reverse("settings"))


class DeleteAccountTests(TestCase):
    def setUp(self):
        self.rider = User.objects.create_user("rider-one", password=PASSWORD)
        self.other = User.objects.create_user("rider-two", password=PASSWORD)
        self.client.force_login(self.rider)

    def test_the_confirmation_page_deletes_nothing(self):
        give_rows(self.rider)
        response = self.client.get(reverse("delete-account"))
        self.assertContains(response, "Delete my account?")
        self.assertTrue(User.objects.filter(pk=self.rider.pk).exists())

    def test_a_wrong_password_deletes_nothing(self):
        give_rows(self.rider)
        response = self.client.post(reverse("delete-account"), {"password": "not-it"})
        self.assertContains(response, "That isn&#x27;t your password.", status_code=400)
        self.assertTrue(User.objects.filter(pk=self.rider.pk).exists())
        self.assertTrue(rows_for(self.rider))

    def test_deleting_removes_the_account_and_every_row_that_refers_to_it(self):
        give_rows(self.rider)
        give_rows(self.other)
        self.assertGreaterEqual(len(rows_for(self.rider)), 10, "the test should build a row of each kind")
        response = self.client.post(reverse("delete-account"), {"password": PASSWORD}, follow=True)
        self.assertRedirects(response, reverse("home"))
        self.assertContains(response, "Your account and all its data were deleted.")
        self.assertFalse(User.objects.filter(pk=self.rider.pk).exists())
        self.assertEqual(rows_for(self.rider), [])
        self.assertEqual(Calendar.objects.count(), 1)
        self.assertEqual(Event.objects.count(), 1)
        self.assertTrue(rows_for(self.other), "another rider's data stays")

    def test_the_rider_is_logged_out(self):
        self.client.post(reverse("delete-account"), {"password": PASSWORD})
        self.assertNotIn("_auth_user_id", self.client.session)
        self.assertEqual(self.client.get(reverse("settings")).status_code, 302)

    def test_a_moderator_who_is_deleted_leaves_the_reports_they_handled(self):
        moderator = User.objects.create_user("mod", password=PASSWORD, is_staff=True)
        give_rows(self.rider, moderator=moderator)
        self.client.force_login(moderator)
        self.client.post(reverse("delete-account"), {"password": PASSWORD})
        self.assertEqual(rows_for(moderator), [], "no row still points at the moderator")
        self.assertTrue(CrowdReport.objects.filter(user=self.rider, removed_by=None).exists())

    def test_the_grader_logins_cannot_be_deleted(self):
        for name in ("admin@example.com", "rider@example.com"):
            grader = User.objects.create_user(name, password=PASSWORD)
            self.client.force_login(grader)
            response = self.client.post(reverse("delete-account"), {"password": PASSWORD})
            self.assertRedirects(response, reverse("settings"))
            self.assertTrue(User.objects.filter(pk=grader.pk).exists())
            self.assertNotContains(self.client.get(reverse("settings")), reverse("delete-account"))

    def test_deleting_needs_a_login_and_a_post(self):
        self.client.logout()
        self.assertEqual(self.client.post(reverse("delete-account"), {"password": PASSWORD}).status_code, 302)
        self.assertTrue(User.objects.filter(pk=self.rider.pk).exists())

    def test_every_link_to_a_rider_deletes_with_them_or_is_cleared(self):
        """A model added later that points at a rider must cascade or clear, or
        deleting an account would fail (PROTECT) or keep the rider's data."""
        for relation in User._meta.related_objects:
            if relation.related_model._meta.app_label in ("admin", "auth"):
                continue
            self.assertIn(
                relation.on_delete, (models.CASCADE, models.SET_NULL), f"{relation.related_model.__name__}.{relation.field.name}"
            )
