import datetime as dt

from django.conf import settings
from django.core.management.base import BaseCommand, CommandError
from django.utils import timezone

from assistant import evals, openrouter, replay
from assistant.decide import decide_notification


class Command(BaseCommand):
    help = (
        "Run the notification evaluation set against the real model through OpenRouter. "
        "Needs OPENROUTER_API_KEY. CI runs the same cases with the LLM mocked."
    )

    def add_arguments(self, parser):
        parser.add_argument(
            "--agent", action="store_true",
            help="Run the cases through the tool-using agent (#28) instead of the one-shot decision (#37).",
        )
        parser.add_argument(
            "--replay", action="store_true",
            help="Also replay real recorded trips (#158) and report the alerts' on-time rate. "
                 "Needs the history in the database (manage.py import_history).",
        )
        parser.add_argument("--since", help="--replay: first date to replay, YYYY-MM-DD (default: 28 days ago).")
        parser.add_argument("--until", help="--replay: the day after the last date to replay (default: tomorrow).")
        parser.add_argument(
            "--trips", type=int, default=replay.DEFAULT_TRIPS,
            help=f"--replay: how many real trips to ask the model about (default {replay.DEFAULT_TRIPS}).",
        )

    def handle(self, *args, **options):
        if not settings.OPENROUTER_API_KEY:
            raise CommandError("Set OPENROUTER_API_KEY to run the evaluation against the real model.")
        trips = self.replayed_trips(options) if options["replay"] else []
        self.stdout.write(f"Model: {settings.OPENROUTER_MODEL} ({'agent with tools' if options['agent'] else 'one-shot'})")
        try:
            decide = evals.agent_decide(strict=True) if options["agent"] else (
                lambda trip, now=None: decide_notification(trip, strict=True)
            )
            results = evals.run(decide)
        except openrouter.OpenRouterError as error:
            # An outage isn't a "don't notify" answer, so don't score it as one.
            raise CommandError(f"Couldn't reach the model, so nothing was evaluated: {error.__cause__ or error}")
        for case_, decision, ok, why in results:
            self.stdout.write(f"{'PASS' if ok else 'FAIL'}  {case_['name']}")
            if not ok:
                self.stdout.write(f"      {why}\n      got: {decision}")
        passed = sum(ok for _, _, ok, _ in results)
        self.stdout.write(f"{passed}/{len(results)} passed")
        if options["replay"]:
            self.replay(decide, trips)
        if passed < len(results):
            raise CommandError("Some evaluation cases failed.")

    def replayed_trips(self, options):
        """The real trips to replay, or an error when the history isn't loaded."""
        now = timezone.now()
        try:
            since = dt.datetime.fromisoformat(options["since"]).replace(tzinfo=dt.UTC) if options["since"] else (
                now - dt.timedelta(days=28))
            until = dt.datetime.fromisoformat(options["until"]).replace(tzinfo=dt.UTC) if options["until"] else (
                now + dt.timedelta(days=1))
        except ValueError:
            raise CommandError("--since and --until are dates like 2026-11-21.")
        trips = replay.replayed_cases(since, until, limit=options["trips"])
        if not trips:
            raise CommandError(
                "No real trips to replay: load the history first (manage.py import_history --since YYYY-MM-DD), "
                "and the range needs days the accuracy dashboard holds out."
            )
        return trips

    def replay(self, decide, trips):
        self.stdout.write(f"\nReplaying {len(trips)} real recorded trips")
        try:
            results = evals.run(decide, trips)
        except openrouter.OpenRouterError as error:
            raise CommandError(f"Couldn't reach the model, so the real trips weren't scored: {error.__cause__ or error}")
        for case_, decision, ok, why in results:
            what = ("ALERT" if decision.notify else "quiet") if ok else "REFUSED"
            self.stdout.write(f"{what:7} {case_['name']}" + ("" if ok else f"\n        {why}"))
        score = replay.score(results)
        rate = "no alerts" if score["on_time_percent"] is None else f"{score['on_time_percent']}% on time"
        self.stdout.write(f"Alerts: {score['alerts']}, {rate} ({score['on_time']} of {score['alerts']})")
        told = "nobody needed one" if score["told_percent"] is None else f"{score['told_percent']}% told"
        self.stdout.write(f"Riders who needed telling: {score['needed']}, {told} ({score['told']} of {score['needed']})")
        if score["rejected"]:
            self.stdout.write(f"{score['rejected']} answers were refused by our checks and count as no alert")
