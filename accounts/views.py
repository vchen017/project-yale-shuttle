from django.contrib import messages
from django.contrib.auth import login, logout
from django.contrib.auth.decorators import login_required
from django.shortcuts import redirect, render
from django.views.decorators.http import require_http_methods, require_safe

from calendars import services as calendar_services

from .forms import DeleteAccountForm, SignUpForm
from .models import RESERVED_USERNAMES


@require_safe
def me(request):
    """The tab bar's "Me" (#164): a rider's own pages and logging out, or
    logging in and signing up for a visitor."""
    return render(request, "accounts/me.html")


def signup(request):
    if request.method == "POST":
        form = SignUpForm(request.POST)
        if form.is_valid():
            login(request, form.save())
            return redirect("home")
    else:
        form = SignUpForm()
    return render(request, "registration/signup.html", {"form": form})


@login_required
@require_safe
def settings_page(request):
    """A rider's control over their data (#9): disconnect the calendar, or
    delete the account."""
    return render(
        request,
        "accounts/settings.html",
        {"calendar": calendar_services.connection(request.user), "can_delete": _can_delete(request.user)},
    )


def _can_delete(user):
    # The two grader logins belong to the seed command, which would only
    # recreate them; a grader who deleted one would be locked out until the
    # next deploy.
    return user.username.lower() not in RESERVED_USERNAMES


@login_required
@require_http_methods(["GET", "HEAD", "POST"])
def delete_account(request):
    """Delete the rider's account and everything tied to it (#9), after they
    type their password. Every table that points at a rider cascades from the
    user row (accounts/test_delete.py checks that none is missed), and the
    rider is logged out."""
    if not _can_delete(request.user):
        messages.warning(request, "This is a demo login, so it can't be deleted.")
        return redirect("settings")
    form = DeleteAccountForm(request.user, request.POST or None)
    if request.method == "POST" and form.is_valid():
        user = request.user
        logout(request)
        user.delete()
        messages.success(request, "Your account and all its data were deleted.")
        return redirect("home")
    return render(request, "accounts/delete.html", {"form": form}, status=400 if form.errors else 200)
