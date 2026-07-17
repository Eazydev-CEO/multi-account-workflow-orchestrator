def unread_notifications(request):
    if not getattr(request, "user", None) or not request.user.is_authenticated:
        return {}
    count = request.user.notifications.filter(read_at__isnull=True).count()
    return {"unread_notification_count": count}
