"""Record and score the predictions riders actually see, at live pace (#230).

The recorded polls are five minutes apart, so a replay of our accuracy scores
an answer aged by the query offset — the live feed a rider's page reads is
fresh (#229), and the replay can't measure that gap or the vanished-bus
errors that only show at real pace. So predict_minutes keeps every answer it
gives a rider right now, and the nightly score_live job settles each one
against the arrival the history says really came next.

Recording must never break a page, and scoring must never count a row the
history can't settle: same rules as the replay scorer (accuracy.py), applied
one row at a time.
"""

import datetime as dt
from bisect import bisect_left

from django.utils import timezone

from .models import LivePrediction
from .predictions import HORIZON, ON_TIME_SLACK, _arrivals_by_pair


def record(route_id, stop_id, minutes, layer, at):
    """One rider-visible answer, kept for the nightly scorer. A write that
    fails is dropped: telemetry must never take a page down with it."""
    try:
        LivePrediction.objects.create(
            route_id=route_id,
            stop_id=stop_id,
            predicted_minutes=float(minutes),
            layer=layer,
            predicted_at=at,
        )
    except Exception:
        pass


def score_pending(now=None):
    """Settle every recorded answer old enough to have an answer: the next
    arrival the history recorded after it, within HORIZON — the same ground
    truth the replay scorer uses, so the two scores read side by side
    honestly. Rows the history can't settle (an import gap, end of service)
    settle with no actual, never against the rate. Safe to run late, twice,
    or after a skipped run: only unsettled rows are read, and each is settled
    once. Returns a short summary for the job log."""
    now = now or timezone.now()
    cutoff = now - HORIZON
    pending = list(
        LivePrediction.objects.filter(settled=False, predicted_at__lte=cutoff)
        .order_by("predicted_at")
        .only("id", "route_id", "stop_id", "predicted_minutes", "predicted_at")
    )
    if not pending:
        return "no live predictions old enough to score"
    # The arrivals the history has for every pair with a pending row, in one
    # read: the scorer runs nightly, right after the import lands the day.
    arrivals = _arrivals_by_pair(pending[0].predicted_at - dt.timedelta(days=1), now)
    scored = unsettled = 0
    for row in pending:
        moments = arrivals.get((row.route_id, row.stop_id), ())
        index = bisect_left(moments, row.predicted_at)
        row.settled = True
        row.scored_at = now
        if index < len(moments) and moments[index] <= row.predicted_at + HORIZON:
            row.actual_minutes = (moments[index] - row.predicted_at).total_seconds() / 60
            row.error_minutes = round(row.predicted_minutes - row.actual_minutes, 2)
            scored += 1
        else:
            unsettled += 1
        row.save()
    return f"scored {scored}, history couldn't settle {unsettled}"


def summary(days=7, now=None):
    """The live-pace score for the dashboard, over the last `days` days of
    settled rows: n, MAE, on-time percent, and the same per layer — shaped
    for the template, with each layer's choice label for display. On-time is
    the replay rule: the bus didn't come before the rider did, give or take
    ON_TIME_SLACK. Unsettled rows don't count anywhere, as in the replay.
    n 0 when nothing has settled yet — a fresh deploy answers with nothing
    to show."""
    since = (now or timezone.now()) - dt.timedelta(days=days)
    rows = list(
        LivePrediction.objects.filter(
            settled=True, actual_minutes__isnull=False, predicted_at__gte=since
        ).only("error_minutes", "layer")
    )
    if not rows:
        return {"n": 0, "mae": None, "on_time_percent": None, "by_layer": {}}
    total = len(rows)
    abs_error = on_time = 0.0
    by_layer = {}
    for row in rows:
        error = row.error_minutes
        abs_error += abs(error)
        caught = error <= ON_TIME_SLACK
        on_time += caught
        counts = by_layer.setdefault(row.layer, [0, 0.0, 0])
        counts[0] += 1
        counts[1] += abs(error)
        counts[2] += caught
    return {
        "n": total,
        "mae": abs_error / total,
        "on_time_percent": round(100 * on_time / total),
        "by_layer": {
            LivePrediction.Layer(layer).label: {
                "n": n,
                "mae": error / n,
                "on_time_percent": round(100 * hit / n),
            }
            for layer, (n, error, hit) in by_layer.items()
        },
    }
