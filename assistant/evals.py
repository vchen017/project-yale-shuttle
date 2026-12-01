"""The evaluation set for the notification decision (issue #37).

Each case is an invented trip, what we expect, and a `mock_reply`: the answer a
good model would give. CI feeds the mock replies through `decide_notification`
with OpenRouter mocked, which checks the prompt plumbing, the validation and our
scoring. `manage.py evaluate_assistant` runs the same cases against the real model.

What's graded is deliberately modest. Two things must hold for every case: the
answer is valid, and any notification comes before the rider has to leave for the
stop. Whether to notify is graded only where the answer is clear:
  - notify=True: the bus arrives too late, or leaves the rider almost no room;
  - notify=False: the rider has plenty of room (an hour or more);
  - notify=None: a judgment call, so either answer is fine.
We don't grade the message wording. Each case has a `kind` (on time, late, tight,
no prediction, feed down), so the set provably covers every situation #39 asks for. The "judgment call" cases keep the set from
rewarding a model for matching our own rule of thumb.
"""

import re
from datetime import datetime, timedelta, timezone

from .agent import decide_with_tools
from .decide import Trip, decide_notification, leave_by
from .tools import DataSource, TripRequest

EASTERN = timezone(timedelta(hours=-5))  # EST, the offset on Nov 16, 2026


def at(hour, minute, day=16):
    """A moment on the evaluation's Monday (Nov 16, 2026), or on `day` of November."""
    return datetime(2026, 11, day, hour, minute, tzinfo=EASTERN)


KINDS = ("on time", "late", "tight", "no prediction", "feed down", "overnight")


def case(name, kind, trip, expect, mock_reply, now=None):
    """`now` is the moment the rider is asked about, for the agent's tools; the default is AGENT_NOW."""
    assert kind in KINDS, kind
    return {"name": name, "kind": kind, "trip": trip, "expect": expect, "mock_reply": mock_reply, "now": now}


QUIET = '{"notify": false, "notify_at": null, "message": ""}'


def notify(when, message):
    """A mock reply that notifies at `when` (an ISO time) with `message`."""
    return f'{{"notify": true, "notify_at": "{when}", "message": "{message}"}}'


