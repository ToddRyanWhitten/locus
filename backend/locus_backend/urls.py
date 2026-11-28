"""
Root URL configuration for Locus Backend.
Serves:
- /admin/          -> Customized Django Administrative Portal (Users, Storage Quotas, Log Viewer, Tags)
- /api/            -> REST API for End-User Web Portal and Mobile App (iOS/Android)
- /api/media/<id>/ -> Authorized / signed media delivery (enforces Circle + TagUnlock permissions)
- /media/          -> Staff-only fallback for Django Admin FileField links (never public)
"""

import os
import re

from django.conf import settings
from django.contrib import admin
from django.http import HttpResponseForbidden, HttpResponseNotFound
from django.urls import include, path, re_path
from django.views.static import serve

from core.admin_views import admin_log_viewer, admin_storage_dashboard
from core.media_security import SAFE_SERVE_MIME_BY_EXT


def staff_only_media_serve(request, path):
    """
    Prevent unauthenticated or non-staff access to raw /media/ paths while keeping
    Django Admin FileField links working for authenticated staff users.
    End-user apps always fetch media via /api/media/<uuid>/?sig=...
    """
    if not (settings.DEBUG or settings.SERVE_MEDIA):
        return HttpResponseNotFound("Not found.")
    if not (request.user.is_authenticated and request.user.is_staff):
        return HttpResponseForbidden("Direct media access is forbidden.")
    response = serve(request, path, document_root=settings.MEDIA_ROOT)
    response["X-Content-Type-Options"] = "nosniff"
    response["Cache-Control"] = "private, no-store"
    ext = os.path.splitext(path)[1].lower()
    if ext not in SAFE_SERVE_MIME_BY_EXT:
        response["Content-Disposition"] = "attachment"
    return response


urlpatterns = [
    # Custom Admin Operations Views (Storage Analytics & Live Log Viewer)
    path("admin/operations/logs/", admin.site.admin_view(admin_log_viewer), name="admin-log-viewer"),
    path("admin/operations/storage/", admin.site.admin_view(admin_storage_dashboard), name="admin-storage-dashboard"),
    # Built-in Django Admin Portal
    path("admin/", admin.site.urls),
    # Locus REST API
    path("api/", include("core.urls")),
    # Staff-only fallback for Django Admin file links
    re_path(
        r"^%s(?P<path>.*)$" % re.escape(settings.MEDIA_URL.lstrip("/")),
        staff_only_media_serve,
    ),
]
