"""Reading an ICS file (#25): the parsing only, with the bytes passed
straight to `ical.parse`, so nothing here touches the network. In its own
file, so it doesn't collide with other pull requests."""

import datetime as dt
from unittest import mock
from urllib.error import URLError
from zoneinfo import ZoneInfo

from django.test import SimpleTestCase

from . import ical

ET = ZoneInfo("America/New_York")
UTC = dt.timezone.utc

# CRLF line endings and the folding of a long line are part of the format.
FIXTURE = (
    b"BEGIN:VCALENDAR\r\n"
    b"VERSION:2.0\r\n"
    b"PRODID:-//Test//EN\r\n"
    b"BEGIN:VEVENT\r\n"
    b"UID:lecture@yale\r\n"
    b"SUMMARY:MGT 656 Lecture\r\n"
    b"DTSTART;TZID=America/New_York:20261120T130000\r\n"
    b"DTEND;TZID=America/New_York:20261120T141500\r\n"
    b"LOCATION:Watson Center\\, Room 202\r\n"
    b"RRULE:FREQ=WEEKLY;COUNT=3\r\n"
    b"END:VEVENT\r\n"
    b"BEGIN:VEVENT\r\n"
    b"UID:office-hours@yale\r\n"
    b"SUMMARY:Office hours with a summary line long enough that it has to be fo\r\n"
    b" lded across two lines the way RFC 5545 asks\r\n"
    b"DTSTART:20261120T223000Z\r\n"
    b"DTEND:20261120T233000Z\r\n"
    b"END:VEVENT\r\n"
    b"BEGIN:VEVENT\r\n"
    b"UID:study-group@yale\r\n"
    b"SUMMARY:Study group\r\n"
    b"DTSTART:20261121T190000\r\n"
    b"DURATION:PT1H\r\n"
    b"END:VEVENT\r\n"
    b"BEGIN:VEVENT\r\n"
    b"UID:recess@yale\r\n"
    b"SUMMARY:Fall recess begins\r\n"
    b"DTSTART;VALUE=DATE:20261121\r\n"
    b"END:VEVENT\r\n"
    b"END:VCALENDAR\r\n"
)

# A fortnight that catches every occurrence the fixture describes.
WINDOW = (dt.datetime(2026, 11, 19, tzinfo=ET), dt.datetime(2026, 12, 5, tzinfo=ET))


def parse(data=FIXTURE, window=WINDOW):
    return ical.parse(data, *window)


class ParseTests(SimpleTestCase):
    def test_the_first_event_with_its_eastern_times_and_escaped_location(self):
        events = parse()
        self.assertEqual(events[0]["uid"], "lecture@yale")
        self.assertEqual(events[0]["title"], "MGT 656 Lecture")
        self.assertEqual(events[0]["start"], dt.datetime(2026, 11, 20, 13, 0, tzinfo=ET))
        self.assertEqual(events[0]["end"], dt.datetime(2026, 11, 20, 14, 15, tzinfo=ET))
        self.assertEqual(events[0]["location"], "Watson Center, Room 202")

    def test_a_repeat_becomes_one_row_per_occurrence_with_the_same_uid(self):
        events = [event for event in parse() if event["uid"] == "lecture@yale"]
        self.assertEqual([event["start"] for event in events], [
            dt.datetime(2026, 11, 20, 18, 0, tzinfo=UTC),
            dt.datetime(2026, 11, 27, 18, 0, tzinfo=UTC),
            dt.datetime(2026, 12, 4, 18, 0, tzinfo=UTC),
        ])

    def test_every_stored_datetime_is_time_zone_aware(self):
        for event in parse():
            self.assertIsNotNone(event["start"].tzinfo)
            self.assertIsNotNone(event["end"].tzinfo)

    def test_a_folded_line_is_read_as_one(self):
        events = [event for event in parse() if event["uid"] == "office-hours@yale"]
        self.assertEqual(
            events[0]["title"],
            "Office hours with a summary line long enough that it has to be folded across two lines the way RFC 5545 asks",
        )
        self.assertEqual(events[0]["start"], dt.datetime(2026, 11, 20, 22, 30, tzinfo=UTC))

    def test_a_duration_becomes_an_end_and_a_floating_time_is_eastern(self):
        events = [event for event in parse() if event["uid"] == "study-group@yale"]
        self.assertEqual(events[0]["start"], dt.datetime(2026, 11, 21, 19, 0, tzinfo=ET))
        self.assertEqual(events[0]["end"], dt.datetime(2026, 11, 21, 20, 0, tzinfo=ET))

    def test_an_all_day_event_is_midnight_eastern(self):
        events = [event for event in parse() if event["uid"] == "recess@yale"]
        self.assertEqual(events[0]["start"], dt.datetime(2026, 11, 21, tzinfo=ET))

    def test_events_come_back_soonest_first(self):
        self.assertEqual([event["start"] for event in parse()], sorted(event["start"] for event in parse()))

    def test_an_unreadable_file_raises(self):
        with self.assertRaises(ical.CalendarUnavailable):
            parse(b"<html><body>not a calendar</body></html>")

    def test_a_missing_start_drops_one_event_and_keeps_the_rest(self):
        broken = FIXTURE.replace(b"DTSTART;TZID=America/New_York:20261120T130000\r\n", b"")
        events = parse(broken)
        # Soonest first: the recess's midnight Eastern beats the 7 PM study group.
        self.assertEqual([event["uid"] for event in events], ["office-hours@yale", "recess@yale", "study-group@yale"])

    def test_events_outside_the_window_are_left_out(self):
        # The weekly lecture's second occurrence, and nothing else, falls in this window.
        events = parse(
            FIXTURE,
            (dt.datetime(2026, 11, 26, tzinfo=ET), dt.datetime(2026, 11, 28, tzinfo=ET)),
        )
        self.assertEqual([event["uid"] for event in events], ["lecture@yale"])


