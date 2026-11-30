"""Step-free travel (#15): which routes and buses riders who need step-free
travel can use, the accessible van and how to book it, and each rider's
choice to see only those.

The Downtowner feed says nothing about accessibility, so admins keep these
lists in /admin/. Routes are identified by their numeric id, since short names
aren't unique. Buses are identified by their name, the vehicle number ("#301"):
the feed's bus ids change several times a day, and a vehicle moves between
routes, so its number is the only thing that stays with it.
"""

import re

from django.conf import settings
from django.core.exceptions import ValidationError
from django.db import models

_BUS_NUMBER = re.compile(r"^[A-Za-z0-9-]{1,10}$")


def bus_number(name):
    """A bus's vehicle number as we compare it: "#301", " 301" and "301" are
    the same bus. "" for anything that isn't a vehicle number."""
    number = str(name or "").strip().lstrip("#").strip()
    return number.casefold() if _BUS_NUMBER.match(number) else ""


class AccessibleRoute(models.Model):
    """A route whose every bus riders can board without steps."""

    route_id = models.PositiveIntegerField(
        "route", unique=True, help_text="The route, by the Downtowner's numeric id."
    )
    route_name = models.CharField(
        max_length=200, help_text="The route's name when it was added, so this list reads well while the feed is down."
    )
    note = models.CharField(max_length=200, blank=True, help_text="For admins only, such as who confirmed it and when.")
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["route_name"]
        verbose_name = "step-free route"

    def __str__(self):
        return f"{self.route_name} (route {self.route_id})"


class AccessibleBus(models.Model):
    """One bus riders can board without steps, on whatever route it drives."""

    number = models.CharField(
        max_length=10,
        unique=True,
        help_text="The bus's number as riders and the Downtowner see it, such as #301.",
    )
    note = models.CharField(max_length=200, blank=True, help_text="For admins only, such as “ramp at the middle door”.")
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["number"]
        verbose_name = "step-free bus"
        verbose_name_plural = "step-free buses"

    def __str__(self):
        return f"#{self.number}"

    def clean(self):
        number = bus_number(self.number)
        if not number:
            raise ValidationError({"number": "Type the bus's number, such as #301."})
        self.number = number


class AccessibleVan(models.Model):
    """A door-to-door accessible van service, shown with how to book it."""

    name = models.CharField(max_length=100, unique=True)
    shown = models.BooleanField(default=True, help_text="Untick to hide it from riders without deleting it.")
    summary = models.TextField(help_text="What it is and who can use it.")
    how_to_book = models.TextField(help_text="The steps a rider takes, one per line.")
    hours = models.TextField(blank=True, help_text="When it runs, one line per set of days.")
    phone = models.CharField(
        max_length=40,
        blank=True,
        help_text="Dispatch's number alone, such as 203-281-5470. Menu prompts go in How to book.",
    )
    app_store_url = models.URLField("App Store link", max_length=500, blank=True)
    play_store_url = models.URLField("Google Play link", max_length=500, blank=True)
    info_url = models.URLField("more information", max_length=500, blank=True, help_text="The service's own page.")

    class Meta:
        ordering = ["name"]
        verbose_name = "accessible van"

    def __str__(self):
        return self.name

    def clean(self):
        digits = self.phone_link
        if self.phone and not (len(digits) == 10 or (len(digits) == 11 and digits.startswith("1"))):
            raise ValidationError({"phone": "Type a 10-digit phone number, such as 203-281-5470."})

    def lines(self, field):
        """A text field's non-empty lines, for showing as a list."""
        return [line.strip() for line in getattr(self, field).splitlines() if line.strip()]

    @property
    def booking_steps(self):
        return self.lines("how_to_book")

    @property
    def hour_lines(self):
        return self.lines("hours")

    @property
    def phone_link(self):
        """The phone number for a tel: link: digits only, "" if there aren't any."""
        return "".join(c for c in self.phone if c.isdigit())


class FilterChoice(models.Model):
    """Whether a logged-in rider sees only step-free buses on the next-buses
    page. It hints at a rider's health, so like saved places it isn't in the
    admin. Deleting the account deletes it (#9)."""

    user = models.OneToOneField(
        settings.AUTH_USER_MODEL, on_delete=models.CASCADE, related_name="step_free_choice"
    )
    step_free_only = models.BooleanField(default=False)
    updated_at = models.DateTimeField(auto_now=True)

    def __str__(self):
        return f"{self.user}: {'step-free only' if self.step_free_only else 'every bus'}"
