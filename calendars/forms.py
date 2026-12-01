from django import forms

from accounts.forms import BootstrapFormMixin


class IcsUrlField(forms.URLField):
    """A calendar's web address, as riders really paste it (#211): calendar
    apps share `webcal://` links — the scheme Apple's Calendar shows when it
    shares a subscribed calendar — so that scheme counts as the `https://`
    address it points at, and is validated and fetched as one. The rewrite
    happens here, before the field validator runs: `clean_ics_url` never sees
    a value the validator has already refused."""

    def to_python(self, value):
        if isinstance(value, str):
            trimmed = value.strip()
            if trimmed.lower().startswith("webcal://"):
                value = "https://" + trimmed[len("webcal://"):]
        return super().to_python(value)


class CalendarForm(BootstrapFormMixin, forms.Form):
    """The ICS address a rider connects their calendar with (#25).

    No Google sign-in: every calendar app can share a secret web address that
    serves the same events as an .ics file.
    """

    ics_url = IcsUrlField(
        label="Calendar address (ICS)",
        max_length=500,
        help_text=(
            "The web address your calendar shares, ending in .ics. "
            "In Google Calendar: Settings → your calendar → “Secret address in iCal format”."
        ),
    )

    def clean_ics_url(self):
        return self.cleaned_data["ics_url"].strip()
