"""The live-pace score (#230): recording what riders see, the nightly
settling of those rows against the recorded history, and the dashboard's
live block. Nothing here reaches the network: the feed is mocked at
predict_minutes' own seam, and the history is rows we write."""

import datetime as dt
from unittest.mock import patch as mock_patch

from django.contrib.auth import get_user_model
from django.test import TestCase
from django.urls import reverse
from django.utils import timezone

from . import live
from .models import Eta, LivePrediction, Poll

User = get_user_model()

AT = timezone.now().replace(microsecond=0)


def arrival(bus, at, minutes=4, route=1, stop=10):
    """A recorded poll whose countdown has run out to the arrival — the end
    of an approach — so the bus reaches the stop at `at + minutes`
    (predictions._arrival_events' reading)."""
    poll = Poll.objects.create(polled_at=at)
    Eta.objects.create(
        poll=poll,
        polled_at=at,
        route_id=route,
        route_name="Blue",
        stop_id=stop,
        stop_name="Elm York",
        bus_id=bus,
        bus_name=str(bus),
        eta_minutes=minutes,
    )


def row(**kwargs):
    """One recorded answer, settled or not."""
    fields = dict(
        route_id=1,
        stop_id=10,
        predicted_minutes=20,
        layer=LivePrediction.Layer.COUNTDOWN,
        predicted_at=AT,
    )
    fields.update(kwargs)
    return LivePrediction.objects.create(**fields)


def mock_feed(minutes):
    """The live feed's countdown, as transit's tests mock the feed — here at
    predict_minutes' own seam."""
    return mock_patch("history.predictions._live_feed_minutes", return_value=minutes)


def mock_history(minutes):
    """The history layer's answer."""
    return mock_patch("history.predictions._history_answer", return_value=minutes)


def answered_now(route=1, stop=10):
    """predict_minutes for a rider right now, the call the board and the AI
    tool make. The walk has run in no test, so every stop counts as served."""
    from .predictions import predict_minutes

    return predict_minutes(route, stop)


class RecordingTests(TestCase):
    """What predict_minutes keeps when it answers a rider right now."""

    def test_a_live_answer_is_recorded_with_its_layer(self):
        with mock_feed(12):
            minutes = answered_now(route=1, stop=10)
        shown = LivePrediction.objects.get()
        self.assertEqual(minutes, shown.predicted_minutes)
        self.assertEqual(LivePrediction.Layer.COUNTDOWN, shown.layer)
        self.assertFalse(shown.settled)

    def test_the_far_agreement_records_as_history(self):
        with mock_feed(40), mock_history(45):
            answered_now(route=1, stop=10)
        self.assertEqual(LivePrediction.Layer.HISTORY, LivePrediction.objects.get().layer)

    def test_no_fresh_poll_records_the_fallback(self):
        with mock_feed(None), mock_history(25):
            answered_now(route=1, stop=10)
        self.assertEqual(LivePrediction.Layer.FALLBACK, LivePrediction.objects.get().layer)

    def test_a_feed_outage_records_the_recorded_polls_answer_as_countdown(self):
        # Feed down but a recorded poll is fresh: the polls' countdown is the
        # answer (the fall-through the outage tests pin), and it records as
        # the countdown layer, not the fallback.
        with mock_feed(None), mock_patch("history.predictions._live_minutes", return_value=5.0):
            self.assertEqual(5.0, answered_now(route=1, stop=10))
        shown = LivePrediction.objects.get()
        self.assertEqual(5.0, shown.predicted_minutes)
        self.assertEqual(LivePrediction.Layer.COUNTDOWN, shown.layer)

    def test_a_simulated_answer_is_not_recorded(self):
        from .predictions import predict_minutes

        with mock_feed(12):
            predict_minutes(1, 10, now=AT)  # a replay instant, not a rider asking
        self.assertEqual(0, LivePrediction.objects.count())

    def test_a_recording_failure_never_breaks_the_answer(self):
        with mock_feed(12), mock_patch.object(
            LivePrediction.objects, "create", side_effect=RuntimeError("database down")
        ):
            self.assertEqual(12, answered_now(route=1, stop=10))
        self.assertEqual(0, LivePrediction.objects.count())