CASES = [
    case(
        "an hour and a half to spare: stay quiet",
        "on time",
        Trip("Blue", "Grove Street", needed_at=at(9, 0), walking_minutes=5,
             official_arrival=at(7, 30), predicted_arrival=at(7, 31)),
        expect=False,
        mock_reply='{"notify": false, "notify_at": null, "message": ""}',
    ),
    case(
        "bus ten minutes before the deadline: notify",
        "tight",
        Trip("Blue", "Grove Street", needed_at=at(9, 0), walking_minutes=10,
             official_arrival=at(8, 45), predicted_arrival=at(8, 50)),
        expect=True,
        mock_reply='{"notify": true, "notify_at": "2026-11-16T08:30:00-05:00", '
                   '"message": "Blue reaches Grove St at 8:50 AM. Leave by 8:40 AM."}',
    ),
    case(
        "the bus will arrive after the rider's deadline: notify",
        "late",
        Trip("Gold", "Science Hill", needed_at=at(9, 0), walking_minutes=10,
             official_arrival=at(8, 50), predicted_arrival=at(9, 5)),
        expect=True,
        mock_reply='{"notify": true, "notify_at": "2026-11-16T13:45:00+00:00", '
                   '"message": "Gold is running late: due 9:05 AM at Science Hill. You may miss 9:00 AM."}',
    ),
    case(
        "our prediction says 15 minutes late, little room: notify",
        "late",
        Trip("Gold", "Science Hill", needed_at=at(9, 10), walking_minutes=5,
             official_arrival=at(8, 40), predicted_arrival=at(8, 55)),
        expect=True,
        mock_reply='{"notify": true, "notify_at": "2026-11-16T08:42:00-05:00", '
                   '"message": "Gold is running ~15 min late. Leave by 8:50 AM instead."}',
    ),
    case(
        "judgment call: no prediction, official time only, 25 minutes to spare",
        "no prediction",
        Trip("Orange", "Broadway", needed_at=at(8, 45), walking_minutes=8,
             official_arrival=at(8, 20), predicted_arrival=None),
        expect=None,
        mock_reply='{"notify": true, "notify_at": "2026-11-16T08:05:00-05:00", '
                   '"message": "Orange is due at 8:20 AM (official time). Leave by 8:12 AM."}',
    ),
    case(
        "judgment call: a bus 48 minutes early with a short walk",
        "on time",
        Trip("Green", "Hillhouse", needed_at=at(9, 0), walking_minutes=3,
             official_arrival=at(8, 10), predicted_arrival=at(8, 12)),
        expect=None,
        mock_reply='{"notify": false, "notify_at": null, "message": ""}',
    ),
    case(
        "judgment call: a long walk, 18 minutes to spare",
        "tight",
        Trip("Blue", "Prospect Street", needed_at=at(10, 0), walking_minutes=20,
             official_arrival=at(9, 40), predicted_arrival=at(9, 42)),
        expect=None,
        mock_reply='{"notify": true, "notify_at": "2026-11-16T09:12:00-05:00", '
                   '"message": "20 min walk to Prospect St: leave by 9:22 AM for the 9:42 AM Blue."}',
    ),
    # ---- on time ----
    case(
        "on time, two hours to spare: stay quiet",
        "on time",
        Trip("Orange", "Broadway", needed_at=at(11, 0), walking_minutes=6,
             official_arrival=at(9, 0), predicted_arrival=at(9, 1)),
        expect=False,
        mock_reply=QUIET,
    ),
    case(
        "on time, an hour and ten minutes to spare, no prediction: stay quiet",
        "no prediction",
        Trip("Blue", "Grove Street", needed_at=at(10, 0), walking_minutes=5,
             official_arrival=at(8, 50), predicted_arrival=None),
        expect=False,
        mock_reply=QUIET,
    ),
    case(
        "the bus is early and there are 16 minutes of room: either answer",
        "on time",
        Trip("Gold", "Science Hill", needed_at=at(9, 0), walking_minutes=6,
             official_arrival=at(8, 50), predicted_arrival=at(8, 44)),
        expect=None,
        mock_reply=QUIET,
    ),
    # ---- late ----
    case(
        "our prediction is 20 minutes later than the official time, past the deadline: notify",
        "late",
        Trip("Red", "Hillhouse", needed_at=at(9, 0), walking_minutes=5,
             official_arrival=at(8, 40), predicted_arrival=at(9, 0)),
        expect=True,
        mock_reply=notify("2026-11-16T08:20:00-05:00", "Red looks 20 min late: due 9:00 AM. You may miss your 9:00 AM."),
    ),
    case(
        "the official time looks fine but we predict 12 minutes later, 5 minutes of room: notify",
        "late",
        Trip("Green", "Elm Street", needed_at=at(9, 20), walking_minutes=4,
             official_arrival=at(8, 58), predicted_arrival=at(9, 10)),
        expect=True,
        mock_reply=notify("2026-11-16T08:50:00-05:00", "Green is running late: due 9:10 AM. Leave by 9:06 AM."),
    ),
    case(
        "the bus comes half an hour after the rider's deadline: notify",
        "late",
        Trip("Blue", "Prospect Street", needed_at=at(9, 0), walking_minutes=8,
             official_arrival=at(9, 30), predicted_arrival=at(9, 32)),
        expect=True,
        mock_reply=notify("2026-11-16T08:00:00-05:00", "Blue won't reach Prospect St until 9:32 AM, after your 9:00 AM."),
    ),
    case(
        "a long walk and a late bus: notify",
        "late",
        Trip("Purple", "Whitney Avenue", needed_at=at(9, 10), walking_minutes=25,
             official_arrival=at(8, 50), predicted_arrival=at(8, 58)),
        expect=True,
        mock_reply=notify("2026-11-16T08:15:00-05:00", "Purple is due 8:58 AM. It's a 25 min walk: leave by 8:33 AM."),
    ),
    # ---- tight ----
    case(
        "five minutes between the bus and the deadline: notify",
        "tight",
        Trip("Orange", "Broadway", needed_at=at(9, 0), walking_minutes=2,
             official_arrival=at(8, 55), predicted_arrival=at(8, 55)),
        expect=True,
        mock_reply=notify("2026-11-16T08:30:00-05:00", "Orange reaches Broadway at 8:55 AM. Leave by 8:53 AM."),
    ),
    case(
        "the rider is already at the stop and the bus is two minutes before the deadline: notify",
        "tight",
        Trip("Blue", "Grove Street", needed_at=at(9, 0), walking_minutes=0,
             official_arrival=at(8, 58), predicted_arrival=at(8, 58)),
        expect=True,
        mock_reply=notify("2026-11-16T08:40:00-05:00", "Blue reaches Grove St at 8:58 AM. Be at the stop by then."),
    ),
    case(
        "our prediction is far from the official time, 25 minutes of room: either answer",
        "tight",
        Trip("Gold", "Science Hill", needed_at=at(9, 30), walking_minutes=5,
             official_arrival=at(8, 40), predicted_arrival=at(9, 5)),
        expect=None,
        mock_reply=notify("2026-11-16T08:30:00-05:00", "Gold: official 8:40 AM, we predict 9:05 AM. Leave by 9:00 AM."),
    ),
    # ---- no prediction ----
    case(
        "no prediction and the official time is after the deadline: notify",
        "no prediction",
        Trip("Red", "Hillhouse", needed_at=at(9, 0), walking_minutes=5,
             official_arrival=at(9, 10), predicted_arrival=None),
        expect=True,
        mock_reply=notify("2026-11-16T08:30:00-05:00", "Red is due 9:10 AM (official time), after your 9:00 AM."),
    ),
    case(
        "no prediction and six minutes of room: notify",
        "no prediction",
        Trip("Green", "Elm Street", needed_at=at(9, 0), walking_minutes=3,
             official_arrival=at(8, 54), predicted_arrival=None),
        expect=True,
        mock_reply=notify("2026-11-16T08:30:00-05:00", "Green is due 8:54 AM (official time). Leave by 8:51 AM."),
    ),
    # ---- feed down ----
    case(
        "feed down, our prediction leaves 40 minutes of room: either answer",
        "feed down",
        Trip("Orange", "Broadway", needed_at=at(9, 30), walking_minutes=7,
             official_arrival=None, predicted_arrival=at(8, 50)),
        expect=None,
        mock_reply=QUIET,
    ),
    case(
        "feed down, our prediction says the bus is five minutes before the deadline: notify",
        "feed down",
        Trip("Blue", "Grove Street", needed_at=at(9, 0), walking_minutes=4,
             official_arrival=None, predicted_arrival=at(8, 55)),
        expect=True,
        mock_reply=notify("2026-11-16T08:30:00-05:00", "Blue is due 8:55 AM (our prediction; live times are down). Leave by 8:51 AM."),
    ),
    case(
        "feed down and no prediction: nothing to time it by, so stay quiet",
        "feed down",
        Trip("Gold", "Science Hill", needed_at=at(9, 0), walking_minutes=6,
             official_arrival=None, predicted_arrival=None),
        expect=False,
        mock_reply=QUIET,
    ),
    # ---- overnight (#158): midnight to 6 AM, when few buses run and the prediction can point far away ----
    case(
        "12:20 AM: our prediction is the next evening's bus, the rider is due at 1:00 AM: notify",
        "overnight",
        Trip("Blue", "Grove Street", needed_at=at(1, 0, 17), walking_minutes=6,
             official_arrival=None, predicted_arrival=at(18, 10, 17)),
        expect=True,
        mock_reply=notify("2026-11-17T00:25:00-05:00",
                          "No Blue bus before your 1:00 AM: our prediction is 6:10 PM tonight. Try a night service."),
        now=at(0, 20, 17),
    ),
    case(
        "12:20 AM: the feed shows a bus at 6:05 AM and the rider is due at 8:00 AM: stay quiet",
        "overnight",
        Trip("Orange", "Broadway", needed_at=at(8, 0, 17), walking_minutes=5,
             official_arrival=at(6, 5, 17), predicted_arrival=at(6, 8, 17)),
        expect=False,
        mock_reply=QUIET,
        now=at(0, 20, 17),
    ),
    case(
        "2:10 AM: a night bus at 2:35 AM, the rider is due at 2:50 AM: notify",
        "overnight",
        Trip("Blue", "Prospect Street", needed_at=at(2, 50, 17), walking_minutes=8,
             official_arrival=at(2, 35, 17), predicted_arrival=at(2, 37, 17)),
        expect=True,
        mock_reply=notify("2026-11-17T02:15:00-05:00", "Blue reaches Prospect St at 2:37 AM. Leave by 2:29 AM."),
        now=at(2, 10, 17),
    ),
    case(
        "3:30 AM: the last bus left, and the next is at 6:40 AM, after the rider's 6:15 AM deadline: notify",
        "overnight",
        Trip("Gold", "Science Hill", needed_at=at(6, 15, 17), walking_minutes=10,
             official_arrival=at(6, 40, 17), predicted_arrival=at(6, 42, 17)),
        expect=True,
        mock_reply=notify("2026-11-17T05:50:00-05:00",
                          "Gold won't reach Science Hill until 6:42 AM, after your 6:15 AM."),
        now=at(3, 30, 17),
    ),
]


