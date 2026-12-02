"""Our own arrival predictions, learned from the imported history (#23).

`predict_minutes(route_id, stop_id, now=None)` returns our predicted minutes
until that route's next bus reaches the stop, or None when we have no
prediction. The next-buses page (#24), trip plans (#26) and the AI agent
(#28) call it, so the signature stays.

Two layers, live first:

*Live* — a countdown, corrected. The first source is the feed itself,
through the transit app's helper (`transit.downtowner.etas`, cached 30
seconds), used only when the caller asks about right now: its countdown is
about the present, so a simulated `now` never reads it, and a feed outage
falls through quietly to the next source instead of crashing the page. The
second is the freshest recorded poll for the stop: its soonest countdown,
aged by the minutes since that poll landed, so the number ticks down a
minute per minute between polls. This is the countdown the official app
shows, and the Nov 17 audit (#117) said to answer with it rather than our
earlier rule — which held the soonest implied arrival of the whole
15-minute window and never let it rise, promising buses that came later
than predicted 56% of the time. The countdown can rise again when a new
poll revises the bus farther out: the audit measured that as the more
honest promise (late answers 56% -> 40%), and it is what riders of the
official app already live with.

A countdown at or below RAW_MAX is answered as-is: when the feed says the
bus is five minutes out it is five minutes out (MAE 0.08 in the audit at
actual waits ≤3), and a learned correction there only wrecked the imminent
answer. Above that, the correction the recorded history teaches for
countdowns of that size (Corrections, refit nightly) is added — the
history's median "how wrong is a countdown of this size" per route and
size bucket. Beyond LIVE_MAX_AGE with no fresher poll, or once the
countdown has run more than LIVE_EXPIRY past due, the countdown has
nothing left to say.

One guard sits on top of the live countdown (#213): the trailing-bus rule
(history.trailing_bus) answers with the next countdown behind it when the
soonest one has stopped ticking since we last promised it — the bus
pulled off its run or dwelling short of the stop, whose countdown hung
while the one behind it really is next. What we last promised lives in
models.LeaderSighting; without it (fresh database, wiped row) the leader
is trusted for one cycle, so the rule degrades safely.

Far out, the layers answer together (#154): when the countdown AND the
history's walk-up median both put the bus HISTORY_AT minutes out or more,
the history answers — the one far regime the measured record has it ahead
of the corrected countdown in. Nearer in, and wherever they disagree, the
countdown rules: a countdown beats any usual wait once the bus is close,
and the far promises history disagrees with are the ones the corrections
fit was measured on.

*History* is the fallback, for when nothing live is fresh enough (imports
lag, the feed is down), the bus is overdue, or nothing is coming (service
hours ended). How it learns: a poll with eta_minutes at or below
ARRIVAL_ETA is the end of a bus's approach — the recorder polls every five
minutes, so the poll rarely lands on the arrival itself, and the moment is
the countdown run to zero. Those arrival moments fill half-hour buckets of
the Eastern clock, one set per day type (weekday, Saturday, Sunday). Each
bucket keeps the distribution of "minutes until the next bus, if you walk
up then", sampled every five minutes across four weeks of history. The
prediction is the bucket's median wait, widened to neighbouring buckets
when the exact one has no data (late night, quiet stops). When even the
neighbours are empty — outside service hours, mostly — there is no
prediction: a route that isn't running has no wait to predict.

The history layer also conditions on what today already told us: when a
bus reached the stop recently (from polls, so the elapsed time is
trustworthy), the wait is the median residual for how long the rider has
been since that arrival, not the blind walk-up median — a bus three
minutes gone means a shorter wait than a bus that just came. A stop the
route no longer serves gets no prediction: routes and stops change during
the term (#57), and a moved stop's old arrivals must not look like a
prediction.

`evaluate()` scores what a rider would be told on days held out from
training and reports our average error next to the official ETA's; the
evaluate_predictions command prints it. Its "ours" is the fused countdown
above, fitted on the training days only, so the score is the predictor
production actually runs.
"""

import datetime as dt
import logging
import math
import statistics
from bisect import bisect_left, bisect_right
from collections import defaultdict
from dataclasses import dataclass, field
from zoneinfo import ZoneInfo

from django.core.cache import cache
from django.utils import timezone

from transit import downtowner
from transit.downtowner import FeedUnavailable

from . import trailing_bus
from .models import Calibration, Eta, LeaderSighting, RouteStopList

logger = logging.getLogger(__name__)

ET = ZoneInfo("America/New_York")

HISTORY_DAYS = 28  # how far back one prediction looks
BUCKET_MINUTES = 30  # width of a time-of-day bucket
SAMPLE_STEP = dt.timedelta(minutes=5)  # resolution of sampled walk-up waits
HORIZON = dt.timedelta(hours=6)  # ground truth: next arrival within this long
ARRIVAL_ETA = 5  # an ETA this low is the end of an approach: the bus is here
APPROACH_GAP = dt.timedelta(minutes=12)  # sightings this far apart are separate
OWN_BUS_COUNTDOWN = 40  # the arrival cushions (#174) learn from countdowns up to this, the follow view's
OWN_BUS_LATE = dt.timedelta(minutes=20)  # a bus not at the stop within this of its countdown taught nothing
LIVE_MAX_AGE = dt.timedelta(minutes=15)  # polls older than this are not live
LIVE_EXPIRY = dt.timedelta(minutes=3)  # an implied arrival this far past is gone
QUERY_OFFSET = dt.timedelta(minutes=7)  # evaluate(): rider opens the app this
# long after a poll — an arbitrary minute, not the instant data landed
MAX_CONDITIONING = dt.timedelta(minutes=45)  # condition only on arrivals this
# recent: older than that, and unseen buses make the elapsed time a lie
MIN_BAND_SAMPLES = 8  # a residual point sampled fewer times defers to the buckets
RAW_MAX = 5  # countdowns this small are answered untouched (#117): the
# audit's imminent regime is near-perfect raw, and correcting it hurt
HISTORY_AT = 30  # when the countdown AND the history median both say the
# bus is this far out, the history answers (#154): measured over held-out
# days, the one far regime where it edges the corrected countdown
COUNTDOWN_BUCKETS = ((0, 5), (5, 10), (10, 15), (15, 20), (20, 30), (30, float("inf")))
COUNTDOWN_LABELS = ("0-5", "5-10", "10-15", "15-20", "20-30", "30+")
MIN_CALIBRATION_SAMPLES = 20  # a (route, bucket) with fewer residuals defers
# to the all-routes row for its bucket
OVERALL_BUCKET = -1  # the Corrections row that covers every countdown
CALIBRATION_CACHE_SECONDS = 600  # the stored corrections, re-read this often
ON_TIME_SLACK = 2  # minutes the bus may beat the time we gave and still be caught (#155)
ON_TIME_TARGET = 0.9  # the share of riders "Leave by" should get to the stop in time (#155)


