from django.urls import path

from . import views

urlpatterns = [
    path("step-free/", views.choose, name="step_free"),
]
