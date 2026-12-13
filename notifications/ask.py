"""Asking the trip agent about one upcoming trip, from the when-to-leave page
(#148): the part of our AI feature (#11) a rider sees without push
notifications, and graders can try on staging at any hour.

The agent (#28) gets the question the trip watch (#29) asks it, about the
same trip, planned the same way, with the live countdown, our prediction and
crowding, only on demand, and for a rider with no device too. The page shows
whether it would notify them now, when, what it would say, and what it looked
up to decide. Like the watch, it's only asked about trips in the next two
hours (AHEAD): its tools read the next buses, which say nothing about a trip
tomorrow. The demo office hours (calendars/demo.py) are always that close.

One decision can take up to 90 seconds (assistant.agent.TOTAL_SECONDS), past
the 30 seconds a request gets, so the request only saves the question as an
AgentAnswer and starts the agent in a thread of its own once that commits, as
trips.first_check_soon does. The page polls for the answer. Asking again
within AgentAnswer.REUSE shows the saved answer instead of calling the LLM
again.

Each rider can send the AI AgentAsk.LIMIT questions an hour (#161), so one
rider can't use up our OpenRouter credits. Past that, the answer says when
they can ask again, without asking the AI.

A rider can also ask the agent about their next trip in their own words, on
the next trip card (#165): ask_question saves a TripQuestion, and the agent
answers it the same way, about the same trip planned the same way, with the
same tools, counted toward the same limit. Its answer is checked against the
live times before the card shows it (assistant/question.py).
"""

import datetime as dt
import functools
import logging

from django.conf import settings
from django.contrib.auth import get_user_model
from django.db import connections, transaction
from django.utils import dateformat, timezone

from assistant import openrouter
from assistant.agent import decide_with_tools
from assistant.decide import InvalidAnswer
from assistant.question import WrongTime
from assistant.question import answer_question as answer_own_question
from assistant.tools import DataSource, LiveData, TripRequest
from calendars.models import Event
from places.models import Place
from transit import downtowner
from transit.downtowner import FeedUnavailable
from transit.network import network

from . import trips
from .models import AgentAnswer, AgentAsk, TripQuestion

logger = logging.getLogger(__name__)

NOT_SET_UP = "this site isn't set up to reach it yet (it has no OpenRouter key)"
# The agent reads the next buses, so it's asked only about trips this close,
# as the trip watch asks it: the next bus says nothing about tomorrow's.
AHEAD = trips.WATCH


class Unanswerable(Exception):
    """There's nothing to ask the agent about: why, in words for the rider."""


class Looked(DataSource):
    """The trip watch's data for one trip, noting what the agent's tools read
    from it, so the page can show what the agent looked up."""

    def __init__(self, source):
        self.source, self.seen = source, {}

    @property
    def now(self):
        return self.source.now

    def official_minutes(self, trip):
        try:
            minutes = self.source.official_minutes(trip)
        except FeedUnavailable:
            self.seen["official"] = "down"
            raise
        self.seen["official"] = minutes
        return minutes

    def predicted_minutes(self, trip):
        self.seen["predicted"] = minutes = self.source.predicted_minutes(trip)
        return minutes

    def spare_minutes(self, trip):
        return self.source.spare_minutes(trip)

    def following_minutes(self, trip):
        return self.source.following_minutes(trip)  # the bus after this one (#203)

    def crowding(self, trip):
        self.seen["crowding"] = answer = self.source.crowding(trip)
        return answer


class FollowedData(LiveData):
    """The live data for the bus the next trip card follows (#261), at the
    stop the rider is heading for: the feed's minutes for that bus, the same
    minutes corrected as the card shows them (#153), and the route's next bus
    after it there. One read of the stop's arrivals, so the tools agree."""

    def __init__(self, bus_id):
        self.bus_id, self._arrivals = bus_id, None

    def arrivals(self, trip):
        if self._arrivals is None:
            self._arrivals = [
                arrival for arrival in downtowner.etas(trip.stop_id)
                if arrival["route_id"] == trip.route_id and arrival["minutes"] >= 0
            ]
        return self._arrivals

    def official_minutes(self, trip):
        times = [a["minutes"] for a in self.arrivals(trip) if self.bus_id is None or a["bus_id"] == self.bus_id]
        return min(times) if times else None

    def predicted_minutes(self, trip):
        from history.predictions import stored_corrections

        minutes = self.official_minutes(trip)
        if minutes is None:
            return None
        corrected = stored_corrections().correct(trip.route_id, minutes)
        return minutes if corrected is None else round(corrected)

    def following_minutes(self, trip):
        mine = self.official_minutes(trip)
        if mine is None:
            return None
        later = [a["minutes"] for a in self.arrivals(trip) if a["bus_id"] != self.bus_id and a["minutes"] > mine]
        return min(later) if later else None


