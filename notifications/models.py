import dataclasses
import datetime as dt

from django.conf import settings
from django.db import models
from django.utils import dateformat, timezone

from crowding.models import CrowdReport


class PushSubscription(models.Model):
    """One device's browser push subscription: where to send a rider's
    notifications on that device, and the keys to encrypt them with (#27)."""

    user = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.CASCADE, related_name="push_subscriptions"
    )
    # The push service's address for this device. A browser gives each device
    # its own, so it identifies the device.
    endpoint = models.URLField(max_length=1000, unique=True)
    p256dh = models.CharField(max_length=200)
    auth = models.CharField(max_length=100)
    user_agent = models.CharField(max_length=300, blank=True)
    created_at = models.DateTimeField(auto_now_add=True)
    last_sent_at = models.DateTimeField(null=True, blank=True)

    class Meta:
        ordering = ["-created_at"]

    def __str__(self):
        return f"{self.user} on {self.device}"

    @property
    def device(self):
        """A short label for the device, like "Safari on iPhone", from its user agent."""
        agent = self.user_agent
        browser = next(
            (
                name
                for marker, name in [
                    ("Edg/", "Edge"),
                    ("Firefox/", "Firefox"),
                    ("FxiOS/", "Firefox"),
                    ("CriOS/", "Chrome"),
                    ("Chrome/", "Chrome"),
                    ("Safari/", "Safari"),
                ]
                if marker in agent
            ),
            "A browser",
        )
        system = next(
            (
                name
                for marker, name in [
                    ("iPhone", "iPhone"),
                    ("iPad", "iPad"),
                    ("Android", "Android"),
                    ("Mac OS X", "Mac"),
                    ("Windows", "Windows"),
                    ("CrOS", "Chromebook"),
                    ("Linux", "Linux"),
                ]
                if marker in agent
            ),
            None,
        )
        return f"{browser} on {system}" if system else browser

    def info(self):
        """The subscription in the shape the push library expects."""
        return {"endpoint": self.endpoint, "keys": {"p256dh": self.p256dh, "auth": self.auth}}


class TripNotification(models.Model):
    """A notification the trip watch sent a rider about an upcoming event (#29).

    It's recorded before it goes out, under a unique constraint, so two
    overlapping runs, or a rerun, never send the same one twice: the second
    insert fails, and that run stands down. `sequence` counts a trip's
    notifications: 0 for the first, then one more each time the time to
    leave moves by 5 minutes or more (notifications.trips.RENOTIFY_SHIFT).

    The bus the alert was about is recorded with it (#162): the route and
    stop it was due at, and when the rider was planned to be there. The
    nightly scoring (history.accuracy.alerts) checks the recorded history
    for when that bus really came. Rows from before #162 leave these empty,
    and are never scored.
    """

    user = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.CASCADE, related_name="trip_notifications"
    )
    # The event the way it survives the hourly calendar refresh, which
    # replaces its rows: its calendar, its UID and its start.
    calendar = models.ForeignKey(
        "calendars.Calendar", on_delete=models.CASCADE, related_name="trip_notifications"
    )
    event_uid = models.CharField(max_length=255)
    event_start = models.DateTimeField()
    event_title = models.CharField(max_length=200)
    sequence = models.PositiveSmallIntegerField(default=0)
    leave_by = models.DateTimeField(help_text="The time to leave this notification was about.")
    message = models.CharField(max_length=200)
    devices = models.PositiveSmallIntegerField(
        default=0, help_text="How many of the rider's devices' push services took it."
    )
    sent_at = models.DateTimeField()
    # What the watch knew about the bus when it sent this (#162), kept so the
    # nightly scoring never re-plans the trip: the feed is live-only, and a
    # job must not read it. Routes are identified by their numeric id, never
    # their short name.
    route_id = models.IntegerField(
        null=True, blank=True, help_text="The numeric id of the route the alert's bus was due on."
    )
    route_name = models.CharField(max_length=100, blank=True, default="")
    stop_id = models.IntegerField(
        null=True, blank=True, help_text="The numeric id of the stop the alert's bus was due at."
    )
    stop_name = models.CharField(max_length=100, blank=True, default="")
    planned_arrival = models.DateTimeField(
        null=True,
        blank=True,
        help_text=(
            "When the rider was planned to reach the stop: leave_by plus the walk the watch built in."
        ),
    )
    bus_due = models.DateTimeField(
        null=True,
        blank=True,
        help_text=(
            "When the alerted bus itself was predicted to reach the stop, as the watch "
            "computed it when it decided to send (#212). The nightly scoring checks the "
            "recorded arrival closest to this, so an earlier bus on bunched service "
            "doesn't score a good alert as missed; rows without it fall back to the "
            "first arrival from the time to leave on."
        ),
    )

    class Meta:
        ordering = ["-sent_at"]
        constraints = [
            models.UniqueConstraint(
                fields=["calendar", "event_uid", "event_start", "sequence"],
                name="notifications_one_per_trip_and_sequence",
            ),
        ]

    def __str__(self):
        return f"{self.user} · {self.event_title} at {self.event_start:%Y-%m-%d %H:%M} UTC (#{self.sequence})"


