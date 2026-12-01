"""Ask the LLM whether and when to notify a rider about a trip (issue #37).

`decide_notification(trip)` is the entry point. In Sprint 3 the agent (#28) will
feed it real trips (#26), our predictions (#23) and crowding (#12).

The model's answer is checked against a fixed structure. Anything that doesn't
fit, or any failure to reach the model, counts as "don't notify" and is logged:
a missing notification is better than a wrong one.
"""

import json
import logging
import zoneinfo
from dataclasses import dataclass
from datetime import datetime, timedelta

from django.conf import settings

from . import openrouter

logger = logging.getLogger(__name__)

MAX_MESSAGE_LENGTH = 160  # one short push notification


@dataclass(frozen=True)
class Trip:
    """One upcoming trip. All datetimes must be time-zone aware."""

    route: str
    stop: str
    needed_at: datetime  # when the rider needs to be at their destination
    walking_minutes: int  # walk to the stop
    official_arrival: datetime | None  # the Downtowner's ETA for the next bus, or None when the feed is down
    predicted_arrival: datetime | None = None  # ours, or None when we have none
    following_arrival: datetime | None = None  # the route's bus after this one, or None when we can't tell (#203)


@dataclass(frozen=True)
class Decision:
    notify: bool
    notify_at: datetime | None = None  # aware, UTC; set only when notify is True
    message: str = ""


DONT_NOTIFY = Decision(notify=False)

def leave_by(trip):
    """When the rider has to leave for the stop to meet the bus: arithmetic, so it's done here
    and handed to the model, not left for it to work out. Our prediction wins when we have one.
    None when there's no arrival time at all (feed down and no prediction)."""
    arrival = trip.predicted_arrival or trip.official_arrival
    return None if arrival is None else arrival - timedelta(minutes=trip.walking_minutes)


def twelve_hour(moment):
    """3:47 PM for a datetime, in the time zone it already has. Built by hand because strftime's %-I
    (no leading zero) is a glibc extension that raises on Windows."""
    return f"{moment.hour % 12 or 12}:{moment:%M %p}"


PLENTY_OF_ROOM = 60  # minutes from the bus to the deadline at which a rider doesn't need telling (#201)
PREDICTION_LATER = 10  # unless our prediction says the bus is this many minutes later than the official time
LITTLE_ROOM = 15  # minutes from a bus to the deadline under which it leaves the rider little or no room

# What a source's following_minutes returns when it can tell there is no bus after this one (#214):
# the usual-gap guess would land past the last run the route has ever been recorded to make, so the
# bus the rider is looking at is the night's last one. Not None (#203): None means nobody can tell,
# which leaves the answer to the hour rules — and end of service is exactly when the alert must go
# out, so a "no" this sure is the fact that un-holds it (the review of #218).
NO_LATER_BUS = "no bus after this one tonight"


def plenty_of_room(needed_at, official, predicted, following=None):
    """A rider with an hour or more to spare, whose bus isn't running far later than the feed says, and
    who could still take the bus after it. Held in code like leave_by: a small model ignored the rule in
    the prompt and alerted riders with hours to spare (#201). But where the bus after this one leaves
    little or no room — or the source says there is no bus after this one tonight (#214) — this is the
    rider's last good bus, an hour early or not: weekend daytime Blue runs one bus about once an hour
    (#203). With no arrival time, False; with no `following`, the hour rules."""
    arrival = predicted or official
    if arrival is None or (needed_at - arrival).total_seconds() / 60 < PLENTY_OF_ROOM:
        return False
    late = predicted and official and (predicted - official).total_seconds() / 60 >= PREDICTION_LATER
    last_good_bus = following is not None and (
        following == NO_LATER_BUS or (needed_at - following).total_seconds() / 60 < LITTLE_ROOM
    )
    return not (late or last_good_bus)


NOTIFY_LEAD = 10  # minutes before the time to leave (or the deadline, if earlier) the alert goes out


def settle(decision, needed_at, leave):
    """A notification the model wants to send, at a time we can use (#223). The model sets the alert time
    after the deadline for a bus that comes after it, and refusing the answer left that rider untold, so the
    time is moved instead: never after the time to leave or the rider's deadline, and when it is, NOTIFY_LEAD
    minutes before the earlier of the two. A time already early enough stays as the model chose it."""
    latest = min(leave, needed_at)
    if decision.notify_at <= latest:
        return decision
    return Decision(notify=True, notify_at=latest - timedelta(minutes=NOTIFY_LEAD), message=decision.message)


