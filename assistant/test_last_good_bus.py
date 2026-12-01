"""The rider's last good bus (#203): an hour or more to spare is plenty of room
only when the bus after this one would still get them there. Weekend daytime
Blue runs one bus about once an hour, so there the bus an hour early is often
the last one that does. The model is mocked everywhere, so no test reaches the
network. In its own file so it doesn't collide with other pull requests."""

import json
from datetime import datetime, timedelta, timezone
from unittest import mock

from django.test import SimpleTestCase

from assistant import agent, decide, evals
from assistant.decide import DONT_NOTIFY, Trip, decide_notification
from assistant.tools import ToolBox, TripRequest

from .test_agent import LOOK_EVERYTHING_UP, FakeData, answers

EST = timezone(timedelta(hours=-5))
NOW = datetime(2026, 11, 16, 8, 0, tzinfo=EST)
# A 10:30 class, and a bus at 8:20 with a 10-minute walk: 130 minutes to spare, leave by 8:10.
CLASS = TripRequest(route="Blue", stop="129 York", needed_at=datetime(2026, 11, 16, 10, 30, tzinfo=EST),
                    walking_minutes=10, route_id=4, stop_id=129)
YES = {"notify": True, "notify_at": "2026-11-16T08:00:00-05:00", "message": "Blue is due 8:20 AM. Leave by 8:10 AM."}


class Following(FakeData):
    """FakeData that also knows when the route's bus after this one comes."""

    def __init__(self, following=None, **kwargs):
        super().__init__(**kwargs)
        self.following = following

    def following_minutes(self, trip):
        return self.following


class RuleTests(SimpleTestCase):
    def test_an_hour_to_spare_is_plenty_only_if_the_bus_after_still_gets_them_there(self):
        at = evals.at
        bus = at(7, 50)  # 70 minutes before a 9:00 deadline
        self.assertTrue(decide.plenty_of_room(at(9, 0), bus, bus, following=at(8, 30)))  # the next leaves 30
        self.assertTrue(decide.plenty_of_room(at(9, 0), bus, bus, following=at(8, 45)))  # exactly 15 still does
        self.assertFalse(decide.plenty_of_room(at(9, 0), bus, bus, following=at(8, 46)))  # 14: this is the last
        self.assertFalse(decide.plenty_of_room(at(9, 0), bus, bus, following=at(9, 10)))  # the next is late
        self.assertFalse(decide.plenty_of_room(at(9, 0), bus, bus, following=decide.NO_LATER_BUS))  # none tonight (#214)
        self.assertTrue(decide.plenty_of_room(at(9, 0), bus, bus, following=None))  # can't tell: the hour rules
        self.assertTrue(decide.plenty_of_room(at(9, 0), bus, bus))  # as #201 has it

    def test_the_rules_both_prompts_share_say_so(self):
        from assistant import agent as agent_module

        self.assertIn("comes after the deadline, or there is no bus after", decide.DECISION_RULES)
        self.assertIn("60 minutes or more: don't notify", decide.DECISION_RULES)  # still the rule (#201)
        self.assertIn("next_bus_after_this_one", agent_module.SYSTEM_PROMPT)
        self.assertIn("no_bus_after_this_one_tonight", agent_module.SYSTEM_PROMPT)  # the refused invention (#214)


class OneShotTests(SimpleTestCase):
    def trip(self, following):
        at = evals.at
        return Trip("Blue", "129 York", needed_at=at(15, 0), walking_minutes=5,
                    official_arrival=at(13, 55), predicted_arrival=at(13, 56), following_arrival=following)

    def test_the_bus_after_this_one_is_a_fact_only_when_we_know_it(self):
        _, user = decide.build_messages(self.trip(evals.at(14, 58)))
        self.assertIn("The bus after this one: 2026-11-16T14:58-05:00, 2 minutes before the deadline", user["content"])
        for case in evals.CASES:  # the evaluation set's requests don't change
            with self.subTest(case["name"]):
                _, user = decide.build_messages(case["trip"])
                self.assertNotIn("The bus after this one", user["content"])

    def test_a_yes_for_the_last_good_bus_stands_and_one_with_a_later_bus_is_held_back(self):
        yes = json.dumps({"notify": True, "notify_at": "2026-11-16T13:30:00-05:00",
                          "message": "Blue is due 1:56 PM, the last bus before 3:00 PM. Leave by 1:51 PM."})
        with mock.patch("assistant.decide.openrouter.chat", return_value=yes):
            self.assertTrue(decide_notification(self.trip(evals.at(14, 58))).notify)  # the next leaves 2 minutes
            self.assertEqual(decide_notification(self.trip(evals.at(14, 20))), DONT_NOTIFY)  # the next leaves 40
            self.assertEqual(decide_notification(self.trip(None)), DONT_NOTIFY)  # can't tell: as #201 has it


