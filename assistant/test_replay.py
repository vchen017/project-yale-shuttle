"""Replayed real trips (#158): the trips built from recorded history, their scoring, and the
evaluate_assistant --replay report. A small fixture history stands in for the recorded polls and the
model is mocked, so nothing reaches the network."""

import datetime as dt
import io
import logging
from unittest import mock
from zoneinfo import ZoneInfo

from django.core.management import call_command
from django.core.management.base import CommandError
from django.test import SimpleTestCase, TestCase, override_settings

from assistant import evals, replay
from assistant.decide import Decision, twelve_hour
from history.models import Eta, Poll, RouteStopList

ET = ZoneInfo("America/New_York")
UTC = dt.UTC
HELD_OUT = dt.date(2026, 11, 21)  # its ordinal divides by 3: the accuracy dashboard scores it, not trains on it
TRAINING = dt.date(2026, 11, 20)
assert HELD_OUT.toordinal() % 3 == 0 and TRAINING.toordinal() % 3 != 0
SINCE = dt.datetime(2026, 11, 20, tzinfo=UTC)
UNTIL = dt.datetime(2026, 11, 23, tzinfo=UTC)


def eastern(day, hour, minute=0):
    return dt.datetime.combine(day, dt.time(hour, minute), tzinfo=ET).astimezone(UTC)


def run_a_bus(day, hour, minute, bus_id, route_id=1, stop_id=100, late_by=0):
    """One bus approaching a stop, as the recorder saw it: a poll every five minutes with the feed's
    countdown, down to 0 at the arrival. `late_by`: the feed says the bus is due this many minutes
    sooner than it really comes, so its countdowns are that much too small."""
    arrival = eastern(day, hour, minute)
    for ahead in range(30, -1, -5):
        polled_at = arrival - dt.timedelta(minutes=ahead)
        poll, _ = Poll.objects.get_or_create(polled_at=polled_at, defaults={"status": Poll.Status.RECORDED})
        Eta.objects.create(
            poll=poll, polled_at=polled_at, stop_id=stop_id, stop_name="Grove Street", route_id=route_id,
            route_name="Blue", bus_id=bus_id, bus_name=f"#{bus_id}", eta_minutes=max(ahead - late_by, 0),
        )


def fixture_history():
    """A training day with buses all morning, and a held-out day with buses at 12:30 AM, 2:00 AM and
    every half hour from 8 AM to 10 AM."""
    for number, hour in enumerate(range(8, 11)):
        run_a_bus(TRAINING, hour, 0, bus_id=number)
    run_a_bus(HELD_OUT, 0, 30, bus_id=10)
    run_a_bus(HELD_OUT, 2, 0, bus_id=11)
    for number, (hour, minute) in enumerate([(8, 0), (8, 30), (9, 0), (9, 30), (10, 0)]):
        run_a_bus(HELD_OUT, hour, minute, bus_id=20 + number)


