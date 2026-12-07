"""Counterfactual grid on top of the shipped evaluate() loop (same mirror as
eval_audit.py), hunting MAE reductions the shipped blend can't reach:

- UP:    when the countdown is near/mid (>= UP_CD_MIN, < HISTORY_AT) but the
         history answer is HISTORY_AT+MARGIN or more, take the history. This
         is the disagreement _blended never tests: it only switches when BOTH
         say >= HISTORY_AT. The ghost buses (countdown said 15, actual 35)
         live here.
- BLENDFAR: w * ours + (1-w) * history when the countdown is >= 30 (the S30
         switch loses overall; a weighted answer may not).
- RECENCY: corrections fitted on the current network only (since Nov 13)
         instead of the whole window.

Read-only: no writes to the database, nothing outside this directory.
"""

import datetime as dt
import os
import sys
import time
from bisect import bisect_left
from collections import defaultdict
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
os.environ.setdefault("DJANGO_SETTINGS_MODULE", "config.settings")
os.environ.setdefault("DJANGO_DEBUG", "1")

import django  # noqa: E402

django.setup()

from history import predictions as P  # noqa: E402
from history.models import Eta  # noqa: E402

ET = P.ET
UTC = dt.timezone.utc


def run(since, until, tag, recency_since=None):
    t0 = time.time()
    arrivals_by_pair = P._arrivals_by_pair(since, until)
    history_days = {m.astimezone(ET).date() for ms in arrivals_by_pair.values() for m in ms}
    test_days = P.held_out_days(history_days, 3)
    profiles = {
        pair: P._learn(moments, exclude_dates=test_days)
        for pair, moments in arrivals_by_pair.items()
    }
    residuals = P._shown_residuals(since, until, exclude_dates=test_days, arrivals_by_pair=arrivals_by_pair)
    corrections = P._fit_corrections(residuals)
    if recency_since is not None:
        recent_residuals = P._shown_residuals(
            recency_since, until, exclude_dates=test_days, arrivals_by_pair=arrivals_by_pair
        )
        corrections_recent = P._fit_corrections(recent_residuals)
    else:
        corrections_recent = corrections
    served = P.current_stops_by_route()

    rows = []  # (cd, ours, history, actual, pair, day)
    for day in sorted(test_days):
        day_start_utc = dt.datetime.combine(day, dt.time(0), tzinfo=ET).astimezone(UTC)
        polls = Eta.objects.filter(
            polled_at__gte=day_start_utc, polled_at__lt=day_start_utc + dt.timedelta(days=1)
        ).values_list("polled_at", "route_id", "stop_id", "eta_minutes")
        by_poll = defaultdict(lambda: defaultdict(list))
        for polled_at, route_id, stop_id, eta_minutes in polls:
            by_poll[polled_at][(route_id, stop_id)].append(eta_minutes)
        poll_times = sorted(by_poll)
        shown_times = defaultdict(list)
        shown_values = defaultdict(list)
        for polled_at in poll_times:
            for pair, etas in by_poll[polled_at].items():
                shown_times[pair].append(polled_at)
                shown_values[pair].append(min(etas))
        for polled_at in poll_times[::2]:
            query_at = polled_at + P.QUERY_OFFSET
            for pair in sorted(by_poll[polled_at]):
                if not P._stop_is_served(*pair, current_by_route=served):
                    continue
                moments = arrivals_by_pair.get(pair, ())
                index = bisect_left(moments, query_at)
                next_arrival = moments[index] if index < len(moments) else None
                if next_arrival is None or next_arrival > query_at + P.HORIZON:
                    continue
                actual = (next_arrival - query_at).total_seconds() / 60
                profile = profiles.get(pair)
                if profile is None:
                    continue
                last_arrival = P._last_arrival_before(moments, query_at)
                history = P._predict_history(profile, query_at, last_arrival)
                cd = P._shown_fresh(shown_times.get(pair, []), shown_values.get(pair, []), query_at)
                ours = P._blended(pair[0], cd, corrections, history)
                ours_recent = P._blended(pair[0], cd, corrections_recent, history)
                if ours is None:
                    continue
                rows.append((cd, ours, ours_recent, history, actual, pair, day))

    def score(name, fn):
        err = n = 0.0
        wait5 = 0
        byreg = defaultdict(lambda: [0.0, 0])
        switched = 0
        for cd, ours, ours_recent, history, actual, pair, day in rows:
            val = fn(cd, ours, ours_recent, history, actual, day)
            if val is None:
                continue
            if val is not ours:
                switched += 1
            e = val - actual
            err += abs(e)
            n += 1
            if e < -5:
                wait5 += 1
            label = "<=3" if actual <= 3 else "3-5" if actual <= 5 else "5-15" if actual <= 15 else "15-25" if actual <= 25 else "25+"
            byreg[label][0] += abs(e)
            byreg[label][1] += 1
        if not n:
            return
        regs = "  ".join(f"{lab}={byreg[lab][0] / byreg[lab][1]:.2f}" for lab in ("<=3", "3-5", "5-15", "15-25", "25+") if byreg[lab][1])
        print(f"{name:<16} MAE {err / n:6.2f}  wait5 {100 * wait5 / n:5.1f}%  switched {100 * switched / n:5.1f}%  n={n}  | {regs}")

    print(f"\n=== {tag} ===  {since:%m-%d} -> {until:%m-%d} UTC, {len(test_days)} test days, "
          f"{len(rows)} queries ({time.time() - t0:.0f}s)")
    score("ours (shipped)", lambda cd, ours, orr, h, a, d: ours)
    score("ours-recency", lambda cd, ours, orr, h, a, d: orr)

    def up(margin, cd_min=8.0, at=P.HISTORY_AT):
        def f(cd, ours, orr, h, a, d):
            if cd is not None and cd >= cd_min and cd < at and h is not None and h >= at + margin:
                return h
            return ours
        return f

    for m in (5, 10, 15, 20, 30):
        score(f"UP m{m}", up(m))
    for m in (10, 15):
        score(f"UP m{m} cd>=12", up(m, cd_min=12.0))

    def blendfar(w):
        def f(cd, ours, orr, h, a, d):
            if cd is not None and cd >= 30 and h is not None:
                return w * ours + (1 - w) * h
            return ours
        return f

    for w in (0.25, 0.5, 0.75):
        score(f"BLENDFAR w{w}", blendfar(w))

    # UP inside the deep tail only (history far later than a mid countdown):
    # floor the answer at a fraction of history when history dwarfs ours.
    def floor_frac(frac, margin):
        def f(cd, ours, orr, h, a, d):
            if h is not None and h >= P.HISTORY_AT + margin and (cd is None or cd >= 8.0) and frac * h > ours:
                return frac * h
            return ours
        return f

    for frac in (0.5, 0.75, 1.0):
        score(f"FLOOR f{frac} m10", floor_frac(frac, 10))


run(
    dt.datetime(2026, 11, 14, 5, 0, tzinfo=UTC),
    dt.datetime(2026, 11, 30, 20, 20, tzinfo=UTC),
    "CURRENT NETWORK Nov 14-30",
    recency_since=dt.datetime(2026, 11, 13, 5, 0, tzinfo=UTC),
)
print("\ndone")