def key(event):
    """An event the way an AgentAnswer names it, which outlasts the hourly
    calendar refresh."""
    return (event.calendar_id, event.uid, event.start)


def has_a_bus(plan):
    """Whether a when-to-leave plan is one the agent can be asked about, once
    it's close enough: a bus to catch from Home rather than a walk, as the
    trip watch would watch."""
    return plan.plan is not None and not plan.plan.walking_is_quicker and bool(plan.route_names)


def ask_from(event, now):
    """When the agent can first be asked about this event: None once it can."""
    return event.start - AHEAD if event.start - now > AHEAD else None


def answers_for(user, events):
    """The rider's answer about each of these events that has one, by key(event)."""
    events = list(events)
    if not events:
        return {}
    wanted = {key(event) for event in events}
    found = AgentAnswer.objects.filter(
        user=user,
        calendar_id__in={event.calendar_id for event in events},
        event_start__in={event.start for event in events},
    )
    return {
        (answer.calendar_id, answer.event_uid, answer.event_start): answer
        for answer in found
        if (answer.calendar_id, answer.event_uid, answer.event_start) in wanted
    }


def ask_again_at(user, now):
    """When the rider can next send the AI a question, or None while they're
    under the hourly limit (#161): the moment enough of their questions in the
    last WINDOW stop counting, to the next whole minute, so the time the page
    shows hasn't passed by then."""
    times = list(
        AgentAsk.objects.filter(user=user, asked_at__gt=now - AgentAsk.WINDOW)
        .order_by("asked_at")
        .values_list("asked_at", flat=True)
    )
    if len(times) < AgentAsk.LIMIT:
        return None
    again = times[len(times) - AgentAsk.LIMIT] + AgentAsk.WINDOW
    if again.second or again.microsecond:
        again = again.replace(second=0, microsecond=0) + dt.timedelta(minutes=1)
    return again


def over_the_limit(again):
    """Why the AI wasn't asked, in words for the rider: when they can ask again."""
    when = dateformat.format(timezone.localtime(again), "g:i A")
    return f"you've asked the AI {AgentAsk.LIMIT} times in the last hour: ask again at {when}"


def start(user, event, now=None):
    """Ask the agent about one of the rider's events, or keep the answer it
    already has: one still on its way, or one given within REUSE. Returns the
    AgentAnswer, which the agent fills in from a thread of its own once this
    request's changes commit. A question that goes to the AI counts toward the
    rider's hourly limit; over it, the answer says when to ask again (#161)."""
    now = now or timezone.now()
    with transaction.atomic():
        # One rider's questions one at a time, so two at once can't both slip
        # under the limit. SQLite ignores this; PostgreSQL holds the row.
        get_user_model().objects.select_for_update().filter(pk=user.pk).first()
        answer, created = AgentAnswer.objects.select_for_update().get_or_create(
            calendar_id=event.calendar_id, event_uid=event.uid, event_start=event.start,
            defaults={"user": user, "asked_at": now},
        )
        if not created and answer.still_current(now):
            return answer
        answer.status, answer.asked_at, answer.answered_at = AgentAnswer.ASKING, now, None
        answer.notify, answer.notify_at, answer.message, answer.looked_up, answer.reason = None, None, "", {}, ""
        _count_or_refuse(answer, user, now)
        answer.save()
    if answer.status == AgentAnswer.ASKING:
        transaction.on_commit(lambda: trips._in_background(_answer_and_close, answer.pk))
    return answer


