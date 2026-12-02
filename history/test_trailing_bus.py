"""The trailing-bus rule (#213) and its live wiring.

Unit tests walk history.trailing_bus.pick() by hand: which countdown the
rule promises, when it crosses to the one behind, and what it remembers.
The wiring tests mock the feed (transit.downtowner.etas) and check that
predict_minutes' live answer really crosses, really remembers, and really
falls back — nothing here reaches the network.
"""

import datetime as dt
from unittest import mock

from django.test import TestCase
from django.utils import timezone

from history import predictions, trailing_bus
from history.models import LeaderSighting

UTC = dt.UTC
NOW = dt.datetime(2026, 12, 2, 15, 0, tzinfo=UTC)


def seen(minutes_ago, at=None):
    """A sighting from this many minutes before `at` (real now, unless the
    test anchors its own clock)."""
    return (at or timezone.now()) - dt.timedelta(minutes=minutes_ago)


def feed(*buses):
    """What transit.downtowner.etas returns: (route_id, bus_id, minutes)."""
    return [
        {"route_id": route, "bus_id": bus, "bus_name": f"#{bus}", "minutes": minutes}
        for route, bus, minutes in buses
    ]


class PickTests(TestCase):
    """pick() by hand: the countdown we promise, and when we cross."""

    def test_the_leader_answers_on_its_first_sighting(self):
        chosen, reason = trailing_bus.pick([(7, 4), (9, 15)], NOW, None, (), NOW)
        self.assertEqual(chosen, (7, 4))
        self.assertIsNone(reason)

    def test_a_leader_that_ticks_keeps_its_promise(self):
        state = trailing_bus.Sighting(7, 12, seen(5, NOW))
        chosen, reason = trailing_bus.pick([(7, 7), (9, 20)], NOW, state, (), NOW)
        self.assertEqual(chosen, (7, 7))
        self.assertIsNone(reason)

    def test_a_stuck_leader_past_its_due_crosses_to_the_bus_behind_it(self):
        state = trailing_bus.Sighting(7, 4, seen(6, NOW))
        chosen, reason = trailing_bus.pick([(7, 4), (9, 20)], NOW, state, (), NOW)
        self.assertEqual(chosen, (9, 20))
        self.assertEqual(reason, trailing_bus.PAST_DUE)

    def test_a_leader_stuck_before_its_due_is_stuck_all_the_same(self):
        state = trailing_bus.Sighting(7, 20, seen(5, NOW))
        chosen, reason = trailing_bus.pick([(7, 18), (9, 30)], NOW, state, (), NOW)
        self.assertEqual(chosen, (9, 30))
        self.assertEqual(reason, trailing_bus.STUCK)

    def test_a_stuck_leader_alone_defers_to_history(self):
        chosen, reason = trailing_bus.pick([(7, 4)], NOW, trailing_bus.Sighting(7, 4, seen(6, NOW)), (), NOW)
        self.assertIsNone(chosen)
        self.assertEqual(reason, trailing_bus.PAST_DUE)

    def test_a_leader_that_arrived_keeps_its_promise(self):
        """Dwelling at the stop is not stuck: the bus is here."""
        state = trailing_bus.Sighting(7, 4, seen(6, NOW))
        arrived = [seen(1, NOW)]
        chosen, reason = trailing_bus.pick([(7, 4), (9, 20)], NOW, state, arrived, NOW)
        self.assertEqual(chosen, (7, 4))
        self.assertIsNone(reason)

    def test_an_expired_sighting_is_trusted_once(self):
        state = trailing_bus.Sighting(7, 12, seen(20, NOW))
        chosen, reason = trailing_bus.pick([(7, 12), (9, 20)], NOW, state, (), NOW)
        self.assertEqual(chosen, (7, 12))
        self.assertIsNone(reason)

    def test_a_fresh_sighting_has_no_verdict_yet(self):
        state = trailing_bus.Sighting(7, 12, seen(1, NOW))
        chosen, reason = trailing_bus.pick([(7, 12), (9, 20)], NOW, state, (), NOW)
        self.assertEqual(chosen, (7, 12))
        self.assertIsNone(reason)

    def test_a_state_for_another_bus_is_ignored(self):
        state = trailing_bus.Sighting(5, 12, seen(5, NOW))
        chosen, reason = trailing_bus.pick([(7, 12), (9, 20)], NOW, state, (), NOW)
        self.assertEqual(chosen, (7, 12))
        self.assertIsNone(reason)


