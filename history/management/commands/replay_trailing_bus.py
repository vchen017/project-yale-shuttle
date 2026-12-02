"""Replay the trailing-bus rule (#213) over the recorded polls, and print
what it would have changed:

    python manage.py replay_trailing_bus --since 2026-11-14 --until 2026-12-01

Every sampled poll of every (route, stop) pair stands for a rider opening
the app --offset minutes later, the evaluation's standing pattern (#23).
Each query is scored four ways against the minutes until the next recorded
arrival, and every side falls back to the history answer when its countdown
has nothing honest to say, the way predict_minutes does:

* ``grid`` — today's answer over the poll grid: the freshest poll's soonest
  countdown, aged by the minutes since the poll, expired past
  LIVE_EXPIRY. This is what evaluate() scores; on the five-minute grid it
  burns on buses that arrived between polls as well as on ghosts.
* ``live`` — the same countdown from a simulated live feed: buses listed
  with a negative countdown are dropped (production filters those out),
  and a bus recorded as arrived between the poll and the query drops out
  too, the way the real feed stops listing a bus that reached the stop.
  This is the pace visitors see, and what the rule must beat where it
  matters.
* ``grid+rule`` / ``live+rule`` — the same two, with trailing_bus.pick()
  choosing which countdown to promise: the leader unless it is overdue or
  stale, then the one behind it; with nothing behind it, the history
  answers.

Metrics, per side: average error; on-time share (|error| <= 2 min, #155's
bar); the imminent bucket (shown 0-5): its size, its false-imminent share
(real wait > 5) and its error; the deep tail (real wait >= 25): size and
error. The guard row counts queries the raw countdown answered right
(shown <= 3 and the bus really came <= 3 away) — the rule must not give
those back. Held-out days (1 in every --holdout-modulus) train nothing:
corrections and the history profiles are fitted without them, so both
sides answer the way production would. Tune on one window, freeze the
constants, then run the acceptance window — the PR's numbers come from
this command, so a reviewer can rerun them.
"""

import bisect
import datetime as dt
from collections import defaultdict
from zoneinfo import ZoneInfo

from django.core.management.base import BaseCommand, CommandError

from history import predictions, trailing_bus
from history.models import Eta
from history.predictions import (
    HORIZON,
    _arrival_events,
    _blended,
    _last_arrival_before,
    _learn,
    _predict_history,
    _shown_residuals,
    current_stops_by_route,
    held_out_days,
)

ET = ZoneInfo("America/New_York")
LIVE_EXPIRY_FLOOR = -predictions.LIVE_EXPIRY.total_seconds() / 60


