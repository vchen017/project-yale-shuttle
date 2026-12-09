"""Tests for the limit on how often a rider can ask the AI (#161): ten questions
an hour, counted only when a question goes to the AI. The live feed and the LLM
are mocked: nothing here reaches the network."""

import datetime as dt
from unittest import mock

from django.contrib.auth import get_user_model
from django.test import TestCase, override_settings
from django.urls import reverse
from django.utils.html import escape

from assistant.openrouter import OpenRouterError
from places.models import Place

from . import ask, trips
from .models import AgentAnswer, AgentAsk
from .test_ask import ASKED, Rider, planned
from .test_trips import NETWORK, SET_UP

User = get_user_model()
MINUTE = dt.timedelta(minutes=1)
# Ten questions in the hour before 9:45 AM, the first at 8:55, which stops counting at 9:55.
TEN = (50, 45, 40, 35, 30, 25, 20, 15, 10, 5)
OVER = "you've asked the AI 10 times in the last hour: ask again at 9:55 AM"


def asked(user, *minutes_ago):
    """Questions this rider sent the AI, these many minutes before ASKED."""
    AgentAsk.objects.bulk_create(AgentAsk(user=user, asked_at=ASKED - minutes * MINUTE) for minutes in minutes_ago)


def questions(user):
    return AgentAsk.objects.filter(user=user).count()


@override_settings(**SET_UP)
@mock.patch.object(trips.plans, "plan_event", side_effect=planned)
@mock.patch.object(ask, "network", return_value=NETWORK)
class LimitTests(Rider, TestCase):
    def setUp(self):
        self.make_rider()

    def ask(self, now=ASKED):
        """Ask about the lecture at `now`: the answer, and how many threads
        would start for the agent once the request commits."""
        with self.captureOnCommitCallbacks() as threads:
            answer = ask.start(self.rider, self.event, now=now)
        return answer, len(threads)

    def test_the_tenth_question_in_an_hour_goes_to_the_ai(self, network, plan_event):
        asked(self.rider, *TEN[:9])
        answer, threads = self.ask()
        self.assertEqual((answer.status, threads), (AgentAnswer.ASKING, 1))
        self.assertEqual(questions(self.rider), 10)

    def test_the_eleventh_says_when_to_ask_again_without_asking_the_ai(self, network, plan_event):
        asked(self.rider, *TEN)
        answer, threads = self.ask()
        self.assertEqual((answer.status, answer.reason, threads), (AgentAnswer.FAILED, OVER, 0))
        self.assertEqual(questions(self.rider), 10)  # being told to wait isn't a question
        self.assertTrue(answer.can_ask_again)  # the page keeps its Try again button

    def test_the_limit_lifts_as_questions_turn_an_hour_old(self, network, plan_event):
        asked(self.rider, *TEN)
        self.assertEqual(self.ask(now=ASKED + 9 * MINUTE)[0].reason, OVER)
        answer, threads = self.ask(now=ASKED + 10 * MINUTE)  # 9:55: the 8:55 question no longer counts
        self.assertEqual((answer.status, threads), (AgentAnswer.ASKING, 1))
        self.assertEqual(questions(self.rider), 11)

    def test_the_time_to_ask_again_has_not_passed_when_it_shows(self, network, plan_event):
        asked(self.rider, *TEN)
        first = AgentAsk.objects.get(asked_at=ASKED - 50 * MINUTE)
        first.asked_at += dt.timedelta(seconds=20)  # 8:55:20, which stops counting at 9:55:20
        first.save()
        self.assertEqual(self.ask()[0].reason, "you've asked the AI 10 times in the last hour: ask again at 9:56 AM")
        self.assertEqual(self.ask(now=ASKED + 10 * MINUTE)[0].status, AgentAnswer.FAILED)  # 9:55:00
        self.assertEqual(self.ask(now=ASKED + 11 * MINUTE)[0].status, AgentAnswer.ASKING)  # 9:56:00

    def test_a_saved_answer_shown_again_is_not_a_question(self, network, plan_event):
        self.answer(self.ask()[0], decide=self.agent)
        again, threads = self.ask(now=ASKED + 4 * MINUTE)  # within REUSE: the saved answer
        self.assertEqual((again.status, threads), (AgentAnswer.ANSWERED, 0))
        self.assertEqual(questions(self.rider), 1)

    def test_a_saved_answer_is_still_shown_to_a_rider_over_the_limit(self, network, plan_event):
        self.answer(self.ask()[0], decide=self.agent)
        asked(self.rider, *TEN[1:])
        again, threads = self.ask(now=ASKED + 4 * MINUTE)
        self.assertEqual((again.status, threads), (AgentAnswer.ANSWERED, 0))

    @override_settings(OPENROUTER_API_KEY="")
    def test_without_an_openrouter_key_nothing_counts(self, network, plan_event):
        answer, threads = self.ask()
        self.assertEqual((answer.reason, threads, questions(self.rider)), (ask.NOT_SET_UP, 0, 0))

    def test_a_question_with_nothing_to_ask_about_is_given_back(self, network, plan_event):
        answer, _ = self.ask()
        self.assertEqual(questions(self.rider), 1)
        Place.objects.all().delete()
        self.assertEqual(self.answer(answer).reason, "there's no Home to plan the trip from")
        self.assertEqual(questions(self.rider), 0)  # nothing went to the AI

    def test_a_question_the_ai_failed_on_still_counts(self, network, plan_event):
        answer, _ = self.ask()
        with self.assertLogs("notifications.ask", "WARNING"):
            answer = self.answer(answer, decide=mock.Mock(side_effect=OpenRouterError("timed out")))
        self.assertEqual((answer.status, questions(self.rider)), (AgentAnswer.FAILED, 1))

    def test_each_rider_has_a_limit_of_their_own(self, network, plan_event):
        other = User.objects.create_user("rider-two", password="not-a-real-one")
        asked(other, *TEN)
        answer, threads = self.ask()
        self.assertEqual((answer.status, threads), (AgentAnswer.ASKING, 1))


