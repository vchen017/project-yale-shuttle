from django.contrib.auth import views as auth_views
from django.urls import include, path

from . import views
from .forms import LoginForm

urlpatterns = [
    path("signup/", views.signup, name="signup"),
    path("me/", views.me, name="me"),
    path("settings/", views.settings_page, name="settings"),
    path("settings/delete/", views.delete_account, name="delete-account"),
    path("login/", auth_views.LoginView.as_view(form_class=LoginForm), name="login"),
    # logout/, password_change/, password_reset/ and friends
    path("", include("django.contrib.auth.urls")),
]