class ToolTests(SimpleTestCase):
    def test_both_arrivals_say_when_the_bus_after_this_one_comes(self):
        box = ToolBox(CLASS, Following(following=140, official=20, predicted=20), NOW)  # 10:20: 10 minutes left
        for name in ("get_official_arrival", "get_our_prediction"):
            with self.subTest(name):
                result = json.loads(box.call(name, "{}"))
                self.assertEqual(result["minutes_from_arrival_to_deadline"], 130)
                self.assertEqual(result["next_bus_after_this_one"],
                                 {"arrival": "2026-11-16T10:20-05:00", "minutes_from_arrival_to_deadline": 10})
        self.assertEqual(box.following, datetime(2026, 11, 16, 10, 20, tzinfo=EST))

    def test_when_we_cant_tell_the_arrival_says_nothing_about_it(self):
        box = ToolBox(CLASS, Following(following=None, official=20, predicted=20), NOW)
        self.assertNotIn("next_bus_after_this_one", json.loads(box.call("get_our_prediction", "{}")))
        self.assertIsNone(box.following)

    def test_when_there_is_no_bus_tonight_the_arrival_says_so(self):
        """The refused invention (#214): the source knows there is no bus after
        this one, which is not the same as not knowing — the answer says so to
        the model, and the code rule reads it as the last good bus."""
        box = ToolBox(CLASS, Following(following=decide.NO_LATER_BUS, official=20, predicted=20), NOW)
        result = json.loads(box.call("get_our_prediction", "{}"))
        self.assertTrue(result["no_bus_after_this_one_tonight"])
        self.assertNotIn("next_bus_after_this_one", result)
        self.assertEqual(box.following, decide.NO_LATER_BUS)

    def test_a_source_that_fails_at_it_still_gives_the_arrival(self):
        data = Following(official=20, predicted=20)
        data.following_minutes = mock.Mock(side_effect=RuntimeError("broken"))
        box = ToolBox(CLASS, data, NOW)
        with self.assertLogs("assistant.tools", "WARNING"):
            result = json.loads(box.call("get_our_prediction", "{}"))
        self.assertEqual((result["available"], result["arrival"]), (True, "2026-11-16T08:20-05:00"))
        self.assertNotIn("next_bus_after_this_one", result)


class AgentTests(SimpleTestCase):
    def decide(self, following):
        data = Following(following=following, official=20, predicted=20)
        with mock.patch("assistant.agent.openrouter.chat_message", side_effect=[LOOK_EVERYTHING_UP, answers(YES)]):
            return agent.decide_with_tools(CLASS, data, now=NOW)

    def test_an_hour_early_its_yes_stands_when_the_bus_after_is_too_late(self):
        self.assertTrue(self.decide(following=140).notify)  # 10:20, 10 minutes before the class
        self.assertTrue(self.decide(following=160).notify)  # 10:40, after it

    def test_its_yes_is_held_back_when_the_bus_after_still_gets_them_there(self):
        self.assertEqual(self.decide(following=85), DONT_NOTIFY)  # 9:25, 65 minutes before the class
        self.assertEqual(self.decide(following=None), DONT_NOTIFY)  # can't tell: as #201 has it

    def test_its_yes_stands_when_there_is_no_bus_after_this_one_tonight(self):
        """The review of #218: the refused invention used to come back as None,
        which the hour rules read as "don't know" and held. A "no" this sure
        is the last-good-bus fact, so the alert goes out an hour early."""
        self.assertTrue(self.decide(following=decide.NO_LATER_BUS).notify)