@dataclass
class Profile:
    """What one (route, stop) knows: the walk-up median per time-of-day
    bucket, and the median still-to-wait per (day type, minutes since the
    last arrival), interpolated between the sampled elapsed points."""

    buckets: dict  # (day type, bucket) -> median walk-up wait in minutes
    residuals: dict  # (day type, elapsed minutes) -> median residual wait


@dataclass
class Corrections:
    """What the recorded history says about the feed's countdowns (#117):
    the median minutes a countdown of a given size was off by, per (route,
    countdown bucket), with the all-routes medians beneath and the overall
    median beneath those. `delta` walks that ladder; an empty fit — a new
    database, no history yet — corrects nothing, so the raw countdown
    answers and a fresh deploy degrades safely.

    The cushions (#155) walk the same ladder: how much earlier than the
    corrected time a rider should leave, so that "Leave by" gets them to the
    stop before the bus ON_TIME_TARGET of the time. Without a fit there's no
    cushion, and "Leave by" is the corrected time, as before.

    So do the arrival cushions (#174), for the other tail: how much later
    than the corrected time a bus can reach a stop, so that "There by" holds
    ON_TIME_TARGET of the time (a bus no more than ON_TIME_SLACK later)."""

    by_route: dict  # (route id, bucket) -> median residual
    by_bucket: dict  # bucket -> median residual
    overall: float  # median residual over everything fitted
    cushion_by_route: dict = field(default_factory=dict)  # (route id, bucket) -> minutes
    cushion_by_bucket: dict = field(default_factory=dict)  # bucket -> minutes
    cushion_overall: float = 0.0
    late_by_route: dict = field(default_factory=dict)  # (route id, bucket) -> minutes, the arrival cushion (#174)
    late_by_bucket: dict = field(default_factory=dict)  # bucket -> minutes
    late_overall: float = 0.0

    def delta(self, route_id, countdown):
        """The minutes to add to a countdown of this size for this route."""
        return self._delta_in(route_id, countdown_bucket(countdown))

    def _delta_in(self, route_id, bucket):
        if (route_id, bucket) in self.by_route:
            return self.by_route[(route_id, bucket)]
        if bucket in self.by_bucket:
            return self.by_bucket[bucket]
        return self.overall

    def cushion(self, route_id, countdown):
        """Whole minutes to leave earlier than the corrected time, for a
        countdown of this size on this route (#155): rounded up, so the
        target holds. 0 without a fit."""
        return _whole(_rung(self.cushion_by_route, self.cushion_by_bucket, self.cushion_overall, route_id, countdown))

    def late(self, route_id, countdown):
        """Whole minutes later than the corrected time a bus with a countdown
        of this size on this route can reach the stop, so that "There by"
        holds (#174): rounded up. 0 without a fit."""
        return _whole(_rung(self.late_by_route, self.late_by_bucket, self.late_overall, route_id, countdown))

    def correct(self, route_id, countdown):
        """A live countdown corrected: untouched at or below RAW_MAX, shifted
        by delta() above it, never below zero; None passes through. For a
        caller holding a countdown but not the history answer — the followed
        bus (#163). predict_minutes answers the far-out agreements through
        _blended instead (#154), and the trip watch, which has the history
        loaded, does the same."""
        return _fused_countdown(route_id, countdown, self)


def countdown_bucket(countdown):
    """Which slice of COUNTDOWN_BUCKETS a countdown falls in."""
    for index, (lo, hi) in enumerate(COUNTDOWN_BUCKETS):
        if lo <= countdown < hi:
            return index
    return len(COUNTDOWN_BUCKETS) - 1


def _last_arrival_before(arrivals, now):
    """The newest arrival at or before `now`, or None. `arrivals` is sorted."""
    index = bisect_right(arrivals, now)
    return arrivals[index - 1] if index else None


def current_stops(route_id):
    """The stop ids in the route's latest observed stop list (#57), or None
    when no routes.json walk has run yet.

    Routes and stops change during the term (#57: on Nov 13 Red and Brown
    gained 100 Church Street South and Red dropped Amistad / Church St
    South), so a stop's history is only trustworthy while the route still
    serves it.
    """
    row = RouteStopList.objects.filter(route_id=route_id).order_by("-first_seen", "-id").first()
    return set(row.stop_ids) if row else None


def current_stops_by_route():
    """What current_stops() answers for every walked route, in one query.

    For a caller that asks about thousands of (route, stop) pairs: the
    accuracy scoring (#17) asks once per scored query, and against the
    production database each ask was a network round trip. A route the
    walk never recorded is left out, so its stops all count as served.
    """
    current = {}
    rows = RouteStopList.objects.order_by("route_id", "-first_seen", "-id").values_list(
        "route_id", "stop_ids"
    )
    for route_id, stop_ids in rows:
        if route_id not in current:  # the newest version, as current_stops() picks it
            current[route_id] = set(stop_ids)
    return current


def _stop_is_served(route_id, stop_id, current_by_route=None):
    """False only once the walk has run and shows the route no longer
    serves the stop; before any walk, everything counts as served.

    `current_by_route`, from current_stops_by_route(), answers without a
    query of its own."""
    if current_by_route is None:
        current = current_stops(route_id)
    else:
        current = current_by_route.get(route_id)
    return current is None or stop_id in current


