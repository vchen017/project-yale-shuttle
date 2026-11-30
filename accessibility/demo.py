"""Demo data for step-free travel (#15), run by `manage.py seed`.

Yale's own accessible van, Yale Accessible Transit, with how to book it, as
Yale's page describes it:
https://your.yale.edu/campus-essentials/getting-around-campus/accessible-transit
It's created only if no van has its name, so a rerun never undoes an admin's
edits or a hidden van.

No routes or buses are marked step-free here: neither the feed nor Yale's
pages say which are, and a wrong one would send a rider to a bus they can't
board. Admins add them once Yale Transit confirms.
"""

from .models import AccessibleVan

YALE_VAN = {
    "name": "Yale Accessible Transit",
    "summary": (
        "Yale Transit's door-to-door accessible van, for Yale community members with a permanent "
        "or temporary disability, within Yale's in-bounds service area. Riders apply first; an approved "
        "rider can bring one guest."
    ),
    "how_to_book": "\n".join(
        [
            "Apply once: students through Student Accessibility Services, faculty and staff through their accommodations office.",
            "Once approved, request a ride in the Yale Accessible Transit app, on demand or scheduled ahead.",
            "The van waits up to 3 minutes when it arrives. After cancelling a request, wait 5 minutes to make a new one.",
            "If you can't use the app, or your ride is late, call dispatch and press 1.",
        ]
    ),
    "hours": "\n".join(
        [
            "Monday – Friday: 6 AM – 1 AM",
            "Saturday and Sunday: 9 AM – 11 PM",
            "No rides on Yale holidays, such as Thanksgiving and Christmas.",
        ]
    ),
    "phone": "203-281-5470",
    "app_store_url": "https://apps.apple.com/us/app/yale-accessible-transit/id1665000142",
    "play_store_url": "https://play.google.com/store/apps/details?id=com.downtownerapp.yale",
    "info_url": "https://your.yale.edu/campus-essentials/getting-around-campus/accessible-transit",
}


def seed(accounts, stdout):
    defaults = {key: value for key, value in YALE_VAN.items() if key != "name"}
    _, created = AccessibleVan.objects.get_or_create(name=YALE_VAN["name"], defaults=defaults)
    stdout.write(f"{'Created' if created else 'Kept'} the accessible van {YALE_VAN['name']!r}")