class AdvanceTests(TestCase):
    """What a read leaves behind for the next one."""

    def test_the_first_sighting_is_kept_while_the_same_bus_leads(self):
        state = trailing_bus.Sighting(7, 12, seen(5, NOW))
        self.assertEqual(trailing_bus.advance([(7, 10), (9, 18)], NOW, state), state)

    def test_a_leadership_change_resets_the_sighting(self):
        state = trailing_bus.Sighting(7, 12, seen(5, NOW))
        self.assertEqual(
            trailing_bus.advance([(9, 18)], NOW, state),
            trailing_bus.Sighting(9, 18, NOW),
        )

    def test_an_arrival_recorded_for_the_leader_resets_the_promise(self):
        state = trailing_bus.Sighting(7, 12, seen(5, NOW))
        self.assertEqual(
            trailing_bus.advance([(7, 12), (9, 20)], NOW, state, [seen(2, NOW)]),
            trailing_bus.Sighting(7, 12, NOW),
        )

    def test_no_buses_forgets_the_sighting(self):
        self.assertIsNone(trailing_bus.advance([], NOW, trailing_bus.Sighting(7, 12, seen(5, NOW))))


class LiveWiringTests(TestCase):
    """predict_minutes' live answer, with the feed mocked."""

    def route_feed(self, *buses):
        """Patch the feed helper for stop 72's etas."""
        patcher = mock.patch.object(predictions.downtowner, "etas", return_value=feed(*buses))
        return patcher

    def test_a_normal_countdown_answers_untouched(self):
        with self.route_feed((3, 7, 4), (3, 9, 15)):
            self.assertEqual(predictions.predict_minutes(3, 72), 4.0)
        self.assertTrue(LeaderSighting.objects.filter(route_id=3, stop_id=72, bus_id=7).exists())

    def test_a_stuck_leader_crosses_to_the_bus_behind_it(self):
        LeaderSighting.objects.create(route_id=3, stop_id=72, bus_id=7, minutes=4, seen_at=seen(6))
        with self.route_feed((3, 7, 4), (3, 9, 15)):
            self.assertEqual(predictions.predict_minutes(3, 72), 15.0)

    def test_a_stuck_leader_alone_falls_through_to_history(self):
        LeaderSighting.objects.create(route_id=3, stop_id=72, bus_id=7, minutes=4, seen_at=seen(6))
        with self.route_feed((3, 7, 4)):
            # no recorded poll is fresh and the buckets are empty: no answer
            self.assertIsNone(predictions.predict_minutes(3, 72))

    def test_a_countdown_run_to_zero_is_stuck_like_any_hang(self):
        LeaderSighting.objects.create(route_id=3, stop_id=72, bus_id=7, minutes=4, seen_at=seen(6))
        with self.route_feed((3, 7, 0), (3, 9, 15)):
            self.assertEqual(predictions.predict_minutes(3, 72), 15.0)
        # the leader still leads, so the memory keeps the original promise
        row = LeaderSighting.objects.get(route_id=3, stop_id=72)
        self.assertEqual(row.bus_id, 7)
        self.assertEqual(row.minutes, 4.0)

    def test_a_leadership_change_freshens_the_memory(self):
        LeaderSighting.objects.create(route_id=3, stop_id=72, bus_id=7, minutes=4, seen_at=seen(6))
        with self.route_feed((3, 9, 12)):
            self.assertEqual(predictions.predict_minutes(3, 72), 12.0)
        row = LeaderSighting.objects.get(route_id=3, stop_id=72)
        self.assertEqual(row.bus_id, 9)
        self.assertEqual(row.minutes, 12.0)

    def test_a_feed_outage_leaves_the_answer_and_the_memory_alone(self):
        LeaderSighting.objects.create(route_id=3, stop_id=72, bus_id=7, minutes=4, seen_at=seen(6))
        with mock.patch.object(
            predictions.downtowner, "etas", side_effect=predictions.FeedUnavailable("down")
        ):
            # the recorded polls aren't fresh either: the history layer,
            # empty here, has nothing — but nothing is written either
            self.assertIsNone(predictions.predict_minutes(3, 72))
        self.assertTrue(
            LeaderSighting.objects.filter(route_id=3, stop_id=72, bus_id=7, minutes=4).exists()
        )

    def test_a_negative_countdown_is_not_a_candidate(self):
        with self.route_feed((3, 7, -1), (3, 9, 8)):
            self.assertEqual(predictions.predict_minutes(3, 72), 8.0)
        row = LeaderSighting.objects.get(route_id=3, stop_id=72)
        self.assertEqual(row.bus_id, 9)