class FromTheAgent:
    """What a page shows of an answer from the trip agent: whether it's still
    on its way, why it couldn't answer, and what it checked. Shared by the
    agent's answer about a trip (AgentAnswer, #148) and its answer to a
    rider's own question (TripQuestion, #165), which both have status,
    asked_at, reason and looked_up."""

    ASKING, ANSWERED, FAILED = "asking", "answered", "failed"
    STATUSES = [(ASKING, "Asking"), (ANSWERED, "Answered"), (FAILED, "Couldn't answer")]
    GIVE_UP = dt.timedelta(minutes=3)  # still asking after this long: its thread is gone (a restart)

    def gave_up(self, now=None):
        """Asked so long ago without an answer that its thread must be gone."""
        return self.status == self.ASKING and (now or timezone.now()) - self.asked_at >= self.GIVE_UP

    @property
    def is_asking(self):
        return self.status == self.ASKING and not self.gave_up()

    @property
    def is_failed(self):
        return self.status == self.FAILED or self.gave_up()

    @property
    def failure(self):
        return "it took too long to answer" if self.gave_up() else self.reason

    @property
    def checks(self):
        """What the AI checked before it answered, as the page lists it: a
        Check per tool it called, none when it called none."""
        seen = self.looked_up or {}
        checks = []
        if "official" in seen:
            official = seen["official"]
            value = "Feed down" if official == "down" else "No bus listed" if official is None else _clock(official)
            checks.append(Check("broadcast", "Downtowner", value))
        if "predicted" in seen:
            predicted = seen["predicted"]
            check = Check("graph-up", "Our prediction", "None" if predicted is None else _clock(predicted))
            if self.lateness:
                check.note, check.tone = self.lateness
            checks.append(check)
        if "crowding" in seen:
            reports = seen["crowding"] or {}
            if reports.get("current"):
                value, label = f"Riders report {reports['current'].lower()}", reports["current"]
            elif reports.get("typical_now"):
                value, label = f"Usually {reports['typical_now'].lower()}", reports["typical_now"]
            else:
                value, label = "No reports", None
            checks.append(Check("people", "Crowding", value, crowd=_crowd_level(label)))
        return checks

    @property
    def lateness(self):
        """How our prediction for the bus compares with the Downtowner's time,
        as (note, tone): ("8 min late", "late"), ("2 min early", "ok") or
        ("On time", "ok"). None unless the AI had both."""
        seen = self.looked_up or {}
        official, predicted = seen.get("official"), seen.get("predicted")
        if official in (None, "down") or predicted is None:
            return None
        later = _minutes_between(official, predicted)
        if later > 0:
            return f"{later} min late", "late" if later >= Check.LATE else ""
        if later < 0:
            return f"{-later} min early", "ok"
        return "On time", "ok"


class AgentAnswer(FromTheAgent, models.Model):
    """What the trip agent said when a rider asked it about one upcoming trip
    on the when-to-leave page (#148), or why it couldn't say. One per event,
    replaced when the rider asks again. Saved rather than kept in memory: the
    agent answers from a thread of its own, and Render's free plan restarts
    the server when it sleeps."""

    REUSE = dt.timedelta(minutes=5)  # an answer this fresh is shown again rather than asked for again

    user = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.CASCADE, related_name="agent_answers")
    # The event the way it survives the hourly calendar refresh, as in TripNotification.
    calendar = models.ForeignKey("calendars.Calendar", on_delete=models.CASCADE, related_name="agent_answers")
    event_uid = models.CharField(max_length=255)
    event_start = models.DateTimeField()
    status = models.CharField(max_length=8, choices=FromTheAgent.STATUSES, default=FromTheAgent.ASKING)
    asked_at = models.DateTimeField()
    answered_at = models.DateTimeField(null=True, blank=True)
    notify = models.BooleanField(null=True, blank=True)
    notify_at = models.DateTimeField(null=True, blank=True)
    message = models.CharField(max_length=200, blank=True, default="")
    looked_up = models.JSONField(
        default=dict, blank=True, help_text="What the agent's tools read: the next bus's times and crowding."
    )
    reason = models.CharField(
        max_length=200, blank=True, default="", help_text="Why the agent couldn't answer, as the rider reads it."
    )

    class Meta:
        ordering = ["-asked_at"]
        constraints = [
            models.UniqueConstraint(
                fields=["calendar", "event_uid", "event_start"], name="notifications_one_agent_answer_per_trip"
            ),
        ]

    def __str__(self):
        return f"{self.user} · {self.event_uid} at {self.event_start:%Y-%m-%d %H:%M} UTC ({self.status})"

    def still_current(self, now=None):
        """Show this again rather than ask again: still on its way, or answered within REUSE."""
        now = now or timezone.now()
        if self.status == self.ASKING:
            return not self.gave_up(now)
        return self.status == self.ANSWERED and now - self.asked_at < self.REUSE

    # What the when-to-leave page shows (templates/notifications/_agent.html), with FromTheAgent's.

    @property
    def can_ask_again(self):
        return not self.still_current()

    @property
    def notify_now(self):
        """Its notification would go out right away, not at a later time."""
        return bool(self.notify and self.notify_at and self.answered_at and self.notify_at <= self.answered_at)


