"""The accuracy dashboard (#17). Synthetic history builds a day where the
feed's countdown revises a bus closer than it first promised, so every
scored query has an error computable by hand; nothing here reaches the
network, and the dashboard's date range is passed explicitly."""

import datetime as dt
from itertools import count
from unittest import mock
from zoneinfo import ZoneInfo

from django.contrib.auth import get_user_model
from django.db import connection
from django.test import TestCase
from django.test.utils import CaptureQueriesContext
from django.urls import reverse

from calendars.models import Calendar
from history import accuracy, predictions, snapshots
from history.models import AccuracySnapshot, Eta, Poll, RiderReport, RouteStopList
from notifications.models import TripNotification

ET = ZoneInfo("America/New_York")
UTC = dt.UTC
DAYS = [dt.date(2026, 11, day) for day in range(2, 8)]  # Mon Nov 2 - Sat Nov 7, all EST
START, END = DAYS[0], DAYS[-1]


def eastern(day, hour=0, minute=0):
    """A moment on the Eastern clock, as it is stored: UTC."""
    return dt.datetime.combine(day, dt.time(hour, minute), tzinfo=ET).astimezone(UTC)


def add_approach(day, stop_id, bus_id, stop_name):
    """One bus's morning: first promised at 10:30, revised at the last minute
    to 10:26, then a second approach arriving 11:00. The implied arrivals
    are the feed's word; the arrival events are what actually happened."""
    schedule = [
        (10, 5, 25),  # implied 10:30, and so on down to...
        (10, 10, 20),
        (10, 15, 15),
        (10, 20, 10),
        (10, 25, 1),  # ...revised: the bus now due 10:26, and it arrives then
        (10, 35, 25),  # second approach, implied 11:00
        (10, 40, 20),
        (10, 45, 15),
        (10, 50, 10),
        (10, 55, 5),  # arrives 11:00
        (11, 5, 25),  # a third promise the history never sees kept
    ]
    for hour, minute, eta in schedule:
        moment = eastern(day, hour, minute)
        poll, _ = Poll.objects.get_or_create(
            polled_at=moment, defaults={"status": Poll.Status.RECORDED}
        )
        Eta.objects.create(
            poll=poll,
            polled_at=moment,
            stop_id=stop_id,
            stop_name=stop_name,
            route_id=1,
            route_name="Test route",
            bus_id=bus_id,
            bus_name=f"#{bus_id}",
            eta_minutes=eta,
            calculation_time=moment,
        )


def seed_history():
    for day in DAYS:
        add_approach(day, 100, 7, "Science Park")
        add_approach(day, 200, 8, "Phelps Gate")


def add_countdown(day, hour, minute, eta, stop_id=100, bus_id=9):
    """One bus's countdown at one poll, like the feed serves it."""
    moment = eastern(day, hour, minute)
    poll, _ = Poll.objects.get_or_create(
        polled_at=moment, defaults={"status": Poll.Status.RECORDED}
    )
    Eta.objects.create(
        poll=poll,
        polled_at=moment,
        stop_id=stop_id,
        stop_name="Science Park",
        route_id=1,
        route_name="Test route",
        bus_id=bus_id,
        bus_name=f"#{bus_id}",
        eta_minutes=eta,
        calculation_time=moment,
    )


def add_report(route_id, stop_id, when, user, is_sample=False):
    return RiderReport.objects.create(
        user=user,
        route_id=route_id,
        route_name="Test route",
        stop_id=stop_id,
        stop_name="A stop",
        kind=RiderReport.Kind.NEVER_CAME,
        created_at=when,
        is_sample=is_sample,
    )


_ALERT_SEQUENCE = count()


def add_alert(leave_by, route_id=1, stop_id=100, walk=5, calendar=None, bus_due=None):
    """One trip-watch alert (#162), with the facts the watch records when it
    sends it: a bus due at stop 100 on route 1, the rider planned at the
    stop `walk` minutes after the time to leave, and — #212 — when that bus
    itself was predicted to reach the stop. None for the ids or the
    walk stands for a row from before #162, which recorded none of it."""
    return TripNotification.objects.create(
        user=calendar.user,
        calendar=calendar,
        event_uid=f"alert-{next(_ALERT_SEQUENCE)}",
        event_start=leave_by + dt.timedelta(hours=1),
        event_title="Econ 101",
        sequence=0,
        leave_by=leave_by,
        message="Leave now for the Test route bus.",
        sent_at=leave_by - dt.timedelta(minutes=10),
        route_id=route_id,
        route_name="Test route" if route_id is not None else "",
        stop_id=stop_id,
        stop_name="Science Park" if stop_id is not None else "",
        planned_arrival=None if walk is None else leave_by + dt.timedelta(minutes=walk),
        bus_due=bus_due,
    )


class AccuracyTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        User = get_user_model()
        cls.rider = User.objects.create_user("rider@example.com", password="a-rider-password-1")
        seed_history()
        add_report(1, 100, eastern(START, 10, 20), cls.rider)  # real, at hour 10
        add_report(1, 200, eastern(START + dt.timedelta(days=2), 8, 5), cls.rider)  # real, hour 8
        add_report(1, 100, eastern(START + dt.timedelta(days=1), 10, 40), cls.rider, is_sample=True)
        add_report(99, 1, eastern(START + dt.timedelta(days=1), 12), cls.rider)  # a route history never served
        add_report(1, 100, eastern(END + dt.timedelta(days=1), 10), cls.rider)  # outside the window
        # Scored days: what the holdout discipline picks, deterministically.
        cls.scored = sorted(predictions.held_out_days(set(DAYS), accuracy.HOLDOUT_MODULUS))
        cls.result = accuracy.accuracy(eastern(START), eastern(END + dt.timedelta(days=1)))

    def test_scored_days_follow_the_holdout_discipline(self):
        self.assertTrue(self.scored)  # the fixture only works if some day is scored
        self.assertEqual(self.result["scored_days"], self.scored)
        self.assertEqual(self.result["history_days"], len(DAYS))

    def test_every_side_errors_as_the_revision_implied(self):
        """Five queries per stop per scored day: ours +2, +4, -11.5, -2, 0;
        the official +4, +4, -28, 0, 0.

        The feed promises 10:30 and delivers 10:26, so the official ETA runs
        4 minutes ahead of the truth twice, floors at 0 while the revised bus
        is overdue (28 minutes to the next bus) and reads the second approach
        spot on twice. Ours answers the same countdowns corrected by the
        history fit (#117): the two promises lose 2 minutes each to the fit,
        the overdue countdown defers to the history layer instead of reading
        0 (16.5 against 28), the 13-minute countdown is corrected down to 11,
        and the 3-minute one answers raw — below five minutes the countdown
        is already right, and correcting it only hurt (#117)."""
        overall = self.result["overall"]
        self.assertEqual(overall["queries"], 10 * len(self.scored))
        self.assertEqual(round(overall["ours"]["mean"], 1), -1.5)
        self.assertEqual(round(overall["ours"]["mae"], 1), 3.9)
        self.assertEqual(overall["ours"]["answered"], overall["queries"])
        self.assertEqual(overall["ours"]["mean_display"], "-1.5")
        self.assertEqual(round(overall["official"]["mean"], 1), -4.0)
        self.assertEqual(round(overall["official"]["mae"], 1), 7.2)
        self.assertEqual(overall["official"]["answered"], overall["queries"])
        self.assertEqual(overall["official"]["mean_display"], "-4.0")
        # The history layer answered everywhere too, and it stayed sane:
        # trained on days identical to the scored ones, it can't be far off.
        self.assertEqual(overall["history"]["answered"], overall["queries"])
        self.assertLessEqual(round(overall["history"]["mae"], 1), 30.0)
        self.assertEqual(self.result["no_prediction"], 0)
        self.assertEqual(self.result["not_served"], 0)

    def test_on_time_counts_the_answers_that_would_have_caught_the_bus(self):
        """#156. Of the five queries per stop above, ours errs +2, +4,
        -11.5, -2 and 0: only at +4 did the bus come more than 2 minutes
        before the time we gave, so 4 in 5 are on time. The official ETA's
        +4, +4, -28, 0 and 0 catch 3 in 5. Every group carries the rate."""
        overall = self.result["overall"]
        self.assertEqual((overall["ours"]["on_time"], overall["ours"]["on_time_percent"]), (0.8, 80))
        self.assertEqual((overall["official"]["on_time"], overall["official"]["on_time_percent"]), (0.6, 60))
        route = next(data for data in self.result["by_route"] if data["key"] == 1)
        hour = next(data for data in self.result["by_hour"] if data["key"] == 10)
        stop = next(data for data in self.result["by_stop"] if data["key"] == (1, 100))
        self.assertEqual(
            [data["ours"]["on_time_percent"] for data in (route, hour, stop)], [80, 80, 80]
        )

    def test_by_route_groups_the_errors_and_the_reports(self):
        routes = {data["key"]: data for data in self.result["by_route"]}
        self.assertEqual(set(routes), {1, 99})
        test_route = routes[1]
        self.assertEqual(test_route["queries"], 10 * len(self.scored))
        self.assertEqual(test_route["reports"], 2)
        self.assertEqual(test_route["sample_reports"], 1)
        self.assertEqual(round(test_route["ours"]["mean"], 1), -1.5)
        # A report-only route still shows, by name, with no errors to show.
        self.assertEqual(routes[99]["queries"], 0)
        self.assertEqual(routes[99]["reports"], 1)
        self.assertIsNone(routes[99]["ours"])
        self.assertEqual(routes[99]["label"], "Route 99")

    def test_by_stop_names_each_stop_and_counts_its_reports(self):
        stops = {data["key"]: data for data in self.result["by_stop"]}
        # The report-only stop (route 99, stop 1) shows too, with nothing scored.
        self.assertEqual(set(stops), {(1, 100), (1, 200), (99, 1)})
        science_park = stops[(1, 100)]
        self.assertEqual(science_park["label"], "Test route · Science Park")
        self.assertEqual(science_park["reports"], 1)
        self.assertEqual(science_park["sample_reports"], 1)
        phelps = stops[(1, 200)]
        self.assertEqual(phelps["reports"], 1)
        self.assertEqual(phelps["sample_reports"], 0)
        self.assertEqual(round(phelps["official"]["mae"], 1), 7.2)
        stray = stops[(99, 1)]
        self.assertEqual(stray["queries"], 0)
        self.assertEqual(stray["label"], "Route 99 · stop 1")

    def test_by_hour_puts_reports_next_to_the_hours_around_them(self):
        hours = {data["key"]: data for data in self.result["by_hour"]}
        self.assertEqual(hours[10]["queries"], 10 * len(self.scored))  # every query is at 10 AM
        self.assertEqual(hours[10]["reports"], 1)
        self.assertEqual(hours[10]["sample_reports"], 1)
        self.assertEqual(hours[10]["label"], "10 AM")
        # A hour with a report but no scored queries shows the report alone.
        self.assertEqual(hours[8]["queries"], 0)
        self.assertEqual(hours[8]["reports"], 1)
        self.assertIsNone(hours[8]["ours"])
        self.assertEqual(hours[8]["label"], "8 AM")

    def test_reports_outside_the_window_are_not_counted(self):
        self.assertEqual(self.result["reports"], 3)
        self.assertEqual(self.result["sample_reports"], 1)