class ReplayedCasesTests(TestCase):
    def setUp(self):
        fixture_history()

    def cases(self, **kwargs):
        return replay.replayed_cases(SINCE, UNTIL, **kwargs)

    def test_trips_come_only_from_days_the_dashboard_holds_out(self):
        cases = self.cases()
        self.assertTrue(cases)
        for case in cases:
            self.assertEqual(case["now"].astimezone(ET).date(), HELD_OUT, case["name"])

    def test_a_trip_carries_the_feeds_time_ours_and_the_arrival_that_really_came(self):
        for case in self.cases():
            trip, actual, now = case["trip"], case["actual_arrival"], case["now"]
            with self.subTest(case["name"]):
                self.assertEqual((trip.route, trip.stop), ("Blue", "Grove Street"))
                self.assertIn(trip.walking_minutes, replay.WALKS)
                for moment in (now, trip.official_arrival, trip.predicted_arrival, actual, trip.needed_at):
                    self.assertIsNotNone(moment.tzinfo)  # every datetime time-zone aware
                self.assertGreaterEqual(actual, now)  # a bus that is still to come
                self.assertLessEqual(actual - now, dt.timedelta(hours=6))
                room = round((trip.needed_at - actual).total_seconds() / 60)
                self.assertIn(room, replay.ROOMS)

    def test_the_sample_is_spread_across_the_hours_and_includes_the_small_hours(self):
        hours = {case["now"].astimezone(ET).hour for case in self.cases()}
        self.assertTrue(hours & {0, 1, 2}, hours)  # the 12:30 AM and 2:00 AM buses
        self.assertTrue(hours & {7, 8, 9}, hours)

    def test_the_limit_caps_the_trips_and_the_same_trips_come_back_every_run(self):
        first = self.cases(limit=4)
        self.assertEqual(len(first), 4)
        self.assertEqual([c["name"] for c in first], [c["name"] for c in self.cases(limit=4)])
        self.assertGreater(len(self.cases(limit=1000)), 4)

    def test_every_replayed_trip_is_asked_about_at_the_moment_it_happened(self):
        seen = []
        evals.run(lambda trip, now=None: seen.append(now) or Decision(False), self.cases(limit=3))
        self.assertEqual(len(seen), 3)
        self.assertTrue(all(now.tzinfo for now in seen))

    def test_a_stop_the_route_no_longer_serves_is_left_out(self):
        RouteStopList.objects.create(
            route_id=1, stop_ids=[555], commit_sha="a" * 40, first_seen=eastern(HELD_OUT, 0),
        )
        self.assertEqual(self.cases(), [])

    def test_a_range_with_no_held_out_day_has_no_trips(self):
        self.assertEqual(replay.replayed_cases(eastern(TRAINING, 0), eastern(HELD_OUT, 0)), [])

    def test_with_no_history_there_are_no_trips(self):
        Poll.objects.all().delete()
        self.assertEqual(self.cases(), [])


def fake_case(room, *, official_error=0, actual_offset=0):
    """A replayed case by hand: a bus due at 9:00 AM by the feed and by us, really there
    `actual_offset` minutes later, and a rider whose deadline is `room` minutes after the real bus."""
    base = dt.datetime(2026, 11, 21, 14, 0, tzinfo=UTC)  # 9:00 AM Eastern
    actual = base + dt.timedelta(minutes=actual_offset)
    trip = evals.Trip(
        "Blue", "Grove Street", needed_at=actual + dt.timedelta(minutes=room), walking_minutes=5,
        official_arrival=base + dt.timedelta(minutes=official_error), predicted_arrival=base,
    )
    return {"name": f"fake {room}", "kind": "replayed", "trip": trip, "expect": None, "mock_reply": None,
            "now": base - dt.timedelta(minutes=20), "actual_arrival": actual}


def alert_at(trip, minutes_before_leave=10, message="Blue is due at 9:00 AM. Leave by 8:55 AM."):
    from assistant.decide import leave_by

    return Decision(True, leave_by(trip) - dt.timedelta(minutes=minutes_before_leave), message)


class ScoreTests(SimpleTestCase):
    def score(self, cases, decide):
        return replay.score(evals.run(decide, cases))

    def test_an_alert_is_on_time_when_the_bus_was_no_earlier_than_the_riders_planned_arrival(self):
        cases = [fake_case(20, actual_offset=0), fake_case(20, actual_offset=5), fake_case(20, actual_offset=-5)]
        score = self.score(cases, lambda trip, now=None: alert_at(trip))
        # On the dot and 5 minutes late: the rider was at the stop first. 5 minutes early, past the 2
        # minutes of slack: the bus had gone.
        self.assertEqual((score["alerts"], score["on_time"], score["on_time_percent"]), (3, 2, 67))

    def test_the_bus_beating_the_rider_by_the_slack_still_counts_as_on_time(self):
        score = self.score([fake_case(20, actual_offset=-replay.ON_TIME_SLACK)], lambda trip, now=None: alert_at(trip))
        self.assertEqual(score["on_time"], 1)

    def test_riders_the_real_bus_left_under_15_minutes_needed_telling(self):
        cases = [fake_case(-6), fake_case(4), fake_case(14), fake_case(15), fake_case(75)]
        score = self.score(cases, lambda trip, now=None: Decision(False))
        self.assertEqual((score["needed"], score["told"], score["told_percent"]), (3, 0, 0))
        everything = self.score(cases, lambda trip, now=None: alert_at(trip))
        self.assertEqual((everything["needed"], everything["told"], everything["told_percent"]), (3, 3, 100))

    def test_a_refused_answer_counts_as_no_alert_and_is_reported(self):
        def late(trip, now=None):
            return alert_at(trip, minutes_before_leave=-1)  # after the time to leave

        score = self.score([fake_case(4), fake_case(75)], late)
        self.assertEqual((score["rejected"], score["alerts"], score["told"]), (2, 0, 0))
        self.assertIsNone(score["on_time_percent"])
        self.assertEqual(score["needed"], 1)

    def test_a_message_with_a_24_hour_time_is_refused(self):
        score = self.score([fake_case(4)], lambda trip, now=None: alert_at(trip, message="Leave by 15:47."))
        self.assertEqual((score["rejected"], score["alerts"]), (1, 0))

    def test_with_no_trips_there_are_no_rates(self):
        score = replay.score([])
        self.assertEqual((score["trips"], score["on_time_percent"], score["told_percent"]), (0, None, None))


