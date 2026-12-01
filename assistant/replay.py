"""Real recorded trips for the AI's evaluation set (issue #158).

The invented cases in evals.py prove the prompt and our checks. These prove the AI
against what buses really did: each replayed trip is a moment a rider could have
asked, on a day the accuracy dashboard holds out (#17), with the arrival times the
feed and our predictions gave then, and the arrival the recorded polls show came next.

The AI is scored on what happened, not on a rule of thumb:
  - an alert's **on-time rate**: of the alerts that passed our checks, the share where
    the bus reached the stop no earlier than the rider's planned arrival (leave-by plus
    the walk), give or take ON_TIME_SLACK, the rule the dashboard scores the trip-watch
    alerts by (#156, #162);
  - **told when it mattered**: of the riders whose real bus left them under 15 minutes
    (or was after their deadline), the share who got an alert.

Only the rider's deadline and walk are invented, because the history can't know them:
they cycle through fixed values around the bus's real arrival, so every run replays the
same trips and a reviewer gets the same numbers. The sample is spread across the hours
of the day, so an overnight trip is in it whenever the history has one.

Nothing here calls the model: evaluate_assistant hands the trips to it.
"""

import datetime as dt
from bisect import bisect_left
from collections import defaultdict

from history.accuracy import HOLDOUT_MODULUS, STRIDE, eastern_midnight
from history.models import Eta
from history.predictions import (
    ET,
    HORIZON,
    ON_TIME_SLACK,
    QUERY_OFFSET,
    _arrivals_by_pair,
    _fit_corrections,
    _fused_countdown,
    _last_arrival_before,
    _learn,
    _predict_history,
    _shown_countdown,
    _shown_fresh,
    _shown_residuals,
    _stop_is_served,
    current_stops_by_route,
    held_out_days,
)

from .decide import LITTLE_ROOM, Trip, twelve_hour

WALKS = (3, 6, 10, 15)  # minutes walking to the stop
ROOMS = (-6, 4, 10, 20, 40, 75, 120)  # minutes from the bus's real arrival to the rider's deadline
DEFAULT_TRIPS = 30


def replayed_cases(since, until, limit=DEFAULT_TRIPS):
    """Up to `limit` real trips from the held-out days in [since, until), as cases for evals.run().

    Each case has the usual keys plus `actual_arrival`, when the next bus really reached the stop.
    Candidates are every second poll's pairs, as in history.accuracy.accuracy(), and the sample takes
    them hour by hour in turn, so the day's shape (including the small hours) is in it.
    """
    arrivals_by_pair = _arrivals_by_pair(since, until)
    history_days = {
        moment.astimezone(ET).date() for moments in arrivals_by_pair.values() for moment in moments
    }
    test_days = held_out_days(history_days, HOLDOUT_MODULUS)
    profiles = {
        pair: _learn(moments, exclude_dates=test_days) for pair, moments in arrivals_by_pair.items()
    }
    corrections = _fit_corrections(
        _shown_residuals(since, until, exclude_dates=test_days, arrivals_by_pair=arrivals_by_pair)
    )
    current_stops = current_stops_by_route()

    by_hour = defaultdict(list)  # Eastern hour -> candidates, in time order
    for day in sorted(test_days):
        start = eastern_midnight(day)
        polls = (
            Eta.objects.filter(polled_at__gte=start, polled_at__lt=start + dt.timedelta(days=1))
            .order_by("polled_at", "id")
            .values_list("polled_at", "route_id", "route_name", "stop_id", "stop_name", "eta_minutes")
        )
        by_poll = defaultdict(lambda: defaultdict(list))
        names = {}
        for polled_at, route_id, route_name, stop_id, stop_name, eta_minutes in polls:
            by_poll[polled_at][(route_id, stop_id)].append(eta_minutes)
            names.setdefault((route_id, stop_id), (route_name, stop_name))
        poll_times = sorted(by_poll)
        shown_times, shown_values = defaultdict(list), defaultdict(list)
        for polled_at in poll_times:
            for pair, etas in by_poll[polled_at].items():
                shown_times[pair].append(polled_at)
                shown_values[pair].append(min(etas))

        for polled_at in poll_times[::STRIDE]:
            query_at = polled_at + QUERY_OFFSET
            for pair in sorted(by_poll[polled_at]):
                if not _stop_is_served(*pair, current_by_route=current_stops):
                    continue
                moments = arrivals_by_pair.get(pair, ())
                index = bisect_left(moments, query_at)
                if index >= len(moments) or moments[index] > query_at + HORIZON:
                    continue  # no measurable arrival: nothing to score against
                ours = _fused_countdown(
                    pair[0], _shown_fresh(shown_times[pair], shown_values[pair], query_at), corrections
                )
                if ours is None and pair in profiles:
                    ours = _predict_history(profiles[pair], query_at, _last_arrival_before(moments, query_at))
                official = _shown_countdown(shown_times[pair], shown_values[pair], query_at)
                if ours is None or official is None:
                    continue
                by_hour[query_at.astimezone(ET).hour].append(
                    (query_at, pair, names[pair], official, ours, moments[index])
                )

    chosen = []
    # Each hour's trips in a fixed scrambled order, so its picks are spread over the day and the
    # same every run; then one pick from each hour in turn.
    hours = [
        sorted(group, key=lambda row: (int(row[0].timestamp()) * 2654435761 + row[1][1]) % 2**32)
        for _, group in sorted(by_hour.items())
    ]
    for spread in range(max(map(len, hours), default=0)):
        for group in hours:
            if spread < len(group) and len(chosen) < limit:
                chosen.append(group[spread])
    chosen.sort(key=lambda row: (row[0], row[1]))
    return [_case(number, *row) for number, row in enumerate(chosen)]