@override_settings(**SET_UP)
@mock.patch("django.utils.timezone.now", return_value=ASKED)
@mock.patch.object(trips.plans, "plan_event", side_effect=planned)
@mock.patch.object(ask, "network", return_value=NETWORK)
@mock.patch("calendars.views.network", return_value=NETWORK)
class LimitPageTests(Rider, TestCase):
    """What the when-to-leave page says to a rider over the limit."""

    def setUp(self):
        self.make_rider()
        self.client.force_login(self.rider)
        asked(self.rider, *TEN)

    def post(self, **headers):
        form = {"calendar": self.calendar.pk, "uid": self.event.uid, "start": self.event.start.isoformat()}
        with self.captureOnCommitCallbacks() as threads:
            response = self.client.post(reverse("agent-ask"), form, **headers)
        return response, len(threads)

    def test_the_page_says_when_the_rider_can_ask_again(self, *mocks):
        response, threads = self.post(HTTP_ACCEPT="application/json")
        body = response.json()
        self.assertEqual((response.status_code, body["status"], threads), (200, "failed", 0))
        said = escape("You've asked the AI 10 times in the last hour: ask again at 9:55 AM.")
        self.assertIn(said, body["html"])
        self.assertIn(said, self.client.get(reverse("when-to-leave")).content.decode())

    def test_without_javascript_the_page_says_it_too(self, *mocks):
        response, threads = self.post()
        self.assertRedirects(
            response, f"{reverse('when-to-leave')}#event-{self.event.pk}", fetch_redirect_response=False
        )
        self.assertEqual(threads, 0)
        page = self.client.get(reverse("when-to-leave")).content.decode()
        self.assertIn(escape("You've asked the AI 10 times in the last hour: ask again at 9:55 AM."), page)


class LimitAdminTests(TestCase):
    """Admins see each rider's questions in /admin/."""

    def test_admins_see_each_riders_questions(self):
        rider = User.objects.create_user("rider-one", password="not-a-real-one")
        other = User.objects.create_user("rider-two", password="not-a-real-one")
        asked(rider, 30, 20, 10)
        asked(other, 5)
        self.client.force_login(User.objects.create_user("admin@example.com", is_staff=True, is_superuser=True))
        url = reverse("admin:notifications_agentask_changelist")
        page = self.client.get(url).content.decode()
        self.assertIn("4 AI questions", page)
        self.assertIn("rider-one", page)
        self.assertIn("rider-two", page)
        page = self.client.get(url, {"user__id__exact": rider.pk}).content.decode()
        self.assertIn("3 AI questions", page)

    def test_riders_cannot_see_them(self):
        self.client.force_login(User.objects.create_user("rider-one", password="not-a-real-one"))
        response = self.client.get(reverse("admin:notifications_agentask_changelist"))
        self.assertEqual(response.status_code, 302)  # to the admin's log-in