def ask_question(user, event, question, now=None, follow=None):
    """Send the AI the rider's own question about one of their events (#165),
    from the next trip card. Returns the TripQuestion, which the agent answers
    from a thread of its own once this request's changes commit. It counts
    toward the rider's hourly limit as start's questions do, and past it says
    when they can ask again, without asking the AI. A question about the same
    trip that's still on its way is returned instead, so a double tap doesn't
    ask twice. `follow` is the bus the card followed when it was asked (#261),
    from the rider's session: then the agent is asked about that bus."""
    now = now or timezone.now()
    trip = {"calendar_id": event.calendar_id, "event_uid": event.uid, "event_start": event.start}
    with transaction.atomic():
        get_user_model().objects.select_for_update().filter(pk=user.pk).first()  # one at a time, as in start
        on_its_way = TripQuestion.objects.filter(
            user=user, status=TripQuestion.ASKING, asked_at__gt=now - TripQuestion.GIVE_UP, **trip
        ).first()
        if on_its_way is not None:
            return on_its_way
        record = TripQuestion(
            user=user, question=question[: TripQuestion.MAX_LENGTH], asked_at=now, follow=follow, **trip
        )
        _count_or_refuse(record, user, now)
        record.save()
    if record.status == TripQuestion.ASKING:
        transaction.on_commit(lambda: trips._in_background(_answer_question_and_close, record.pk))
    return record


def latest_question(user, event):
    """The rider's latest question about this event (#165), which the next
    trip card shows, or None."""
    return TripQuestion.objects.filter(
        user=user, calendar_id=event.calendar_id, event_uid=event.uid, event_start=event.start
    ).first()


def questions_for(user, events):
    """The rider's latest question about each of these events that has one
    (#165, #260), by key(event): one query for the when-to-leave page."""
    events = list(events)
    if not events:
        return {}
    wanted = {key(event) for event in events}
    found = TripQuestion.objects.filter(
        user=user,
        calendar_id__in={event.calendar_id for event in events},
        event_start__in={event.start for event in events},
    ).order_by("-asked_at")
    latest = {}
    for question in found:
        trip = (question.calendar_id, question.event_uid, question.event_start)
        if trip in wanted:
            latest.setdefault(trip, question)
    return latest


def _count_or_refuse(record, user, now):
    """Count a question that's about to go to the AI toward the rider's hourly
    limit (#161), or mark the record failed instead: with no OpenRouter key,
    saying so at once rather than start a thread that can only fail, and past
    the limit, saying when they can ask again."""
    if not settings.OPENROUTER_API_KEY:
        record.status, record.answered_at, record.reason = record.FAILED, now, NOT_SET_UP
    elif (again := ask_again_at(user, now)) is not None:
        record.status, record.answered_at, record.reason = record.FAILED, now, over_the_limit(again)
    else:
        AgentAsk.objects.create(user=user, asked_at=now)


def _answer_and_close(pk):
    try:
        answer(pk)
    finally:
        connections.close_all()  # the connection this thread opened


def _answer_question_and_close(pk):
    try:
        answer_question(pk)
    finally:
        connections.close_all()


def answer(pk, now=None, decide=None):
    """Ask the agent about a saved question and save what it says, or why it
    couldn't say. Never raises: a failure here only ever shows on the page."""
    now = now or timezone.now()
    decide = decide or functools.partial(decide_with_tools, strict=True, report_invalid=True)
    record = AgentAnswer.objects.filter(pk=pk).first()
    if record is None:
        return None  # the rider disconnected their calendar while the agent thought

    def ask():
        request, data = _trip_for(record, now)
        decision = decide(request, data, now=now)
        return {
            "notify": decision.notify, "notify_at": decision.notify_at, "message": decision.message[:200],
            "looked_up": _looked_up(request, data.seen, now),
        }

    return _settle(record, now, ask)


def answer_question(pk, now=None, ask_ai=None):
    """Put a rider's saved question (#165) to the agent and save its answer,
    checked against the live times, or why it couldn't answer. Never raises,
    like answer. `ask_ai` stands in for the agent in tests."""
    now = now or timezone.now()
    ask_ai = ask_ai or answer_own_question
    record = TripQuestion.objects.filter(pk=pk).first()
    if record is None:
        return None  # the rider disconnected their calendar while the agent thought

    def ask():
        if record.follow:  # asked while the card followed the trip's bus (#261)
            request, data = _followed_trip(record, now)
            text = ask_ai(request, record.question, data, now=now, on_the_way=True)
        else:
            request, data = _trip_for(record, now)
            text = ask_ai(request, record.question, data, now=now)
        return {"answer": text[:400], "looked_up": _looked_up(request, data.seen, now)}

    return _settle(record, now, ask)


