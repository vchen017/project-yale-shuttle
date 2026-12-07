"""Grid 2: does lowering MIN_CALIBRATION_SAMPLES (per-route countdown
corrections) buy MAE on the thin one-bus routes the pooled median under-
corrects? Plus: how big is the deep-tail capture ceiling really — what the
seen countdown looked like on queries whose actual wait went 25+, and what
pure-history / pure-official score there. Read-only."""

import datetime as dt
import os
import statistics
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
SINCE = dt.datetime(2026, 11, 14, 5, 0, tzinfo=UTC)
UNTIL = dt.datetime(2026, 11, 30, 20, 20, tzinfo=UTC)


def fit_with_threshold(residuals, threshold):
    by_route = {
        key: statistics.median(values)
        for key, values in residuals.items()
        if len(values) >= threshold
    }
    pooled = defaultdict(list)
    for (route_id, bucket), values in residuals.items():
        pooled[bucket].extend(values)
    by_bucket = {bucket: statistics.median(values) for bucket, values in pooled.items()}
    everything = [value for values in residuals.values() for value in values]
    overall = statistics.median(everything) if everything else 0.0
    return P.Corrections(by_route=by_route, by_bucket=by_bucket, overall=overall)


t0 = time.time()
arrivals_by_pair = P._arrivals_by_pair(SINCE, UNTIL)
history_days = {m.astimezone(ET).date() for ms in arrivals_by_pair.values() for m in ms}
test_days = P.held_out_days(history_days, 3)
profiles = {
    pair: P._learn(moments, exclude_dates=test_days)
    for pair, moments in arrivals_by_pair.items()
}
residuals = P._shown_residuals(SINCE, UNTIL, exclude_dates=test_days, arrivals_by_pair=arrivals_by_pair)
sizes = [len(v) for v in residuals.values()]
route_only = defaultdict(list)
for (route_id, bucket), values in residuals.items():
    route_only[route_id].extend(values)
small = sum(1 for v in residuals.values() if 0 < len(v) < 20)
print(f"residual keys: {len(residuals)}, sizes p25/p50/p75 = "
      f"{statistics.quantiles(sizes, n=4)[0]:.0f}/{statistics.median(sizes):.0f}/{statistics.quantiles(sizes, n=4)[2]:.0f}, "
      f"keys under 20 samples: {small}, routes: {len(route_only)}")
fits = {t: fit_with_threshold(residuals, t) for t in (20, 12, 8, 5)}
corrections = fits[20]
served = P.current_stops_by_route()

rows = []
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
            official = P._shown_countdown(shown_times.get(pair, []), shown_values.get(pair, []), query_at)
            answers = {t: P._blended(pair[0], cd, fit, history) for t, fit in fits.items()}
            if answers[20] is None:
                continue
            rows.append((cd, official, history, actual, pair, answers))

print(f"loaded {len(rows)} queries ({time.time() - t0:.0f}s)")


def score(name, fn):
    err = n = 0.0
    tail = [0.0, 0.0]
    for cd, official, history, actual, pair, answers in rows:
        val = fn(cd, official, history, actual, pair, answers)
        e = val - actual
        err += abs(e)
        n += 1
        if actual >= 25:
            tail[0] += abs(e)
            tail[1] += 1
    print(f"{name:<22} MAE {err / n:6.2f}  25+ {tail[0] / tail[1]:6.2f} (n={tail[1]:.0f})")


score("ours (min=20)", lambda cd, o, h, a, p, ans: ans[20])
for t in (12, 8, 5):
    score(f"ours (min={t})", lambda cd, o, h, a, p, ans, t=t: ans[t])
score("official (app-like)", lambda cd, o, h, a, p, ans: o if o is not None else ans[20])
score("history always", lambda cd, o, h, a, p, ans: h if h is not None else ans[20])

# Deep-tail anatomy: what did we see on queries that turned out 25+?
seen = defaultdict(lambda: [0, 0.0, 0.0])  # bucket -> [n, ours_abs, hist_abs]
for cd, official, history, actual, pair, answers in rows:
    if actual < 25:
        continue
    lab = "no-cd" if cd is None else "0-10" if cd < 10 else "10-20" if cd < 20 else "20-30" if cd < 30 else "30+"
    seen[lab][0] += 1
    seen[lab][1] += abs(answers[20] - actual)
    if history is not None:
        seen[lab][2] += abs(history - actual)
print("\ndeep tail (actual 25+) by seen countdown: n, ours MAE, history MAE")
for lab, (n, o, h) in sorted(seen.items()):
    print(f"  {lab:>6}: n={n:5}  ours {o / n:6.2f}  hist {h / n:6.2f}")

# And the reverse: where the history answer is far later than the countdown,
# how often was history right? (the UP gate's precision, by history bucket)
late = defaultdict(lambda: [0, 0, 0.0, 0.0])
for cd, official, history, actual, pair, answers in rows:
    if cd is None or cd >= P.HISTORY_AT or history is None or history < P.HISTORY_AT + 10:
        continue
    lab = "hist 30-45" if history < 45 else "hist 45-60" if history < 60 else "hist 60+"
    late[lab][0] += 1
    late[lab][1] += 1 if actual >= 25 else 0
    late[lab][2] += abs(answers[20] - actual)
    late[lab][3] += abs(history - actual)
print("\nUP-gate precision (cd<30, history>=40): was actual really 25+?")
for lab, (n, hit, o, h) in sorted(late.items()):
    print(f"  {lab}: n={n:4}  actually-25+ {100 * hit / n:5.1f}%  ours {o / n:5.2f} vs hist {h / n:5.2f}")
print("\ndone")