class Command(BaseCommand):
    help = (
        "Replay the trailing-bus rule (#213) over the recorded polls and "
        "print what it would have changed, against today's answer."
    )

    def add_arguments(self, parser):
        parser.add_argument("--since", default="2026-11-14", help="ET date to replay from.")
        parser.add_argument("--until", default="2026-12-01", help="ET date to replay to (exclusive).")
        parser.add_argument(
            "--holdout-modulus",
            type=int,
            default=3,
            help="Hold out every Nth day from the corrections and history fits (default 3).",
        )
        parser.add_argument(
            "--stride",
            type=int,
            default=2,
            help="Score only every Nth poll of each pair (default 2).",
        )
        parser.add_argument(
            "--offset",
            type=int,
            default=7,
            help="Minutes after a poll the rider opens the app (default 7).",
        )
        parser.add_argument(
            "--min-elapsed",
            type=float,
            default=trailing_bus.MIN_ELAPSED_MINUTES,
            help="Minutes between reads needed to judge a tick (default 2).",
        )
        parser.add_argument(
            "--slack",
            type=float,
            default=trailing_bus.TICK_SLACK_MINUTES,
            help="Minutes of missed decay a countdown may get away with (default 1.5).",
        )

    def handle(self, *args, **options):
        since = dt.datetime.combine(dt.date.fromisoformat(options["since"]), dt.time(0), tzinfo=ET)
        until = dt.datetime.combine(dt.date.fromisoformat(options["until"]), dt.time(0), tzinfo=ET)
        if since >= until:
            raise CommandError("--since must come before --until.")
        stride = options["stride"]
        if stride < 1:
            raise CommandError("--stride must be at least 1.")
        offset = dt.timedelta(minutes=options["offset"])
        # The sweep knobs, poked straight onto the module: this command is a
        # one-shot process, and the library reads them at call time.
        trailing_bus.MIN_ELAPSED_MINUTES = options["min_elapsed"]
        trailing_bus.TICK_SLACK_MINUTES = options["slack"]

        # The window's polls, plus the offset and a horizon beyond it, so
        # the last queries still have their ground truth and their leader's
        # fate.
        since_utc = since.astimezone(dt.UTC)
        until_utc = until.astimezone(dt.UTC)
        load_until = until_utc + offset + HORIZON
        self.stdout.write(f"Loading polls {since_utc:%Y-%m-%d %H:%M} to {load_until:%Y-%m-%d %H:%M} UTC...")
        polls_by_pair, flat_by_pair = _load_pairs(since_utc, load_until)
        moments = {pair: _arrival_events(rows) for pair, rows in flat_by_pair.items()}
        bus_arrivals = {}
        for pair, rows in flat_by_pair.items():
            by_bus = defaultdict(list)
            for polled_at, bus_id, eta in rows:
                by_bus[bus_id].append((polled_at, bus_id, eta))
            for bus_id, sightings in by_bus.items():
                bus_arrivals[(pair, bus_id)] = _arrival_events(sightings)
        del flat_by_pair

        # A stop the route no longer serves must not be scored (#57).
        served = current_stops_by_route()
        polls_by_pair = {
            pair: polls
            for pair, polls in polls_by_pair.items()
            if served.get(pair[0]) is None or pair[1] in served[pair[0]]
        }

        history_days = {m.astimezone(ET).date() for days in moments.values() for m in days}
        test_days = held_out_days(history_days, options["holdout_modulus"] or 0)
        self.stdout.write(
            f"{len(polls_by_pair)} route-stop pairs, {len(history_days)} days of arrivals, "
            f"{len(test_days)} held out for scoring."
        )
        if not test_days:
            raise CommandError(
                "No day in this window is held out for scoring (their Eastern dates must "
                "divide by --holdout-modulus). Widen --since/--until."
            )
        if not (history_days - test_days):
            raise CommandError(
                "This window holds no training day behind its held-out day, so the "
                "corrections and history profiles have nothing to fit. Widen --since/--until."
            )

        self.stdout.write("Fitting corrections and history profiles on the training days...")
        corrections = predictions._fit_corrections(
            _shown_residuals(
                since_utc, until_utc, exclude_dates=test_days, arrivals_by_pair=moments
            )
        )
        profiles = {
            pair: _learn(days, exclude_dates=test_days) for pair, days in moments.items()
        }

        tallies = {side: _Tally() for side in ("grid", "live", "grid+rule", "live+rule")}
        guard = _Tally()
        fires = defaultdict(int)  # reason -> count, on the live pace

        self.stdout.write("Scoring queries...")
        for pair, polls in sorted(polls_by_pair.items()):
            route_id = pair[0]
            days = moments.get(pair) or []
            profile = profiles.get(pair)
            if not days or profile is None:
                continue
            # Two parallel walks: the grid tracks every countdown the polls
            # show; the live simulation tracks what production would see,
            # negative countdowns filtered out.
            state_grid = state_live = None
            states_grid = []
            states_live = []
            for polled_at, etas in polls:
                grid_leader = min(etas, key=lambda b: etas[b])
                state_grid = trailing_bus.advance(
                    _candidates(etas),
                    polled_at,
                    state_grid,
                    bus_arrivals.get((pair, grid_leader), ()),
                )
                states_grid.append(state_grid)
                feedable = _feedable(etas)
                if feedable:
                    live_leader = min(feedable, key=lambda b: feedable[b])
                    state_live = trailing_bus.advance(
                        _candidates(feedable),
                        polled_at,
                        state_live,
                        bus_arrivals.get((pair, live_leader), ()),
                    )
                else:
                    state_live = None
                states_live.append(state_live)
            for i in range(0, len(polls), stride):
                polled_at, etas = polls[i]
                query_at = polled_at + offset
                if query_at >= until_utc:
                    continue
                index = bisect.bisect_left(days, query_at)
                if index >= len(days) or days[index] > query_at + HORIZON:
                    continue  # no measurable arrival: nobody gets scored
                actual = (days[index] - query_at).total_seconds() / 60
                last = _last_arrival_before(days, query_at)
                history = _predict_history(profile, query_at, last)
                lag = (query_at - polled_at).total_seconds() / 60

                # grid: today's answer over the poll grid.
                grid_shown = _aged(min(etas.values()), lag, expiry=True)
                tallies["grid"].score(
                    *_answer(route_id, grid_shown, corrections, history), actual, grid_shown
                )

                # live: the simulated feed, with buses that arrived between
                # the poll and the query dropped the way the real feed
                # drops them.
                live_etas = {
                    bus: eta
                    for bus, eta in etas.items()
                    if eta >= 0
                    and not _arrived_in(bus_arrivals.get((pair, bus)), polled_at, query_at)
                }
                live_shown = _aged(min(live_etas.values()), lag) if live_etas else None
                tallies["live"].score(
                    *_answer(route_id, live_shown, corrections, history), actual, live_shown
                )

                # the rule over the grid's candidates
                grid_leader = min(etas, key=lambda b: etas[b])
                grid_choice, _reason = trailing_bus.pick(
                    _candidates(etas),
                    polled_at,
                    states_grid[i],
                    bus_arrivals.get((pair, grid_leader), ()),
                    query_at,
                )
                grid_rule_shown = _aged(grid_choice[1], lag, expiry=True) if grid_choice else None
                tallies["grid+rule"].score(
                    *_answer(route_id, grid_rule_shown, corrections, history),
                    actual,
                    grid_rule_shown,
                )
                # and over the live feed's
                live_leader = min(live_etas, key=lambda b: live_etas[b]) if live_etas else None
                live_choice, live_reason = trailing_bus.pick(
                    _candidates(live_etas),
                    polled_at,
                    states_live[i],
                    bus_arrivals.get((pair, live_leader), ()),
                    query_at,
                )
                if live_reason:
                    fires[live_reason] += 1
                live_rule_shown = _aged(live_choice[1], lag) if live_choice else None
                tallies["live+rule"].score(
                    *_answer(route_id, live_rule_shown, corrections, history),
                    actual,
                    live_rule_shown,
                )
                # the guard: what the raw countdown got right at most 3
                # minutes out, the rule must not give back
                if grid_shown is not None and grid_shown <= 3 and actual <= 3:
                    guard.held += 1
                    _score_guard(
                        guard,
                        tallies["grid"].last_answer,
                        tallies["grid+rule"].last_answer,
                        actual,
                    )

        _report(self.stdout, since, until, len(polls_by_pair), tallies, guard, fires)


