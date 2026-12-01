"""Fetch and read a rider's ICS calendar (#25).

The server fetches the address the rider pasted — no Google sign-in — and
reads it with icalendar, which handles the folding, escaping and time zones of
the iCalendar format, and recurring-ical-events, which expands the repeats
(class schedules repeat weekly). Floating times, the ones with no time zone in
the file, are read as Eastern: that's where our riders are.

Tests never reach the network: they patch `calendars.ical.urlopen`, the same
way transit patches the Downtowner feed, or pass the file's bytes straight to
`parse`.
"""

import datetime as dt
import ipaddress
import re
import socket
from urllib.parse import urlparse
from urllib.request import HTTPRedirectHandler, build_opener
from uuid import uuid4
from zoneinfo import ZoneInfo

import icalendar
import recurring_ical_events

ET = ZoneInfo("America/New_York")
TIMEOUT = 5  # seconds, the same as the other outside calls
WINDOW_DAYS = 7  # imported ahead; the when-to-leave page looks at 24 hours
SCHEMES = ("http", "https")  # what a calendar address may use (#215)


class CalendarUnavailable(Exception):
    """The calendar's server didn't answer, or what it sent isn't a calendar."""


class _WebRedirects(HTTPRedirectHandler):
    """A redirect is followed only to another web address (#215): urllib
    would otherwise chase a Location header to file://, or back into the
    network the server sits on."""

    def redirect_request(self, req, fp, code, msg, headers, newurl):
        if urlparse(newurl).scheme.lower() not in SCHEMES:
            raise CalendarUnavailable("that address redirects somewhere we can't follow")
        return super().redirect_request(req, fp, code, msg, headers, newurl)


_opener = build_opener(_WebRedirects())


def urlopen(url, timeout=TIMEOUT):
    """The calendar at the address, opened only where it's safe (#215): the
    server fetches what riders paste, so the address must be a web one whose
    host resolves on the public internet — no other scheme, no loopback, no
    office network. Tests patch this the same way transit patches the feed."""
    scheme = urlparse(url).scheme.lower()
    if scheme not in SCHEMES:
        raise CalendarUnavailable(f"only {' and '.join(SCHEMES)} addresses are fetched, not {scheme or 'that'}")
    host = urlparse(url).hostname
    if not host:
        raise CalendarUnavailable("that address has no host in it")
    try:
        addresses = {info[4][0] for info in socket.getaddrinfo(host, None)}
    except OSError:
        raise CalendarUnavailable(f"we couldn't look up {host}") from None
    for address in addresses:
        if not ipaddress.ip_address(address).is_global:
            raise CalendarUnavailable(f"{host} is not a public address, so we won't fetch it")
    return _opener.open(url, timeout=timeout)


def fetch(url):
    """The calendar file at the address, or CalendarUnavailable."""
    try:
        with urlopen(url, timeout=TIMEOUT) as response:
            return response.read()
    except Exception as error:
        raise CalendarUnavailable(f"We couldn't reach that address ({error}).") from error


def parse(data, window_start, window_end):
    """The events in the file between two aware datetimes, soonest first:
    [{"uid", "title", "start", "end", "location"}], datetimes aware."""
    try:
        calendar = icalendar.Calendar.from_ical(_near_window(data, window_start, window_end))
        # One event without a start would break the expansion for all of them.
        calendar.subcomponents = [
            part for part in calendar.subcomponents
            if part.name != "VEVENT" or part.get("DTSTART") is not None
        ]
        occurrences = recurring_ical_events.of(calendar).between(window_start, window_end)
    except ValueError as error:
        # icalendar raises ValueError for a file it can't read; that covers
        # HTML error pages and other answers that aren't calendars.
        raise CalendarUnavailable("That address doesn't serve a calendar we can read.") from error

    events = []
    for occurrence in occurrences:
        try:
            start = _aware(occurrence["DTSTART"].dt)
        except (KeyError, ValueError, TypeError):
            continue  # one malformed event shouldn't lose the rest
        events.append({
            "uid": _uid(occurrence),
            "title": str(occurrence.get("SUMMARY") or "Untitled event")[:200],
            "start": start,
            "end": _aware(occurrence["DTEND"].dt) if occurrence.get("DTEND") else _end_from_duration(occurrence, start),
            "location": str(occurrence.get("LOCATION") or "")[:300],
        })
    events.sort(key=lambda event: event["start"])
    return events


# Reading a whole calendar is slow: a Google Calendar keeps every event the
# rider has ever had, and a real one is 2.3 MB with 5,027 events, 45 of them
# in the week we import (#220). Reading all of it took 6 to 10 seconds on a
# laptop, and Render's free plan is several times slower, so connecting it
# never finished. Before icalendar reads the file, the events that can't
# reach the window are left out, at the text level. Each event is kept or
# left out whole, exactly as written, so what's kept reads as before.
_EVENT = re.compile(
    rb"^BEGIN:VEVENT[ \t\r]*\n.*?^END:VEVENT[ \t\r]*(?:\n|\Z)", re.MULTILINE | re.DOTALL | re.IGNORECASE
)
_BEGIN = re.compile(rb"^BEGIN:VEVENT", re.MULTILINE | re.IGNORECASE)
_FOLD = re.compile(rb"\r?\n[ \t]")  # a long line continues on the next, after one space or tab
NEAR = dt.timedelta(days=2)  # slack around the window: only the dates are compared, not times or zones