def vevent(*lines):
    return b"BEGIN:VEVENT\r\n" + b"".join(line + b"\r\n" for line in lines) + b"END:VEVENT\r\n"


def vcalendar(*events):
    return b"BEGIN:VCALENDAR\r\nVERSION:2.0\r\nPRODID:-//Test//EN\r\n" + b"".join(events) + b"END:VCALENDAR\r\n"


# A calendar like the ones Google keeps (#220): years of events, and a week we
# import, Tuesday Dec 1 to Tuesday Dec 8, 2026.
WEEK = (dt.datetime(2026, 12, 1, tzinfo=ET), dt.datetime(2026, 12, 8, tzinfo=ET))
LONG_AGO = vevent(
    b"UID:old@yale", b"SUMMARY:September office hours",
    b"DTSTART;TZID=America/New_Yo\r\n rk:20260903T100000",  # folded mid-line
    b"DTEND;TZID=America/New_York:20260903T110000",
)
NEXT_YEAR = vevent(
    b"UID:later@yale", b"SUMMARY:Spring term starts",
    b"DTSTART;TZID=America/New_York:20270120T090000", b"DTEND;TZID=America/New_York:20270120T100000",
)
SEMINAR = vevent(  # weekly since September, so its DTSTART is long before the week
    b"UID:seminar@yale", b"SUMMARY:Seminar",
    b"DTSTART;TZID=America/New_York:20260901T160000", b"DTEND;TZID=America/New_York:20260901T171500",
    b"RRULE:FREQ=WEEKLY",
)
LAST_YEARS_CLASS = vevent(
    b"UID:ended@yale", b"SUMMARY:Last fall's class",
    b"DTSTART;TZID=America/New_York:20250902T090000", b"DTEND;TZID=America/New_York:20250902T101500",
    b"RRULE:FREQ=WEEKLY;UNTIL=20251216T045959Z",
)
MOVED_OUT = (  # a weekly meeting whose Dec 2 meeting moved to Dec 16, out of the week
    vevent(
        b"UID:moved-out@yale", b"SUMMARY:Team meeting",
        b"DTSTART;TZID=America/New_York:20260902T110000", b"DTEND;TZID=America/New_York:20260902T120000",
        b"RRULE:FREQ=WEEKLY",
    ),
    vevent(
        b"UID:moved-out@yale", b"SUMMARY:Team meeting",
        b"RECURRENCE-ID;TZID=America/New_York:20261202T110000",
        b"DTSTART;TZID=America/New_York:20261216T110000", b"DTEND;TZID=America/New_York:20261216T120000",
    ),
)
MOVED_IN = (  # a series that ended in October, but one meeting moved into the week
    vevent(
        b"UID:moved-in@yale", b"SUMMARY:Reading group",
        b"DTSTART;TZID=America/New_York:20260903T130000", b"DTEND;TZID=America/New_York:20260903T140000",
        b"RRULE:FREQ=WEEKLY;UNTIL=20261015T235959Z",
    ),
    vevent(
        b"UID:moved-in@yale", b"SUMMARY:Reading group",
        b"RECURRENCE-ID;TZID=America/New_York:20261001T130000",
        b"DTSTART;TZID=America/New_York:20261203T130000", b"DTEND;TZID=America/New_York:20261203T140000",
    ),
)
TERM = vevent(  # one event spanning the whole term, and so the week
    b"UID:term@yale", b"SUMMARY:Fall term", b"DTSTART;VALUE=DATE:20260831", b"DTEND;VALUE=DATE:20261219",
)
RETREAT = vevent(  # said by a duration that runs into the week
    b"UID:retreat@yale", b"SUMMARY:Retreat", b"DTSTART;TZID=America/New_York:20261120T090000", b"DURATION:P15D",
)
SHORT_CALL = vevent(  # and one that doesn't
    b"UID:call@yale", b"SUMMARY:Call", b"DTSTART;TZID=America/New_York:20261101T090000", b"DURATION:PT1H",
)
GOOGLE_LIKE = vcalendar(
    LONG_AGO, NEXT_YEAR, SEMINAR, LAST_YEARS_CLASS, *MOVED_OUT, *MOVED_IN, TERM, RETREAT, SHORT_CALL,
)


