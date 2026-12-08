"""Corrections to the official routes and stops (#54).

The Downtowner's stop lists are not always right: the evening Blue also drives
the daytime Blue's northern loop and the feed never lists those stops for it,
and a moved stop shows up only in an announcement. One table holds what we
know better than the feed, edited in /admin/ and read by `transit.network`,
so the next-buses page (#24) and trip plans (#26) both see it.
"""

from django.core.exceptions import ValidationError
from django.db import models
from django.utils import timezone


class StopCorrection(models.Model):
    class Kind(models.TextChoices):
        SERVES = "serves", "A route really serves this stop (the official list leaves it out)"
        MOVED = "moved", "The stop has temporarily moved"
        CLOSED = "closed", "The stop is closed"

    kind = models.CharField(max_length=6, choices=Kind.choices)
    # Stops are identified by their numeric id from the feed, never by name.
    stop_id = models.PositiveIntegerField(help_text="The stop's id in the Downtowner feed (routes_stops.php).")
    stop_name = models.CharField(max_length=100, help_text="The stop's name, so this list is readable.")
    route_id = models.PositiveIntegerField(
        null=True,
        blank=True,
        help_text=(
            "The route's numeric id (short names aren't unique). Required for “really serves”. "
            "For moved or closed, leave empty to apply to every route at the stop."
        ),
    )
    new_lat = models.FloatField("temporary latitude", null=True, blank=True)
    new_lon = models.FloatField("temporary longitude", null=True, blank=True)
    note = models.CharField(
        max_length=300, blank=True, help_text="What riders read, such as where to wait instead."
    )
    starts_on = models.DateField(default=timezone.localdate, help_text="Eastern date.")
    ends_on = models.DateField(null=True, blank=True, help_text="Eastern date; the last day it applies. Empty: until removed.")
    from_time = models.TimeField(null=True, blank=True, help_text="“Really serves” only: Eastern time of day the bus starts serving it. Empty: all day.")
    to_time = models.TimeField(null=True, blank=True, help_text="Eastern time of day it stops. May be earlier than the start for a stretch past midnight.")
    confirmed = models.BooleanField(
        default=False,
        help_text=(
            "“Really serves” only. Tick it once one of us has ridden the bus and seen it pick people "
            "up at this stop. Until then riders never see it."
        ),
    )
    confirmed_note = models.CharField(max_length=200, blank=True, help_text="Who rode it, when, and what they saw.")
    created_at = models.DateTimeField(default=timezone.now)

    class Meta:
        ordering = ["kind", "stop_name", "route_id"]
        indexes = [models.Index(fields=["stop_id"])]

    def __str__(self):
        return f"{self.get_kind_display()}: {self.stop_name}"

    def clean(self):
        errors = {}
        if self.kind == self.Kind.SERVES:
            if self.route_id is None:
                errors["route_id"] = "Say which route serves the stop."
        else:
            if self.from_time or self.to_time:
                errors["from_time"] = "Times of day are only for a stop a route really serves."
            if self.confirmed:
                errors["confirmed"] = "Only a stop a route really serves needs a confirmation ride."
        if self.kind == self.Kind.MOVED and not self.note:
            errors["note"] = "Say where riders should wait."
        if (self.new_lat is None) != (self.new_lon is None):
            errors["new_lat"] = "Give both the latitude and the longitude, or neither."
        elif self.new_lat is not None and self.kind != self.Kind.MOVED:
            errors["new_lat"] = "A temporary location is only for a moved stop."
        elif self.new_lat is not None and not (-90 <= self.new_lat <= 90 and -180 <= self.new_lon <= 180):
            errors["new_lat"] = "That isn't a latitude and longitude."
        if (self.from_time is None) != (self.to_time is None):
            errors["from_time"] = "Give both times of day, or neither."
        if self.ends_on and self.starts_on and self.ends_on < self.starts_on:
            errors["ends_on"] = "The last day can't be before the first."
        if errors:
            raise ValidationError(errors)
