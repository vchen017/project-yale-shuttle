from django.shortcuts import redirect
from django.urls import reverse
from django.utils.http import url_has_allowed_host_and_scheme
from django.views.decorators.http import require_POST

from . import services

# Every host the site is served on, spelled out: Render gives each service its
# fixed subdomain (settings.py reads RENDER_EXTERNAL_HOSTNAME, so these are the
# same names ALLOWED_HOSTS ends up with), and Django's test client is
# "testserver". A literal allow-list is also what static scanners can verify —
# one built from environment variables they can't see, and CodeQL kept
# reporting this redirect as open even after we switched to settings.
# Anything aimed elsewhere lands on the stops map.
BACK_HOSTS = {"testserver", "yale-shuttle.onrender.com", "yale-shuttle-staging.onrender.com"}


@require_POST
def choose(request):
    """The next-buses page's step-free button (#15): turn the filter on
    (on=1) or off, remember it, and go back to the page it came from."""
    services.choose(request, request.POST.get("on") == "1")
    back = request.POST.get("next", "")
    # The Host header is rider-controlled, so never trust it as the allow-list.
    if not url_has_allowed_host_and_scheme(back, allowed_hosts=BACK_HOSTS, require_https=request.is_secure()):
        back = reverse("stops")
    return redirect(back)
