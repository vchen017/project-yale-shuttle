"""Settle the recorded rider-visible predictions against the history (#230).

The nightly job runs this after the history import (same slot as the replay
scoring), so each row waits at most a day for its answer. Run it by hand to
catch up: only unsettled rows are read, so rerunning adds nothing twice.
"""

from django.core.management.base import BaseCommand

from history import live


class Command(BaseCommand):
    help = "Score recorded rider-visible predictions against the recorded history (#230)."

    def handle(self, *args, **options):
        self.stdout.write(live.score_pending())
