"""Tests for the trip watch (#29). The live feed, the LLM and the push service
are mocked: nothing here reaches the network."""

import datetime as dt
import json
import threading
from unittest import mock

from django.contrib.auth import get_user_model
from django.core.cache import cache
from django.core.exceptions import ImproperlyConfigured
from django.test import TestCase, override_settings
from django.urls import reverse
from django.utils import timezone

from assistant.decide import DONT_NOTIFY, NO_LATER_BUS, Decision
from calendars import plans
from calendars.models import Calendar, Event
from crowding.models import CrowdReport
from history.models import Calibration
from history.predictions import countdown_bucket
from jobs.registry import all_jobs
from places.models import Place
from transit import trips as transit_trips
from transit.downtowner import FeedUnavailable

from . import trips
from .models import PushSubscription, TripNotification
from .tests import AUTH, KEYS, P256DH, push_error

User = get_user_model()

START = dt.datetime(2026, 11, 20, 14, 45, tzinfo=dt.timezone.utc)  # a run at 9:45 AM Eastern
WALK = 5  # minutes from Home to the stop
BLUE = {"id": 1, "name": "Blue", "label": "Blue", "color": "00356b", "path": []}  # as network() gives routes
NETWORK = {"stops": [], "routes": [BLUE]}
SET_UP = {**KEYS, "OPENROUTER_API_KEY": "test-openrouter-key"}


class FakeTime:
    """The watch's clock: it moves only when the watch sleeps."""

    def __init__(self, start):
        self.now = start
        self.slept = []

    def __call__(self):
        return self.now

    def sleep(self, seconds):
        self.slept.append(seconds)
        self.now += dt.timedelta(seconds=seconds)


def a_plan(event, home, **kwargs):
    """What plan_event gives for every event here: board the Blue route at
    Grove St, a 5-minute walk from Home."""
    ride = transit_trips.Plan(
        board_at={"id": 10, "name": "Grove St", "lat": 41.3127, "lon": -72.9279, "routes": [1]},
        get_off_at={"id": 20, "name": "Science Hill", "lat": 41.3160, "lon": -72.9220, "routes": [1]},
        walk_to_stop=WALK, walk_from_stop=3, walk_all_the_way=30,
    )
    building = {"name": "Watson Center", "lat": 41.3156, "lon": -72.9238}
    return plans.EventPlan(event=event, building=building, plan=ride, route_names=["Blue"])


class Bus:
    """The feed's countdown for the Blue bus at Grove St: when it reaches the
    stop, which a test can move."""

    def __init__(self, clock, arrives):
        self.clock, self.arrives = clock, arrives

    def etas(self, stop_id):
        minutes = round((self.arrives - self.clock()).total_seconds() / 60)
        return [{"route_id": 1, "bus_id": 7, "bus_name": "#7", "minutes": minutes}] if minutes >= 0 else []


def inline(target, user):
    """Stands in for trips._in_background in the connect-page tests: the first
    check runs at once, in the test's thread and database connection."""
    trips.first_check(user)


class Agent:
    """Stands in for the LLM agent: notify 5 minutes before the time to leave,
    by the feed's countdown, as the real one would be asked to."""

    def __init__(self):
        self.asked = []

    def __call__(self, request, data, now):
        self.asked.append(now)
        minutes = data.official_minutes(request)
        if minutes is None:
            return DONT_NOTIFY
        leave_by = now + dt.timedelta(minutes=minutes - request.walking_minutes)
        return Decision(
            notify=True, notify_at=max(leave_by - dt.timedelta(minutes=5), now),
            message=f"The Blue bus reaches Grove St in {minutes} minutes. Leave by {leave_by:%H:%M}.",
        )


