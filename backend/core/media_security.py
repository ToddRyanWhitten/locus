"""
Security utilities for TagMedia uploads and authorized delivery:
- Strict extension + MIME allowlist and Pillow image verification (blocks HTML/SVG XSS uploads).
- Short-lived HMAC-signed URLs via Django's TimestampSigner so <img>/<audio>/<video> and
  React Native media players work seamlessly without exposing /media/ publicly.
- Live authorization check on every media fetch (creator, staff, or Circle member with TagUnlock).
- HTTP Range streaming support for audio/video playback across browsers and iOS/Android.
"""

from __future__ import annotations

import os
import re
from pathlib import Path
from typing import Optional

from django.conf import settings
from django.core.exceptions import ValidationError
from django.core.signing import BadSignature, SignatureExpired, TimestampSigner
from django.http import FileResponse, HttpResponse, StreamingHttpResponse
from PIL import Image, UnidentifiedImageError

from .models import Tag, TagMedia, TagUnlock

MEDIA_SIGNER_SALT = "locus-tag-media-v1"

ALLOWED_EXTENSIONS = {
    TagMedia.MediaType.IMAGE: {".jpg", ".jpeg", ".png", ".gif", ".webp", ".heic", ".heif"},
    TagMedia.MediaType.AUDIO: {".mp3", ".m4a", ".wav", ".ogg", ".webm", ".aac", ".mp4", ".caf", ".flac"},
    TagMedia.MediaType.VIDEO: {".mp4", ".mov", ".webm", ".m4v", ".mkv", ".3gp"},
}

PILLOW_VERIFIED_EXTENSIONS = {".jpg", ".jpeg", ".png", ".gif", ".webp"}

FORBIDDEN_MIME_SUBSTRINGS = (
    "text/html",
    "application/xhtml",
    "image/svg",
    "javascript",
    "ecmascript",
    "text/xml",
    "application/xml",
    "text/css",
)

SAFE_SERVE_MIME_BY_EXT = {
    # Images
    ".jpg": "image/jpeg",
    ".jpeg": "image/jpeg",
    ".png": "image/png",
    ".gif": "image/gif",
    ".webp": "image/webp",
    ".heic": "image/heic",
    ".heif": "image/heif",
    # Audio
    ".mp3": "audio/mpeg",
    ".m4a": "audio/mp4",
    ".wav": "audio/wav",
    ".ogg": "audio/ogg",
    ".aac": "audio/aac",
    ".caf": "audio/x-caf",
    ".flac": "audio/flac",
    # Video (also handles .webm/.mp4 based on media_type)
    ".mp4": "video/mp4",
    ".mov": "video/quicktime",
    ".webm": "video/webm",
    ".m4v": "video/x-m4v",
    ".mkv": "video/x-matroska",
    ".3gp": "video/3gpp",
}

_RANGE_RE = re.compile(r"^bytes=(\d*)-(\d*)$")


def get_safe_content_type(filename: str, media_type: str) -> str:
    """Return a safe, allowlisted Content-Type for serving a validated TagMedia file."""
    ext = os.path.splitext(filename or "")[1].lower()
    if media_type == TagMedia.MediaType.AUDIO:
        if ext == ".webm":
            return "audio/webm"
        if ext == ".mp4":
            return "audio/mp4"
    return SAFE_SERVE_MIME_BY_EXT.get(ext, "application/octet-stream")


def validate_uploaded_media(uploaded_file, requested_media_type: str = "") -> str:
    """
    Validate an uploaded file's size, extension, MIME type, and (for raster images)
    actual image bytes via Pillow. Returns the resolved TagMedia.MediaType value.
    Raises django.core.exceptions.ValidationError if invalid.
    """
    max_bytes = getattr(settings, "MAX_UPLOAD_SIZE_MB", 50) * 1024 * 1024
    file_size = getattr(uploaded_file, "size", 0) or 0
    if file_size <= 0:
        raise ValidationError("Uploaded file is empty.")
    if file_size > max_bytes:
        raise ValidationError(
            f"File exceeds the maximum allowed size of {getattr(settings, 'MAX_UPLOAD_SIZE_MB', 50)} MB."
        )

    filename = getattr(uploaded_file, "name", "") or ""
    ext = os.path.splitext(filename)[1].lower()
    content_type = (getattr(uploaded_file, "content_type", "") or "").lower().split(";")[0].strip()

    if any(bad in content_type for bad in FORBIDDEN_MIME_SUBSTRINGS):
        raise ValidationError("Disallowed file content type.")

    requested = (requested_media_type or "").upper().strip()
    if requested:
        if requested not in ALLOWED_EXTENSIONS:
            raise ValidationError("Invalid media_type. Expected IMAGE, AUDIO, or VIDEO.")
        if ext not in ALLOWED_EXTENSIONS[requested]:
            raise ValidationError(
                f"File extension '{ext or '(none)'}' is not allowed for {requested} uploads."
            )
        resolved_type = requested
    else:
        if content_type.startswith("audio/") and ext in ALLOWED_EXTENSIONS[TagMedia.MediaType.AUDIO]:
            resolved_type = TagMedia.MediaType.AUDIO
        elif content_type.startswith("video/") and ext in ALLOWED_EXTENSIONS[TagMedia.MediaType.VIDEO]:
            resolved_type = TagMedia.MediaType.VIDEO
        elif content_type.startswith("image/") and ext in ALLOWED_EXTENSIONS[TagMedia.MediaType.IMAGE]:
            resolved_type = TagMedia.MediaType.IMAGE
        elif ext in ALLOWED_EXTENSIONS[TagMedia.MediaType.IMAGE]:
            resolved_type = TagMedia.MediaType.IMAGE
        elif ext in ALLOWED_EXTENSIONS[TagMedia.MediaType.AUDIO]:
            resolved_type = TagMedia.MediaType.AUDIO
        elif ext in ALLOWED_EXTENSIONS[TagMedia.MediaType.VIDEO]:
            resolved_type = TagMedia.MediaType.VIDEO
        else:
            raise ValidationError(
                f"Unsupported file type '{ext or '(none)'}'. Only photos, audio, and video are allowed."
            )

    if resolved_type == TagMedia.MediaType.IMAGE and ext in PILLOW_VERIFIED_EXTENSIONS:
        try:
            uploaded_file.seek(0)
            with Image.open(uploaded_file) as img:
                img.verify()
        except (UnidentifiedImageError, OSError, SyntaxError, ValueError) as exc:
            raise ValidationError("Uploaded file is not a valid image.") from exc
        finally:
            try:
                uploaded_file.seek(0)
            except Exception:
                pass

    return resolved_type


