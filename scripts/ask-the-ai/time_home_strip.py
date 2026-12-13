"""Real-data check for #266: the home page's way to the AI, for a rider with a full calendar.

The strip reads only the database (the feed is mocked to fail if it's read), so this times the home
page for a rider with 34 events in the next two hours, located the way calendars write them: a Zoom
link and a street address (neither is a Yale building), then Evans Hall, Sterling and Watson Center.
It prints the strip, which should name the office hours at Evans Hall, and 20 load times.

It writes a rider named time-266-rider to your local development database (never point it at
staging or production):

    DJANGO_DEBUG=1 .venv/bin/python manage.py migrate
    DJANGO_DEBUG=1 .venv/bin/python scripts/ask-the-ai/time_home_strip.py
"""
import datetime as dt
import os
import pathlib
import sys
import time
from unittest import mock

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parents[2]))
os.environ.setdefault("DJANGO_SETTINGS_MODULE", "config.settings")
import django  # noqa: E402

django.setup()
from django.contrib.auth import get_user_model  # noqa: E402
from django.test import Client  # noqa: E402
from django.test.utils import setup_test_environment  # noqa: E402
from django.utils import timezone  # noqa: E402

from calendars.models import Calendar, Event  # noqa: E402
from places.models import Place  # noqa: E402

setup_test_environment()
rider, _ = get_user_model().objects.get_or_create(username="time-266-rider")
Place.objects.update_or_create(user=rider, is_home=True, defaults={"name": "Home", "lat": 41.30589, "lon": -72.93105})
cal, _ = Calendar.objects.get_or_create(user=rider, is_demo=False, defaults={"ics_url": "https://calendar.example.com/t266.ics"})
Event.objects.filter(calendar=cal).delete()
now = timezone.now()
# What Google, Apple and Outlook put in LOCATION, soonest first: the first two match no building.
for i, (title, where) in enumerate([
    ("Core nonprofit video", "https://yale.zoom.us/j/123456789"),
    ("Dinner", "986 Chapel St, New Haven, CT 06510, USA"),
    ("Office hours", "Evans Hall, 165 Whitney Ave, New Haven, CT 06511, United States"),
    ("Seminar", "Sterling Memorial Library"),
    *[(f"Class {n}", "Watson Center, 60 Sachem Street") for n in range(30)],
]):
    Event.objects.create(calendar=cal, uid=f"t266-{i}", title=title, location=where, start=now + dt.timedelta(minutes=10 + 3 * i))
client = Client()
client.force_login(rider)
times = []
with mock.patch("transit.downtowner._get", side_effect=AssertionError("the home page read the feed")):
    for _ in range(20):
        began = time.perf_counter()
        response = client.get("/")
        times.append(time.perf_counter() - began)
html = response.content.decode()
start = html.find('class="home-ask')
print("status", response.status_code)
print("strip:", " ".join(html[start:html.find("</a>", start)].split()) if start >= 0 else None)
times.sort()
print(f"home page, 20 loads: median {times[10]*1000:.0f} ms, slowest {times[-1]*1000:.0f} ms")