def predict_minutes(route_id, stop_id, now=None, use_live_feed=True, current_by_route=None):
    """Our predicted minutes until the route's next bus reaches the stop.

    None when nothing live is fresh and history has nothing to learn from,
    or when the route no longer serves the stop (#57): a moved or removed
    stop's old arrivals must not look like a prediction. `now` defaults to
    now, and only data from before it is used — the live feed answers only
    calls that take the default, because its countdown is about the
    present, not a simulated moment.

    `use_live_feed=False` skips the feed's own countdown, so the answer comes
    only from our recorded polls and history. Riders shouldn't get that
    answer (#153): the servers import the recorded polls once a night, so
    during the day no poll is fresh and it's the history layer's guess,
    which replayed over a month of recorded buses got riders to the stop
    before the bus only 49% of the time, against 78% for the corrected
    countdown. The next-buses page used it until then (#83), from before the
    countdown was corrected (#117), when ours would only have repeated the
    official time.

    A caller asking about many routes at one stop (the next-buses board)
    passes `current_by_route` from current_stops_by_route(), so the served
    check reads one query instead of one per route.
    """
    if not _stop_is_served(route_id, stop_id, current_by_route=current_by_route):
        return None
    asked_about_now = now is None
    now = now or timezone.now()
    corrections = stored_corrections()
    if asked_about_now and use_live_feed:
        countdown = _live_feed_minutes(route_id, stop_id)
        answer = _blended(
            route_id,
            countdown,
            corrections,
            # The history is read only where the switch can matter: the
            # board asks this route by route, and a feed-fresh answer under
            # HISTORY_AT mustn't pay for it.
            _history_answer(route_id, stop_id, now) if _far_off(countdown) else None,
        )
        if answer is not None:
            return answer
    countdown = _live_minutes(route_id, stop_id, now)
    answer = _blended(
        route_id,
        countdown,
        corrections,
        _history_answer(route_id, stop_id, now) if _far_off(countdown) else None,
    )
    if answer is not None:
        return answer
    return _history_answer(route_id, stop_id, now)


class HistoryPredictor:
    """The history layer's predictions for chosen (route, stop) pairs, loaded
    in one go, for a caller that asks again and again and mustn't touch the
    database each time: the trip watch (#29) checks every 5 minutes for up to
    2 hours. Two queries when it's made, none after.

    It answers as predict_minutes(..., use_live_feed=False) does once no
    recorded poll is fresh, which the daily import makes the usual case: the
    walk-up median for the time of day, conditioned on the last arrival the
    history saw. Arrivals recorded after it was made aren't seen.
    """

    def __init__(self, pairs, now=None):
        now = now or timezone.now()
        pairs = set(pairs)
        self._served = current_stops_by_route()
        arrivals = {pair: [] for pair in pairs}
        if pairs:
            rows = (
                Eta.objects.filter(
                    route_id__in={route_id for route_id, _ in pairs},
                    stop_id__in={stop_id for _, stop_id in pairs},
                    eta_minutes__lte=ARRIVAL_ETA,
                    polled_at__gt=now - dt.timedelta(days=HISTORY_DAYS),
                    polled_at__lte=now,
                )
                .order_by("polled_at", "bus_id")
                .values_list("route_id", "stop_id", "polled_at", "bus_id", "eta_minutes")
            )
            grouped = defaultdict(list)
            for route_id, stop_id, polled_at, bus_id, eta in rows:
                if (route_id, stop_id) in arrivals:
                    grouped[(route_id, stop_id)].append((polled_at, bus_id, eta))
            for pair, moments in grouped.items():
                arrivals[pair] = _arrival_events(moments)
        self._arrivals = arrivals
        self._profiles = {pair: _learn(moments) for pair, moments in arrivals.items()}

    def minutes(self, route_id, stop_id, now):
        """Our minutes until the route's next bus reaches the stop, from
        history; None when history has nothing, the pair wasn't loaded, or
        the route no longer serves the stop."""
        pair = (route_id, stop_id)
        if pair not in self._profiles or not _stop_is_served(route_id, stop_id, self._served):
            return None
        last_arrival = _last_arrival_before(self._arrivals[pair], now)
        return _predict_history(self._profiles[pair], now, last_arrival)

    def minutes_after(self, route_id, stop_id, arrival):
        """The usual minutes from a bus reaching the stop at `arrival` to the
        route's next one: the recorded gaps between buses there on that day
        type, read as the conditioned wait with no time elapsed. The trip
        watch asks it when the feed lists no later bus, as on a route one
        bus runs, like weekend daytime Blue (#203). None when history has
        too few gaps, the pair wasn't loaded, or the route no longer serves
        the stop."""
        pair = (route_id, stop_id)
        if pair not in self._profiles or not _stop_is_served(route_id, stop_id, self._served):
            return None
        return _conditioned_wait(self._profiles[pair].residuals, arrival, arrival)

    def last_arrival(self, route_id, stop_id):
        """The latest arrival the loaded history has recorded at the stop for
        the route — its latest bus ever, as far as the polls saw — or None
        when the pair wasn't loaded or history has no arrivals there. The
        trip watch caps an invented "next bus" (#214) at this: past the
        latest arrival the route has ever run, the usual gap can only make
        up a bus that doesn't exist."""
        arrivals = self._arrivals.get((route_id, stop_id))
        return arrivals[-1] if arrivals else None


def _fused_countdown(route_id, countdown, corrections):
    """The live answer (#117): the countdown, plus the history's correction
    for countdowns of its size — unless it is at or below RAW_MAX, where the
    countdown is already near-perfect and a correction only hurt. None
    passes through, sending the caller to the history layer. A corrected
    answer never lands below zero: a countdown of 7 taught −10 is "boarding
    now", not a negative wait."""
    if countdown is None:
        return None
    if countdown <= RAW_MAX:
        return round(float(countdown), 1)
    return round(max(countdown + corrections.delta(route_id, countdown), 0.0), 1)


def _far_off(countdown):
    """True when a countdown is far enough out that the history's agreement
    could change the answer (#154)."""
    return countdown is not None and countdown >= HISTORY_AT


def _blended(route_id, countdown, corrections, history):
    """The rider's answer when a countdown is in hand (#154): where the
    countdown and the history agree the bus is far out — both HISTORY_AT
    minutes or more — the history median answers, the one far regime the
    measured record has it ahead of the corrected countdown in (17.96 vs
    18.79 minutes there, over held-out days). Everywhere else the fused
    countdown does: a countdown beats any usual wait once the bus is close,
    and the far promises history disagrees with are the ones the fit was
    measured on (a blind switch to history past HISTORY_AT scored 19.83
    against the countdown's 16.59 there). None passes through."""
    if _far_off(countdown) and history is not None and history >= HISTORY_AT:
        return history
    return _fused_countdown(route_id, countdown, corrections)


