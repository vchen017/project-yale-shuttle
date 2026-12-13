"""A rider's own question to the AI about their next trip (#165): saving it,
the hourly limit, the agent's answer and the endpoints the next trip card
uses. The live feed and the LLM are mocked, as in test_ask: nothing here
reaches the network."""

import datetime as dt
from unittest import mock

from django.test import TestCase, override_settings
from django.urls import reverse
from django.utils.html import escape

from assistant import question as own_question
from assistant.decide import InvalidAnswer
from assistant.openrouter import OpenRouterError
from assistant.question import WrongTime

from . import ask, trips
from .models import AgentAsk, TripQuestion
from .test_ask import ASKED, NETWORK, Rider, planned
from .test_trips import SET_UP

QUESTION = "If I leave at 9:50, will I make it?"


class ReadsTheTimes:
    """Stands in for the agent: reads the tools' sources, then answers."""

    def __init__(self, answer="Yes: leave by 9:47 AM for the 9:57 AM bus.", error=None):
        self.answer, self.error, self.asked = answer, error, []

    def __call__(self, request, text, data, now):
        self.asked.append(text)
        data.official_minutes(request)
        data.predicted_minutes(request)
        if self.error:
            raise self.error
        return self.answer


@override_settings(**SET_UP)
@mock.patch.object(trips.plans, "plan_event", side_effect=planned)
@mock.patch.object(ask, "network", return_value=NETWORK)
class AskQuestionTests(Rider, TestCase):
    def setUp(self):
        self.make_rider()

    def ask(self, text=QUESTION, now=ASKED):
        """Ask the question at `now`: the TripQuestion, and how many threads would start."""
        with self.captureOnCommitCallbacks() as threads:
            record = ask.ask_question(self.rider, self.event, text, now=now)
        return record, len(threads)

    def answer_it(self, record, agent, now=ASKED):
        with mock.patch.object(trips.downtowner, "etas", side_effect=self.bus.etas):
            return ask.answer_question(record.pk, now=now, ask_ai=agent)

    def test_the_question_is_saved_counted_and_answered_from_a_thread(self, network, plan_event):
        record, threads = self.ask()
        self.assertEqual((record.status, record.question, threads), (TripQuestion.ASKING, QUESTION, 1))
        self.assertEqual(AgentAsk.objects.filter(user=self.rider).count(), 1)
        agent = ReadsTheTimes()
        record = self.answer_it(record, agent)
        self.assertEqual(agent.asked, [QUESTION])
        record.refresh_from_db()
        self.assertEqual(record.status, TripQuestion.ANSWERED)
        self.assertEqual(record.answer, "Yes: leave by 9:47 AM for the 9:57 AM bus.")
        self.assertEqual({check.label for check in record.checks}, {"Downtowner", "Our prediction"})
        self.assertEqual(ask.latest_question(self.rider, self.event), record)

    def test_a_double_tap_doesnt_ask_twice(self, network, plan_event):
        first, _ = self.ask()
        again, threads = self.ask("Is the bus late?", now=ASKED + dt.timedelta(seconds=5))
        self.assertEqual((again.pk, threads), (first.pk, 0))
        self.assertEqual(AgentAsk.objects.count(), 1)

    def test_a_new_question_once_the_last_is_answered_is_asked_and_counted(self, network, plan_event):
        first, _ = self.ask()
        self.answer_it(first, ReadsTheTimes())
        second, threads = self.ask("Is it crowded?", now=ASKED + dt.timedelta(minutes=1))
        self.assertNotEqual(second.pk, first.pk)
        self.assertEqual((threads, AgentAsk.objects.count()), (1, 2))
        self.assertEqual(ask.latest_question(self.rider, self.event), second)

    def test_past_the_hourly_limit_it_says_when_to_ask_again(self, network, plan_event):
        for minute in range(AgentAsk.LIMIT):  # the trip agent's questions count too (#161)
            AgentAsk.objects.create(user=self.rider, asked_at=ASKED - dt.timedelta(minutes=50 - minute))
        record, threads = self.ask()
        self.assertEqual((record.status, threads), (TripQuestion.FAILED, 0))
        self.assertEqual(record.reason, f"you've asked the AI {AgentAsk.LIMIT} times in the last hour: ask again at 9:55 AM")
        self.assertEqual(AgentAsk.objects.count(), AgentAsk.LIMIT)

    @override_settings(OPENROUTER_API_KEY="")
    def test_without_a_key_it_says_so_at_once(self, network, plan_event):
        record, threads = self.ask()
        self.assertEqual((record.status, record.reason, threads), (TripQuestion.FAILED, ask.NOT_SET_UP, 0))
        self.assertEqual(AgentAsk.objects.count(), 0)

    def test_an_answer_with_a_time_the_live_data_doesnt_give_isnt_shown(self, network, plan_event):
        record, _ = self.ask()
        record = self.answer_it(record, ReadsTheTimes(error=WrongTime("it names 10:03 AM")))
        self.assertEqual(record.status, TripQuestion.FAILED)
        self.assertEqual(record.failure, "its answer named a time the live bus times don't")
        self.assertEqual(record.answer, "")
        self.assertEqual(AgentAsk.objects.count(), 1)  # it went to the AI, so it counts

    def test_other_failures_say_what_went_wrong(self, network, plan_event):
        for error, reason in (
            (OpenRouterError("down"), "the AI service didn't answer"),
            (InvalidAnswer("not JSON"), "its answer didn't make sense"),
        ):
            with self.subTest(reason):
                record, _ = self.ask(now=ASKED + dt.timedelta(minutes=len(reason)))
                self.assertEqual(self.answer_it(record, ReadsTheTimes(error=error)).reason, reason)

    def test_with_nothing_to_ask_about_the_question_doesnt_count(self, network, plan_event):
        record, _ = self.ask()
        self.event.start = ASKED - dt.timedelta(minutes=1)  # it started while the agent thought
        self.event.save()
        record.event_start = self.event.start
        record.save()
        record = self.answer_it(record, ReadsTheTimes())
        self.assertEqual((record.status, record.reason), (TripQuestion.FAILED, "the event has started"))
        self.assertEqual(AgentAsk.objects.count(), 0)

    def test_the_page_gets_each_events_latest_question_in_one_go(self, network, plan_event):
        first, _ = self.ask("Is it crowded?")
        self.answer_it(first, ReadsTheTimes())
        second, _ = self.ask("Will I make it?", now=ASKED + dt.timedelta(minutes=1))
        other = self.calendar.events.create(uid="other", title="Other", start=self.event.start + dt.timedelta(hours=1))
        with self.assertNumQueries(1):
            found = ask.questions_for(self.rider, [self.event, other])
        self.assertEqual(found, {ask.key(self.event): second})
        self.assertEqual(ask.questions_for(self.rider, []), {})

    def test_asked_while_following_the_agent_is_asked_about_that_bus(self, network, plan_event):
        # #261: the bus the card follows is 812, 6 minutes from Union Station (30); 900 comes after it.
        follow = {"route_id": 1, "route": "Blue", "board_id": 30, "board": "Union Station", "bus_id": 812, "boarded": False}
        record, _ = self.ask("Will I make it?")
        record.follow = follow
        record.save()
        seen = {}

        def agent(request, text, data, now, on_the_way=False):
            seen.update(stop=(request.stop, request.stop_id, request.walking_minutes), on_the_way=on_the_way,
                        official=data.official_minutes(request), following=data.following_minutes(request),
                        predicted=data.predicted_minutes(request))
            return "Yes: the bus reaches Union Station at 9:51 AM."

        arrivals = [{"route_id": 1, "bus_id": 900, "bus_name": "900", "minutes": 18},
                    {"route_id": 1, "bus_id": 812, "bus_name": "812", "minutes": 6},
                    {"route_id": 2, "bus_id": 5, "bus_name": "5", "minutes": 1}]
        with mock.patch.object(ask.downtowner, "etas", return_value=arrivals) as etas:
            record = ask.answer_question(record.pk, now=ASKED, ask_ai=agent)
        self.assertEqual(record.status, TripQuestion.ANSWERED)
        self.assertEqual(seen, {"stop": ("Union Station", 30, 0), "on_the_way": True, "official": 6,
                                "following": 18, "predicted": 6})
        self.assertEqual(etas.call_count, 1)  # one read, so the tools agree
        self.assertEqual(record.looked_up["official"], (ASKED + dt.timedelta(minutes=6)).isoformat())

    def test_asked_while_following_but_on_the_bus_already_it_points_to_the_card(self, network, plan_event):
        record, _ = self.ask("Will I make it?")
        record.follow = {"route_id": 1, "route": "Blue", "board_id": 30, "board": "Union Station", "bus_id": 812,
                         "boarded": True}
        record.save()
        record = self.answer_it(record, ReadsTheTimes())
        self.assertEqual(record.reason, "you're on the bus: the card shows when you'll be there")
        self.assertEqual(AgentAsk.objects.count(), 0)  # given back

    def test_the_real_agent_is_the_default(self, network, plan_event):
        record, _ = self.ask()
        with mock.patch.object(ask, "answer_own_question", return_value="Leave by 9:47 AM.") as agent, \
                mock.patch.object(trips.downtowner, "etas", side_effect=self.bus.etas):
            ask.answer_question(record.pk, now=ASKED)
        self.assertEqual(agent.call_args.args[1], QUESTION)

    def test_the_model_s_limits_match_the_agent_s(self, network, plan_event):
        self.assertEqual(TripQuestion.MAX_LENGTH, own_question.MAX_QUESTION_LENGTH)
        self.assertEqual(TripQuestion._meta.get_field("answer").max_length, own_question.MAX_ANSWER_LENGTH)


