import datetime as dt
import os

from django.http import JsonResponse
from django.shortcuts import redirect, render
from django.templatetags.static import static
from django.utils import timezone
from django.views.decorators.cache import never_cache
from django.views.decorators.http import require_safe

from alerts.services import current_alerts, home_page_alerts
from calendars import demo as calendar_demo
from calendars import services as calendar_services
from calendars.plans import match_building
from notifications.ask import AHEAD
from places.models import Place
from transit.downtowner import FeedUnavailable
from transit.network import network


def home(request):
    """The home page. Its service alerts start with the admins' own, plus any
    detour noticed in the last minute, all from the database and the
    detection cache; the page then fetches the full list from home_alerts, so
    it never waits on the shuttle feed (#13, #55). A logged-in rider with a
    trip the AI can be asked about gets a way to it (#266)."""
    return render(
        request,
        "core/home.html",
        {"alerts": home_page_alerts(), "feed_ok": True, "ask_trip": _trip_to_ask_about(request.user, timezone.now())},
    )


def _trip_to_ask_about(user, now):
    """The rider's next event the AI can be asked about now (#266), for the
    home page to point to: in the next two hours (notifications.ask.AHEAD), at
    a Yale building we know, with a Home to ride from. From the database only,
    so the home page never waits on the feed: When to leave then says whether
    it's a bus ride. None for anyone else."""
    if not user.is_authenticated or not Place.objects.filter(user=user, is_home=True).exists():
        return None
    calendar_demo.reanchor(now)  # as When to leave does, so the demo rider's office hours are still ahead
    for event in calendar_services.upcoming(user, now=now, hours=AHEAD / dt.timedelta(hours=1)):
        if match_building(event.location):
            return event
    return None


@require_safe
def home_alerts(request):
    """The home page's service alerts (#13): the admins' and the Downtowner's,
    newest first, as HTML the page swaps in. When the feed is down, the admins'
    alerts still show, with a note that the feed's are missing."""
    alerts, feed_ok = current_alerts()
    response = render(request, "alerts/_list.html", {"alerts": alerts, "feed_ok": feed_ok})
    response["Cache-Control"] = "max-age=30"
    return response


@require_safe
def network_json(request):
    """The routes running now and their stops, for the home page's map (#71).

    The page fetches it after loading, so the page itself never waits on the
    shuttle feed. Browsers may reuse it for 30 seconds, as long as the server
    caches the feed.
    """
    try:
        data = network()
    except FeedUnavailable:
        return JsonResponse({"error": "Live shuttle data is unavailable right now."}, status=503)
    response = JsonResponse(data)
    response["Cache-Control"] = "max-age=30"
    return response


def favicon(request):
    """Browsers and bots ask for /favicon.ico; send them to our SVG icon."""
    return redirect(static("core/favicon.svg"), permanent=True)


@never_cache
@require_safe
def healthz(request):
    """Is the app up, and which commit is it running?

    Render's health check uses it, so a deploy that can't serve pages never
    goes live, and the promote workflow waits until production reports the
    commit it promoted. It deliberately doesn't query the database: Render
    calls it every few seconds, which would keep Neon's free compute from
    ever sleeping.
    """
    return JsonResponse({"status": "ok", "commit": os.environ.get("RENDER_GIT_COMMIT", "")[:7]})