def _load_pairs(since_utc, until_utc):
    """The window's eta rows grouped per (route, stop): its polls as
    [(polled_at, {bus_id: eta_minutes})] in time order, and its flat
    [(polled_at, bus_id, eta_minutes)] rows for the arrival walk."""
    rows = (
        Eta.objects.filter(polled_at__gte=since_utc, polled_at__lt=until_utc)
        .order_by("polled_at", "route_id", "stop_id", "bus_id")
        .values_list("polled_at", "route_id", "stop_id", "bus_id", "eta_minutes")
        .iterator(chunk_size=50_000)
    )
    polls = defaultdict(list)
    flat = defaultdict(list)
    for polled_at, route_id, stop_id, bus_id, eta in rows:
        pair = (route_id, stop_id)
        poll = polls[pair]
        if poll and poll[-1][0] == polled_at:
            poll[-1][1][bus_id] = eta
        else:
            poll.append((polled_at, {bus_id: eta}))
        flat[pair].append((polled_at, bus_id, eta))
    return polls, flat


def _candidates(etas):
    """A poll's buses as [(bus_id, minutes)], soonest first, negatives
    kept: a countdown past due is the leader's promise run out, which the
    rule reads."""
    return sorted(etas.items(), key=lambda item: item[1])


def _feedable(etas):
    """The part of a poll the live answer would see: production filters
    negative countdowns out of the route's arrivals, so a bus listed past
    due is not a candidate until the feed lists it at 0 or more."""
    return {bus: eta for bus, eta in etas.items() if eta >= 0}


def _aged(minutes, lag, expiry=False):
    """A countdown aged to the query instant, floored at 0; None when it has
    run more than LIVE_EXPIRY past due and the grid must defer to history."""
    shown = minutes - lag
    if expiry and shown < LIVE_EXPIRY_FLOOR:
        return None
    return max(shown, 0.0)


def _arrived_in(arrivals, since, when):
    """True when a bus is recorded as having reached the stop in the
    (since, when] window — the gap between the poll we're reading from and
    the query instant. Arrivals before the poll are earlier laps: a bus
    listed again after them is approaching now, not gone."""
    if not arrivals:
        return False
    index = bisect.bisect_right(arrivals, since)
    return index < len(arrivals) and arrivals[index] <= when