def _clock(moment):
    """A time the way a rider reads it: 3:47 PM, in Eastern time."""
    return twelve_hour(moment.astimezone(zoneinfo.ZoneInfo(settings.TIME_ZONE)))


def must_tell(needed_at, arrival):
    """A rider the bus leaves under LITTLE_ROOM minutes (or after the deadline) must be told, whatever
    the model said: it stayed quiet for such riders in a real run (#223). False with no arrival time."""
    return arrival is not None and (needed_at - arrival).total_seconds() / 60 < LITTLE_ROOM


def told_anyway(route, stop, needed_at, arrival, leave):
    """The notification for a rider who must be told when the model didn't: built from the arrival times
    the checks already use, with 12-hour times, sent NOTIFY_LEAD minutes before the time to leave."""
    if arrival > needed_at:
        message = f"{route} reaches {stop} at {_clock(arrival)}, after your {_clock(needed_at)}. You may be late."
    else:
        message = f"{route} reaches {stop} at {_clock(arrival)}. Leave by {_clock(leave)}."
    when = min(leave, needed_at) - timedelta(minutes=NOTIFY_LEAD)
    return Decision(notify=True, notify_at=when, message=message[:MAX_MESSAGE_LENGTH])


def room_minutes(trip):
    """Minutes between the bus reaching the stop and the time the rider has to be there: arithmetic, done
    here like leave_by. Negative when the bus is later than the deadline. None with no arrival time."""
    arrival = trip.predicted_arrival or trip.official_arrival
    return None if arrival is None else round((trip.needed_at - arrival).total_seconds() / 60)


REPLY_FORMAT = f"""\
Reply with only a JSON object with exactly these keys:
  "notify": true or false
  "notify_at": an ISO 8601 time with a UTC offset, e.g. "2026-11-16T08:40:00-05:00"
               (null when notify is false)
  "message": a short plain-text notification, at most {MAX_MESSAGE_LENGTH} characters
             (empty when notify is false)
"""

# The rules both prompts share (#201). The first real run (#39) showed a small model given only
# "use your judgment" stays quiet for late buses and alerts riders with hours to spare, so the
# lines that matter are stated with numbers: whether to notify turns on one figure that code works
# out, the minutes from the bus's arrival to the deadline (negative: the bus is later than that).
DECISION_RULES = """\
Whether to notify depends on the minutes from the bus's arrival to the rider's deadline
(negative means the bus arrives after the deadline). Use our prediction's arrival when we have
one, otherwise the official one.
  - Under 15 minutes, or negative: notify. This rider has little or no room, or will be late.
    A bus after the deadline always gets a notification, even if the rider can't make it:
    they need to know.
  - 60 minutes or more: don't notify, unless our prediction is 10 or more minutes later than
    the official time. They have plenty of room, with one exception: when you're told the bus
    after this one leaves under 15 minutes, comes after the deadline, or there is no bus after
    this one tonight, this bus is the last one that gets them there, so notify.
  - In between: your judgment. Notify when our prediction is meaningfully later than the
    official time, or it's very crowded and they're tight. Otherwise stay quiet.

When you notify:
  - Set notify_at to 10 minutes before "leave for the stop by", or 10 minutes before the rider's
    deadline if that is earlier (a bus after the deadline leaves the deadline as the limit). It is
    never after either of them.
  - Write times in the message the way a rider reads them, in 12-hour form with AM or PM, like
    "9:32 AM" or "11:50 PM". Never "09:32" or "23:50", and never a date or a time zone.
  - The message names the bus, says when it arrives at the stop and when to leave.
"""


SYSTEM_PROMPT = f"""\
You decide whether and when to notify a Yale shuttle rider about an upcoming trip.

You get the route, the stop, the time the rider needs to be there, how many
minutes they walk to the stop, the official arrival time of the next bus (it is
missing when the live feed is down), our own predicted arrival time (it may be
missing), "Leave for the stop by": the bus's arrival (ours when we have one,
otherwise the official time) minus the walking time, and, when we can tell, when
the bus after this one arrives. When there is no arrival time
at all, don't notify: there is nothing to time a notification by, and don't guess.
Our prediction is usually better than the official time when it exists.

You don't know how long the ride takes, so don't promise the rider will arrive on time.

{DECISION_RULES}
{REPLY_FORMAT}"""


def _local(moment):
    """A datetime as Eastern time with its offset, for the model to read."""
    eastern = zoneinfo.ZoneInfo(settings.TIME_ZONE)
    return moment.astimezone(eastern).isoformat(timespec="minutes")


