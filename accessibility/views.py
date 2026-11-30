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
    if not url_has_allowed_host_and_scheme(back, allowed_hosts={request.get_host()}, require_https=request.is_secure()):
        back = reverse("stops")
    return redirect(back)
