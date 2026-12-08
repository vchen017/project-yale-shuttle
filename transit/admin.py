from django.contrib import admin

from .models import StopCorrection


@admin.register(StopCorrection)
class StopCorrectionAdmin(admin.ModelAdmin):
    list_display = ("stop_name", "kind", "route_id", "starts_on", "ends_on", "confirmed", "note")
    list_filter = ("kind", "confirmed")
    search_fields = ("stop_name", "note")