def _property(name):
    """One property's line in an unfolded event: its parameters (a quoted one
    may hold a colon, like some Outlook time zone names), then its value."""
    return re.compile(rb"^" + name + rb'((?:;(?:"[^"\r\n]*"|[^:;"\r\n])*)*):([^\r\n]*)', re.MULTILINE | re.IGNORECASE)


_DTSTART, _DTEND, _DURATION, _RRULE, _RDATE, _RECURRENCE_ID = (
    _property(name) for name in (b"DTSTART", b"DTEND", b"DURATION", b"RRULE", b"RDATE", b"RECURRENCE-ID")
)
_YYYYMMDD = re.compile(rb"(\d{4})(\d{2})(\d{2})")
_UNTIL = re.compile(rb"(?:^|;)UNTIL=(\d{4})(\d{2})(\d{2})", re.IGNORECASE)
_LENGTH = re.compile(rb"\+?P(?:(\d+)W)?(?:(\d+)D)?(?:T(?:(\d+)H)?(?:(\d+)M)?(?:(\d+)S)?)?")


def _near_window(data, window_start, window_end):
    """The file without the events that can't reach the window (#220).

    Left out: an event that ends before the window or starts after it, and a
    repeating event that stopped repeating before it (its rule's UNTIL) or
    starts after it. Kept: a repeating event still running, whose DTSTART is
    its first occurrence, often months back; one moved occurrence (it has a
    RECURRENCE-ID) when the time it replaces or the time it moved to is near
    the window; and anything whose dates can't be read from the text, for
    icalendar to decide. A moved occurrence reads the same without its
    series, so a series that ended is left out even when one of its
    occurrences moved into the window. Dates are compared with NEAR to
    spare, so time zones never matter.
    """
    if not isinstance(data, bytes):
        return data
    first, last = window_start.date() - NEAR, window_end.date() + NEAR
    try:
        pieces, position = [], 0
        for match in _EVENT.finditer(data):
            if not _reaches(_FOLD.sub(b"", match.group()), first, last):
                pieces.append(data[position : match.start()])
                position = match.end()
        pieces.append(data[position:])
        return b"".join(pieces)
    except (ValueError, OverflowError):
        return data  # a date we misread: read the whole file, as before


def _reaches(event, first, last):
    """Whether one event, its folded lines joined, can have an occurrence
    between the dates first and last, or might: True when unsure."""
    start = _date(_DTSTART, event)
    if start is None or _RDATE.search(event) or len(_BEGIN.findall(event)) > 1:
        return True  # its dates can't be told from the text: icalendar decides, as before
    rules = [match.group(2) for match in _RRULE.finditer(event)]
    moved = _RECURRENCE_ID.search(event)
    if moved:
        if rules or b"RANGE=" in moved.group(1).upper():
            return True  # it changes a run of occurrences, not just one
        replaces = _date(_RECURRENCE_ID, event)
        if replaces is None or first <= replaces <= last:
            return True  # it replaces an occurrence in the window, wherever it moved it
        # Otherwise it is one occurrence at its own time, like a one-off event.
    if start > last:
        return False  # it starts after the window, and so does every repeat
    lasts = _length(event, start)
    if lasts is None:
        return True  # it starts by the window's end, and we can't tell how long it lasts
    if rules:
        untils = [_until(rule) for rule in rules]
        return not (all(until is not None for until in untils) and max(untils) + lasts < first)
    return start + lasts >= first


def _date(pattern, event):
    """The date the property's value starts with, or None when the event has
    no such property or its value isn't a date we can read."""
    match = pattern.search(event)
    return _to_date(_YYYYMMDD.match(match.group(2).strip())) if match else None


def _until(rule):
    """The date a repeat rule stops at, or None when it has no UNTIL."""
    return _to_date(_UNTIL.search(rule))


def _to_date(match):
    if match is None:
        return None
    try:
        return dt.date(*(int(part) for part in match.groups()))
    except ValueError:
        return None


def _length(event, start):
    """How many days an occurrence can run past its start date: from DTEND,
    or a DURATION rounded up to whole days, or none for an event with neither
    (it lasts a day at most). None when it says but we can't read it."""
    if _DTEND.search(event):
        end = _date(_DTEND, event)
        return None if end is None else max(end - start, dt.timedelta(0))
    duration = _DURATION.search(event)
    if duration is None:
        return dt.timedelta(0)
    parts = _LENGTH.fullmatch(duration.group(2).strip())
    if parts is None:
        return None
    weeks, days, hours, minutes, seconds = (int(part or 0) for part in parts.groups())
    within = dt.timedelta(hours=hours, minutes=minutes, seconds=seconds)
    return dt.timedelta(weeks=weeks, days=days + within.days + (1 if within.seconds else 0))


def _aware(value):
    """Anything the file calls a time, as an aware datetime: a plain date is
    an all-day event and becomes midnight Eastern, a floating time is Eastern,
    and UTC and named zones stay as they are."""
    if isinstance(value, dt.date) and not isinstance(value, dt.datetime):
        value = dt.datetime.combine(value, dt.time())
    if value.tzinfo is None:
        value = value.replace(tzinfo=ET)
    return value


def _end_from_duration(occurrence, start):
    """An event may say how long it lasts instead of when it ends."""
    duration = occurrence.get("DURATION")
    if duration is None:
        return None
    try:
        return start + duration.dt
    except TypeError:
        return None


def _uid(occurrence):
    """The event's UID, or a fresh one when the file left it out, so two
    events without UIDs never claim the same row."""
    uid = str(occurrence.get("UID") or "").strip()
    return uid or f"generated-{uuid4().hex}"