class AlertScoringTests(TestCase):
    """The AI's track record on its real alerts (#162). The nightly scoring
    checks the recorded history for when each alert's bus really came: the
    first arrival at its stop from the time to leave on, and the rider makes
    it when that bus reached the stop no earlier than their planned arrival,
    give or take ON_TIME_SLACK. Nothing here reaches the network."""

    @classmethod
    def setUpTestData(cls):
        User = get_user_model()
        cls.rider = User.objects.create_user("rider@example.com", password="a-rider-password-1")
        cls.calendar = Calendar.objects.create(user=cls.rider, ics_url="https://calendar.example.com/a.ics")

    def score(self):
        """What the nightly run would save for the fixture's range."""
        return accuracy.accuracy(eastern(START), eastern(END + dt.timedelta(days=1)))["alerts"]

    def test_an_empty_range_scores_nothing(self):
        self.assertEqual(
            self.score(),
            {"total": 0, "scored": 0, "on_time": 0, "unscored": 0, "on_time_percent": None},
        )

    def test_an_on_time_alert_is_counted_for_the_rider(self):
        # The alert said leave at 10:05 for the five-minute walk, planned at
        # the stop 10:10; the bus it was about reached the stop at 10:10.
        add_countdown(dt.date(2026, 11, 3), 10, 10, 0)
        add_alert(eastern(dt.date(2026, 11, 3), 10, 5), calendar=self.calendar)
        result = self.score()

        self.assertEqual((result["total"], result["scored"], result["on_time"]), (1, 1, 1))
        self.assertEqual((result["unscored"], result["on_time_percent"]), (0, 100))

    def test_an_alert_whose_bus_came_before_the_rider_did_counts_against_the_rate(self):
        # The watch promised a bus 5 minutes out but it reached the stop at
        # 10:02, while the rider was still walking to their 10:10 arrival:
        # leaving when told, they watch it pull away.
        add_countdown(dt.date(2026, 11, 3), 10, 5, -3)  # already arriving at the 10:05 poll
        add_alert(eastern(dt.date(2026, 11, 3), 10, 5), calendar=self.calendar)
        result = self.score()

        self.assertEqual((result["scored"], result["on_time"], result["on_time_percent"]), (1, 0, 0))

    def test_a_bus_that_came_late_still_counts_as_on_time(self):
        # The alert's bus ran 12 behind: the rider was at the stop from 10:10
        # anyway, waiting. As on the page (#156), only a bus that beat the
        # rider counts against the rate.
        add_countdown(dt.date(2026, 11, 3), 10, 20, 2)  # arriving 10:22, at the 10:20 poll
        add_alert(eastern(dt.date(2026, 11, 3), 10, 5), calendar=self.calendar)
        result = self.score()

        self.assertEqual((result["scored"], result["on_time"], result["on_time_percent"]), (1, 1, 100))

    def test_the_slack_keeps_a_slightly_early_bus_on_time(self):
        # Arrivals are only known to within a poll or so, so a bus up to
        # ON_TIME_SLACK (2 minutes) before the rider still counts as caught.
        add_countdown(dt.date(2026, 11, 3), 10, 0, 3)  # arrival 10:03, two before the rider
        add_alert(eastern(dt.date(2026, 11, 3), 10, 0), calendar=self.calendar)
        self.assertEqual(self.score()["on_time_percent"], 100)
        add_countdown(dt.date(2026, 11, 4), 10, 0, 2)  # arrival 10:02, three before
        add_alert(eastern(dt.date(2026, 11, 4), 10, 0), calendar=self.calendar)
        result = self.score()

        self.assertEqual((result["scored"], result["on_time"], result["on_time_percent"]), (2, 1, 50))

    def test_bunching_scores_the_alert_on_the_bus_it_named(self):
        """#212. Two buses arrive close together; the watch named the second,
        the first being already too close to walk to when it sent. The rider
        boards the second on time. The first bus "arrives" a few minutes
        after the time to leave — inside the rider's walking window — and the
        old first-arrival rule scored that: a good alert as missed. With the
        bus's own due time on the record, the arrival closest to it is the
        one that counts."""
        # The first bus reaches the stop 10:07, while the rider is still
        # walking to their 10:10 arrival; the named bus (its own bus id, so
        # the fixture keeps the approaches apart) reaches it 10:11, right
        # when the watch said. Arrival = poll + countdown, as the fixture
        # records it; any eta at or below 5 is an approach's end.
        add_countdown(dt.date(2026, 11, 3), 10, 5, 2, bus_id=9)  # the early bus, arriving 10:07
        add_countdown(dt.date(2026, 11, 3), 10, 11, 0, bus_id=10)  # the named bus, arriving 10:11
        leave_by = eastern(dt.date(2026, 11, 3), 10, 5)
        add_alert(leave_by, calendar=self.calendar, bus_due=leave_by + dt.timedelta(minutes=6))
        result = self.score()

        self.assertEqual((result["scored"], result["on_time"], result["on_time_percent"]), (1, 1, 100))

    def test_a_bus_due_with_no_arrival_in_the_window_is_unscored(self):
        # Same HORIZON rule as the old rows: no recorded arrival from the
        # time to leave to HORIZON out, and the history can't settle it.
        add_alert(
            eastern(dt.date(2026, 11, 3), 10, 5),
            calendar=self.calendar,
            bus_due=eastern(dt.date(2026, 11, 3), 10, 30),
        )
        result = self.score()

        self.assertEqual((result["total"], result["scored"], result["unscored"]), (1, 0, 1))
        self.assertIsNone(result["on_time_percent"])

    def test_rows_from_before_bus_due_were_recorded_keep_the_first_arrival_rule(self):
        # An alert without a bus_due (sent before #212 landed) is scored the
        # way it always was: on the first arrival from the time to leave on,
        # even where that first bus is one the rider couldn't have caught.
        add_countdown(dt.date(2026, 11, 3), 10, 5, 2)  # the uncatchable earlier bus, at 10:07
        add_alert(eastern(dt.date(2026, 11, 3), 10, 5), calendar=self.calendar)
        result = self.score()

        self.assertEqual((result["scored"], result["on_time"], result["on_time_percent"]), (1, 0, 0))

    def test_rows_from_before_the_facts_were_recorded_are_never_scored(self):
        # An alert sent before #162 recorded no route, stop or planned
        # arrival: counted, never against the rate.
        add_countdown(dt.date(2026, 11, 3), 10, 10, 0)
        add_alert(
            eastern(dt.date(2026, 11, 3), 10, 5),
            route_id=None, stop_id=None, walk=None, calendar=self.calendar,
        )
        result = self.score()

        self.assertEqual((result["total"], result["scored"], result["unscored"]), (1, 0, 1))
        self.assertIsNone(result["on_time_percent"])

    def test_an_alert_the_history_cannot_settle_is_unscored(self):
        # No recorded arrival at the stop within HORIZON of the time to
        # leave — the bus never came, or the polls missed it. Either way
        # there is nothing to check the alert against.
        add_alert(eastern(dt.date(2026, 11, 3), 10, 5), calendar=self.calendar)
        result = self.score()

        self.assertEqual((result["total"], result["scored"], result["unscored"]), (1, 0, 1))
        self.assertIsNone(result["on_time_percent"])

    def test_alerts_outside_the_window_are_not_counted(self):
        add_countdown(dt.date(2026, 11, 3), 10, 10, 0)
        add_alert(eastern(START) - dt.timedelta(minutes=1), calendar=self.calendar)
        add_alert(eastern(END + dt.timedelta(days=1)) + dt.timedelta(minutes=1), calendar=self.calendar)
        result = self.score()

        self.assertEqual((result["total"], result["scored"]), (0, 0))


