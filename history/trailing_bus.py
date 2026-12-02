"""The trailing-bus rule (#213): when the leader's countdown has stopped
ticking, answer from the next bus behind it.

The feed lists a route's countdowns at a stop, soonest first, and the live
answer has always been the soonest one. But a countdown is a promise, and
some buses break it: pulled off its run, or dwelling short of the stop with
its countdown hung at 0-2 minutes, the leader stays listed while it never
comes. The rider asking then is told "boarding now" for a bus that is not
boarding, while the bus that really is next sits behind it in the feed —
a bus we discard by reading only the minimum.

Replayed over the recorded polls (Nov 14-30, the #213 numbers), queries the
countdown answered "0-5 minutes" were really more than 5 away more often
than not. Forensics on the doomed promises split by what the leader did:
mostly its countdown revised farther out or it arrived late — and in both
cases the clock between our reads tells us: the countdown did not decay the
minutes the reads sat apart. A countdown that ticks down with the clock is
a bus that is coming, however late; the promise still lives, and near-in
answers like those are the best numbers we have (MAE 0.05 when the bus
really comes ≤3 out, from the #213 audit). But a countdown that ignores
the clock — a minute-granular countdown five minutes later than it should
be, still where it was — is not counting down to anything. That is the
tell, and it is what this rule fires on: the leader stops ticking, we stop
promising it, and the next countdown behind it answers instead.

What it deliberately does not do: cross away for lateness alone. A leader
past its original promise that still ticks is arriving late, not never —
crossing there burned exactly the good imminent answers in replay (the
≤3-minute guard), so the rule needs the failed tick, not just a stale due
time. And it cannot see a vanish: a bus dropped from the feed before
reaching the stop is already off the list when we next read, so the
soonest countdown is the follower by then and today's answer already
follows it.

The replay over the recorded polls measured what this rule buys, and it
is not the acceptance's win (see replay_trailing_bus, and #213's
discussion): the doomed promises mostly revise AFTER we answer, so no
readable signal separates them from honest ones, and crossing costs the
≤3-minute bucket at every setting tested. What it does buy is deep-tail
error (answers where the bus really took 25+ minutes). This module is
where a re-scoped rule starts; the unshipped live wiring — predict_minutes
choosing with it, and the LeaderSighting row it would read and write — is
preserved on the 213-live-wiring-experiment branch, measured harmful at
every tested setting.

`Sighting` is what one read remembers for the next: the leader bus, its
countdown as first promised, and when the feed showed it. The promise is
remembered from the first sighting on purpose — the tick check needs the
original promise to compare against, and a hung countdown whose sighting
kept refreshing would never look hung. Without a sighting, a single read
alone can't say a bus is stuck. `pick()` is the one chooser: the replay
command answers with it, so any score it prints is the rule itself, not a
copy of it.
"""

import bisect
import datetime as dt
from dataclasses import dataclass

MIN_ELAPSED_MINUTES = 2.0  # reads this far apart are needed to judge a tick
TICK_SLACK_MINUTES = 1.5  # minutes of missed decay a countdown may get away with
STATE_MAX_AGE = dt.timedelta(minutes=15)  # sightings this much older than
# the read we're answering from are forgotten: the bus they described has
# long since come or gone
STUCK = "stuck"  # the countdown stopped ticking, promise broken
PAST_DUE = "past-due"  # the same, and the original promise has run out too


@dataclass
class Sighting:
    """What a read promised for the leader: its bus, its countdown, when."""

    bus_id: int
    minutes: float
    seen_at: dt.datetime  # time-zone aware


def expired(state, read_at):
    """True when a remembered sighting is too old to reason from: reads
    gapped past it, so the bus it described has long since come or gone.
    No state at all counts as expired."""
    return state is None or read_at - state.seen_at > STATE_MAX_AGE


def advance(countdowns, seen_at, state, leader_arrivals=()):
    """The sighting to remember after a read at `seen_at`: the leader's,
    kept from its first sighting while the same bus leads (the tick check
    compares against the original promise), replaced when the leader
    changes or the old sighting has expired — or when an arrival is
    recorded for the leader, which ends that promise and starts whatever
    the bus does next. `leader_arrivals` are the leader's recorded arrival
    moments at the stop, sorted; the live path, which can't observe
    arrivals between reads, passes nothing."""
    if not countdowns:
        return None
    leader_bus, leader_minutes = countdowns[0]
    if expired(state, seen_at) or state.bus_id != leader_bus:
        return Sighting(leader_bus, leader_minutes, seen_at)
    if leader_arrivals:
        index = bisect.bisect_right(leader_arrivals, state.seen_at)
        if index < len(leader_arrivals) and leader_arrivals[index] <= seen_at:
            return Sighting(leader_bus, leader_minutes, seen_at)
    return state


def distrust_reason(leader_bus, leader_minutes, seen_at, state, leader_arrivals, now):
    """Why the leader's countdown shouldn't be promised, or None to trust it.

    `leader_bus` and `leader_minutes` are the leader at the read we're
    answering from (`seen_at`); `state` is the remembered sighting for this
    (route, stop); `leader_arrivals` are the arrival moments recorded for
    the leader's bus at the stop, sorted; `now` is the instant we answer
    for, a little after the read. A leader on its first sighting, or one
    whose remembered sighting has expired or names another bus, is trusted —
    which is what keeps good imminent answers, the ≤3-minute bucket
    included, untouched."""
    if expired(state, seen_at) or state.bus_id != leader_bus:
        return None
    elapsed = (seen_at - state.seen_at).total_seconds() / 60
    if elapsed < MIN_ELAPSED_MINUTES:
        return None  # a single read has nothing to compare against yet
    # Ticking with the clock is a promise that lives, however late it has
    # run: the bus is coming, and near-in answers like these are the ones
    # we must not give back.
    expected = state.minutes - elapsed
    if leader_minutes <= expected + TICK_SLACK_MINUTES:
        return None
    # Stopped ticking. A bus that arrived since we first promised it kept
    # that promise — dwelling at the stop, mostly — so it stays trusted.
    index = bisect.bisect_left(leader_arrivals, state.seen_at)
    if index < len(leader_arrivals) and leader_arrivals[index] <= now:
        return None
    due = state.seen_at + dt.timedelta(minutes=state.minutes)
    return PAST_DUE if now > due else STUCK


def pick(countdowns, seen_at, state, leader_arrivals, now):
    """The countdown to answer with, for one route at one stop.

    `countdowns` is the read's buses as [(bus_id, minutes)], soonest first;
    the rest as distrust_reason(). Returns ((bus_id, minutes), reason): the
    leader unless it has stopped ticking, then the next countdown behind it
    — the trailing bus; a stuck leader with nothing behind it returns None,
    and the caller's next layer (the recorded polls, then history) answers
    instead of promising a bus that isn't coming. The reason (STUCK,
    PAST_DUE, or None when the leader is trusted) is for logging and the
    replay's tallies. The caller records `advance()`'s sighting after the
    read; `pick` itself reads state and changes nothing.
    """
    if not countdowns:
        return None, None
    leader_bus, leader_minutes = countdowns[0]
    reason = distrust_reason(leader_bus, leader_minutes, seen_at, state, leader_arrivals, now)
    if reason is None:
        return (leader_bus, leader_minutes), None
    if len(countdowns) > 1:
        return countdowns[1], reason
    return None, reason