def unfiltered(data, window):
    """What parse read before #220: the whole file, every event."""
    with mock.patch.object(ical, "_near_window", side_effect=lambda data, *_: data):
        return ical.parse(data, *window)


class NearWindowTests(SimpleTestCase):
    """Before reading the file, the events that can't reach the window are
    left out (#220): a real Google Calendar of 5,027 events took longer to
    read than Render gives a page. Reading the rest must give exactly what
    reading everything gave."""

    def test_events_that_cant_reach_the_week_are_left_out(self):
        kept = ical._near_window(GOOGLE_LIKE, *WEEK)
        for uid in (b"old@yale", b"later@yale", b"ended@yale", b"call@yale"):
            self.assertNotIn(uid, kept)
        for uid in (b"seminar@yale", b"moved-out@yale", b"term@yale", b"retreat@yale"):
            self.assertIn(uid, kept)
        # The reading group's ended series is left out, its moved meeting kept.
        self.assertEqual(kept.count(b"UID:moved-in@yale"), 1)
        self.assertIn(b"RECURRENCE-ID;TZID=America/New_York:20261001T130000", kept)

    def test_the_week_reads_as_before(self):
        events = parse(GOOGLE_LIKE, WEEK)
        self.assertEqual(
            [(event["uid"], event["start"]) for event in events],
            [
                ("term@yale", dt.datetime(2026, 8, 31, tzinfo=ET)),
                ("retreat@yale", dt.datetime(2026, 11, 20, 9, 0, tzinfo=ET)),
                ("seminar@yale", dt.datetime(2026, 12, 1, 16, 0, tzinfo=ET)),
                # Reading group: its series ended in October, but this meeting moved here.
                ("moved-in@yale", dt.datetime(2026, 12, 3, 13, 0, tzinfo=ET)),
                # No team meeting: Wednesday's moved out of the week.
            ],
        )
        self.assertEqual(events, unfiltered(GOOGLE_LIKE, WEEK))

    def test_every_window_reads_the_same_with_or_without_leaving_events_out(self):
        # Windows every 9 days, so they start on every weekday, from Aug 2025
        # to Mar 2027, over this file and the one above, and with plain line
        # endings instead of the format's CRLF.
        for data in (GOOGLE_LIKE, FIXTURE, GOOGLE_LIKE.replace(b"\r\n", b"\n")):
            day = dt.datetime(2025, 8, 1, 9, tzinfo=ET)
            while day < dt.datetime(2027, 3, 1, tzinfo=ET):
                window = (day, day + dt.timedelta(days=7))
                with self.subTest(window=day.date(), lines=b"\r\n" in data):
                    self.assertEqual(parse(data, window), unfiltered(data, window))
                day += dt.timedelta(days=9)

    def test_an_event_whose_dates_cant_be_read_is_left_for_the_parser(self):
        odd = vevent(b"UID:odd@yale", b"SUMMARY:Odd", b"DTSTART:sometime in 2019")
        # It started a month before the week, and might run into it.
        unsure = vevent(
            b"UID:unsure@yale", b"SUMMARY:Unsure",
            b"DTSTART;TZID=America/New_York:20261101T090000", b"DTEND;TZID=America/New_York:when it's done",
        )
        kept = ical._near_window(vcalendar(odd, unsure, LONG_AGO), *WEEK)
        self.assertIn(b"odd@yale", kept)
        self.assertIn(b"unsure@yale", kept)
        self.assertNotIn(b"old@yale", kept)

    def test_a_years_long_calendar_shrinks_to_what_reaches_the_week(self):
        years = [
            vevent(
                b"UID:day-%d@yale" % n, b"SUMMARY:Something",
                b"DTSTART:%sT150000Z" % (dt.date(2020, 1, 1) + dt.timedelta(days=n)).strftime("%Y%m%d").encode(),
                b"DTEND:%sT160000Z" % (dt.date(2020, 1, 1) + dt.timedelta(days=n)).strftime("%Y%m%d").encode(),
            )
            for n in range(2600)  # one a day, Jan 2020 to Feb 2027
        ]
        kept = ical._near_window(vcalendar(*years, SEMINAR), *WEEK)
        # The days Dec 1 to 8, NEAR's two days either side, and the seminar.
        self.assertEqual(kept.count(b"BEGIN:VEVENT"), 8 + 2 + 2 + 1)
        self.assertIn(b"seminar@yale", kept)

    def test_text_that_isnt_bytes_is_read_whole(self):
        self.assertEqual(ical._near_window("BEGIN:VCALENDAR", *WEEK), "BEGIN:VCALENDAR")


