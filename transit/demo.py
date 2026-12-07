"""Demo data for graders (#54): the State St Station note, run by `manage.py seed`.

The Downtowner's announcement reads "The Chaple and Union stop has been moved
to the State street train Station." (checked against the live feed's
routes_announcements.php and the recorded history, which has it since Nov 21):
Red and Brown riders who used to wait at Chapel and Union wait at State St
Station now. The feed already lists the stop there, so the correction moves
nothing on the map; it puts the note where riders read it. Created only when
none exists for the stop, so a rerun never undoes an admin's edit or end date;
dated at a fixed Eastern day, not relative to the deploy.
"""

import datetime as dt

from .models import StopCorrection

STATE_ST_STATION = 115  # the feed's id for "State St Station"
NOTE = "The Chapel and Union stop has moved to the State Street train station. Wait here for the Red and Brown."


def seed(accounts, stdout):
    _, created = StopCorrection.objects.get_or_create(
        kind=StopCorrection.Kind.MOVED,
        stop_id=STATE_ST_STATION,
        defaults={
            "stop_name": "State St Station",
            "note": NOTE,
            "starts_on": dt.date(2026, 11, 1),
            "ends_on": dt.date(2027, 1, 15),
        },
    )
    stdout.write(f"{'Created' if created else 'Kept'} the demo State St Station note")