def _answer(route_id, shown, corrections, history):
    """The rider's answer for a shown countdown, and whether it came from
    the history fallback: the fused countdown (#117), the history median
    where both agree the bus is far out (#154), and the history answer when
    the countdown has nothing at all — the blend evaluate() scores, plus
    the fallback predict_minutes ends with."""
    blended = _blended(route_id, shown, corrections, history)
    if blended is not None:
        return blended, False
    return history, history is not None


def _differs(a, b):
    """True when two answers disagree by more than rounding."""
    if a is None or b is None:
        return a != b
    return abs(a - b) > 0.01


def _score_guard(guard, grid_answer, rule_answer, actual):
    """One held <=3-minute query, re-answered or not. A re-answer with
    nothing behind it (the rule fell through and history has no answer for
    this stop) counts as changed -- the rider's answer went away -- but adds
    no error, there being no answer to be wrong."""
    if not _differs(rule_answer, grid_answer):
        return
    guard.changed += 1
    if rule_answer is None:
        guard.changed_no_answer += 1
    else:
        guard.changed_error += abs(rule_answer - actual)


class _Tally:
    """One side's running score; the guard uses the last three fields."""

    def __init__(self):
        self.n = 0
        self.error = 0.0
        self.ontime = 0
        self.imminent_n = 0
        self.imminent_error = 0.0
        self.imminent_false = 0
        self.deep_n = 0
        self.deep_error = 0.0
        self.no_answer = 0
        self.fallback = 0  # answered from history, the countdown having none
        self.held = 0
        self.changed = 0
        self.changed_error = 0.0
        self.changed_no_answer = 0
        self.last_answer = None

    def score(self, answer, fallback, actual, shown):
        self.last_answer = answer
        if answer is None:
            self.no_answer += 1
            return
        self.n += 1
        if fallback:
            self.fallback += 1
        error = abs(answer - actual)
        self.error += error
        if error <= 2:
            self.ontime += 1
        if shown is not None and shown <= 5:
            self.imminent_n += 1
            self.imminent_error += error
            if actual > 5:
                self.imminent_false += 1
        if actual >= 25:
            self.deep_n += 1
            self.deep_error += error


def _report(out, since, until, pairs, tallies, guard, fires):
    out.write("")
    out.write(f"Replayed {since:%b %d} - {until:%b %d, %Y} (ET)")
    out.write(
        f"  {pairs} route-stop pairs. Errors are minutes against the next recorded arrival; "
        "on-time is |error| <= 2 min."
    )
    out.write("")
    out.write(
        "  side              queries    MAE  on-time   0-5 shown  false-imminent   0-5 MAE"
        "  deep(>=25) n  deep MAE"
    )
    for side, t in tallies.items():
        maes = (
            _fmt(t.error / t.n if t.n else None),
            _fmt(t.ontime / t.n if t.n else None),
            _fmt(t.imminent_false / t.imminent_n if t.imminent_n else None),
            _fmt(t.imminent_error / t.imminent_n if t.imminent_n else None),
            _fmt(t.deep_error / t.deep_n if t.deep_n else None),
        )
        out.write(
            f"  {side:12} {t.n:10,}  {maes[0]:>5}  {maes[1]:>6}  {t.imminent_n:10,}  "
            f"{maes[2]:>14}  {maes[3]:>7}  {t.deep_n:12,}  {maes[4]:>8}"
        )
        notes = []
        if t.no_answer:
            notes.append(f"{t.no_answer:,} had no answer")
        if t.fallback:
            notes.append(f"{t.fallback:,} answered from history")
        if notes:
            out.write(f"      ({'; '.join(notes)})")
    out.write("")
    scored = guard.changed - guard.changed_no_answer
    line = (
        f"  <=3-minute guard: the raw countdown was right {guard.held:,} times at <=3 out; "
        f"the rule re-answered {guard.changed:,} of them"
    )
    line += f", average error {_fmt(guard.changed_error / scored)} min there." if scored else "."
    if guard.changed_no_answer:
        line += f" {guard.changed_no_answer:,} re-answer(s) had nothing behind them to score."
    out.write(line)
    if fires:
        out.write(
            "  rule fired (live pace, scored queries): "
            + ", ".join(f"{reason} {count:,}" for reason, count in sorted(fires.items()))
            + "."
        )


def _fmt(value):
    return "-" if value is None else f"{value:.2f}"
