"""Read-only accuracy audit of the shipped predictor, mirroring
history.predictions.evaluate()'s loop exactly (same holdout, same stride,
same functions) with extra tallies: MAE by actual-wait regime and by
countdown bucket, signed bias, miss/wait rates, branch shares, selector
counterfactuals, worst pairs with names, data coverage. No writes.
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
from history.models import Calibration, Eta, Poll  # noqa: E402

ET = P.ET
SLACK = P.ON_TIME_SLACK
REGIMES = ((0, 3), (3, 5), (5, 15), (15, 25), (25, 10**9))
RLABELS = ("<=3", "3-5", "5-15", "15-25", "25+")
SIDES = ("ours", "official", "history")


def regime(actual):
    for (lo, hi), label in zip(REGIMES, RLABELS):
        if lo <= actual < hi:
            return label
    return RLABELS[-1]


def cd_label(cd):
    if cd is None:
        return "no-cd"
    return P.COUNTDOWN_LABELS[P.countdown_bucket(cd)]


def run(since, until, tag):
    t0 = time.time()
    arrivals_by_pair = P._arrivals_by_pair(since, until)
    history_days = {m.astimezone(ET).date() for ms in arrivals_by_pair.values() for m in ms}
    test_days = P.held_out_days(history_days, 3)
    profiles = {
        pair: P._learn(moments, exclude_dates=test_days)
        for pair, moments in arrivals_by_pair.items()
    }
    corrections = P._fit_corrections(
        P._shown_residuals(since, until, exclude_dates=test_days, arrivals_by_pair=arrivals_by_pair)
    )
    served = P.current_stops_by_route()

    err = defaultdict(float)
    signed = defaultdict(float)
    n = defaultdict(int)
    miss2 = defaultdict(int)   # e > SLACK: bus beat the rider's arrival -> missed it
    wait2 = defaultdict(int)   # e < -SLACK: rider still waiting past the promise
    wait5 = defaultdict(int)   # e < -5: waiting 5+ min past the promise
    byreg = defaultdict(float)
    byregn = defaultdict(int)
    bycd_err = defaultdict(float)
    bycd_n = defaultdict(int)
    bycd_wait5 = defaultdict(int)
    branch = defaultdict(int)
    sel = defaultdict(lambda: [0.0, 0])  # selector -> [abs err, n]
    worst = defaultdict(lambda: [0.0, 0])
    ours_none = not_served = skipped_pairs = 0

    for day in sorted(test_days):
        day_start_utc = dt.datetime.combine(day, dt.time(0), tzinfo=ET).astimezone(dt.timezone.utc)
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
            for pair, etas in sorted(by_poll[polled_at].items()):
                if not P._stop_is_served(*pair, current_by_route=served):
                    not_served += 1
                    continue
                moments = arrivals_by_pair.get(pair, ())
                index = bisect_left(moments, query_at)
                next_arrival = moments[index] if index < len(moments) else None
                if next_arrival is None or next_arrival > query_at + P.HORIZON:
                    continue
                actual = (next_arrival - query_at).total_seconds() / 60
                last_arrival = P._last_arrival_before(moments, query_at)
                profile = profiles.get(pair)
                if profile is None:
                    skipped_pairs += 1
                    continue
                history = P._predict_history(profile, query_at, last_arrival)
                cd = P._shown_fresh(shown_times.get(pair, []), shown_values.get(pair, []), query_at)
                ours = P._blended(pair[0], cd, corrections, history)
                # accuracy()'s copy of "ours" (dashboard): fused countdown, no
                # #154 far-agreement blend, history fallback when None.
                acc = P._fused_countdown(pair[0], cd, corrections)
                if acc is None and history is not None:
                    acc = history
                official = P._shown_countdown(shown_times.get(pair, []), shown_values.get(pair, []), query_at)
                if ours is None:
                    ours_none += 1
                    continue
                # Selector counterfactuals on the same queries:
                # S30: hand the answer to history whenever the countdown is
                # >= HISTORY_AT (blind switch, no agreement needed).
                # S25: same at 25.
                s30 = history if (cd is not None and cd >= 30 and history is not None) else ours
                s25 = history if (cd is not None and cd >= 25 and history is not None) else ours
                if cd is not None and cd >= P.HISTORY_AT and history is not None and history >= P.HISTORY_AT and abs(ours - history) < 1e-9:
                    branch["history-agreement"] += 1
                elif cd is not None:
                    branch["countdown"] += 1
                else:
                    branch["history-fallback"] += 1
                rlabel = regime(actual)
                clabel = cd_label(cd)
                for name, val in (("ours", ours), ("acc", acc), ("official", official), ("history", history),
                                  ("S30", s30), ("S25", s25)):
                    if val is None:
                        continue
                    e = val - actual
                    err[name] += abs(e)
                    signed[name] += e
                    n[name] += 1
                    if e > SLACK:
                        miss2[name] += 1
                    if e < -SLACK:
                        wait2[name] += 1
                    if e < -5:
                        wait5[name] += 1
                    s = sel[name]
                    s[0] += abs(e)
                    s[1] += 1
                    if name in ("ours", "acc", "official", "history"):
                        byreg[f"{name}|{rlabel}"] += abs(e)
                        byregn[f"{name}|{rlabel}"] += 1
                        bycd_err[f"{name}|{clabel}"] += abs(e)
                        bycd_n[f"{name}|{clabel}"] += 1
                        if e < -5:
                            bycd_wait5[f"{name}|{clabel}"] += 1
                if ours is not None:
                    w = worst[pair]
                    w[0] += abs(ours - actual)
                    w[1] += 1

    total_q = n["ours"]
    print(f"\n=== {tag} ===  {since:%m-%d} -> {until:%m-%d} UTC, "
          f"{len(history_days)} days, {len(test_days)} held out, "
          f"{len(arrivals_by_pair)} pairs, {total_q} queries "
          f"({time.time() - t0:.0f}s)")
    print("branches: " + ", ".join(f"{k}={v} ({100 * v / max(total_q, 1):.1f}%)"
                                   for k, v in sorted(branch.items())))
    print(f"skipped: ours_none={ours_none} not_served={not_served} profile_missing={skipped_pairs}")
    print(f"{'side':<10}{'n':>7}{'MAE':>7}{'bias':>7}{'miss%':>7}{'wait2%':>8}{'wait5%':>8}{'onTime%':>9}")
    for name in ("ours", "acc", "official", "history", "S30", "S25"):
        if not n[name]:
            continue
        print(f"{name:<10}{n[name]:>7}{err[name] / n[name]:>7.2f}{signed[name] / n[name]:>7.2f}"
              f"{100 * miss2[name] / n[name]:>7.1f}{100 * wait2[name] / n[name]:>8.1f}"
              f"{100 * wait5[name] / n[name]:>8.1f}"
              f"{100 * (n[name] - miss2[name]) / n[name]:>9.1f}")
    print("by actual wait (MAE):")
    for rlabel in RLABELS:
        cells = []
        for name in ("ours", "acc", "official", "history"):
            c = byregn[f"{name}|{rlabel}"]
            cells.append(f"{name}={byreg[f'{name}|{rlabel}'] / c:.2f}(n={c})" if c else f"{name}=n/a")
        print(f"  {rlabel:>5}: " + "  ".join(cells))
    print("by countdown seen (MAE + wait5%):")
    labels = [lab for lab in list(P.COUNTDOWN_LABELS) + ["no-cd"] if bycd_n[f"ours|{lab}"]]
    print("  " + " ".join(f"{lab:>8}" for lab in labels))
    for name in ("ours", "official", "history"):
        cells = []
        for lab in labels:
            c = bycd_n[f"{name}|{lab}"]
            if c:
                cells.append(f"{bycd_err[f'{name}|{lab}'] / c:.1f}/{100 * bycd_wait5[f'{name}|{lab}'] / c:.0f}%")
            else:
                cells.append("n/a")
        print(f"  {name:<10}" + " ".join(f"{cell:>8}" for cell in cells))
    ranked = sorted(((pair, s / c, c) for pair, (s, c) in worst.items() if c >= 30),
                    key=lambda x: -x[1])
    named = []
    for pair, mae, c in ranked[:8]:
        nm = (
            Eta.objects.filter(route_id=pair[0], stop_id=pair[1])
            .order_by("-polled_at")
            .values_list("route_name", "stop_name")
            .first()
        )
        named.append(f"r{pair[0]}/s{pair[1]} {nm[0] if nm else '?'} @ {nm[1] if nm else '?'}: {mae:.1f} (n={c})")
    print("worst pairs (ours MAE, n>=30):")
    for line in named:
        print("  " + line)


def coverage(lo, hi, tag):
    recorded = Poll.objects.filter(polled_at__gte=lo, polled_at__lt=hi, status="recorded").count()
    total = Poll.objects.filter(polled_at__gte=lo, polled_at__lt=hi).count()
    days = (hi - lo).total_seconds() / 86400
    print(f"[{tag}] polls recorded {recorded}/{total} (~{days:.0f} days, "
          f"{288 * days:.0f} expected), missing={total - recorded}")
    times = list(
        Poll.objects.filter(polled_at__gte=lo, polled_at__lt=hi, status="recorded")
        .values_list("polled_at", flat=True)
    )
    per_day = defaultdict(int)
    for p in times:
        per_day[p.astimezone(ET).date()] += 1
    bad = {d: c for d, c in per_day.items() if c < 280}
    if bad:
        print(f"  thin days (<280 recorded polls): {dict(sorted(bad.items()))}")


UTC = dt.timezone.utc
coverage(dt.datetime(2026, 11, 14, 5, 0, tzinfo=UTC), dt.datetime(2026, 12, 1, 5, 0, tzinfo=UTC), "current window")
coverage(dt.datetime(2026, 10, 26, 4, 0, tzinfo=UTC), dt.datetime(2026, 11, 14, 5, 0, tzinfo=UTC), "old window")

cal = Calibration.objects.count()
cal_routes = Calibration.objects.filter(route_id__isnull=False).count()
print(f"\nCalibration table: {cal} rows ({cal_routes} route-specific), "
      f"overall row present={Calibration.objects.filter(bucket=-1).exists()}")

run(dt.datetime(2026, 11, 14, 5, 0, tzinfo=UTC), dt.datetime(2026, 11, 30, 20, 20, tzinfo=UTC), "CURRENT NETWORK Nov 14-30")
run(dt.datetime(2026, 10, 26, 4, 0, tzinfo=UTC), dt.datetime(2026, 11, 14, 5, 0, tzinfo=UTC), "OLD NETWORK Oct 26 - Nov 13")
print("\ndone")