class DisplayNameTests(TestCase):
    """Which name a renamed pair shows, when the window sees both (#190)."""

    @classmethod
    def setUpTestData(cls):
        User = get_user_model()
        cls.rider = User.objects.create_user("rider@example.com", password="a-rider-password-1")
        # A day the holdout rule scores (its ordinal divides by three), with
        # a real approach so the day counts as history: Nov 3, 2026.
        day = dt.date(2026, 11, 3)
        assert day.toordinal() % accuracy.HOLDOUT_MODULUS == 0
        for hour, minute, eta, name in (
            (10, 0, 25, "Old name"),  # promised 10:25
            (10, 55, 4, "Old name"),  # the approach's end: an arrival, 10:59
            (13, 0, 25, "New name"),  # renamed by the early afternoon
        ):
            moment = eastern(day, hour, minute)
            poll = Poll.objects.create(polled_at=moment, status=Poll.Status.RECORDED)
            Eta.objects.create(
                poll=poll,
                polled_at=moment,
                stop_id=100,
                stop_name="Science Park",
                route_id=1,
                route_name=name,
                bus_id=7,
                bus_name="#7",
                eta_minutes=eta,
                calculation_time=moment,
            )
        # One report is what puts the pair on the dashboard with nothing
        # scored worth reading, so its label is all this test reads.
        add_report(1, 100, eastern(day, 11), cls.rider)
        cls.result = accuracy.accuracy(eastern(day), eastern(day + dt.timedelta(days=1)))

    def test_a_renamed_pair_shows_the_name_the_window_first_knew(self):
        route = next(data for data in self.result["by_route"] if data["key"] == 1)
        stop = next(data for data in self.result["by_stop"] if data["key"] == (1, 100))
        self.assertEqual(route["label"], "Old name")
        self.assertEqual(stop["label"], "Old name · Science Park")


class DashboardPageTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        User = get_user_model()
        cls.staff = User.objects.create_user("admin@example.com", password="an-admin-password-1", is_staff=True)
        cls.rider = User.objects.create_user("rider@example.com", password="a-rider-password-1")
        seed_history()
        add_report(1, 100, eastern(DAYS[0], 10, 20), cls.rider)
        # The nightly job's saved score for the fixture's range; the page only
        # ever reads saved scores (snapshots.py), it never computes one.
        snapshots.score(START, END)

    def test_staff_sees_the_saved_numbers_for_the_range_they_pick(self):
        self.client.force_login(self.staff)

        response = self.client.get(reverse("accuracy-dashboard"), {"from": "2026-11-02", "to": "2026-11-07"})

        self.assertEqual(response.status_code, 200)
        self.assertContains(response, "Prediction accuracy")
        self.assertContains(response, "Test route")
        self.assertContains(response, "-4.0 / 7.2")
        self.assertContains(response, "10 AM")
        self.assertContains(response, "Science Park")
        self.assertContains(response, "scoring took")

    def test_the_on_time_rate_shows_against_the_official_eta_the_baseline_and_the_goal(self):
        # #156: ours 80% and the official ETA 60% in this fixture (AccuracyTests).
        self.client.force_login(self.staff)

        response = self.client.get(reverse("accuracy-dashboard"), {"from": "2026-11-02", "to": "2026-11-07"})

        self.assertContains(response, 'class="ontime-meter"')
        self.assertContains(response, '<span class="ontime-fill" style="width: 80%">', html=False)
        self.assertContains(response, "Ours 80%")
        self.assertContains(response, "Official ETA 60%")
        self.assertContains(response, f"Baseline {accuracy.ON_TIME_BASELINE}% (Nov 25)")
        self.assertContains(response, f"Goal {accuracy.ON_TIME_GOAL}%")
        self.assertContains(response, "· official 60%")  # in the tables, per route, stop and hour

    def test_a_score_saved_before_the_on_time_rate_still_shows(self):
        snapshot = AccuracySnapshot.objects.get()
        for group in [snapshot.payload["overall"], *snapshot.payload["by_route"], *snapshot.payload["by_stop"],
                      *snapshot.payload["by_hour"], *snapshot.payload["overall_list"]]:
            for side in accuracy.SIDES:
                if group[side]:
                    del group[side]["on_time"], group[side]["on_time_percent"]
        snapshot.save()
        self.client.force_login(self.staff)

        response = self.client.get(reverse("accuracy-dashboard"), {"from": "2026-11-02", "to": "2026-11-07"})

        self.assertEqual(response.status_code, 200)
        self.assertNotContains(response, 'class="ontime-meter"')
        self.assertContains(response, "-4.0 / 7.2")  # the errors as before

    def test_the_page_only_reads_the_saved_score_it_never_computes(self):
        with mock.patch.object(
            accuracy, "accuracy", side_effect=AssertionError("the dashboard computed a score")
        ):
            self.client.force_login(self.staff)
            response = self.client.get(reverse("accuracy-dashboard"), {"from": "2026-11-02", "to": "2026-11-07"})

        self.assertEqual(response.status_code, 200)
        self.assertContains(response, "Test route")

    def test_an_unscored_range_says_so_and_links_the_saved_ones(self):
        self.client.force_login(self.staff)
        response = self.client.get(reverse("accuracy-dashboard"))

        self.assertEqual(response.status_code, 200)
        self.assertContains(response, "No saved score for this range")
        self.assertContains(response, "from=2026-11-02")
        self.assertContains(response, "to=2026-11-07")

    def test_riders_and_anonymous_visitors_are_sent_away(self):
        self.client.force_login(self.rider)
        response = self.client.get(reverse("accuracy-dashboard"))
        self.assertEqual(response.status_code, 302)
        self.assertIn("login", response["Location"])
        self.client.logout()
        response = self.client.get(reverse("accuracy-dashboard"))
        self.assertEqual(response.status_code, 302)

    def test_a_backwards_range_falls_back_with_a_message(self):
        self.client.force_login(self.staff)
        response = self.client.get(reverse("accuracy-dashboard"), {"from": "2026-11-07", "to": "2026-11-02"})
        self.assertContains(response, "is after")
        self.assertContains(response, "Showing the default range")

    def test_an_oversized_range_is_refused(self):
        self.client.force_login(self.staff)
        response = self.client.get(reverse("accuracy-dashboard"), {"from": "2026-10-01", "to": "2026-11-07"})
        self.assertContains(response, "at most 31 days")

    def test_a_bad_date_is_refused(self):
        self.client.force_login(self.staff)
        response = self.client.get(reverse("accuracy-dashboard"), {"from": "November"})
        self.assertContains(response, "Use YYYY-MM-DD dates")

    def test_the_navbar_links_the_dashboard_for_staff_only(self):
        self.client.force_login(self.staff)
        self.assertContains(self.client.get("/"), 'href="/reliability/dashboard/"')
        self.client.force_login(self.rider)
        self.assertNotContains(self.client.get("/"), "reliability/dashboard/")