def _settle(record, now, ask):
    """Run ask(), which puts the record's question to the agent and returns
    its answer as the record's fields, and save them, or why it couldn't
    answer. Never raises: a failure here only ever shows on the page."""
    try:
        fields = ask()
    except Unanswerable as why:
        # Nothing went to the AI, so the question doesn't count toward the
        # rider's hourly limit (#161): it was counted at the moment it was asked.
        AgentAsk.objects.filter(user_id=record.user_id, asked_at=record.asked_at).delete()
        return _failed(record, now, str(why))
    except openrouter.OpenRouterError as error:
        logger.warning("The agent couldn't answer about %s: %s", record, error)
        return _failed(record, now, "the AI service didn't answer")
    except WrongTime:
        return _failed(record, now, "its answer named a time the live bus times don't")  # the agent logged it
    except InvalidAnswer:
        return _failed(record, now, "its answer didn't make sense")  # the agent logged it
    except Exception:
        logger.exception("Asking the agent about %s failed", record)
        return _failed(record, now, "something went wrong")
    # answered_at is the moment the agent was told it is
    return _finish(record, status=record.ANSWERED, answered_at=now, **fields)


def _event_for(record, now):
    """The record's event, if the agent can be asked about it now. Raises
    Unanswerable when it's gone, has started or is still too far off."""
    event = (
        Event.objects.filter(calendar_id=record.calendar_id, uid=record.event_uid, start=record.event_start)
        .select_related("calendar")
        .first()
    )
    if event is None:
        raise Unanswerable("the event isn't on your calendar anymore")
    if event.start <= now:
        raise Unanswerable("the event has started")
    if ask_from(event, now):
        when = dateformat.format(timezone.localtime(ask_from(event, now)), "g:i A")
        raise Unanswerable(f"it's more than {trips._hours(AHEAD)} away, and the agent looks at the next buses: ask from {when}")
    return event


def _trip_for(record, now):
    """The trip the agent is asked about for the record's event, planned from
    the rider's Home, as a tools.TripRequest, and the data its tools read,
    which notes what they looked up. Raises Unanswerable when there's nothing
    to ask it about."""
    event = _event_for(record, now)
    home = Place.objects.filter(user_id=record.user_id, is_home=True).first()
    if home is None:
        raise Unanswerable("there's no Home to plan the trip from")
    try:
        net = network()
    except FeedUnavailable:
        raise Unanswerable("live shuttle times are unavailable right now") from None
    trip = trips.plan_trip(
        event, home, now=now, stops=net["stops"], routes_by_id={route["id"]: route for route in net["routes"]},
    )
    if trip is None:
        raise Unanswerable("there's no bus to catch for this trip right now")
    data = Looked(trips.watch_data([trip], now))
    request, _, _ = trips._request(trip, data)
    if request is None:
        raise Unanswerable("there's no bus time to go by: the feed lists no bus and we have no prediction")
    data.seen.clear()  # picking the route read the times too; keep only what the agent looks up
    return request, data


def _followed_trip(record, now):
    """For a question asked while the card follows the trip's bus (#261): the
    trip as the agent is asked about it, at the stop the rider is heading
    for, with that bus's live data. Their walk there isn't known, so it's 0.
    Raises Unanswerable when there's nothing to ask about, or they're on the
    bus already, when the card says when they'll be there."""
    event = _event_for(record, now)
    follow = record.follow
    if follow.get("boarded"):
        raise Unanswerable("you're on the bus: the card shows when you'll be there")
    request = TripRequest(
        route=follow["route"], stop=follow["board"], needed_at=event.start, walking_minutes=0,
        route_id=follow["route_id"], stop_id=follow["board_id"],
    )
    return request, Looked(FollowedData(follow.get("bus_id")))


def _looked_up(request, seen, now):
    """What the agent's tools read, for the page: times as ISO text, so the
    JSON field can hold them."""
    looked = {"route": request.route, "stop": request.stop}
    for name in ("official", "predicted"):
        if name in seen:
            minutes = seen[name]
            if minutes not in (None, "down"):
                # To the minute, the way the agent's tools told the model.
                minutes = (now + dt.timedelta(minutes=minutes)).replace(second=0, microsecond=0).isoformat()
            looked[name] = minutes
    if "crowding" in seen:
        looked["crowding"] = seen["crowding"]
    return looked


def _failed(record, now, reason):
    return _finish(record, status=record.FAILED, answered_at=now, reason=reason[:200])


def _finish(record, **fields):
    """Save the agent's answer onto the question it answers (an AgentAnswer
    or a TripQuestion), if it's still the question: a rider who asked again
    since (after GIVE_UP) has a newer one, and a disconnected calendar has none."""
    type(record).objects.filter(pk=record.pk, asked_at=record.asked_at).update(**fields)
    for name, value in fields.items():
        setattr(record, name, value)
    return record