class ScoringTests(TestCase):
    """The nightly settling: what really came, inside the horizon."""

    def test_a_recorded_answer_settles_against_the_arrival_that_came(self):
        # answered 09:50-ish at 20 min; the bus reached the stop 14 min later
        shown = row()
        arrival(7, AT + dt.timedelta(minutes=10))
        summary = live.score_pending(now=AT + dt.timedelta(hours=7))
        shown.refresh_from_db()
        self.assertTrue(shown.settled)
        self.assertAlmostEqual(shown.actual_minutes, 14, places=1)
        self.assertAlmostEqual(shown.error_minutes, 6, places=1)
        self.assertIn("scored 1", summary)

    def test_no_arrival_within_the_horizon_settles_without_an_actual(self):
        shown = row()
        arrival(7, AT + dt.timedelta(hours=7))  # past HORIZON: end of service, not a miss
        live.score_pending(now=AT + dt.timedelta(hours=8))
        shown.refresh_from_db()
        self.assertTrue(shown.settled)
        self.assertIsNone(shown.actual_minutes)

    def test_too_recent_to_settle_waits_for_the_next_run(self):
        row()
        arrival(7, AT + dt.timedelta(minutes=10))
        summary = live.score_pending(now=AT + dt.timedelta(minutes=30))
        self.assertFalse(LivePrediction.objects.get().settled)
        self.assertIn("no live predictions", summary)

    def test_rerunning_settles_nothing_twice(self):
        row()
        arrival(7, AT + dt.timedelta(minutes=10))
        live.score_pending(now=AT + dt.timedelta(hours=7))
        self.assertIn("no live predictions", live.score_pending(now=AT + dt.timedelta(hours=8)))

    def test_a_pair_the_history_never_saw_settles_without_an_actual(self):
        shown = row(route_id=99)
        live.score_pending(now=AT + dt.timedelta(hours=7))
        shown.refresh_from_db()
        self.assertTrue(shown.settled)
        self.assertIsNone(shown.actual_minutes)


class SummaryTests(TestCase):
    """The dashboard's aggregate, shaped for the page."""

    def test_settled_rows_aggregate_and_unsettled_do_not_count(self):
        row(settled=True, actual_minutes=14, error_minutes=6)
        row(
            predicted_minutes=12, layer=LivePrediction.Layer.FALLBACK,
            settled=True, actual_minutes=11, error_minutes=1,
        )
        row(  # settled, but the history couldn't settle it
            predicted_minutes=15, layer=LivePrediction.Layer.FALLBACK, settled=True,
        )
        result = live.summary(now=AT + dt.timedelta(days=1))
        self.assertEqual(2, result["n"])
        self.assertAlmostEqual(3.5, result["mae"])
        # the 6-minute answer's bus came 6 min before promised: past the
        # slack, the rider missed it — the replay rule counts that a miss
        self.assertEqual(50, result["on_time_percent"])
        self.assertEqual(1, result["by_layer"]["Countdown"]["n"])
        self.assertEqual(1, result["by_layer"]["History fallback"]["n"])

    def test_nothing_yet(self):
        result = live.summary()
        self.assertEqual(0, result["n"])
        self.assertEqual({}, result["by_layer"])


class DashboardTests(TestCase):
    def setUp(self):
        self.staff = User.objects.create_user("staffer", password="pw", is_staff=True)
        self.client.force_login(self.staff)

    def test_the_page_shows_the_live_block(self):
        row(settled=True, actual_minutes=14, error_minutes=6)
        response = self.client.get(reverse("accuracy-dashboard"))
        self.assertContains(response, "Live pace")
        self.assertContains(response, "Countdown")

    def test_the_page_answers_before_anything_settled(self):
        response = self.client.get(reverse("accuracy-dashboard"))
        self.assertEqual(200, response.status_code)