@override_settings(**SET_UP)
@mock.patch.object(trips.plans, "plan_event", side_effect=planned)
@mock.patch.object(ask, "network", return_value=NETWORK)
class QuestionViewTests(Rider, TestCase):
    def setUp(self):
        self.make_rider()
        self.client.force_login(self.rider)

    def post(self, text=QUESTION, json=True, **fields):
        data = {"calendar": self.calendar.pk, "uid": self.event.uid, "start": self.event.start.isoformat(),
                "question": text, **fields}
        headers = {"HTTP_ACCEPT": "application/json"} if json else {}
        with mock.patch.object(trips, "_in_background"):
            return self.client.post(reverse("ask-question"), data, **headers)

    def test_asking_returns_the_question_and_where_to_poll(self, network, plan_event):
        response = self.post("Will I make it if I leave at <b>9:50</b>?")
        self.assertEqual(response.status_code, 200)
        record = TripQuestion.objects.get()
        body = response.json()
        self.assertEqual(body["status"], TripQuestion.ASKING)
        self.assertIn(escape("Will I make it if I leave at <b>9:50</b>?"), body["html"])  # escaped, never markup
        self.assertIn(f'data-agent-poll="{reverse("question-answer", args=[record.pk])}"', body["html"])
        self.assertNotIn("<form", body["html"])  # no second question while this one's on its way

    def test_the_answer_comes_back_with_the_box_to_ask_another(self, network, plan_event):
        self.post()
        record = TripQuestion.objects.get()
        record.status, record.answer = TripQuestion.ANSWERED, "Yes: leave by 9:47 AM."
        record.looked_up = {"route": "Blue", "stop": "Grove St", "official": "2026-11-16T09:57:00-05:00"}
        record.save()
        body = self.client.get(reverse("question-answer", args=[record.pk])).json()
        self.assertEqual(body["status"], TripQuestion.ANSWERED)
        self.assertIn("Yes: leave by 9:47 AM.", body["html"])
        self.assertIn("Downtowner", body["html"])  # what it checked
        self.assertIn(f'action="{reverse("ask-question")}"', body["html"])

    def test_an_empty_or_long_question_isnt_sent(self, network, plan_event):
        for text in ("   ", "x" * (TripQuestion.MAX_LENGTH + 1)):
            with self.subTest(len(text)):
                self.assertEqual(self.post(text).status_code, 400)
        self.assertFalse(TripQuestion.objects.exists())
        self.assertFalse(AgentAsk.objects.exists())

    def test_without_javascript_it_goes_back_to_the_card(self, network, plan_event):
        response = self.post(json=False)
        self.assertRedirects(response, f"{reverse('when-to-leave')}#next-trip", fetch_redirect_response=False)

    def test_a_gone_event_says_so(self, network, plan_event):
        self.assertEqual(self.post(uid="not-on-the-calendar").status_code, 404)

    def test_nobody_else_can_read_a_rider_s_question(self, network, plan_event):
        self.post()
        record = TripQuestion.objects.get()
        self.client.force_login(self.rider.__class__.objects.create_user("someone-else", password="not-a-real-one"))
        self.assertEqual(self.client.get(reverse("question-answer", args=[record.pk])).status_code, 404)