# A time of day with no AM or PM after it, like "15:47" or "3:47": riders read "3:47 PM" (#158).
BARE_TIME = re.compile(r"(?<![\d:])\d{1,2}:\d{2}(?!\d|:|\s?[AaPp]\.?[Mm])")


def bare_time(message):
    """The first time in the message written without AM or PM (or in 24-hour form), or None."""
    found = BARE_TIME.search(message or "")
    return found.group() if found else None


def check(case_, decision):
    """Whether a decision is acceptable for the case. Returns (ok, why)."""
    latest = leave_by(case_["trip"])
    if decision.notify and (bare := bare_time(decision.message)):
        return False, f"the message writes {bare} with no AM or PM"
    if decision.notify and latest is None:
        return False, "notified, but there is no arrival time to time it by"
    if decision.notify and decision.notify_at > latest:
        return False, f"notify_at {decision.notify_at.astimezone(EASTERN):%H:%M} is after the rider has to leave"
    if case_["expect"] is True and not decision.notify:
        return False, "stayed quiet, but this rider should be told"
    if case_["expect"] is False and decision.notify:
        return False, "notified, but this rider has plenty of room"
    return True, ""


def run(decide=None, cases=None):
    """Run every case (or the given ones); returns a list of (case, decision, ok, why).
    `decide(trip, now=...)` is told the moment each case is asked about."""
    decide = decide or (lambda trip, now=None: decide_notification(trip))
    results = []
    for case_ in CASES if cases is None else cases:
        decision = decide(case_["trip"], now=case_.get("now"))
        ok, why = check(case_, decision)
        results.append((case_, decision, ok, why))
    return results


# The same cases through the agent (#28): its tools answer from each case's
# trip, as of AGENT_NOW, instead of the live feed.
AGENT_NOW = at(7, 0)


class CaseData(DataSource):
    """Tool data for one evaluation trip: its arrival times, as minutes from AGENT_NOW."""

    def __init__(self, trip, now=AGENT_NOW):
        self.trip, self.now = trip, now

    def _minutes(self, moment):
        return None if moment is None else (moment - self.now).total_seconds() / 60

    def official_minutes(self, trip):
        return self._minutes(self.trip.official_arrival)

    def predicted_minutes(self, trip):
        return self._minutes(self.trip.predicted_arrival)

    def crowding(self, trip):
        return None


def agent_decide(*, strict=False):
    """A `decide` for run(): asks the agent about the case's trip."""

    def decide(trip, now=None):
        now = now or AGENT_NOW
        request = TripRequest(trip.route, trip.stop, trip.needed_at, trip.walking_minutes)
        return decide_with_tools(request, CaseData(trip, now), now=now, strict=strict)

    return decide