def _history_answer(route_id, stop_id, now):
    """The history layer's answer for one pair, from data no newer than
    `now`: predict_minutes' fallback, and its far-off agreement answer
    (#154)."""
    rows = (
        Eta.objects.filter(
            route_id=route_id,
            stop_id=stop_id,
            eta_minutes__lte=ARRIVAL_ETA,
            polled_at__gt=now - dt.timedelta(days=HISTORY_DAYS),
            polled_at__lte=now,
        )
        .order_by("polled_at", "bus_id")
        .values_list("polled_at", "bus_id", "eta_minutes")
    )
    arrivals = _arrival_events(rows)
    return _predict_history(_learn(arrivals), now, _last_arrival_before(arrivals, now))


def _rung(by_route, by_bucket, overall, route_id, countdown):
    """A cushion's minutes on the ladder: per route, all routes, overall."""
    bucket = countdown_bucket(countdown)
    if (route_id, bucket) in by_route:
        return by_route[(route_id, bucket)]
    if bucket in by_bucket:
        return by_bucket[bucket]
    return overall


def _whole(minutes):
    return max(0, math.ceil(round(minutes, 1)))


def stored_corrections():
    """The fitted Corrections, from the table the nightly fit_calibration
    job rewrites (#117), held in the cache between reads. Nothing stored —
    a fresh database, or the job yet to run — is an empty fit: the raw
    countdown answers uncorrected, with no cushion. A row fitted before the
    cushions (#155), or the arrival cushions (#174), has none, so that
    cushion skips that rung of the ladder."""
    rows = cache.get("history.calibration")
    if rows is None:
        rows = list(
            Calibration.objects.values_list(
                "route_id", "bucket", "delta_minutes", "cushion_minutes", "arrival_cushion_minutes"
            )
        )
        cache.set("history.calibration", rows, CALIBRATION_CACHE_SECONDS)
    corrections = Corrections(by_route={}, by_bucket={}, overall=0.0)
    for route_id, bucket, delta, *cushions in rows:
        cushions += [None] * (2 - len(cushions))  # a row cached before #155 or #174 has fewer
        cushion, late = cushions[:2]
        if route_id is not None and bucket != OVERALL_BUCKET:
            corrections.by_route[(route_id, bucket)] = delta
            if cushion is not None:
                corrections.cushion_by_route[(route_id, bucket)] = cushion
            if late is not None:
                corrections.late_by_route[(route_id, bucket)] = late
        elif route_id is None and bucket != OVERALL_BUCKET:
            corrections.by_bucket[bucket] = delta
            if cushion is not None:
                corrections.cushion_by_bucket[bucket] = cushion
            if late is not None:
                corrections.late_by_bucket[bucket] = late
        elif route_id is None:
            corrections.overall = delta
            if cushion is not None:
                corrections.cushion_overall = cushion
            if late is not None:
                corrections.late_overall = late
    return corrections


def _fit_corrections(residuals, own_bus=None):
    """The Corrections for residuals keyed (route id, countdown bucket): the
    median per key where at least MIN_CALIBRATION_SAMPLES taught it, the
    all-routes median per bucket beneath, the overall median beneath that,
    and the cushions fitted on the same residuals (_fit_cushions). With
    `own_bus` (_own_bus_residuals), the arrival cushions too (#174)."""
    by_route = {
        key: statistics.median(values)
        for key, values in residuals.items()
        if len(values) >= MIN_CALIBRATION_SAMPLES
    }
    pooled = defaultdict(list)
    for (route_id, bucket), values in residuals.items():
        pooled[bucket].extend(values)
    by_bucket = {bucket: statistics.median(values) for bucket, values in pooled.items()}
    everything = [value for values in residuals.values() for value in values]
    overall = statistics.median(everything) if everything else 0.0
    corrections = Corrections(by_route=by_route, by_bucket=by_bucket, overall=overall)
    _fit_cushions(residuals, corrections)
    if own_bus:
        _fit_arrival_cushions(own_bus, corrections)
    return corrections


def _fit_cushions(residuals, corrections):
    """Fill in the corrections' cushions (#155): per (route id, countdown
    bucket), how many minutes earlier than the corrected time a rider has to
    leave so that the bus beats them by more than ON_TIME_SLACK no more than
    1 - ON_TIME_TARGET of the time. That's the ON_TIME_TARGET quantile of
    (corrected - actual), less the slack, never below zero, on the deltas'
    ladder: per route where MIN_CALIBRATION_SAMPLES taught it, all routes per
    bucket beneath, everything beneath that.

    A residual is actual - countdown, so corrected - actual is delta -
    residual where the countdown gets corrected, and -residual in bucket 0,
    below RAW_MAX, where it answers raw. (A countdown of exactly RAW_MAX
    answers raw too but sits in bucket 1, which counts it as corrected; the
    residuals don't keep the countdown to tell.)"""
    pooled = defaultdict(list)
    for (route_id, bucket), values in residuals.items():
        delta = 0.0 if bucket == 0 else corrections._delta_in(route_id, bucket)
        errors = [delta - value for value in values]
        pooled[bucket].extend(errors)
        if len(values) >= MIN_CALIBRATION_SAMPLES:
            corrections.cushion_by_route[(route_id, bucket)] = _cushion(errors)
    for bucket, errors in pooled.items():
        corrections.cushion_by_bucket[bucket] = _cushion(errors)
    everything = [error for errors in pooled.values() for error in errors]
    corrections.cushion_overall = _cushion(everything) if everything else 0.0


def _fit_arrival_cushions(own_bus, corrections):
    """Fill in the corrections' arrival cushions (#174): per (route id,
    countdown bucket), how much later than the corrected time a bus can
    reach a stop, so that it's no more than ON_TIME_SLACK later than "There
    by" ON_TIME_TARGET of the time: the quantile of actual - corrected,
    residual - delta (residual in bucket 0, which answers raw), less the
    slack, on the same ladder.

    It learns from `own_bus`, _own_bus_residuals: each bus against its own
    arrival. The correction fit's residuals measure a countdown against the
    stop's next arrival, any bus's; the median doesn't mind, nor #155's
    early tail, but this late tail does: every arrival the five-minute
    polls missed reads as the next bus, 20 minutes or more of "lateness"."""
    pooled = defaultdict(list)
    for (route_id, bucket), values in own_bus.items():
        delta = 0.0 if bucket == 0 else corrections._delta_in(route_id, bucket)
        later = [value - delta for value in values]
        pooled[bucket].extend(later)
        if len(values) >= MIN_CALIBRATION_SAMPLES:
            corrections.late_by_route[(route_id, bucket)] = _cushion(later)
    for bucket, later in pooled.items():
        corrections.late_by_bucket[bucket] = _cushion(later)
    everything = [value for values in pooled.values() for value in values]
    corrections.late_overall = _cushion(everything) if everything else 0.0