class AlertDashboardTests(TestCase):
    """The dashboard's AI-alerts section (#162): the saved score shows the
    trip watch's track record, and a score saved before #162 — with no
    alerts in its payload — still renders without it."""

    CARD = "real alerts: leaving when told"
    NONE_SCORED = "none scored in this range yet"

    @classmethod
    def setUpTestData(cls):
        User = get_user_model()
        cls.staff = User.objects.create_user("admin@example.com", password="an-admin-password-1", is_staff=True)
        cls.rider = User.objects.create_user("rider@example.com", password="a-rider-password-1")
        cls.calendar = Calendar.objects.create(user=cls.rider, ics_url="https://calendar.example.com/a.ics")
        seed_history()
        # A real alert, on time: its bus reached the stop at 10:26, against
        # the rider planned there 10:25 (the 10:20 leave-by plus the walk).
        add_alert(eastern(dt.date(2026, 11, 3), 10, 20), calendar=cls.calendar)
        # A row from before #162, with no facts: counted, never scored.
        add_alert(
            eastern(dt.date(2026, 11, 3), 11, 20),
            route_id=None, stop_id=None, walk=None, calendar=cls.calendar,
        )
        snapshots.score(START, END)

    def test_the_saved_score_shows_the_alerts_track_record(self):
        self.client.force_login(self.staff)
        response = self.client.get(reverse("accuracy-dashboard"), {"from": "2026-11-02", "to": "2026-11-07"})

        self.assertContains(response, "100%")  # the one scored alert was on time
        self.assertContains(response, self.CARD)
        self.assertContains(response, "2 alerts sent")
        self.assertContains(response, "1 unscored")

    def test_a_score_saved_before_the_alerts_were_recorded_still_renders(self):
        snapshot = AccuracySnapshot.objects.get(range_start=START, range_end=END)
        snapshot.payload.pop("alerts")
        snapshot.save()
        self.client.force_login(self.staff)
        response = self.client.get(reverse("accuracy-dashboard"), {"from": "2026-11-02", "to": "2026-11-07"})

        self.assertEqual(response.status_code, 200)
        self.assertNotContains(response, self.CARD)
        self.assertNotContains(response, self.NONE_SCORED)


