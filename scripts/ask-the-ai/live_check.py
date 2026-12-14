"""Real-data check for #165: a rider's own question, answered from the LIVE Downtowner feed.

Runs the whole path (ask_question, then answer_question: planning the trip, the agent's tools on the
live feed, the check against live times, saving the answer) with only the model scripted, so OpenRouter
is never called and no key is needed. It asks four questions about a lecture 45 minutes from now at
Watson Center, from a Home by Union Station:

  - "When should I leave?", answered with the times the tools gave: it should be saved;
  - "Is the bus running late?" (a one-tap question, #264), answered with the feed's arrival against
    our prediction: it should be saved;
  - "Is the bus running late?" again, answered with a bus 7 minutes after the real one: it should be
    refused;
  - "If I leave at <2 minutes before the time to leave>, will I make it?", answered with the rider's
    own time and when they'd reach the stop: it should be saved.

It reads the live feed, so run it while buses are running, and it writes a rider named
real-165-rider to your local development database (never point it at staging or production):

    DJANGO_DEBUG=1 .venv/bin/python manage.py migrate
    DJANGO_DEBUG=1 .venv/bin/python scripts/ask-the-ai/live_check.py
"""
import os
import pathlib
import sys

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parents[2]))
os.environ.setdefault("DJANGO_SETTINGS_MODULE", "config.settings")
import django  # noqa: E402

django.setup()
import datetime as dt  # noqa: E402
import json  # noqa: E402
import time  # noqa: E402
from unittest import mock  # noqa: E402

from django.contrib.auth import get_user_model  # noqa: E402
from django.test import override_settings  # noqa: E402
from django.utils import dateformat, timezone  # noqa: E402

from calendars.models import Calendar, Event  # noqa: E402
from notifications import ask  # noqa: E402
from notifications.models import TripQuestion  # noqa: E402
from places.models import Place  # noqa: E402


def clock(iso):
    return dateformat.format(timezone.localtime(dt.datetime.fromisoformat(iso)), "g:i A")


def call(call_id, name):
    return {"id": call_id, "type": "function", "function": {"name": name, "arguments": "{}"}}


def scripted_model(say):
    """A model that looks up the trip, the feed's bus and ours, then answers with say(results)."""
    def chat_message(messages, tools=None):
        results = [json.loads(m["content"]) for m in messages if m.get("role") == "tool"]
        if not results and tools:
            return {"role": "assistant", "content": None, "tool_calls": [
                call("a", "get_trip"), call("b", "get_official_arrival"), call("c", "get_our_prediction")]}
        return {"role": "assistant", "content": json.dumps({"answer": say(results)})}
    return chat_message


User = get_user_model()
rider, _ = User.objects.get_or_create(username="real-165-rider")
Place.objects.update_or_create(user=rider, is_home=True, defaults={"name": "Home", "lat": 41.2971, "lon": -72.9261})
calendar, _ = Calendar.objects.get_or_create(user=rider, ics_url="https://calendar.example.com/real-165.ics")
start = (timezone.now() + dt.timedelta(minutes=45)).replace(second=0, microsecond=0)
event, _ = Event.objects.update_or_create(
    calendar=calendar, uid="real-165-lecture",
    defaults={"title": "Lecture", "start": start, "location": "Watson Center, 60 Sachem Street"},
)
print(f"now {timezone.localtime():%a %b %d %I:%M %p}, event at {timezone.localtime(start):%I:%M %p} (Watson Center), Home by Union Station")

found = {}


def honest(results):
    trip, official, ours = results[0], results[1], results[2]
    found.update(walk=trip["walking_minutes_to_stop"], official=official, ours=ours)
    best = ours if ours.get("available") else official
    if not best.get("available"):
        return "There's no bus time to go by right now."
    return f"Leave by {clock(best['leave_for_the_stop_by'])} for the {clock(best['arrival'])} bus."


def made_up(results):
    best = results[2] if results[2].get("available") else results[1]
    later = dt.datetime.fromisoformat(best["arrival"]) + dt.timedelta(minutes=7)
    return f"The bus comes at {clock(later.isoformat())}."


def running_late(results):
    official, ours = results[1], results[2]
    if official.get("available") and ours.get("available"):
        return f"The Downtowner says {clock(official['arrival'])}, and we predict {clock(ours['arrival'])}."
    best = ours if ours.get("available") else official
    if not best.get("available"):
        return "There's no bus time to go by right now."
    return f"It's due {clock(best['arrival'])}."


def with_the_rider_s_time(results):
    trip, best = results[0], (results[2] if results[2].get("available") else results[1])
    leave = dt.datetime.fromisoformat(best["leave_for_the_stop_by"])
    mine = leave - dt.timedelta(minutes=2)
    at_stop = mine + dt.timedelta(minutes=trip["walking_minutes_to_stop"])
    return (f"Yes: leaving at {clock(mine.isoformat())} gets you to the stop at {clock(at_stop.isoformat())}, "
            f"before the {clock(best['arrival'])} bus.")


def run(label, text, say):
    # The key only has to be set for ask_question to send the question on: the model is mocked.
    # It answers here, so the thread the real flow starts once the question is saved isn't started.
    with override_settings(OPENROUTER_API_KEY="not-used"), mock.patch("notifications.trips._in_background"), \
            mock.patch("assistant.agent.openrouter.chat_message", side_effect=scripted_model(say)):
        record = ask.ask_question(rider, event, text)
        began = time.monotonic()
        record = ask.answer_question(record.pk)
        took = time.monotonic() - began
    record.refresh_from_db()
    print(f"\n[{label}] Q: {text}")
    print(f"  status={record.status} in {took:.1f}s")
    print(f"  {'A: ' + record.answer if record.answer else 'reason: ' + record.reason}")
    print(f"  looked up: {record.looked_up}")
    return record


run("honest", "When should I leave?", honest)
print(f"  the feed said: {found.get('official')}\n  ours said: {found.get('ours')}")
run("running late", "Is the bus running late?", running_late)
run("made-up time", "Is the bus running late?", made_up)
best = found["ours"] if found.get("ours", {}).get("available") else found.get("official", {})
if best.get("available"):
    mine = clock((dt.datetime.fromisoformat(best["leave_for_the_stop_by"]) - dt.timedelta(minutes=2)).isoformat())
    run("rider's time", f"If I leave at {mine.replace(' AM', '').replace(' PM', '')}, will I make it?", with_the_rider_s_time)
print(f"\nquestions saved for this rider: {TripQuestion.objects.filter(user=rider).count()}")