@override_settings(**SET_UP)
@mock.patch("notifications.push.webpush")
@mock.patch.object(trips.plans, "plan_event", side_effect=a_plan)
@mock.patch.object(trips, "network", return_value=NETWORK)
class WatchTests(TestCase):
    def setUp(self):
        cache.clear()  # no countdown corrections another test left cached (history.stored_corrections)
        self.rider = User.objects.create_user("rider-one", password="not-a-real-one")
        Place.objects.create(user=self.rider, name="Home", lat=41.31, lon=-72.93, is_home=True)
        self.calendar = Calendar.objects.create(user=self.rider, ics_url="https://calendar.example.com/a.ics")
        PushSubscription.objects.create(
            user=self.rider, endpoint="https://fcm.googleapis.com/fcm/send/abc", p256dh=P256DH, auth=AUTH
        )
        self.clock = FakeTime(START)
        self.agent = Agent()

    def lecture(self, minutes_away=40, uid="econ-101"):
        return Event.objects.create(
            calendar=self.calendar, uid=uid, title="Econ 101",
            start=START + dt.timedelta(minutes=minutes_away), location="Watson Center",
        )

    def watch(self, bus):
        with mock.patch.object(trips.downtowner, "etas", side_effect=bus.etas):
            return trips.watch(clock=self.clock, sleep=self.clock.sleep, decide=self.agent)

    def test_nothing_coming_up_ends_the_run_at_once(self, network, plan_event, webpush):
        Event.objects.create(  # three hours out: the next runs' business
            calendar=self.calendar, uid="later", title="Later", start=START + dt.timedelta(hours=3)
        )
        summary = self.watch(Bus(self.clock, START))
        self.assertEqual(summary, "No trips in the next 2 hours with notifications on")
        self.assertEqual(self.clock.slept, [])
        self.assertEqual(self.agent.asked, [])
        network.assert_not_called()  # it never even reads the feed

    def test_riders_without_notifications_on_have_no_trips(self, network, plan_event, webpush):
        PushSubscription.objects.all().delete()
        self.lecture()
        with self.assertNumQueries(1):
            self.assertEqual(trips.load_trips(START), [])

    def test_a_trip_gets_one_notification_at_the_time_the_agent_picks(self, network, plan_event, webpush):
        self.lecture(minutes_away=40)  # 10:25 AM: the bus at 10:10, so leave by 10:05
        summary = self.watch(Bus(self.clock, arrives=START + dt.timedelta(minutes=25)))

        webpush.assert_called_once()
        payload = json.loads(webpush.call_args.kwargs["data"])
        self.assertEqual(payload["title"], "Econ 101")
        self.assertIn("Leave by 15:05", payload["body"])
        self.assertEqual(payload["url"], reverse("when-to-leave"))
        sent = TripNotification.objects.get()
        self.assertEqual(sent.sent_at, START + dt.timedelta(minutes=15))  # 5 minutes before leaving
        self.assertEqual((sent.sequence, sent.devices), (0, 1))
        self.assertEqual(sent.leave_by, START + dt.timedelta(minutes=20))
        self.assertIn("1 notification(s) sent", summary)

    def test_the_alert_records_the_bus_it_was_about(self, network, plan_event, webpush):
        """#162: the facts the nightly scoring needs go on the record as the
        alert goes out — the route and stop its bus was due at, and when the
        rider was planned to be there — so the job can check the recorded
        history later without re-planning the trip against the live feed."""
        self.lecture(minutes_away=40)
        self.watch(Bus(self.clock, arrives=START + dt.timedelta(minutes=25)))

        sent = TripNotification.objects.get()
        self.assertEqual(
            (sent.route_id, sent.route_name, sent.stop_id, sent.stop_name),
            (1, "Blue", 10, "Grove St"),
        )
        self.assertEqual(sent.planned_arrival, sent.leave_by + dt.timedelta(minutes=WALK))

    def test_the_alert_records_when_its_bus_was_due(self, network, plan_event, webpush):
        """#212: the watch also records when the bus it named was predicted
        to reach the stop — 25 minutes past the first check here, exactly
        when the feed's bus arrives — so the scoring checks the alert on the
        bus it named, not on the first bus to arrive after the time to
        leave."""
        self.lecture(minutes_away=40)
        self.watch(Bus(self.clock, arrives=START + dt.timedelta(minutes=25)))

        sent = TripNotification.objects.get()
        self.assertEqual(sent.bus_due, START + dt.timedelta(minutes=25))

    def test_a_delay_of_5_minutes_or_more_sends_one_more(self, network, plan_event, webpush):
        self.lecture(minutes_away=60)
        bus = Bus(self.clock, arrives=START + dt.timedelta(minutes=30))

        def running_late(stop_id):
            if self.clock() >= START + dt.timedelta(minutes=22):
                bus.arrives = START + dt.timedelta(minutes=37)  # 7 minutes late now
            return bus.etas(stop_id)

        with mock.patch.object(trips.downtowner, "etas", side_effect=running_late):
            trips.watch(clock=self.clock, sleep=self.clock.sleep, decide=self.agent)

        sent = list(TripNotification.objects.order_by("sequence"))
        self.assertEqual([notification.sequence for notification in sent], [0, 1])
        self.assertEqual(sent[1].leave_by - sent[0].leave_by, dt.timedelta(minutes=7))
        self.assertEqual(webpush.call_count, 2)

    def test_a_smaller_change_sends_nothing_more(self, network, plan_event, webpush):
        self.lecture(minutes_away=60)
        bus = Bus(self.clock, arrives=START + dt.timedelta(minutes=30))

        def a_little_late(stop_id):
            if self.clock() >= START + dt.timedelta(minutes=22):
                bus.arrives = START + dt.timedelta(minutes=33)
            return bus.etas(stop_id)

        with mock.patch.object(trips.downtowner, "etas", side_effect=a_little_late):
            trips.watch(clock=self.clock, sleep=self.clock.sleep, decide=self.agent)

        self.assertEqual(TripNotification.objects.count(), 1)
        webpush.assert_called_once()

    def test_a_rerun_never_sends_one_twice(self, network, plan_event, webpush):
        self.lecture(minutes_away=40)
        self.watch(Bus(self.clock, arrives=START + dt.timedelta(minutes=25)))
        self.clock.now = START + dt.timedelta(minutes=16)  # rerun just after it went out
        self.watch(Bus(self.clock, arrives=START + dt.timedelta(minutes=25)))
        self.assertEqual(TripNotification.objects.count(), 1)
        webpush.assert_called_once()

    def test_overlapping_runs_send_it_once(self, network, plan_event, webpush):
        self.lecture(minutes_away=40)
        first, second = trips.load_trips(START), trips.load_trips(START)  # loaded before either sends
        decision = Decision(notify=True, notify_at=START, message="Leave now for the Blue bus.")
        for run in (first, second):
            run[0].decision, run[0].decided_on = decision, START + dt.timedelta(minutes=5)
        self.assertEqual(trips.send_due(first, START), 1)
        self.assertEqual(trips.send_due(second, START), 0)  # the record was taken: it stands down
        webpush.assert_called_once()
        self.assertEqual(second[0].sent, [START + dt.timedelta(minutes=5)])  # and caught up

    def test_a_notification_no_device_received_is_tried_again(self, network, plan_event, webpush):
        self.lecture(minutes_away=40)  # due at 10:00, as above
        webpush.side_effect = [OSError("timed out"), None]  # the push service is out of reach once
        with self.assertLogs("notifications.trips", "ERROR"):
            summary = self.watch(Bus(self.clock, arrives=START + dt.timedelta(minutes=25)))
        self.assertEqual(webpush.call_count, 2)
        sent = TripNotification.objects.get()
        self.assertEqual((sent.sequence, sent.devices), (0, 1))
        self.assertEqual(sent.sent_at, START + dt.timedelta(minutes=20))  # the next check, 5 minutes on
        self.assertIn("1 notification(s) sent", summary)

    def test_a_rider_whose_devices_are_all_gone_isnt_asked_again(self, network, plan_event, webpush):
        self.lecture(minutes_away=40)
        webpush.side_effect = push_error(410)  # the rider turned notifications off
        self.watch(Bus(self.clock, arrives=START + dt.timedelta(minutes=25)))
        webpush.assert_called_once()
        self.assertFalse(PushSubscription.objects.exists())
        self.assertFalse(TripNotification.objects.exists())  # nobody received it
        self.assertEqual(len(self.agent.asked), 1)

    def test_checks_touch_no_database(self, network, plan_event, webpush):
        self.lecture(minutes_away=40)
        loaded = trips.load_trips(START)
        data = trips.watch_data(loaded, START)
        bus = Bus(self.clock, arrives=START + dt.timedelta(minutes=25))
        with mock.patch.object(trips.downtowner, "etas", side_effect=bus.etas), self.assertNumQueries(0):
            for minutes in (0, 5, 10):
                trips.check(loaded, START + dt.timedelta(minutes=minutes), data, decide=self.agent)

    def test_the_agent_reads_real_crowding_reports_never_demo_samples(self, network, plan_event, webpush):
        """The seed's samples fill in the crowding page's pattern for graders,
        never what the agent reads (#181)."""
        def report(level, is_sample):
            for days_ago in (1, 2, 3):  # 9:45 AM Eastern, the run's hour, on the days before
                CrowdReport.objects.create(
                    user=self.rider, route_id=BLUE["id"], route_name="Blue", level=level,
                    created_at=START - dt.timedelta(days=days_ago), is_sample=is_sample,
                )

        self.lecture(minutes_away=40)
        loaded = trips.load_trips(START)
        report(CrowdReport.Level.FULL, is_sample=True)
        self.assertEqual(trips.watch_data(loaded, START).crowding_by_route[1], {"current": None, "typical_now": None})
        report(CrowdReport.Level.SEATS, is_sample=False)
        self.assertEqual(
            trips.watch_data(loaded, START).crowding_by_route[1], {"current": None, "typical_now": "Seats available"}
        )

    def test_the_agent_is_asked_only_once_the_time_to_leave_is_near(self, network, plan_event, webpush):
        self.lecture(minutes_away=100)  # the bus at 11:15, leave by 11:10: 85 minutes away
        self.watch(Bus(self.clock, arrives=START + dt.timedelta(minutes=90)))
        self.assertGreaterEqual(self.agent.asked[0] - START, trips.CHECK_EVERY * 11)  # once it's 30 minutes off

    def test_the_feed_countdown_comes_before_our_history_prediction(self, network, plan_event, webpush):
        """Ayush's case on #142: on a quiet route our history prediction is the
        usual wait for the hour, 40 minutes, while the feed sees a bus 8
        minutes out. The feed times the trip, so the agent is asked in time."""
        self.lecture(minutes_away=40)
        loaded = trips.load_trips(START)
        data = trips.watch_data(loaded, START)
        bus = Bus(self.clock, arrives=START + dt.timedelta(minutes=8))
        with mock.patch.object(trips.downtowner, "etas", side_effect=bus.etas), \
             mock.patch.object(data.history, "minutes", return_value=40):
            self.assertEqual(trips._request(loaded[0], data)[1], START + dt.timedelta(minutes=3))
            self.assertEqual(trips.check(loaded, START, data, decide=self.agent), 1)

    def test_without_a_countdown_our_history_prediction_times_the_trip(self, network, plan_event, webpush):
        self.lecture(minutes_away=60)
        loaded = trips.load_trips(START)
        data = trips.watch_data(loaded, START)
        with mock.patch.object(trips.downtowner, "etas", side_effect=FeedUnavailable("down")), \
             mock.patch.object(data.history, "minutes", return_value=12):
            self.assertEqual(trips._request(loaded[0], data)[1], START + dt.timedelta(minutes=7))

    def test_our_prediction_is_the_feeds_countdown_corrected_as_on_the_page(self, network, plan_event, webpush):
        """#153: the agent's prediction is the page's, the feed's countdown
        corrected by what the recorded history says about countdowns that
        size: here, Blue's countdowns of 10 to 15 minutes run 3 minutes
        short. It times the trip, not the raw countdown or history's usual
        wait for the hour, which the servers only know as of the nightly
        import."""
        Calibration.objects.create(route_id=1, bucket=countdown_bucket(12), delta_minutes=3.0, samples=40)
        self.lecture(minutes_away=60)
        loaded = trips.load_trips(START)
        data = trips.watch_data(loaded, START)
        bus = Bus(self.clock, arrives=START + dt.timedelta(minutes=12))
        with mock.patch.object(trips.downtowner, "etas", side_effect=bus.etas), \
             mock.patch.object(data.history, "minutes", return_value=40):
            request, leave_by, _ = trips._request(loaded[0], data)
            self.assertEqual(data.official_minutes(request), 12)
            self.assertEqual(data.predicted_minutes(request), 15)
        self.assertEqual(leave_by, START + dt.timedelta(minutes=10))  # the bus in 15, then a 5-minute walk

    def test_the_time_to_leave_keeps_the_minutes_to_spare_the_page_keeps(self, network, plan_event, webpush):
        """#155: Blue's 10-15 minute countdowns need 3 minutes to spare, so
        with the bus 12 minutes out and a 5-minute walk, leave in 4, not 7."""
        Calibration.objects.create(
            route_id=1, bucket=countdown_bucket(12), delta_minutes=0.0, samples=40, cushion_minutes=3.0
        )
        self.lecture(minutes_away=60)
        loaded = trips.load_trips(START)
        data = trips.watch_data(loaded, START)
        bus = Bus(self.clock, arrives=START + dt.timedelta(minutes=12))
        with mock.patch.object(trips.downtowner, "etas", side_effect=bus.etas):
            request, leave_by, _ = trips._request(loaded[0], data)
            self.assertEqual((data.predicted_minutes(request), data.spare_minutes(request)), (12, 3))
        self.assertEqual(leave_by, START + dt.timedelta(minutes=4))

    def test_a_far_off_countdown_is_historys_where_history_agrees(self, network, plan_event, webpush):
        """#154: the feed counts a bus 33 minutes out and the usual wait
        agrees it's far (50): the history times the trip — with the
        countdown's cushion riding along (the review of #186), sized by the
        countdown the rider saw. Bare, a third of far-out riders miss the
        bus."""
        Calibration.objects.create(
            route_id=1, bucket=countdown_bucket(33), delta_minutes=0.0, samples=40, cushion_minutes=4.0
        )
        self.lecture(minutes_away=100)
        loaded = trips.load_trips(START)
        data = trips.watch_data(loaded, START)
        bus = Bus(self.clock, arrives=START + dt.timedelta(minutes=33))
        with mock.patch.object(trips.downtowner, "etas", side_effect=bus.etas), \
             mock.patch.object(data.history, "minutes", return_value=50.0):
            request, leave_by, _ = trips._request(loaded[0], data)
            self.assertEqual((data.predicted_minutes(request), data.spare_minutes(request)), (50, 4))
        self.assertEqual(leave_by, START + dt.timedelta(minutes=50 - WALK - 4))

    def test_a_far_off_countdown_stays_when_history_disagrees(self, network, plan_event, webpush):
        # The feed says 33 minutes and the usual wait is 12: the countdown
        # times the trip, corrected, with its cushion (#154).
        Calibration.objects.create(
            route_id=1, bucket=countdown_bucket(33), delta_minutes=2.0, samples=40, cushion_minutes=3.0
        )
        self.lecture(minutes_away=100)
        loaded = trips.load_trips(START)
        data = trips.watch_data(loaded, START)
        bus = Bus(self.clock, arrives=START + dt.timedelta(minutes=33))
        with mock.patch.object(trips.downtowner, "etas", side_effect=bus.etas), \
             mock.patch.object(data.history, "minutes", return_value=12):
            request, leave_by, _ = trips._request(loaded[0], data)
            self.assertEqual((data.predicted_minutes(request), data.spare_minutes(request)), (35, 3))
        self.assertEqual(leave_by, START + dt.timedelta(minutes=35 - WALK - 3))

    def test_with_no_bus_in_the_feed_our_prediction_is_historys(self, network, plan_event, webpush):
        self.lecture(minutes_away=60)
        loaded = trips.load_trips(START)
        data = trips.watch_data(loaded, START)
        with mock.patch.object(trips.downtowner, "etas", return_value=[]), \
             mock.patch.object(data.history, "minutes", return_value=12.4):
            request, leave_by, _ = trips._request(loaded[0], data)
            self.assertEqual(data.predicted_minutes(request), 12)  # whole minutes, as the page shows it
        self.assertEqual(leave_by, START + dt.timedelta(minutes=7))

    def test_a_bus_the_rider_cant_walk_to_in_time_is_skipped(self, network, plan_event, webpush):
        """Austin's case on #142: the soonest bus is 3 minutes out and the walk
        is 8, so the time to leave comes from the next bus, 15 minutes out, and
        the agent's tool reads that one too."""
        trip = trips.Trip(
            user_id=self.rider.pk, calendar_id=self.calendar.pk, uid="econ-101", start=START + dt.timedelta(hours=1),
            title="Econ 101", stop_id=10, stop_name="Grove St", routes={1: "Blue"}, walk_to_stop=8, subscriptions=[],
        )
        history = mock.Mock()
        history.minutes.return_value = None
        data = trips.WatchData(history, {}, START)
        buses = [
            {"route_id": 1, "bus_id": 7, "bus_name": "#7", "minutes": 3},
            {"route_id": 1, "bus_id": 8, "bus_name": "#8", "minutes": 15},
        ]
        with mock.patch.object(trips.downtowner, "etas", return_value=buses):
            request, leave_by, _ = trips._request(trip, data)
            self.assertEqual(leave_by, START + dt.timedelta(minutes=7))
            self.assertEqual(data.official_minutes(request), 15)
            self.assertEqual(data.predicted_minutes(request), 15)  # our prediction skips it too, as the page does
        with mock.patch.object(trips.downtowner, "etas", return_value=buses[:1]):
            self.assertEqual(trips._request(trip, data), (None, None, None))  # no bus they can make, and no history

    def test_the_bus_after_this_one_comes_from_the_feed_or_the_usual_gap(self, network, plan_event, webpush):
        """#203: the agent's rule for riders with an hour or more to spare
        needs the bus after theirs. The feed's next countdown when it lists
        one; on a route one bus runs, like weekend daytime Blue, the feed
        lists just the one, and history's usual gap after a bus answers."""
        request = trips.TripRequest(route="Blue", stop="Grove St", needed_at=START + dt.timedelta(minutes=80),
                                    walking_minutes=WALK, route_id=1, stop_id=10)
        history = mock.Mock()
        history.minutes.return_value = 12
        history.minutes_after.return_value = 58.6
        history.last_arrival.return_value = None
        data = trips.WatchData(history, {}, START)
        two = [{"route_id": 1, "bus_id": 7, "bus_name": "#7", "minutes": 12},
               {"route_id": 1, "bus_id": 8, "bus_name": "#8", "minutes": 40}]
        with mock.patch.object(trips.downtowner, "etas", return_value=two):
            self.assertEqual(data.following_minutes(request), 40)
        with mock.patch.object(trips.downtowner, "etas", return_value=two[:1]):
            self.assertEqual(data.following_minutes(request), 12 + 59)
        history.minutes_after.assert_called_with(1, 10, START + dt.timedelta(minutes=12))
        with mock.patch.object(trips.downtowner, "etas", side_effect=FeedUnavailable("down")):
            self.assertEqual(data.following_minutes(request), 12 + 59)  # history's 12, then its gap
        history.minutes_after.return_value = None
        with mock.patch.object(trips.downtowner, "etas", return_value=two[:1]):
            self.assertIsNone(data.following_minutes(request))  # nobody can tell
        history.minutes.return_value = None
        with mock.patch.object(trips.downtowner, "etas", return_value=[]):
            self.assertIsNone(data.following_minutes(request))  # no bus at all

    def test_an_invented_next_bus_past_the_last_recorded_run_is_refused(self, network, plan_event, webpush):
        """#214: with no later bus in the feed, "picked + usual gap" makes up
        a bus — right mid-service, a phantom at the end of it. When the
        invention lands past the latest arrival the route has ever been
        recorded to run, there is no next bus to promise: NO_LATER_BUS, not
        None, which (#203) would mean nobody can tell and hold the very
        alert end of service calls for (the review of #218). Just inside it,
        the invention stands."""
        request = trips.TripRequest(route="Blue", stop="Grove St", needed_at=START + dt.timedelta(minutes=80),
                                    walking_minutes=WALK, route_id=1, stop_id=10)
        history = mock.Mock()
        history.minutes.return_value = 12
        history.minutes_after.return_value = 59  # the invented bus is 12 + 59 = 71 minutes out
        data = trips.WatchData(history, {}, START)
        one_bus = [{"route_id": 1, "bus_id": 7, "bus_name": "#7", "minutes": 12}]
        with mock.patch.object(trips.downtowner, "etas", return_value=one_bus):
            # The route has never run past 70 minutes from now: the invented
            # bus, 71 out, is past it.
            history.last_arrival.return_value = START + dt.timedelta(minutes=70)
            self.assertEqual(data.following_minutes(request), NO_LATER_BUS)
            # It ran until 11:59 PM once: 71 minutes out is inside that.
            history.last_arrival.return_value = START + dt.timedelta(minutes=72)
            self.assertEqual(data.following_minutes(request), 12 + 59)

    def test_the_real_agent_alerts_for_the_last_good_bus_an_hour_early(self, network, plan_event, webpush):
        """#203, end to end with only the LLM mocked: a class in 75 minutes, a
        bus in 10, so 65 minutes to spare. The feed lists only that bus. When
        history says the next comes an hour after it, 5 minutes before the
        class, this is the last good bus and the model's yes stands. When the
        next comes 20 minutes after, there's still time for it: held back.
        And when that bus is also the latest arrival the route has ever been
        recorded to run, the invented next one is refused (#214) — which means
        there is no bus after it tonight (the review of #218), so the alert
        still goes out; on the old refusal-as-None it was held."""
        self.lecture(minutes_away=75)
        bus = Bus(self.clock, arrives=START + dt.timedelta(minutes=10))
        answer = json.dumps({"notify": True, "notify_at": START.isoformat(),
                             "message": "Blue reaches Grove St at 9:55 AM, the last bus in time. Leave by 9:50 AM."})
        look = {"content": None, "tool_calls": [
            {"id": "call-1", "type": "function", "function": {"name": "get_our_prediction", "arguments": "{}"}}
        ]}
        for gap, alerted, last_arrival in ((60, True, None), (20, False, None),
                                           (60, True, START + dt.timedelta(minutes=10))):
            with self.subTest(gap=gap, last_arrival=last_arrival):
                loaded = trips.load_trips(START)
                data = trips.watch_data(loaded, START)
                with mock.patch.object(trips.downtowner, "etas", side_effect=bus.etas), \
                     mock.patch.object(data.history, "minutes_after", return_value=gap), \
                     mock.patch.object(data.history, "last_arrival", return_value=last_arrival), \
                     mock.patch("assistant.openrouter.chat_message", side_effect=[look, {"content": answer}]):
                    self.assertEqual(trips.check(loaded, START, data), 1)
                self.assertEqual(loaded[0].decision is not None, alerted)

    def test_routes_are_compared_by_the_countdown_where_the_feed_has_one(self, network, plan_event, webpush):
        """Blue and Red both link the stop to the event. The feed sees Red's
        bus 6 minutes out and no Blue bus, whose usual wait is 10 minutes. Red
        wins, though its usual wait is 30."""
        trip = trips.Trip(
            user_id=self.rider.pk, calendar_id=self.calendar.pk, uid="econ-101", start=START + dt.timedelta(hours=1),
            title="Econ 101", stop_id=10, stop_name="Grove St", routes={1: "Blue", 2: "Red"}, walk_to_stop=WALK,
            subscriptions=[],
        )
        history = mock.Mock()
        history.minutes.side_effect = lambda route_id, stop_id, now: {1: 10, 2: 30}[route_id]
        red = [{"route_id": 2, "bus_id": 9, "bus_name": "#9", "minutes": 6}]
        with mock.patch.object(trips.downtowner, "etas", return_value=red):
            request, leave_by, _ = trips._request(trip, trips.WatchData(history, {}, START))
        self.assertEqual((request.route, leave_by), ("Red", START + dt.timedelta(minutes=1)))

    def test_a_watch_hands_over_when_the_next_run_cancels_it(self, network, plan_event, webpush):
        self.lecture(minutes_away=90)
        self.clock.sleep = mock.Mock(side_effect=KeyboardInterrupt)  # the workflow cancelling the run
        summary = self.watch(Bus(self.clock, arrives=START + dt.timedelta(minutes=80)))
        self.assertTrue(summary.endswith("then handed over to the next run"), summary)

    def test_without_the_keys_it_fails_where_admins_look(self, network, plan_event, webpush):
        self.lecture()
        with override_settings(OPENROUTER_API_KEY=""), self.assertRaisesMessage(
            ImproperlyConfigured, "can't notify anyone without OPENROUTER_API_KEY"
        ):
            self.watch(Bus(self.clock, arrives=START + dt.timedelta(minutes=25)))
        webpush.assert_not_called()

    def test_with_the_feed_down_there_are_no_trips_to_plan(self, network, plan_event, webpush):
        self.lecture()
        network.side_effect = FeedUnavailable("down")
        self.assertEqual(trips.load_trips(START), [])

    def test_the_real_agent_reads_the_live_countdown_through_its_tools(self, network, plan_event, webpush):
        """The agent itself, with only the LLM mocked: it asks its tool for the
        live countdown, which the watch answers from the feed."""
        self.lecture(minutes_away=40)
        loaded = trips.load_trips(START)
        data = trips.watch_data(loaded, START)
        answer = json.dumps({
            "notify": True, "notify_at": (START + dt.timedelta(minutes=10)).isoformat(),
            "message": "The Blue bus reaches Grove St at 10:10. Leave by 10:05.",
        })
        replies = [
            {"content": None, "tool_calls": [
                {"id": "call-1", "type": "function", "function": {"name": "get_official_arrival", "arguments": "{}"}}
            ]},
            {"content": answer},
        ]
        bus = Bus(self.clock, arrives=START + dt.timedelta(minutes=25))
        with mock.patch.object(trips.downtowner, "etas", side_effect=bus.etas), \
             mock.patch("assistant.openrouter.chat_message", side_effect=replies):
            self.assertEqual(trips.check(loaded, START, data), 1)
        self.assertEqual(loaded[0].decision.notify_at, START + dt.timedelta(minutes=10))


