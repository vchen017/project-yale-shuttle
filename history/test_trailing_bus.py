"""The trailing-bus rule (#213), unit-tested by hand.

These walk history.trailing_bus.pick(): which countdown the rule promises,
when it crosses to the one behind, and what each read remembers. Nothing
here reaches the network or the database. (The replay command,
replay_trailing_bus, scores the rule end to end over the recorded polls;
the live wiring that would use the rule in predict_minutes was measured
harmful in replay and lives unshipped on the 213-live-wiring-experiment
branch, with its own tests there.)
"""

import datetime as dt
import io

from django.core.management import CommandError, call_command
from django.test import TestCase

from history import trailing_bus
from history.management.commands.replay_trailing_bus import _score_guard, _Tally

UTC = dt.UTC
NOW = dt.datetime(2026, 12, 2, 15, 0, tzinfo=UTC)


def seen(minutes_ago, at):
    """A sighting from this many minutes before `at`."""
    return at - dt.timedelta(minutes=minutes_ago)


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


class GuardScoringTests(TestCase):
    """The replay's <=3-minute guard: what a re-answer costs, and what a
    re-answer with nothing behind it (rule fell through, history has no
    answer here) must count as without inventing an error."""

    def test_a_numeric_re_answer_adds_its_error(self):
        guard = _Tally()
        _score_guard(guard, 2.0, 18.0, 1.0)
        self.assertEqual((guard.changed, guard.changed_no_answer), (1, 0))
        self.assertAlmostEqual(guard.changed_error, 17.0)

    def test_a_re_answer_with_nothing_behind_it_counts_but_adds_no_error(self):
        guard = _Tally()
        _score_guard(guard, 2.0, None, 1.0)
        self.assertEqual((guard.changed, guard.changed_no_answer, guard.changed_error), (1, 1, 0.0))

    def test_the_same_answer_changes_nothing(self):
        guard = _Tally()
        _score_guard(guard, 2.0, 2.0, 1.0)
        self.assertEqual((guard.changed, guard.changed_no_answer, guard.changed_error), (0, 0, 0.0))


class ReplayCommandWindowTests(TestCase):
    """The replay command must refuse a window it cannot score, up front,
    with the fix in the message -- a one-day slice has nothing to train on
    and used to crash mid-scoring (found running it on Nov 30 alone)."""

    @staticmethod
    def _seed_poll(base, minute, bus_id=90, eta=8):
        from history.models import Eta, Poll

        polled_at = base + dt.timedelta(minutes=minute)
        poll = Poll.objects.create(polled_at=polled_at)
        Eta.objects.create(
            poll=poll,
            polled_at=polled_at,
            stop_id=1,
            stop_name="College & Temple",
            route_id=4,
            route_name="Blue - Weekend Daytime",
            bus_id=bus_id,
            bus_name=f"#{bus_id}",
            eta_minutes=eta,
        )

    def test_a_one_day_window_is_refused_not_crashed(self):
        base = dt.datetime(2026, 11, 30, 12, 0, tzinfo=UTC)
        self._seed_poll(base, 0)
        self._seed_poll(base, 5, bus_id=91, eta=12)
        out = io.StringIO()
        with self.assertRaisesRegex(CommandError, "--since"):
            call_command(
                "replay_trailing_bus",
                "--since",
                "2026-11-30",
                "--until",
                "2026-12-01",
                stdout=out,
            )

    def test_an_empty_window_is_refused(self):
        out = io.StringIO()
        with self.assertRaisesRegex(CommandError, "--since"):
            call_command(
                "replay_trailing_bus",
                "--since",
                "2026-11-30",
                "--until",
                "2026-12-01",
                stdout=out,
            )
