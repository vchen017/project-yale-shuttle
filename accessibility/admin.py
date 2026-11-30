from django import forms
from django.contrib import admin

from transit import downtowner

from .models import AccessibleBus, AccessibleRoute, AccessibleVan


class AccessibleRouteForm(forms.ModelForm):
    """Pick the route from the live feed's list, every route whether it's
    running now or not. While the feed is down, type its id and name."""

    class Meta:
        model = AccessibleRoute
        fields = ("route_id", "route_name", "note")

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        try:
            routes = downtowner.routes()
        except downtowner.FeedUnavailable:
            self.fields["route_id"].help_text = (
                "The Downtowner feed isn't answering, so type the route's numeric id, and its name below."
            )
            return
        self.names = {route["id"]: route["name"] for route in routes}
        choices = sorted(((rid, f"{name} (route {rid})") for rid, name in self.names.items()), key=lambda c: c[1].casefold())
        current = self.instance.route_id if self.instance.pk else None
        if current is not None and current not in self.names:  # a route the feed no longer lists
            choices.insert(0, (current, f"{self.instance.route_name} (route {current}, not in the feed now)"))
        self.fields["route_id"] = forms.TypedChoiceField(
            label="Route", choices=[("", "---------"), *choices], coerce=int,
            help_text="Every bus on it must be step-free. Mark single buses under Step-free buses.",
        )
        self.fields["route_name"].required = False
        self.fields["route_name"].widget = forms.HiddenInput()

    def clean(self):
        cleaned = super().clean()
        names = getattr(self, "names", None)
        if names is not None and cleaned.get("route_id") is not None:
            cleaned["route_name"] = names.get(cleaned["route_id"]) or self.instance.route_name
        if not cleaned.get("route_name"):
            self.add_error("route_name", "Type the route's name.")
        return cleaned


@admin.register(AccessibleRoute)
class AccessibleRouteAdmin(admin.ModelAdmin):
    """Routes where every bus is step-free (#15). Riders who turn on
    "Step-free only" on a next-buses page see these routes, and any bus
    listed under Step-free buses."""

    form = AccessibleRouteForm
    list_display = ("route_name", "route_id", "note", "created_at")
    search_fields = ("route_name", "note")


@admin.register(AccessibleBus)
class AccessibleBusAdmin(admin.ModelAdmin):
    """Single step-free buses, by the number on the bus (#15). A bus keeps
    its number when it moves to another route, so riders see it on
    whichever route it drives."""

    list_display = ("__str__", "note", "created_at")
    search_fields = ("number", "note")


@admin.register(AccessibleVan)
class AccessibleVanAdmin(admin.ModelAdmin):
    """The accessible van riders see with the step-free filter on, and how to
    book it (#15). Untick Shown to hide one without deleting it."""

    list_display = ("name", "shown", "phone")
    list_filter = ("shown",)
    fields = ("name", "shown", "summary", "how_to_book", "hours", "phone", "app_store_url", "play_store_url", "info_url")