@override_settings(**SET_UP)
@mock.patch("notifications.push.webpush")
@mock.patch.object(trips.plans, "plan_event", side_effect=a_plan)
@mock.patch.object(trips, "network", return_value=NETWORK)
class FirstCheckTests(TestCase):
    """A calendar connected mid-hour: its trips in the next 2 hours get their
    first check in that request, not at the next hourly run."""

    def setUp(self):
        cache.clear()  # no countdown corrections another test left cached (history.stored_corrections)
        self.rider = User.objects.create_user("rider-two", password="not-a-real-one")
        Place.objects.create(user=self.rider, name="Home", lat=41.31, lon=-72.93, is_home=True)
        PushSubscription.objects.create(
            user=self.rider, endpoint="https://fcm.googleapis.com/fcm/send/def", p256dh=P256DH, auth=AUTH
        )
        self.client.force_login(self.rider)

    def ics(self, start):
        stamp = start.astimezone(dt.timezone.utc).strftime("%Y%m%dT%H%M%SZ")
        return (
            "BEGIN:VCALENDAR\r\nVERSION:2.0\r\nPRODID:-//test//EN\r\n"
            f"BEGIN:VEVENT\r\nUID:seminar-1\r\nDTSTAMP:{stamp}\r\nDTSTART:{stamp}\r\n"
            "SUMMARY:Seminar\r\nLOCATION:Watson Center\r\nEND:VEVENT\r\nEND:VCALENDAR\r\n"
        )

    def test_a_trip_added_mid_hour_gets_its_first_check_in_the_request(self, network, plan_event, webpush):
        now = timezone.now()
        bus = [{"route_id": 1, "bus_id": 7, "bus_name": "#7", "minutes": 20}]
        agent = Agent()
        with mock.patch("calendars.services.ical.fetch", return_value=self.ics(now + dt.timedelta(minutes=35))), \
             mock.patch.object(trips.downtowner, "etas", return_value=bus), \
             mock.patch.object(trips, "decide_with_tools", side_effect=agent), \
             mock.patch.object(trips, "next_run_at", side_effect=lambda now: now + dt.timedelta(hours=1)), \
             mock.patch.object(trips, "_in_background", side_effect=inline), \
             self.captureOnCommitCallbacks(execute=True):
            response = self.client.post(reverse("calendar"), {"ics_url": "https://calendar.example.com/b.ics"})
        self.assertEqual(response.status_code, 302)
        self.assertEqual(len(agent.asked), 1)
        webpush.assert_called_once()  # due before the next hourly run: sent now
        self.assertEqual(TripNotification.objects.get().event_title, "Seminar")

    def test_a_failing_check_never_breaks_the_page(self, network, plan_event, webpush):
        now = timezone.now()
        with mock.patch("calendars.services.ical.fetch", return_value=self.ics(now + dt.timedelta(minutes=35))), \
             mock.patch.object(trips, "load_trips", side_effect=RuntimeError("boom")), \
             mock.patch.object(trips, "_in_background", side_effect=inline), \
             self.assertLogs("notifications.trips", "ERROR"), \
             self.captureOnCommitCallbacks(execute=True):
            response = self.client.post(reverse("calendar"), {"ics_url": "https://calendar.example.com/b.ics"})
        self.assertEqual(response.status_code, 302)
        webpush.assert_not_called()

    def test_the_page_doesnt_wait_for_the_first_check(self, network, plan_event, webpush):
        """Austin's point on #142: asking the agent can take longer than the 30
        seconds a request gets, so the connect page only starts the check."""
        now = timezone.now()
        with mock.patch("calendars.services.ical.fetch", return_value=self.ics(now + dt.timedelta(minutes=35))), \
             mock.patch.object(trips, "first_check") as first_check, \
             mock.patch.object(trips, "_in_background") as in_background, \
             self.captureOnCommitCallbacks(execute=True):
            response = self.client.post(reverse("calendar"), {"ics_url": "https://calendar.example.com/b.ics"})
        self.assertEqual(response.status_code, 302)
        in_background.assert_called_once_with(trips._first_check_and_close, self.rider)
        first_check.assert_not_called()  # not in the request

    def test_the_first_check_runs_in_a_thread_of_its_own_and_closes_its_connection(
        self, network, plan_event, webpush
    ):
        ran_in, closed = [], threading.Event()
        with mock.patch.object(trips, "first_check", side_effect=lambda user: ran_in.append(threading.current_thread())), \
             mock.patch.object(trips.connections, "close_all", side_effect=closed.set):
            with self.captureOnCommitCallbacks(execute=True):
                trips.first_check_soon(self.rider)
                self.assertEqual(ran_in, [])  # nothing before the commit
            self.assertTrue(closed.wait(5))
        self.assertEqual(len(ran_in), 1)
        self.assertIsNot(ran_in[0], threading.current_thread())


class ScheduleTests(TestCase):
    def test_the_job_runs_hourly_and_takes_over(self):
        job = all_jobs()["notify_trips"]
        self.assertEqual(job.schedule, trips.SCHEDULE)
        self.assertTrue(job.takes_over)
        self.assertGreater(job.timeout, trips.WATCH)

    def test_the_next_run_is_the_next_45_past(self):
        self.assertEqual(trips.next_run_at(START), START + dt.timedelta(hours=1))
        self.assertEqual(
            trips.next_run_at(START + dt.timedelta(minutes=20)), START + dt.timedelta(minutes=60)
        )