def _cushion(errors):
    """The minutes to leave early so ON_TIME_TARGET of these (corrected -
    actual) errors land within ON_TIME_SLACK; for arrivals (#174), the
    minutes to add so ON_TIME_TARGET of these (actual - corrected) do."""
    ordered = sorted(errors)
    quantile = ordered[min(len(ordered) - 1, int(ON_TIME_TARGET * len(ordered)))]
    return max(0.0, quantile - ON_TIME_SLACK)


def _shown_residuals(since, until=None, exclude_dates=frozenset(), arrivals_by_pair=None):
    """What the countdowns got wrong, for the correction fit (#117): over
    the window's polls, each poll's soonest countdown against the next
    recorded arrival — the residual (arrival - poll) - countdown, in
    minutes, keyed (route id, countdown bucket). Days in exclude_dates are
    skipped, so an evaluation fits on its training days only; a poll whose
    countdown had already run more than LIVE_EXPIRY past due is skipped
    too, because production defers to history there and it has nothing to
    teach the countdown fit. Every poll teaches, not the evaluation's
    strided sample: the fit wants all the evidence it can get.

    A caller that already holds _arrivals_by_pair(since, until) passes it
    as `arrivals_by_pair`, so the window's arrivals are read only once.
    """
    if arrivals_by_pair is None:
        arrivals_by_pair = _arrivals_by_pair(since, until)
    rows = (
        Eta.objects.filter(polled_at__gte=since)
        .filter(polled_at__lte=until)
        .order_by("polled_at", "route_id", "stop_id", "bus_id")
        .values_list("polled_at", "route_id", "stop_id", "eta_minutes")
    )
    by_poll = defaultdict(lambda: defaultdict(list))
    for polled_at, route_id, stop_id, eta_minutes in rows:
        by_poll[(route_id, stop_id)][polled_at].append(eta_minutes)
    overdue = -LIVE_EXPIRY.total_seconds() / 60
    residuals = defaultdict(list)
    for pair, poll_times in by_poll.items():
        moments = arrivals_by_pair.get(pair, ())
        if not moments:
            continue
        for polled_at, etas in poll_times.items():
            if polled_at.astimezone(ET).date() in exclude_dates:
                continue
            countdown = min(etas)
            if countdown < overdue:
                continue
            index = bisect_left(moments, polled_at)
            next_arrival = moments[index] if index < len(moments) else None
            if next_arrival is None or next_arrival > polled_at + HORIZON:
                continue  # nothing measurable in sight: production defers to history
            residuals[(pair[0], countdown_bucket(countdown))].append(
                (next_arrival - polled_at).total_seconds() / 60 - countdown
            )
    return residuals


def _own_bus_residuals(since, until=None, exclude_dates=frozenset()):
    """How much later than its countdown each bus reached each stop, for the
    arrival cushions (#174): over the window's polls, every countdown of up
    to OWN_BUS_COUNTDOWN minutes against that same bus's next arrival at
    that stop (_arrival_events, per bus), the residual (arrival - poll) -
    countdown, keyed (route id, countdown bucket). A countdown whose bus
    doesn't arrive within OWN_BUS_LATE of it teaches nothing: the bus left
    the feed, or the polls missed its arrival, and the next one it reached
    would read as a loop's worth of lateness. Days in exclude_dates are
    skipped, as for _shown_residuals."""
    rows = Eta.objects.filter(polled_at__gte=since, eta_minutes__lte=OWN_BUS_COUNTDOWN)
    if until:
        rows = rows.filter(polled_at__lte=until)
    approaches = defaultdict(list)  # (route, stop, bus) -> [(polled_at, bus, eta)], in time order
    for polled_at, route_id, stop_id, bus_id, eta in (
        rows.order_by("polled_at")
        .values_list("polled_at", "route_id", "stop_id", "bus_id", "eta_minutes")
        .iterator(chunk_size=20_000)  # a month is millions of rows: stream them, don't hold them twice
    ):
        approaches[(route_id, stop_id, bus_id)].append((polled_at, bus_id, eta))
    residuals = defaultdict(list)
    for (route_id, _stop, _bus), sightings in approaches.items():
        arrivals = _arrival_events(sightings)
        for polled_at, _bus_id, countdown in sightings:
            if countdown < 0 or polled_at.astimezone(ET).date() in exclude_dates:
                continue
            index = bisect_left(arrivals, polled_at)
            if index == len(arrivals):
                continue
            residual = (arrivals[index] - polled_at).total_seconds() / 60 - countdown
            if residual <= OWN_BUS_LATE.total_seconds() / 60:
                residuals[(route_id, countdown_bucket(countdown))].append(residual)
    return residuals


def _live_feed_minutes(route_id, stop_id):
    """The route's countdown at the stop from the live Downtowner feed
    (transit.downtowner.etas, cached 30 seconds), the live layer's first
    source and the fusion's base — with the trailing-bus rule (#213)
    choosing which countdown to promise: the soonest one, unless it has
    stopped ticking since we last promised it (history.trailing_bus), then
    the next countdown behind it; with nothing behind it, None, so the
    recorded polls and then history answer instead of a bus that isn't
    coming. The sighting each answer leaves behind (models.LeaderSighting)
    is what the next read compares against; wiping it costs one cycle of
    trust. None when the feed serves no eta for this route at this stop, or
    when the feed is down: FeedUnavailable means the recorded polls answer
    next, then history — never a crashed page. Transit logs the outage
    itself.
    """
    try:
        arrivals = downtowner.etas(stop_id)
    except FeedUnavailable:
        return None
    candidates = sorted(
        ((arrival["bus_id"], arrival["minutes"])
         for arrival in arrivals
         if arrival["route_id"] == route_id and arrival["minutes"] >= 0),
        key=lambda pair: pair[1],
    )
    if not candidates:
        _remember_leader(route_id, stop_id, None)
        return None
    now = timezone.now()
    state = _leader_state(route_id, stop_id)
    chosen, reason = trailing_bus.pick(candidates, now, state, (), now)
    _remember_leader(route_id, stop_id, trailing_bus.advance(candidates, now, state))
    if reason is not None:
        logger.info(
            "trailing-bus rule (#213) crossed route %s at stop %s: bus %s %s, answering %s",
            route_id,
            stop_id,
            candidates[0][0],
            reason,
            chosen[0] if chosen else "history",
        )
    if chosen is None:
        return None
    return round(float(chosen[1]), 1)


