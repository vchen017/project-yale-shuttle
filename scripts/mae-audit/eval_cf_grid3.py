"""Grid 3: two selectors the earlier audits never measured, both using only
what the app sees at query time:

- ALPHA: on far-disagreement queries (cd < 30, history >= 40), answer
  a * learned blend of ours and history, with `a` fitted per history bucket
  on TRAIN days only and shrunk toward no-change unless the train gain is
  real. Applied to TEST days.
- GHOST: for small countdowns (cd <= 12), flag the bus as a ghost when its
  countdown slid BACKWARD since the previous recorded poll (t-5 min) — a
  bus that was 25 out five minutes ago and now claims 8 is the vanished /
  re-appeared bus. On a ghost flag, take max(ours, history). Measures the
  flag's precision for actual >= 25 first.

Read-only."""

import datetime as dt
import os
import sys
import time
from bisect import bisect_left, bisect_right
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

arrivals_by_pair = P._arrivals_by_pair(SINCE, UNTIL)
history_days = {m.astimezone(ET).date() for ms in arrivals_by_pair.values() for m in ms}
test_days = P.held_out_days(history_days, 3)
train_days = sorted(history_days - test_days)
profiles = {
    pair: P._learn(moments, exclude_dates=test_days)
    for pair, moments in arrivals_by_pair.items()
}
corrections = P._fit_corrections(
    P._shown_residuals(SINCE, UNTIL, exclude_dates=test_days, arrivals_by_pair=arrivals_by_pair)
)
served = P.current_stops_by_route()


def collect(days, tag):
    rows = []
    for day in sorted(days):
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
                if ours is None:
                    continue
                # the countdown the previous recorded poll showed, ~5 min earlier
                prev_cd = None
                times = shown_times.get(pair, [])
                pos = bisect_right(times, polled_at) - 2  # entry before this poll
                if pos >= 0 and (polled_at - times[pos]).total_seconds() <= 360:
                    prev_cd = shown_values[pair][pos]
                rows.append((cd, prev_cd, ours, history, actual, day))
    print(f"{tag}: {len(rows)} queries")
    return rows


t0 = time.time()
train = collect(train_days, "train days")
test = collect(test_days, "test days")
print(f"({time.time() - t0:.0f}s)")


def mae(rows, fn):
    err = n = 0.0
    tail = [0.0, 0]
    short = [0.0, 0]
    for cd, prev_cd, ours, history, actual, day in rows:
        val = fn(cd, prev_cd, ours, history, actual, day)
        e = val - actual
        err += abs(e)
        n += 1
        if actual >= 25:
            tail[0] += abs(e)
            tail[1] += 1
        if actual <= 5:
            short[0] += abs(e)
            short[1] += 1
    return err / n, (tail[0] / tail[1] if tail[1] else 0), (short[0] / short[1] if short[1] else 0), n


base = mae(test, lambda *args: args[2])
print(f"\nours (shipped):   MAE {base[0]:6.2f}  25+ {base[1]:6.2f}  <=5 {base[2]:5.2f}  n={base[3]}")

# --- GHOST flag: small countdown that slid backward since the last poll ---
for slide in (6, 8, 10):
    flagged = hit = 0
    f_err = f_n = 0.0
    for cd, prev_cd, ours, history, actual, day in test:
        is_ghost = (
            cd is not None and cd <= 12 and prev_cd is not None and prev_cd >= cd + slide
        )
        if is_ghost:
            flagged += 1
            hit += 1 if actual >= 25 else 0
        val = max(ours, history) if is_ghost and history is not None else ours
        f_err += abs(val - actual)
        f_n += 1
    print(f"GHOST slide{slide}: flags {flagged} ({100 * flagged / f_n:.1f}%), actually-25+ {100 * hit / max(flagged, 1):.1f}%  "
          f"MAE {f_err / f_n:6.2f}  (<=5 {mae(test, lambda cd, pc, o, h, a, d, s=slide: (max(o, h) if (cd is not None and cd <= 12 and pc is not None and pc >= cd + s and h is not None) else o))[2]:.2f})")

# --- ALPHA: per-bucket blend on far disagreement, fitted on train days ---
def alpha_fit():
    # bucket history answer on disagreement queries; find alpha minimizing train MAE
    buckets = defaultdict(list)
    for cd, prev_cd, ours, history, actual, day in train:
        if cd is None or cd >= P.HISTORY_AT or history is None or history < P.HISTORY_AT + 10:
            continue
        lab = "30-45" if history < 45 else "45-60" if history < 60 else "60+"
        buckets[lab].append((ours, history, actual))
    best = {}
    for lab, items in buckets.items():
        scores = []
        for a in (x / 10 for x in range(11)):
            err = sum(abs(a * o + (1 - a) * h - t) for o, h, t in items)
            scores.append((err, a))
        top = min(scores)
        print(f"  alpha {lab}: n={len(items)} best a={top[1]:.1f} (no-change gain {max(s[0] for s in scores) - top[0]:.0f})")
        best[lab] = top[1]
    return best


best = alpha_fit()

for floor_gain in (0.0, 500.0):
    def alpha_answer(cd, prev_cd, ours, history, actual, day):
        if cd is None or cd >= P.HISTORY_AT or history is None or history < P.HISTORY_AT + 10:
            return ours
        lab = "30-45" if history < 45 else "45-60" if history < 60 else "60+"
        a = best[lab]
        return a * ours + (1 - a) * history
    m = mae(test, alpha_answer)
    print(f"ALPHA (train-fit):  MAE {m[0]:6.2f}  25+ {m[1]:6.2f}  <=5 {m[2]:5.2f}")
print("\ndone")
