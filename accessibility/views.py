from django.http import HttpResponseRedirect
from django.shortcuts import redirect
from django.urls import reverse
from django.utils.http import url_has_allowed_host_and_scheme
from django.views.decorators.http import require_POST

from . import services


@require_POST
def choose(request):
    """The next-buses page's step-free button (#15): turn the filter on
    (on=1) or off, remember it, and go back to the page it came from."""
    services.choose(request, request.POST.get("on") == "1")
    back = request.POST.get("next", "")
    # Only the page the rider is on: with no hosts allowed, Django's check
    # passes exactly the relative "/..." paths the button's forms post
    # (request.get_full_path), and sends anything with a host of its own to
    # the stops map. The redirect sits INSIDE the positive guard, the one
    # shape CodeQL's url-redirection query recognizes: guarding the negative
    # case and reassigning (here and in #268's two allow-lists) left the
    # posted value flowing into a sink after the guard, and the alert open
    # (#272).
    if url_has_allowed_host_and_scheme(back, allowed_hosts=None):
        return HttpResponseRedirect(back)
    return redirect(reverse("stops"))
