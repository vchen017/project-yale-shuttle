from django.contrib import admin, messages

from . import push
from .models import AgentAnswer, AgentAsk, PushSubscription, TripNotification


@admin.register(PushSubscription)
class PushSubscriptionAdmin(admin.ModelAdmin):
    """Riders' devices. Devices add themselves from /notifications/; admins can
    send them a test notification, or delete one."""

    list_display = ("user", "device", "created_at", "last_sent_at")
    list_select_related = ("user",)
    search_fields = ("user__username",)
    readonly_fields = ("user", "device", "user_agent", "endpoint", "created_at", "last_sent_at")
    fields = readonly_fields
    actions = ["send_test_notification"]

    def has_add_permission(self, request):
        return False

    def has_change_permission(self, request, obj=None):
        return False

    @admin.action(description="Send a test notification")
    def send_test_notification(self, request, queryset):
        try:
            counts = push.send_test(queryset)
        except push.PushNotConfigured:
            self.message_user(
                request,
                "Notifications aren't set up: set VAPID_PUBLIC_KEY and VAPID_PRIVATE_KEY.",
                messages.ERROR,
            )
            return
        level, text = push.describe(*counts)
        self.message_user(request, text, level)


@admin.register(TripNotification)
class TripNotificationAdmin(admin.ModelAdmin):
    """What the trip watch sent riders about their upcoming events (#29), and
    how many devices took each. Read-only: the watch writes these."""

    list_display = ("sent_at", "user", "event_title", "event_start", "sequence", "leave_by", "devices")
    list_select_related = ("user",)
    search_fields = ("user__username", "event_title")
    readonly_fields = (
        "user", "event_title", "event_start", "sequence", "leave_by", "message", "devices", "sent_at",
    )
    fields = readonly_fields

    def has_add_permission(self, request):
        return False

    def has_change_permission(self, request, obj=None):
        return False


@admin.register(AgentAnswer)
class AgentAnswerAdmin(admin.ModelAdmin):
    """What the trip agent told riders who asked it from the when-to-leave
    page (#148). Read-only: riders ask from the page."""

    list_display = ("user", "event_uid", "event_start", "status", "notify", "notify_at", "asked_at")
    list_filter = ("status", "notify")
    list_select_related = ("user",)
    search_fields = ("user__username", "event_uid", "message")

    def has_add_permission(self, request):
        return False

    def has_change_permission(self, request, obj=None):
        return False


@admin.register(AgentAsk)
class AgentAskAdmin(admin.ModelAdmin):
    """Each question riders sent the AI from the when-to-leave page: what the
    hourly limit counts (#161). Pick a rider under "By user" to see their use.
    Read-only: riders ask from the page."""

    list_display = ("asked_at", "user")
    list_filter = (("user", admin.RelatedOnlyFieldListFilter), ("asked_at", admin.DateFieldListFilter))
    list_select_related = ("user",)
    search_fields = ("user__username",)
    date_hierarchy = "asked_at"

    def has_add_permission(self, request):
        return False

    def has_change_permission(self, request, obj=None):
        return False