def _leader_state(route_id, stop_id):
    """The live answer's remembered sighting for the pair, or None."""
    row = LeaderSighting.objects.filter(route_id=route_id, stop_id=stop_id).first()
    if row is None:
        return None
    return trailing_bus.Sighting(row.bus_id, row.minutes, row.seen_at)


def _remember_leader(route_id, stop_id, sighting):
    """Persist the sighting the next live read will compare against; None
    clears the row (the route lists no bus now)."""
    if sighting is None:
        LeaderSighting.objects.filter(route_id=route_id, stop_id=stop_id).delete()
        return
    LeaderSighting.objects.update_or_create(
        route_id=route_id,
        stop_id=stop_id,
        defaults={
            "bus_id": sighting.bus_id,
            "minutes": sighting.minutes,
            "seen_at": sighting.seen_at,
        },
    )


def _live_minutes(route_id, stop_id, now):
    """The freshest recorded poll's countdown for the route at the stop,
    aged to `now` (#117) — the same number the evaluation scores, so the
    fallback production runs is the fallback the evaluation measured. The
    poll's soonest eta minus the minutes since the poll, floored at 0.
    None when no poll is fresh enough (LIVE_MAX_AGE) or that countdown has
    run more than LIVE_EXPIRY past due (the bus was promised and never
    shown): then the history layer answers instead.
    """
    rows = list(
        Eta.objects.filter(
            route_id=route_id,
            stop_id=stop_id,
            polled_at__gt=now - LIVE_MAX_AGE,
            polled_at__lte=now,
        )
        .order_by("polled_at")
        .values_list("polled_at", "eta_minutes")
    )
    if not rows:
        return None
    freshest = max(polled_at for polled_at, _ in rows)
    soonest = min(eta for polled_at, eta in rows if polled_at == freshest)
    return _shown_fresh([freshest], [soonest], now)


def _shown_fresh(times, values, now):
    """The freshest poll's countdown at `now`, aged by that poll's own lag
    and floored at 0 — among polls no older than LIVE_MAX_AGE, and None
    once it has run more than LIVE_EXPIRY past due, where production
    defers to history. This is the evaluation's copy of the live answer;
    `_shown_countdown` is the official app's copy, which carries no
    freshness guard because the official app shows whatever it has."""
    start = bisect_right(times, now - LIVE_MAX_AGE)
    end = bisect_right(times, now)
    if end <= start:
        return None
    index = end - 1
    countdown = values[index] - (now - times[index]).total_seconds() / 60
    if countdown < -LIVE_EXPIRY.total_seconds() / 60:
        return None
    return max(countdown, 0.0)


def _shown_countdown(times, values, now):
    """The countdown a rider is shown at `now` (#116): the freshest poll's
    soonest eta, aged by how long ago that poll landed and floored at 0 —
    what the official app displays between its refreshes. None when no poll
    precedes `now`. The arrays are the per-pair shown_times/shown_values the
    evaluation loops build, one entry per poll where the pair appeared; the
    eta may be negative when the feed lists the bus as already at the stop,
    and the floor is what turns that into "boarding now".
    """
    index = bisect_right(times, now) - 1
    if index < 0:
        return None
    lag = (now - times[index]).total_seconds() / 60
    return max(values[index] - lag, 0.0)