class TripQuestion(FromTheAgent, models.Model):
    """A rider's own question to the AI about their next trip (#165), like
    "If I leave at 3:45, will I make it?", asked on the next trip card, and
    the AI's answer, or why it couldn't answer. The card shows the latest one
    for the trip; earlier ones stay. Saved rather than kept in memory, like
    AgentAnswer: the agent answers from a thread of its own."""

    MAX_LENGTH = 200  # a question typed on a phone: assistant.question.MAX_QUESTION_LENGTH

    user = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.CASCADE, related_name="trip_questions")
    # The event the way it survives the hourly calendar refresh, as in AgentAnswer.
    calendar = models.ForeignKey("calendars.Calendar", on_delete=models.CASCADE, related_name="trip_questions")
    event_uid = models.CharField(max_length=255)
    event_start = models.DateTimeField()
    question = models.CharField(max_length=MAX_LENGTH)
    status = models.CharField(max_length=8, choices=FromTheAgent.STATUSES, default=FromTheAgent.ASKING)
    asked_at = models.DateTimeField()
    answered_at = models.DateTimeField(null=True, blank=True)
    answer = models.CharField(  # assistant.question.MAX_ANSWER_LENGTH
        max_length=400, blank=True, default="", help_text="The AI's answer, checked against the live times."
    )
    looked_up = models.JSONField(
        default=dict, blank=True, help_text="What the agent's tools read: the next bus's times and crowding."
    )
    reason = models.CharField(
        max_length=200, blank=True, default="", help_text="Why the AI couldn't answer, as the rider reads it."
    )
    follow = models.JSONField(
        null=True, blank=True,
        help_text="Asked while the next trip card followed the trip's bus (#261): that bus, its route and stop.",
    )

    class Meta:
        ordering = ["-asked_at"]
        indexes = [models.Index(fields=["calendar", "event_uid", "event_start"], name="notifications_question_trip")]

    def __str__(self):
        return f"{self.user} · {self.event_uid} at {self.event_start:%Y-%m-%d %H:%M} UTC ({self.status})"


class AgentAsk(models.Model):
    """One question a rider sent the AI from the when-to-leave page: what the
    hourly limit counts, so one rider can't use up our OpenRouter credits, and
    what admins see of each rider's use (#161). Only questions that reach the
    AI count: not a saved answer shown again, and not one with nothing to ask
    about. Saved rather than kept in memory, which a restart wipes."""

    LIMIT = 10  # questions a rider can send the AI in any WINDOW
    WINDOW = dt.timedelta(hours=1)

    user = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.CASCADE, related_name="agent_asks")
    asked_at = models.DateTimeField()

    class Meta:
        ordering = ["-asked_at"]
        indexes = [models.Index(fields=["user", "asked_at"], name="notifications_ask_user_time")]
        verbose_name, verbose_name_plural = "AI question", "AI questions"

    def __str__(self):
        return f"{self.user} at {self.asked_at:%Y-%m-%d %H:%M} UTC"


@dataclasses.dataclass
class Check:
    """One thing the AI checked before it answered, as the when-to-leave page
    lists it: an icon, a label and what it found."""

    LATE = 5  # minutes: our prediction this far behind the Downtowner's time shows in amber

    icon: str  # a Bootstrap icon's name
    label: str
    value: str
    note: str = ""  # for our prediction: how it compares with the Downtowner's time
    tone: str = ""  # late or ok: the note's colour (app.css)
    crowd: int | None = None  # a CrowdReport.Level, for the crowding meter


def _clock(iso):
    """An ISO time from looked_up as the page writes times: 3:45 PM, Eastern."""
    return dateformat.format(timezone.localtime(dt.datetime.fromisoformat(iso)), "g:i A")


def _minutes_between(start, end):
    """Whole minutes from one ISO time in looked_up to another."""
    return round((dt.datetime.fromisoformat(end) - dt.datetime.fromisoformat(start)).total_seconds() / 60)


def _crowd_level(label):
    """The crowding level a rider-facing label names, or None for one it doesn't."""
    return {name: level for level, name in CrowdReport.Level.choices}.get(label)