def _case(number, query_at, pair, names, official, ours, actual):
    walking = WALKS[number % len(WALKS)]
    needed_at = actual + dt.timedelta(minutes=ROOMS[number % len(ROOMS)])
    route_name, stop_name = names
    trip = Trip(
        route=route_name,
        stop=stop_name,
        needed_at=needed_at,
        walking_minutes=walking,
        official_arrival=query_at + dt.timedelta(minutes=official),
        predicted_arrival=query_at + dt.timedelta(minutes=ours),
    )
    asked = query_at.astimezone(ET)
    return {
        "name": f"{asked:%a %b} {asked.day}, {twelve_hour(asked)}: {route_name} at {stop_name}, {ROOMS[number % len(ROOMS)]} min of room",
        "kind": "replayed",
        "trip": trip,
        "expect": None,  # judged by what happened, in score()
        "mock_reply": None,
        "now": query_at,
        "actual_arrival": actual,
    }


def score(results):
    """The replayed trips' track record, from evals.run() results over replayed_cases().

    Returns a dict: `trips`, `rejected` (answers our checks refused: late, malformed times, ...),
    `alerts` (accepted alerts), `on_time` and `on_time_percent` (None with no alerts), `needed`
    (riders the real bus left under LITTLE_ROOM minutes, or without room at all), `told` and
    `told_percent` (None with nobody who needed telling)."""
    rejected = alerts = on_time = needed = told = 0
    for case_, decision, ok, _why in results:
        trip, actual = case_["trip"], case_["actual_arrival"]
        if not ok:
            rejected += 1
        planned = trip.predicted_arrival or trip.official_arrival
        if ok and decision.notify:
            alerts += 1
            if actual >= planned - dt.timedelta(minutes=ON_TIME_SLACK):
                on_time += 1
        real_room = (trip.needed_at - actual).total_seconds() / 60
        if real_room < LITTLE_ROOM:
            needed += 1
            if ok and decision.notify:
                told += 1
    return {
        "trips": len(results),
        "rejected": rejected,
        "alerts": alerts,
        "on_time": on_time,
        "on_time_percent": round(100 * on_time / alerts) if alerts else None,
        "needed": needed,
        "told": told,
        "told_percent": round(100 * told / needed) if needed else None,
    }
