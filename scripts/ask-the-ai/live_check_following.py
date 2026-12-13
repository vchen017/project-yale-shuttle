"""Real-data check for #261: a question asked while the next trip card follows a bus, answered from
the LIVE Downtowner feed.

It finds a stop where one route has two buses coming, follows the first, and asks "Will I make it?"
through the whole path (answer_question: the followed bus's live data, the agent's tools, the check
against live times, saving), with only the model scripted, so OpenRouter is never called and no key is
needed. The scripted model answers twice: once with the times its tools gave (it should be saved), and
once naming a bus 7 minutes later (it should be refused). Compare the tools' times with the feed's
countdowns it prints.

It reads the live feed, so run it while buses are running, and it writes a rider named
real-165-rider to your local development database (never point it at staging or production):

    DJANGO_DEBUG=1 .venv/bin/python manage.py migrate
    DJANGO_DEBUG=1 .venv/bin/python scripts/ask-the-ai/live_check_following.py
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
from unittest import mock  # noqa: E402

from django.contrib.auth import get_user_model  # noqa: E402
from django.utils import dateformat, timezone  # noqa: E402

from calendars.models import Calendar, Event  # noqa: E402
from notifications import ask  # noqa: E402
from notifications.models import TripQuestion  # noqa: E402
from transit import downtowner  # noqa: E402
from transit.network import network  # noqa: E402


def clock(iso):
    return dateformat.format(timezone.localtime(dt.datetime.fromisoformat(iso)), "g:i A")


def call(call_id, name):
    return {"id": call_id, "type": "function", "function": {"name": name, "arguments": "{}"}}


def scripted_model(say):
    def chat_message(messages, tools=None):
        results = [json.loads(m["content"]) for m in messages if m.get("role") == "tool"]
        if not results and tools:
            return {"role": "assistant", "content": None, "tool_calls": [
                call("a", "get_trip"), call("b", "get_official_arrival"), call("c", "get_our_prediction")]}
        return {"role": "assistant", "content": json.dumps({"answer": say(results)})}
    return chat_message


net = network()
names = {route["id"]: route["name"] for route in net["routes"]}
chosen = None
for stop in net["stops"][:60]:
    by_route = {}
    for arrival in downtowner.etas(stop["id"]):
        if arrival["minutes"] >= 0 and arrival["bus_id"] is not None:
            by_route.setdefault(arrival["route_id"], []).append(arrival)
    for route_id, arrivals in by_route.items():
        if len(arrivals) >= 2:
            chosen = stop, route_id, sorted(arrivals, key=lambda arrival: arrival["minutes"])
            break
    if chosen:
        break
if chosen is None:
    sys.exit("No stop in the first 60 has two buses of one route coming: run it while more buses are out.")
stop, route_id, arrivals = chosen
mine, after = arrivals[0], arrivals[1]
print(f"now {timezone.localtime():%a %b %d %I:%M %p}: following bus {mine['bus_id']} on {names.get(route_id)} "
      f"to {stop['name']} ({stop['id']}); the feed says {mine['minutes']} min, then bus {after['bus_id']} "
      f"in {after['minutes']} min")

User = get_user_model()
rider, _ = User.objects.get_or_create(username="real-165-rider")
calendar, _ = Calendar.objects.get_or_create(user=rider, ics_url="https://calendar.example.com/real-165.ics")
start = (timezone.now() + dt.timedelta(minutes=50)).replace(second=0, microsecond=0)
event, _ = Event.objects.update_or_create(
    calendar=calendar, uid="real-261-lecture",
    defaults={"title": "Lecture", "start": start, "location": "Watson Center, 60 Sachem Street"},
)
follow = {"route_id": route_id, "route": names.get(route_id, str(route_id)), "board_id": stop["id"],
          "board": stop["name"], "bus_id": mine["bus_id"], "boarded": False}


def honest(results):
    trip, official = results[0], results[1]
    if not official.get("available"):
        return "The feed doesn't list that bus right now."
    text = f"The bus reaches {trip['stop']} at {clock(official['arrival'])}."
    if "next_bus_after_this_one" in official:
        text += f" If you miss it, the next one comes at {clock(official['next_bus_after_this_one']['arrival'])}."
    return text


def made_up(results):
    later = dt.datetime.fromisoformat(results[1]["arrival"]) + dt.timedelta(minutes=7)
    return f"The bus reaches the stop at {clock(later.isoformat())}."


for label, say in (("honest", honest), ("made-up time", made_up)):
    record = TripQuestion.objects.create(
        user=rider, calendar=calendar, event_uid=event.uid, event_start=event.start,
        question="Will I make it?", asked_at=timezone.now(), follow=follow,
    )
    with mock.patch("assistant.agent.openrouter.chat_message", side_effect=scripted_model(say)):
        record = ask.answer_question(record.pk)
    record.refresh_from_db()
    print(f"\n[{label}] status={record.status}")
    print(f"  {'A: ' + record.answer if record.answer else 'reason: ' + record.reason}")
    print(f"  looked up: {record.looked_up}")