class FetchTests(SimpleTestCase):
    def answer(self, data=FIXTURE):
        response = mock.MagicMock()
        response.__enter__.return_value = response
        response.read.return_value = data
        return mock.Mock(return_value=response)

    def test_the_file_comes_back_with_a_timeout(self):
        with mock.patch("calendars.ical.urlopen", new_callable=self.answer) as urlopen:
            self.assertEqual(ical.fetch("https://example.com/calendar.ics"), FIXTURE)
        self.assertEqual(urlopen.call_args.kwargs["timeout"], ical.TIMEOUT)

    def test_a_server_that_doesnt_answer_raises(self):
        with mock.patch("calendars.ical.urlopen", side_effect=URLError("down")):
            with self.assertRaises(ical.CalendarUnavailable):
                ical.fetch("https://example.com/calendar.ics")

    def test_only_web_addresses_are_fetched(self):
        # The server fetches what riders paste (#215): another scheme would
        # have urllib read a file:// path outright.
        for url in ("file:///etc/hosts", "ftp://example.com/calendar.ics", "webcal://example.com/calendar.ics"):
            with self.subTest(url=url):
                with self.assertRaises(ical.CalendarUnavailable):
                    ical.fetch(url)

    def test_a_host_resolving_off_the_public_internet_is_refused(self):
        # No DNS is consulted: the guard's idea of the host's addresses is
        # patched, and a loopback or office-network answer is refused before
        # anything is opened (#215).
        info = [(2, 1, 6, "", ("127.0.0.1", 0)), (2, 1, 6, "", ("10.0.0.5", 0))]
        with mock.patch("calendars.ical.socket.getaddrinfo", return_value=info):
            with self.assertRaises(ical.CalendarUnavailable):
                ical.urlopen("https://calendar.example.com/calendar.ics")

    def test_a_host_that_doesnt_resolve_is_unreachable(self):
        with mock.patch("calendars.ical.socket.getaddrinfo", side_effect=OSError("no DNS")):
            with self.assertRaises(ical.CalendarUnavailable):
                ical.fetch("https://calendar.example.com/calendar.ics")

    def test_a_public_host_passes_the_guard_to_the_opener(self):
        info = [(2, 1, 6, "", ("140.82.121.4", 0))]
        with mock.patch("calendars.ical.socket.getaddrinfo", return_value=info):
            with mock.patch("calendars.ical._opener") as opener:
                ical.urlopen("https://calendar.example.com/calendar.ics", timeout=ical.TIMEOUT)
        opener.open.assert_called_once_with("https://calendar.example.com/calendar.ics", timeout=ical.TIMEOUT)

    def test_a_redirect_off_the_web_is_not_followed(self):
        handler = ical._WebRedirects()
        with self.assertRaises(ical.CalendarUnavailable):
            handler.redirect_request(mock.Mock(), mock.Mock(), 302, "Found", {}, "file:///etc/hosts")
        try:  # a web redirect is left to urllib's own handler
            handler.redirect_request(mock.Mock(), mock.Mock(), 302, "Found", {}, "https://example.com/b.ics")
        except ical.CalendarUnavailable:
            self.fail("a web redirect should be followed")
        except Exception:
            pass  # urllib's handler may mind the mock request; that's its business