class UnscoredAlertPageTests(TestCase):
    """Alerts the history can't settle show as unscored, and never as a rate."""

    @classmethod
    def setUpTestData(cls):
        User = get_user_model()
        cls.staff = User.objects.create_user("admin@example.com", password="an-admin-password-1", is_staff=True)
        cls.rider = User.objects.create_user("rider@example.com", password="a-rider-password-1")
        calendar = Calendar.objects.create(user=cls.rider, ics_url="https://calendar.example.com/a.ics")
        # An alert with facts, but no recorded arrivals anywhere: the bus
        # never came, or the polls missed it.
        add_alert(eastern(dt.date(2026, 11, 3), 10, 20), calendar=calendar)
        snapshots.score(START, END)

    def test_no_scored_alerts_shows_no_rate(self):
        self.client.force_login(self.staff)
        response = self.client.get(reverse("accuracy-dashboard"), {"from": "2026-11-02", "to": "2026-11-07"})

        self.assertEqual(response.status_code, 200)
        self.assertContains(response, "none scored in this range yet")
        self.assertNotContains(response, "real alerts: leaving when told")
        self.assertContains(response, "1 alert sent")
        self.assertContains(response, "1 unscored")


class FreshOfficialTests(TestCase):
    """The dashboard's official column is what riders see (#116): the
    freshest poll's countdown at the query instant, aged by its own lag —
    not the sampled poll grown stale by the whole offset. A bus revised
    closer between those two polls tells the two scorings apart: the rider
    and the official app both read 13 minutes at 12:02 (spot on), while the
    old scoring kept quoting the 11:55 promise (18 minutes, 5 off)."""

    @classmethod
    def setUpTestData(cls):
        User = get_user_model()
        cls.rider = User.objects.create_user("rider@example.com", password="a-rider-password-1")
        cls.day = next(
            day
            for day in (dt.date(2026, 11, 9), dt.date(2026, 11, 10), dt.date(2026, 11, 11))
            if day.toordinal() % 3 == 0  # the holdout discipline's pick
        )
        for hour, minute, eta in [(11, 55, 25), (12, 0, 15), (12, 10, 5)]:
            add_countdown(cls.day, hour, minute, eta)
        cls.result = accuracy.accuracy(
            eastern(cls.day), eastern(cls.day + dt.timedelta(days=1))
        )

    def test_the_official_column_is_the_countdown_a_rider_acts_on(self):
        overall = self.result["overall"]
        self.assertEqual(overall["queries"], 1)  # the 12:17 ask had no next bus
        self.assertEqual(round(overall["official"]["mean"], 1), 0.0)
        self.assertEqual(round(overall["official"]["mae"], 1), 0.0)
        self.assertEqual(overall["official"]["answered"], 1)
        # Ours read the revision too (the live layer takes the soonest
        # implied arrival); the history layer had no train day to learn from.
        self.assertEqual(overall["ours"]["answered"], 1)
        self.assertIsNone(overall["history"])
        self.assertEqual(self.result["no_prediction"], 0)


