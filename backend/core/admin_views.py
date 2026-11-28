"""
Custom Django Admin Views for Locus System Operations:
1. /admin/operations/logs/    -> Live Application & Geofence Audit Log Viewer (backed by PostgreSQL AuditLog)
2. /admin/operations/storage/ -> User Storage Quota & Media Breakdown Dashboard
"""

import logging
from django.conf import settings
from django.contrib import admin, messages
from django.contrib.auth.models import User
from django.db.models import Count, Sum
from django.db.models.functions import Coalesce
from django.http import HttpRequest, HttpResponse
from django.shortcuts import redirect, render
from django.utils import timezone

from .models import AuditLog, TagMedia, UserProfile

logger = logging.getLogger("locus")


def admin_log_viewer(request: HttpRequest) -> HttpResponse:
    """
    Renders a searchable, filterable application log viewer inside the Django Admin portal,
    backed by the multiprocess-safe `core.AuditLog` PostgreSQL table.
    """
    level_filter = request.GET.get("level", "").upper().strip()
    search_query = request.GET.get("q", "").strip()
    try:
        line_limit = int(request.GET.get("limit", "250"))
    except (TypeError, ValueError):
        line_limit = 250
    line_limit = max(1, min(line_limit, 2000))

    if request.method == "POST" and request.POST.get("action") == "clear_logs":
        try:
            deleted_count, _ = AuditLog.objects.all().delete()
            logger.info(
                f"Audit log cleared ({deleted_count} entries removed) by admin '{request.user.username}'"
            )
            messages.success(request, f"Cleared {deleted_count} audit log entries.")
        except Exception as exc:
            messages.error(request, f"Could not clear audit logs: {exc}")
        return redirect("admin-log-viewer")

    qs = AuditLog.objects.all()
    if level_filter:
        qs = qs.filter(level=level_filter)
    if search_query:
        qs = qs.filter(message__icontains=search_query)

    entries = list(qs[:line_limit])
    lines = [
        f"[{timezone.localtime(e.created_at):%Y-%m-%d %H:%M:%S}] {e.level:<8} [{e.logger_name}] {e.message}"
        for e in entries
    ]

    context = {
        **admin.site.each_context(request),
        "title": "Application & Geofence Audit Log Viewer",
        "log_lines": lines,
        "log_source": "PostgreSQL (core.AuditLog)",
        "level_filter": level_filter,
        "search_query": search_query,
        "line_limit": line_limit,
    }
    return render(request, "admin/operations_logs.html", context)


def admin_storage_dashboard(request: HttpRequest) -> HttpResponse:
    """
    Renders a comprehensive Storage Management Dashboard inside Django Admin.
    Shows per-user quota consumption, media type breakdowns (Images vs Audio vs Video),
    and lets admins update user quotas in one click.
    """
    if request.method == "POST":
        user_id = request.POST.get("user_id")
        new_quota = request.POST.get("storage_quota_mb")
        if user_id and new_quota:
            try:
                profile, _ = UserProfile.objects.get_or_create(user_id=int(user_id))
                profile.storage_quota_mb = max(1, min(int(new_quota), 100000))
                profile.save()
                logger.info(
                    f"Admin '{request.user.username}' updated storage quota for "
                    f"'{profile.user.username}' to {profile.storage_quota_mb} MB"
                )
                messages.success(
                    request,
                    f"Updated storage quota for {profile.user.username} to {profile.storage_quota_mb} MB.",
                )
            except Exception as exc:
                messages.error(request, f"Failed to update quota: {exc}")
        return redirect("admin-storage-dashboard")

    users_qs = (
        User.objects.select_related("profile")
        .annotate(
            tags_created_count=Count("created_tags", distinct=True),
            tags_unlocked_count=Count("unlocked_tags", distinct=True),
            storage_used_bytes=Coalesce(Sum("created_tags__media_items__file_size_bytes"), 0),
        )
        .order_by("username")
    )
    user_rows = []
    for u in users_qs:
        profile = getattr(u, "profile", None)
        quota_mb = profile.storage_quota_mb if profile else settings.DEFAULT_STORAGE_QUOTA_MB
        used_mb = round(u.storage_used_bytes / (1024 * 1024), 2)
        usage_pct = round((used_mb / quota_mb) * 100.0, 1) if quota_mb > 0 else 100.0
        user_rows.append(
            {
                "id": u.id,
                "username": u.username,
                "display_name": (profile.display_name if profile and profile.display_name else u.username),
                "tags_created_count": u.tags_created_count,
                "tags_unlocked_count": u.tags_unlocked_count,
                "storage_used_mb": used_mb,
                "storage_quota_mb": quota_mb,
                "storage_usage_percent": usage_pct,
            }
        )

    media_summary = list(
        TagMedia.objects.values("media_type")
        .annotate(count=Count("id"), total_bytes=Coalesce(Sum("file_size_bytes"), 0))
        .order_by("media_type")
    )

    total_system_bytes = sum(item["total_bytes"] for item in media_summary)
    total_media_files = sum(item["count"] for item in media_summary)

    context = {
        **admin.site.each_context(request),
        "title": "Storage Quotas & Media Analytics",
        "user_rows": user_rows,
        "media_summary": media_summary,
        "total_system_mb": round(total_system_bytes / (1024 * 1024), 2),
        "total_media_files": total_media_files,
    }
    return render(request, "admin/operations_storage.html", context)