def build_messages(trip):
    predicted = _local(trip.predicted_arrival) if trip.predicted_arrival else "none (no prediction)"
    official = _local(trip.official_arrival) if trip.official_arrival else "none (the live feed is unavailable)"
    leave = leave_by(trip)
    leave = _local(leave) if leave else "none (no arrival time to work from)"
    room = room_minutes(trip)
    room = "none (no arrival time to work from)" if room is None else f"{room} (negative: the bus arrives after the deadline)"
    facts = (
        f"Route: {trip.route}\n"
        f"Stop: {trip.stop}\n"
        f"Rider needs to be there by: {_local(trip.needed_at)}\n"
        f"Walking time to the stop: {trip.walking_minutes} minutes\n"
        f"Official arrival of the next bus: {official}\n"
        f"Our predicted arrival: {predicted}\n"
        f"Leave for the stop by: {leave}\n"
        f"Minutes from the bus's arrival to the deadline: {room}\n"
    )
    if trip.following_arrival:  # only when we can tell (#203)
        after = round((trip.needed_at - trip.following_arrival).total_seconds() / 60)
        facts += (
            f"The bus after this one: {_local(trip.following_arrival)}, "
            f"{after} minutes before the deadline (negative: after it)\n"
        )
    return [
        {"role": "system", "content": SYSTEM_PROMPT},
        {"role": "user", "content": facts},
    ]


class InvalidAnswer(ValueError):
    pass


def parse_answer(text, trip):
    """Turn the model's reply into a Decision, or raise InvalidAnswer."""
    try:
        data = json.loads(text)
    except (TypeError, ValueError) as error:
        raise InvalidAnswer("not JSON") from error
    if not isinstance(data, dict):
        raise InvalidAnswer("not a JSON object")
    if set(data) != {"notify", "notify_at", "message"}:
        raise InvalidAnswer(f"keys are {sorted(data)}")

    notify, notify_at, message = data["notify"], data["notify_at"], data["message"]
    if not isinstance(notify, bool):
        raise InvalidAnswer("notify is not true or false")
    if not notify:
        return DONT_NOTIFY

    if not isinstance(message, str) or not message.strip():
        raise InvalidAnswer("message is empty")
    if len(message) > MAX_MESSAGE_LENGTH:
        raise InvalidAnswer("message is too long")
    if not isinstance(notify_at, str):
        raise InvalidAnswer("notify_at is not a time")
    try:
        when = datetime.fromisoformat(notify_at)
    except ValueError as error:
        raise InvalidAnswer("notify_at is not an ISO 8601 time") from error
    if when.tzinfo is None:
        raise InvalidAnswer("notify_at has no UTC offset")
    return Decision(notify=True, notify_at=when.astimezone(zoneinfo.ZoneInfo("UTC")), message=message.strip())


def decide_notification(trip, *, strict=False):
    """Ask the LLM about one trip; returns a Decision.

    LLM trouble never raises: it counts as "don't notify". With strict=True, a
    failure to reach OpenRouter raises OpenRouterError instead, so the by-hand
    evaluation can't mistake an outage for a decision.
    """
    try:
        reply = openrouter.chat(build_messages(trip))
    except openrouter.OpenRouterError as error:
        if strict:
            raise
        logger.warning("Not notifying: %s", error)
        return DONT_NOTIFY
    try:
        decision = parse_answer(reply, trip)
    except InvalidAnswer as error:
        logger.warning("Not notifying: the LLM's answer didn't fit (%s): %.200r", error, reply)
        return DONT_NOTIFY
    latest = leave_by(trip)
    arrival = trip.predicted_arrival or trip.official_arrival
    if not decision.notify:
        if must_tell(trip.needed_at, arrival):
            logger.info("Notifying anyway: this rider has little or no room: %.200r", reply)
            return told_anyway(trip.route, trip.stop, trip.needed_at, arrival, latest)
        return decision
    if plenty_of_room(trip.needed_at, trip.official_arrival, trip.predicted_arrival, trip.following_arrival):
        logger.info("Not notifying: this rider has plenty of room: %.200r", reply)
        return DONT_NOTIFY
    if latest is None:
        # Nothing to time a notification by: held in code, like the agent's rule.
        logger.warning("Not notifying: no arrival time to time it by: %.200r", reply)
        return DONT_NOTIFY
    return settle(decision, trip.needed_at, latest)