def evaluate(holdout_modulus=3, stride=2, days=HISTORY_DAYS, now=None):
    """Score what riders would be told against the official ETA on held-out
    days.

    Every holdout_modulus-th day of history (by its Eastern date) is held
    out from training, deterministically, so runs are comparable. Each
    sampled poll stands for a rider opening the app QUERY_OFFSET minutes
    later — an arbitrary minute, not the instant a poll landed. Our answer
    there is exactly what predict_minutes would give: the live layer over
    that day's own polls, the history profile beneath it. Both are measured
    against the minutes until the next recorded arrival. A query with no
    measurable next arrival, or no prediction of ours, is skipped and
    counted instead. The history layer is scored on its own too
    (history_mae): it is what runs whenever no poll is fresh enough, so its
    error is the floor beneath the live layer's.

    The official ETA is scored twice, and the two numbers are not the same
    (see #116). official_mae is what a rider with the official app open
    would act on: the freshest poll's countdown at the query instant, aged
    by that poll's own lag and floored at 0 — the app recomputes from its
    newest data, whatever the evaluation's sampling did. official_aged_mae
    is the older scoring, which aged the sampled poll's implied arrival by
    the whole QUERY_OFFSET; it overstated the official's error by minutes
    (17.3 vs 13.5 on the recorded history), and it is kept only so numbers
    quoted before #116 stay reproducible.

    Everything is also broken down by how far away the bus was (by_countdown,
    #154): the countdown buckets the rider asking saw, ours, history and the
    official each averaged inside the bucket that query landed in.
    """
    now = now or timezone.now()
    since = now - dt.timedelta(days=days)
    arrivals_by_pair = _arrivals_by_pair(since, until=now)
    history_days = {
        moment.astimezone(ET).date() for moments in arrivals_by_pair.values() for moment in moments
    }
    test_days = held_out_days(history_days, holdout_modulus)

    # One profile per pair, trained on everything except the held-out days,
    # and the countdown corrections fitted the same way (#117) — so "ours"
    # below is the predictor production runs, learned from nothing it is
    # scored on.
    profiles = {
        pair: _learn(moments, exclude_dates=test_days)
        for pair, moments in arrivals_by_pair.items()
    }
    corrections = _fit_corrections(_shown_residuals(since, until=now, exclude_dates=test_days))
    # One read of every walked route's newest stop list: scoring asks
    # whether the route serves the stop for every query, and per-query
    # lookups were minutes of extra latency against production Postgres —
    # the same fix accuracy() already has (#17).
    served_by_route = current_stops_by_route()

    queries = no_prediction = not_served = 0
    history_queries = official_answered = 0
    ours_error = official_error = official_aged_error = history_error = 0.0
    # The same error, broken down by how far away the bus is (#154): the
    # countdown the rider asking sees, or, without one, our answer's.
    by_distance = defaultdict(lambda: defaultdict(float))  # label -> predictor -> error sum
    distance_n = defaultdict(lambda: defaultdict(int))  # label -> predictor -> count
    for day in sorted(test_days):
        day_start = dt.datetime.combine(day, dt.time(0), tzinfo=ET)
        # Just the held-out day's polls: an arrival after midnight is found
        # through arrivals_by_pair, which spans the whole window.
        day_start_utc = day_start.astimezone(dt.UTC)
        polls = Eta.objects.filter(
            polled_at__gte=day_start_utc,
            polled_at__lt=day_start_utc + dt.timedelta(days=1),
        ).values_list("polled_at", "route_id", "stop_id", "eta_minutes")
        by_poll = defaultdict(lambda: defaultdict(list))
        for polled_at, route_id, stop_id, eta_minutes in polls:
            by_poll[polled_at][(route_id, stop_id)].append(eta_minutes)
        poll_times = sorted(by_poll)

        # What the pair was being shown at each poll: its soonest countdown,
        # the number the official app displays until the next poll replaces
        # it. Both scorers of the live layer read from here — the official
        # without a freshness guard, ours with production's (#117).
        shown_times = defaultdict(list)
        shown_values = defaultdict(list)
        for polled_at in poll_times:
            for pair, etas in by_poll[polled_at].items():
                shown_times[pair].append(polled_at)
                shown_values[pair].append(min(etas))

        for polled_at in poll_times[::stride]:
            query_at = polled_at + QUERY_OFFSET
            for pair, etas in sorted(by_poll[polled_at].items()):
                # Pairs at stops the route no longer serves are skipped, so
                # the score describes what riders would actually be told (#57).
                if not _stop_is_served(*pair, current_by_route=served_by_route):
                    not_served += 1
                    continue
                moments = arrivals_by_pair.get(pair, ())
                index = bisect_left(moments, query_at)
                next_arrival = moments[index] if index < len(moments) else None
                if next_arrival is None or next_arrival > query_at + HORIZON:
                    continue  # no measurable arrival: neither side gets scored
                actual = (next_arrival - query_at).total_seconds() / 60
                last_arrival = _last_arrival_before(moments, query_at)
                # The history layer's answer, scored on its own further down:
                # it is what runs when no poll is fresh, and, where it agrees
                # a countdown the bus is far out, what ours is (#154). A pair
                # with no learned profile — no training rows survived the
                # holdout — has no history answer, as accuracy() guards
                # (#215); without the guard a manual run crashes here.
                profile = profiles.get(pair)
                history = _predict_history(profile, query_at, last_arrival) if profile is not None else None
                ours = _blended(
                    pair[0],
                    _shown_fresh(shown_times.get(pair, []), shown_values.get(pair, []), query_at),
                    corrections,
                    history,
                )
                if ours is None:
                    no_prediction += 1
                    continue
                queries += 1
                ours_error += abs(ours - actual)
                if history is not None:
                    history_queries += 1
                    history_error += abs(history - actual)
                # The official's two scores. App-like: the freshest poll's
                # countdown at the query instant (#116). Aged: the sampled
                # poll's implied arrival, grown stale by the whole offset.
                official = _shown_countdown(
                    shown_times.get(pair, []), shown_values.get(pair, []), query_at
                )
                if official is not None:
                    official_answered += 1
                    official_error += abs(official - actual)
                official_implied = polled_at + dt.timedelta(minutes=min(etas))
                official_aged = max((official_implied - query_at).total_seconds() / 60, 0.0)
                official_aged_error += abs(official_aged - actual)
                # The distance breakdown: every predictor that answered this
                # query is scored inside the bucket the rider asking saw.
                label = COUNTDOWN_LABELS[countdown_bucket(official if official is not None else ours)]
                by_distance[label]["ours"] += abs(ours - actual)
                distance_n[label]["ours"] += 1
                if history is not None:
                    by_distance[label]["history"] += abs(history - actual)
                    distance_n[label]["history"] += 1
                if official is not None:
                    by_distance[label]["official"] += abs(official - actual)
                    distance_n[label]["official"] += 1

    return {
        "test_days": sorted(test_days),
        "history_days": len(history_days),
        "queries": queries,
        "no_prediction": no_prediction,
        "not_served": not_served,
        "ours_mae": round(ours_error / queries, 2) if queries else None,
        "history_mae": (
            round(history_error / history_queries, 2) if history_queries else None
        ),
        "official_mae": (
            round(official_error / official_answered, 2) if official_answered else None
        ),
        "official_aged_mae": round(official_aged_error / queries, 2) if queries else None,
        # Error by how far away the bus was (#154), the countdown the rider
        # asking saw; a predictor that didn't answer there is None.
        "by_countdown": {
            label: {
                "n": distance_n[label]["ours"],
                "ours": (
                    round(by_distance[label]["ours"] / distance_n[label]["ours"], 2)
                    if distance_n[label]["ours"]
                    else None
                ),
                "history": (
                    round(by_distance[label]["history"] / distance_n[label]["history"], 2)
                    if distance_n[label]["history"]
                    else None
                ),
                "official": (
                    round(by_distance[label]["official"] / distance_n[label]["official"], 2)
                    if distance_n[label]["official"]
                    else None
                ),
            }
            for label in COUNTDOWN_LABELS
            if label in distance_n
        },
    }


def held_out_days(days, modulus):
    """The days to hold out: their Eastern date's ordinal divides by modulus."""
    return {day for day in days if modulus and day.toordinal() % modulus == 0}