@override_settings(OPENROUTER_API_KEY="test-key", OPENROUTER_MODEL="test/model")
class CommandTests(TestCase):
    """manage.py evaluate_assistant --replay, with the model mocked: it answers every question with a
    notification 10 minutes before the time to leave."""

    def run_command(self, *args):
        logging.disable(logging.CRITICAL)  # the mocked model's refusals are logged, as they would be live
        self.addCleanup(logging.disable, logging.NOTSET)
        out = io.StringIO()

        def chat(messages, *a, **kw):
            user = messages[1]["content"]
            leave = next(line for line in user.splitlines() if line.startswith("Leave for the stop by: "))
            if "Leave for the stop by: none" in user:
                return '{"notify": false, "notify_at": null, "message": ""}'
            when = dt.datetime.fromisoformat(leave.removeprefix("Leave for the stop by: ").strip())
            earlier = (when - dt.timedelta(minutes=10)).isoformat()
            return f'{{"notify": true, "notify_at": "{earlier}", "message": "Leave by 9:00 AM."}}'

        with mock.patch("assistant.decide.openrouter.chat", side_effect=chat):
            try:
                call_command("evaluate_assistant", *args, stdout=out)
            except CommandError as error:
                return out.getvalue(), error
        return out.getvalue(), None

    def test_the_replay_reports_the_on_time_rate_and_who_needed_telling(self):
        fixture_history()
        out, _ = self.run_command("--replay", "--since", "2026-11-20", "--until", "2026-11-23", "--trips", "6")
        self.assertIn("Replaying 6 real recorded trips", out)
        self.assertRegex(out, r"Alerts: \d+, \d+% on time \(\d+ of \d+\)")
        self.assertRegex(out, r"Riders who needed telling: \d+, (\d+% told|nobody needed one)")

    def test_without_the_flag_nothing_is_replayed(self):
        fixture_history()
        out, _ = self.run_command()
        self.assertNotIn("Replaying", out)

    def test_with_no_history_loaded_it_says_how_to_load_it(self):
        out, error = self.run_command("--replay")
        self.assertIsNotNone(error)
        self.assertIn("import_history", str(error))

    def test_a_bad_date_is_a_clear_error(self):
        _, error = self.run_command("--replay", "--since", "last tuesday")
        self.assertIn("2026-11-21", str(error))


class TwelveHourTests(SimpleTestCase):
    def test_times_read_the_way_riders_say_them_on_any_platform(self):
        for hour, minute, text in [(0, 5, "12:05 AM"), (9, 0, "9:00 AM"), (12, 0, "12:00 PM"), (15, 37, "3:37 PM"), (23, 59, "11:59 PM")]:
            self.assertEqual(twelve_hour(dt.datetime(2026, 12, 1, hour, minute)), text)

    def test_a_case_name_carries_the_day_and_a_12_hour_time(self):
        case = fake_case(20)
        self.assertEqual(replay._case(0, case["now"], (1, 100), ("Blue", "Grove Street"), 10, 12, case["actual_arrival"])["name"].split(":")[0], "Sat Nov 21, 8")