class StopListTests(TestCase):
    """Queries at a stop the route no longer serves are counted, not scored
    (#57), going by the route's newest stop list, as predictions do."""

    @classmethod
    def setUpTestData(cls):
        seed_history()
        # Phelps Gate (200) was on the route, then dropped from it.
        for days_before, sha, stop_ids in ((30, "a" * 40, [100, 200]), (1, "b" * 40, [100])):
            RouteStopList.objects.create(
                route_id=1,
                route_name="Test route",
                stop_ids=stop_ids,
                first_seen=eastern(START) - dt.timedelta(days=days_before),
                commit_sha=sha,
            )
        cls.scored = sorted(predictions.held_out_days(set(DAYS), accuracy.HOLDOUT_MODULUS))
        cls.result = accuracy.accuracy(eastern(START), eastern(END + dt.timedelta(days=1)))

    def test_a_stop_the_route_no_longer_serves_is_not_scored(self):
        # Each scored day samples six polls at Phelps Gate, all not served;
        # Science Park still scores its five queries a day.
        self.assertTrue(self.scored)
        self.assertEqual(self.result["not_served"], 6 * len(self.scored))
        self.assertEqual(self.result["overall"]["queries"], 5 * len(self.scored))
        self.assertEqual([data["key"] for data in self.result["by_stop"]], [(1, 100)])


class DatabaseReadsTests(TestCase):
    """The nightly job scores against the production database, where every
    query is a network round trip (#17). Asking once per scored query
    whether the route still serves the stop cost a week's scoring most of
    its ten minutes, so accuracy() reads in bulk: its reads don't grow with
    the queries it scores."""

    @classmethod
    def setUpTestData(cls):
        seed_history()
        RouteStopList.objects.create(
            route_id=1,
            route_name="Test route",
            stop_ids=[100, 200, 300],
            first_seen=eastern(START),
            commit_sha="a" * 40,
        )

    def score(self):
        with CaptureQueriesContext(connection) as context:
            result = accuracy.accuracy(eastern(START), eastern(END + dt.timedelta(days=1)))
        return result["overall"]["queries"], len(context.captured_queries)

    def test_reads_do_not_grow_with_the_queries_scored(self):
        scored, reads = self.score()
        for day in DAYS:
            add_approach(day, 300, 9, "Yale Station")  # a third stop to score
        more_scored, more_reads = self.score()

        self.assertGreater(scored, 0)
        self.assertEqual(more_scored, scored * 3 // 2)
        self.assertEqual(more_reads, reads)