def sign_media_access(media_id, user_id: int) -> str:
    """Create a short-lived HMAC-signed token authorizing `user_id` to fetch `media_id`."""
    signer = TimestampSigner(salt=MEDIA_SIGNER_SALT)
    return signer.sign(f"{media_id}:{user_id}")


def verify_media_signature(sig: str, expected_media_id) -> Optional[int]:
    """
    Verify a signed media token and return the authorized user_id,
    or None if invalid, expired, or bound to a different media_id.
    """
    if not sig:
        return None
    signer = TimestampSigner(salt=MEDIA_SIGNER_SALT)
    max_age = getattr(settings, "MEDIA_URL_TTL_SECONDS", 3600)
    try:
        raw = signer.unsign(sig, max_age=max_age)
    except (BadSignature, SignatureExpired):
        return None

    parts = raw.split(":", 1)
    if len(parts) != 2:
        return None
    media_id_str, user_id_str = parts
    if media_id_str != str(expected_media_id):
        return None
    try:
        return int(user_id_str)
    except ValueError:
        return None


def user_can_access_tag_media(user, tag: Tag) -> bool:
    """Return True only if `user` is allowed to read unlocked media for `tag`."""
    if not user or not getattr(user, "is_authenticated", False) or not getattr(user, "is_active", False):
        return False
    if user.is_staff or tag.creator_id == user.id:
        return True
    is_circle_member = tag.circles.filter(members=user).exists()
    if not is_circle_member:
        return False
    return TagUnlock.objects.filter(tag=tag, user=user).exists()


def _iter_file_range(file_path: Path, start: int, length: int, chunk_size: int = 64 * 1024):
    with open(file_path, "rb") as f:
        f.seek(start)
        remaining = length
        while remaining > 0:
            data = f.read(min(chunk_size, remaining))
            if not data:
                break
            remaining -= len(data)
            yield data


def build_media_file_response(request, file_path: Path, content_type: str) -> HttpResponse:
    """
    Stream a media file with safe headers and HTTP Range support (required for
    audio/video playback and seeking on iOS Safari and mobile media players).
    """
    file_size = file_path.stat().st_size
    range_header = request.META.get("HTTP_RANGE", "").strip()

    if range_header:
        match = _RANGE_RE.match(range_header)
        if not match:
            resp = HttpResponse(status=416)
            resp["Content-Range"] = f"bytes */{file_size}"
            return resp
        start_str, end_str = match.groups()
        if not start_str and not end_str:
            resp = HttpResponse(status=416)
            resp["Content-Range"] = f"bytes */{file_size}"
            return resp
        if start_str:
            start = int(start_str)
            end = int(end_str) if end_str else file_size - 1
        else:
            # Suffix range: last N bytes
            suffix_len = int(end_str)
            start = max(0, file_size - suffix_len)
            end = file_size - 1

        if start >= file_size or end < start:
            resp = HttpResponse(status=416)
            resp["Content-Range"] = f"bytes */{file_size}"
            return resp

        end = min(end, file_size - 1)
        length = end - start + 1
        resp = StreamingHttpResponse(
            _iter_file_range(file_path, start, length),
            status=206,
            content_type=content_type,
        )
        resp["Content-Range"] = f"bytes {start}-{end}/{file_size}"
        resp["Content-Length"] = str(length)
    else:
        resp = FileResponse(open(file_path, "rb"), content_type=content_type)
        resp["Content-Length"] = str(file_size)

    resp["Accept-Ranges"] = "bytes"
    resp["X-Content-Type-Options"] = "nosniff"
    resp["Content-Disposition"] = "inline"
    resp["Cache-Control"] = "private, max-age=300"
    return resp