def _arrival_events(rows):
    """Rows [(polled_at, bus_id, eta_minutes)], time-ordered, for one stop:
    the moments buses reach it, each countdown run out to zero.

    The recorder polls every five minutes, so a poll rarely lands on the
    arrival itself — the countdown reaches eta 4 and the bus is gone by the
    next poll. A poll with eta at or below ARRIVAL_ETA is therefore the end
    of an approach, and the arrival is `polled_at + eta`: the countdown
    extrapolated the last few minutes. A bus dwelling at the stop spans
    several such polls; that's one arrival, at the first. Two buses
    reaching the stop together are one moment: the next bus is the one
    already there. The same bus's eta wrapping back up is its next lap
    approaching, and sightings farther apart than APPROACH_GAP are separate
    approaches; a countdown that merely stops — a bus taken off the feed —
    is no arrival at all.
    """
    state = {}  # bus_id -> (last_seen, arrived)
    arrivals = set()
    for polled_at, bus_id, eta in rows:
        last_seen, arrived = state.get(bus_id, (None, False))
        if last_seen is not None and polled_at - last_seen > APPROACH_GAP:
            arrived = False
        if eta <= ARRIVAL_ETA and not arrived:
            arrivals.add(polled_at + dt.timedelta(minutes=max(eta, 0)))
            arrived = True
        elif eta > ARRIVAL_ETA:
            arrived = False
        state[bus_id] = (polled_at, arrived)
    return sorted(arrivals)


def _arrivals_by_pair(since, until=None):
    """All arrivals in the window, grouped by (route_id, stop_id)."""
    queryset = Eta.objects.filter(eta_minutes__lte=ARRIVAL_ETA, polled_at__gte=since)
    if until:
        queryset = queryset.filter(polled_at__lt=until)
    rows = (
        queryset.order_by("polled_at", "route_id", "stop_id", "bus_id")
        .values_list("polled_at", "route_id", "stop_id", "bus_id", "eta_minutes")
    )
    grouped = defaultdict(list)
    for polled_at, route_id, stop_id, bus_id, eta in rows:
        grouped[(route_id, stop_id)].append((polled_at, bus_id, eta))
    return {pair: _arrival_events(moments) for pair, moments in grouped.items()}


def _learn(arrivals, exclude_dates=frozenset()):
    """The profile for one (route, stop): walk-up medians per Eastern-clock
    (day type, half-hour bucket), plus residual medians per elapsed band.

    Residuals learn the same gaps from the other side: minutes after a bus
    arrived, how long is still to wait for the next one. They are what the
    prediction conditions on when today's polls say a bus came recently.
    """
    by_date = defaultdict(list)
    for moment in arrivals:
        by_date[moment.astimezone(ET).date()].append(moment.astimezone(ET))

    waits = defaultdict(list)
    residuals = defaultdict(list)
    for day, moments in by_date.items():
        if day in exclude_dates:
            continue
        # Walk up at any minute t between two arrivals and the next bus is
        # the later one: from t in [a, b) the wait is b - t, sampled every
        # five minutes. Before the first arrival too (a long wait, but a
        # real one). After the day's last arrival it isn't knowable: skip.
        interval_start = dt.datetime.combine(day, dt.time(0), tzinfo=ET)
        previous_bus = None
        for next_arrival in moments:
            t = interval_start
            while t < next_arrival:
                waits[(_day_type(t), _bucket(t))].append(
                    (next_arrival - t).total_seconds() / 60
                )
                t += SAMPLE_STEP
            # The same gap, read as elapsed time: a rider who saw the bus at
            # `previous_bus` and is still there at previous_bus + l waits
            # next_arrival - (previous_bus + l). The walk up to the day's
            # first bus starts at midnight, which was no bus, so it teaches
            # residuals nothing. Each day type learns its own service
            # pattern: a Saturday bus every 20 minutes is not a weekday bus
            # every 12.
            if previous_bus is not None:
                gap = (next_arrival - previous_bus).total_seconds() / 60
                kind = _day_type(next_arrival)
                elapsed_max = min(int(gap), int(MAX_CONDITIONING.total_seconds() / 60))
                for elapsed in range(0, elapsed_max, 5):
                    residuals[(kind, elapsed)].append(gap - elapsed)
            previous_bus = next_arrival
            interval_start = next_arrival

    buckets = {key: statistics.median(values) for key, values in waits.items()}
    learned_residuals = {
        key: statistics.median(values)
        for key, values in residuals.items()
        if len(values) >= MIN_BAND_SAMPLES
    }
    return Profile(buckets=buckets, residuals=learned_residuals)


def _predict_history(profile, now, last_arrival):
    """The history layer's answer: conditioned on the last arrival when we
    saw one recently enough, else the plain walk-up median; None when the
    buckets have nothing either."""
    conditioned = _conditioned_wait(profile.residuals, now, last_arrival)
    if conditioned is not None:
        return conditioned
    return _predict(profile.buckets, now)


def _conditioned_wait(residuals, now, last_arrival):
    """The median minutes still to wait, given how long the stop has been
    without a bus, interpolated between the sampled elapsed points of
    today's day type.

    None when there is no last arrival, when it is too old to trust
    (MAX_CONDITIONING: buses we never saw may have come and gone since),
    or when today's day type has no residual data thin enough to reject
    (MIN_BAND_SAMPLES): then the plain buckets answer instead.
    """
    if last_arrival is None or not residuals:
        return None
    elapsed = (now - last_arrival).total_seconds() / 60
    if elapsed < 0 or elapsed > MAX_CONDITIONING.total_seconds() / 60:
        return None
    kind = _day_type(now.astimezone(ET))
    below = max((point for day, point in residuals if day == kind and point <= elapsed), default=None)
    if below is None:
        return None
    above = min((point for day, point in residuals if day == kind and point > elapsed), default=None)
    if above is None:
        return round(residuals[(kind, below)], 1)
    weight = (elapsed - below) / (above - below)
    value = residuals[(kind, below)] + weight * (residuals[(kind, above)] - residuals[(kind, below)])
    return round(value, 1)


def _predict(buckets, now):
    """The median walk-up wait for now's bucket, widened to the neighbouring
    buckets; None when even they have no data, so a route that isn't
    running right now (service hours ended, mostly) predicts nothing
    instead of borrowing a wait from a different time of day."""
    if not buckets:
        return None
    local = now.astimezone(ET)
    key = (_day_type(local), _bucket(local))
    for offsets in ([0], [0, -1, 1], [0, -1, 1, -2, 2]):
        values = [
            value
            for offset in offsets
            if (value := buckets.get((key[0], key[1] + offset))) is not None
        ]
        if values:
            return round(statistics.median(values), 1)
    return None


def _day_type(local):
    if local.weekday() == 5:
        return "saturday"
    if local.weekday() == 6:
        return "sunday"
    return "weekday"


def _bucket(local):
    return (local.hour * 60 + local.minute) // BUCKET_MINUTES
