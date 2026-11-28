"""
REST API Views for Locus.

Provides endpoints for:
- Authentication & User switching (including quick demo user login for testing Recorder vs. Daughter/Viewer flows).
- Circle management, invite code joining, and Circle Group Chat messages.
- Tag creation, editing, deletion, media upload, and Geofence Proximity Unlocking.
"""

import logging
import uuid
from pathlib import Path

from django.conf import settings
from django.contrib.auth.models import User
from django.contrib.auth.password_validation import validate_password
from django.contrib.gis.db.models.functions import Distance
from django.contrib.gis.geos import Point
from django.core.exceptions import ValidationError as DjangoValidationError
from django.db import DatabaseError, connection, transaction
from django.db.models import Count, ExpressionWrapper, F, FloatField, Q
from django.shortcuts import get_object_or_404
from rest_framework import permissions, status, viewsets
from rest_framework.decorators import action, api_view, permission_classes, throttle_classes
from rest_framework.parsers import FormParser, JSONParser, MultiPartParser
from rest_framework.response import Response
from rest_framework.throttling import SimpleRateThrottle, UserRateThrottle
from rest_framework_simplejwt.tokens import RefreshToken

from .geo import calculate_distance_meters, parse_coordinates
from .media_security import (
    build_media_file_response,
    get_safe_content_type,
    user_can_access_tag_media,
    validate_uploaded_media,
    verify_media_signature,
)
from .models import (
    Circle,
    CircleMembership,
    CircleMessage,
    Tag,
    TagMedia,
    TagUnlock,
    UserProfile,
)
from .serializers import (
    CircleMessageSerializer,
    CircleSerializer,
    CurrentUserSerializer,
    TagCreateUpdateSerializer,
    TagMediaSerializer,
    TagSerializer,
)

logger = logging.getLogger("locus")


class AuthRateThrottle(SimpleRateThrottle):
    """Per-IP rate limit for login & registration endpoints."""

    scope = "auth"

    def get_cache_key(self, request, view):
        return self.cache_format % {
            "scope": self.scope,
            "ident": self.get_ident(request),
        }


class InviteJoinRateThrottle(UserRateThrottle):
    """Per-user rate limit for guessing Circle invite codes."""

    scope = "invite_join"


@api_view(["POST"])
@permission_classes([permissions.AllowAny])
@throttle_classes([AuthRateThrottle])
def register_user(request):
    """Register a new user account and return JWT tokens."""
    username = (request.data.get("username") or "").strip()
    email = (request.data.get("email") or "").strip()
    password = request.data.get("password") or ""
    display_name = (request.data.get("display_name") or username).strip()

    if not username or not password:
        return Response(
            {"error": "Username and password are required."},
            status=status.HTTP_400_BAD_REQUEST,
        )
    if User.objects.filter(username__iexact=username).exists():
        return Response(
            {"error": "A user with that username already exists."},
            status=status.HTTP_400_BAD_REQUEST,
        )

    candidate_user = User(username=username, email=email)
    try:
        validate_password(password, user=candidate_user)
    except DjangoValidationError as exc:
        return Response(
            {"error": " ".join(exc.messages)},
            status=status.HTTP_400_BAD_REQUEST,
        )

    user = User.objects.create_user(username=username, email=email, password=password)
    profile, _ = UserProfile.objects.get_or_create(user=user)
    profile.display_name = display_name
    profile.save()

    refresh = RefreshToken.for_user(user)
    return Response(
        {
            "user": CurrentUserSerializer(user).data,
            "access": str(refresh.access_token),
            "refresh": str(refresh),
        },
        status=status.HTTP_201_CREATED,
    )


@api_view(["POST"])
@permission_classes([permissions.AllowAny])
@throttle_classes([AuthRateThrottle])
def login_user(request):
    """Authenticate with username & password and receive JWT tokens + user profile."""
    from django.contrib.auth import authenticate

    username = (request.data.get("username") or "").strip()
    password = request.data.get("password") or ""

    user = authenticate(request, username=username, password=password)
    if not user:
        return Response(
            {"error": "Invalid username or password."},
            status=status.HTTP_401_UNAUTHORIZED,
        )

    refresh = RefreshToken.for_user(user)
    logger.info(f"User '{user.username}' signed in via API")
    return Response(
        {
            "user": CurrentUserSerializer(user).data,
            "access": str(refresh.access_token),
            "refresh": str(refresh),
        }
    )


@api_view(["GET"])
@permission_classes([permissions.IsAuthenticated])
def current_user_profile(request):
    """Return the authenticated user's profile and storage quota metrics."""
    return Response(CurrentUserSerializer(request.user).data)


@api_view(["GET"])
@permission_classes([permissions.AllowAny])
@throttle_classes([])
def healthz(request):
    """Lightweight liveness/readiness probe for Fly.io & container orchestrators."""
    try:
        with connection.cursor() as cursor:
            cursor.execute("SELECT 1")
            cursor.fetchone()
    except DatabaseError:
        return Response(
            {"status": "error", "database": "unavailable"},
            status=status.HTTP_503_SERVICE_UNAVAILABLE,
        )
    return Response({"status": "ok", "database": "ok"})


@api_view(["GET"])
@permission_classes([permissions.AllowAny])
def serve_tag_media(request, media_id):
    """
    Authorized media delivery endpoint (`GET /api/media/{media_id}/`).
    Accepts either:
      1. A short-lived HMAC signature (`?sig=...`) generated by TagMediaSerializer
         for browser <img>/<audio>/<video> and mobile media players, OR
      2. A standard authenticated request (JWT / Session).
    In BOTH cases, authorization is re-checked live against the database so
    revoked circle memberships or locked tags cannot access private media.
    """
    media = get_object_or_404(TagMedia.objects.select_related("tag"), id=media_id)

    sig = request.query_params.get("sig")
    if sig is not None:
        signed_user_id = verify_media_signature(sig, media.id)
        if signed_user_id is None:
            return Response(
                {"error": "Invalid or expired media signature."},
                status=status.HTTP_403_FORBIDDEN,
            )
        user = User.objects.filter(id=signed_user_id, is_active=True).first()
    else:
        user = request.user if request.user and request.user.is_authenticated else None

    if not user:
        return Response(
            {"error": "Authentication required to access media."},
            status=status.HTTP_401_UNAUTHORIZED,
        )

    if not user_can_access_tag_media(user, media.tag):
        return Response(
            {"error": "You must unlock this memory to access its media."},
            status=status.HTTP_403_FORBIDDEN,
        )

    if not media.file:
        return Response({"error": "Media file missing."}, status=status.HTTP_404_NOT_FOUND)

    media_root = Path(settings.MEDIA_ROOT).resolve()
    try:
        file_path = Path(media.file.path).resolve()
    except (ValueError, NotImplementedError):
        return Response({"error": "Media file unavailable."}, status=status.HTTP_404_NOT_FOUND)

    if not file_path.is_relative_to(media_root) or not file_path.is_file():
        return Response({"error": "Media file not found."}, status=status.HTTP_404_NOT_FOUND)

    content_type = get_safe_content_type(media.file.name, media.media_type)
    return build_media_file_response(request, file_path, content_type)


class CircleViewSet(viewsets.ModelViewSet):
    """
    Manage shared family/friend Circles, invite codes, and group chat messages.
    """

    serializer_class = CircleSerializer
    permission_classes = [permissions.IsAuthenticated]

    def get_queryset(self):
        return (
            Circle.objects.filter(members=self.request.user)
            .select_related("created_by__profile")
            .prefetch_related("memberships__user__profile")
            .annotate(annotated_tag_count=Count("tags", distinct=True))
            .distinct()
        )

    @staticmethod
    def _is_circle_admin(circle: Circle, user: User) -> bool:
        if user.is_staff or circle.created_by_id == user.id:
            return True
        return CircleMembership.objects.filter(
            circle=circle, user=user, role=CircleMembership.Role.ADMIN
        ).exists()

    def perform_create(self, serializer):
        circle = serializer.save(created_by=self.request.user)
        CircleMembership.objects.create(
            circle=circle,
            user=self.request.user,
            role=CircleMembership.Role.ADMIN,
        )
        CircleMessage.objects.create(
            circle=circle,
            sender=self.request.user,
            text=f"Created the '{circle.name}' memory circle.",
            is_system_event=True,
        )

    def update(self, request, *args, **kwargs):
        circle = self.get_object()
        if not self._is_circle_admin(circle, request.user):
            return Response(
                {"error": "Only a Circle admin can modify this Circle."},
                status=status.HTTP_403_FORBIDDEN,
            )
        return super().update(request, *args, **kwargs)

    def destroy(self, request, *args, **kwargs):
        circle = self.get_object()
        if not self._is_circle_admin(circle, request.user):
            return Response(
                {"error": "Only a Circle admin can delete this Circle."},
                status=status.HTTP_403_FORBIDDEN,
            )
        return super().destroy(request, *args, **kwargs)

    @action(detail=False, methods=["post"], throttle_classes=[InviteJoinRateThrottle])
    def join(self, request):
        """Join a Circle using its invite code."""
        invite_code = (request.data.get("invite_code") or "").strip().upper()
        if not invite_code:
            return Response(
                {"error": "Invite code is required."},
                status=status.HTTP_400_BAD_REQUEST,
            )
        circle = Circle.objects.filter(invite_code__iexact=invite_code).first()
        if not circle:
            return Response(
                {"error": "No Circle found with that invite code."},
                status=status.HTTP_404_NOT_FOUND,
            )

        membership, created = CircleMembership.objects.get_or_create(
            circle=circle,
            user=request.user,
            defaults={"role": CircleMembership.Role.MEMBER},
        )
        if created:
            CircleMessage.objects.create(
                circle=circle,
                sender=request.user,
                text=f"{request.user.profile.display_name or request.user.username} joined the circle!",
                is_system_event=True,
            )
            logger.info(f"User '{request.user.username}' joined Circle '{circle.name}'")

        return Response(CircleSerializer(circle, context={"request": request}).data)

    @action(detail=True, methods=["get", "post"])
    def messages(self, request, pk=None):
        """Get or post group chat messages for this Circle."""
        circle = self.get_object()
        if request.method == "GET":
            msgs = list(
                circle.messages.select_related("sender__profile", "tag")
                .order_by("-created_at", "-id")[:150]
            )
            msgs.reverse()
            return Response(
                CircleMessageSerializer(msgs, many=True, context={"request": request}).data
            )

        text = (request.data.get("text") or "").strip()
        tag_id = request.data.get("tag_id")
        if not text:
            return Response(
                {"error": "Message text cannot be empty."},
                status=status.HTTP_400_BAD_REQUEST,
            )

        linked_tag = None
        if tag_id:
            try:
                parsed_tag_id = uuid.UUID(str(tag_id))
            except (ValueError, TypeError, AttributeError):
                return Response(
                    {"error": "Invalid tag_id."},
                    status=status.HTTP_400_BAD_REQUEST,
                )
            linked_tag = Tag.objects.filter(id=parsed_tag_id, circles=circle).first()
            if not linked_tag:
                return Response(
                    {"error": "Referenced tag not found in this circle."},
                    status=status.HTTP_400_BAD_REQUEST,
                )
            if (
                linked_tag.visibility == Tag.Visibility.HIDDEN
                and linked_tag.creator_id != request.user.id
                and not request.user.is_staff
                and not TagUnlock.objects.filter(tag=linked_tag, user=request.user).exists()
            ):
                return Response(
                    {"error": "Referenced tag not found in this circle."},
                    status=status.HTTP_400_BAD_REQUEST,
                )

        msg = CircleMessage.objects.create(
            circle=circle,
            sender=request.user,
            tag=linked_tag,
            text=text,
            is_system_event=False,
        )
        return Response(
            CircleMessageSerializer(msg, context={"request": request}).data,
            status=status.HTTP_201_CREATED,
        )


class TagViewSet(viewsets.ModelViewSet):
    """
    Create, edit, delete, list, and geofence-unlock location Tags.
    """

    permission_classes = [permissions.IsAuthenticated]
    parser_classes = [JSONParser, MultiPartParser, FormParser]

    def _get_viewer_coords(self):
        lat_str = self.request.query_params.get("lat")
        lon_str = self.request.query_params.get("lng") or self.request.query_params.get("lon")
        if lat_str is not None and lon_str is not None:
            try:
                return parse_coordinates(lat_str, lon_str)
            except ValueError:
                return None
        return None

    def get_queryset(self):
        user = self.request.user
        circle_id = self.request.query_params.get("circle_id")

        qs = (
            Tag.objects.filter(Q(creator=user) | Q(circles__members=user))
            .select_related("creator__profile")
            .prefetch_related("media_items", "circles", "unlocks")
            .distinct()
        )
        if circle_id:
            try:
                parsed_circle_id = uuid.UUID(str(circle_id))
            except (ValueError, TypeError):
                return Tag.objects.none()
            qs = qs.filter(circles__id=parsed_circle_id)

        viewer_coords = self._get_viewer_coords()
        if viewer_coords is not None:
            viewer_lat, viewer_lon = viewer_coords
            viewer_point = Point(viewer_lon, viewer_lat, srid=4326)
            qs = qs.annotate(distance=Distance("location", viewer_point))
        return qs

    def get_serializer_context(self):
        ctx = super().get_serializer_context()
        user = self.request.user
        if user.is_authenticated:
            ctx["unlocked_tag_ids"] = set(
                TagUnlock.objects.filter(user=user).values_list("tag_id", flat=True)
            )
        viewer_coords = self._get_viewer_coords()
        if viewer_coords is not None:
            ctx["viewer_lat"], ctx["viewer_lon"] = viewer_coords
        return ctx

    def get_serializer_class(self):
        if self.action in ("create", "update", "partial_update"):
            return TagCreateUpdateSerializer
        return TagSerializer

    @staticmethod
    def _is_hidden_tag_visible(tag: Tag, user: User, unlocked_ids: set, viewer_lat, viewer_lon) -> bool:
        if tag.visibility != Tag.Visibility.HIDDEN:
            return True
        if user.is_staff or tag.creator_id == user.id or tag.id in unlocked_ids:
            return True
        annotated_dist = getattr(tag, "distance", None)
        if annotated_dist is not None:
            return float(annotated_dist.m) <= (tag.unlock_radius_meters * 1.5)
        if viewer_lat is not None and viewer_lon is not None:
            dist = calculate_distance_meters(viewer_lat, viewer_lon, tag.latitude, tag.longitude)
            # Reveal hidden surprise pin when within unlock_radius_meters * 1.5
            return dist <= (tag.unlock_radius_meters * 1.5)
        return False

    def list(self, request, *args, **kwargs):
        """
        Return Tags visible to the user, using PostGIS geography queries (`ST_DWithin` / `ST_Distance`)
        for `HIDDEN` tag proximity filtering when `?lat=...&lng=...` are provided.
        """
        queryset = self.filter_queryset(self.get_queryset())
        ctx = self.get_serializer_context()
        unlocked_ids = ctx.get("unlocked_tag_ids", set())
        viewer_lat = ctx.get("viewer_lat")
        viewer_lon = ctx.get("viewer_lon")

        if not request.user.is_staff:
            visibility_q = (
                Q(visibility=Tag.Visibility.TEASER)
                | Q(creator=request.user)
                | Q(id__in=unlocked_ids)
            )
            if viewer_lat is not None and viewer_lon is not None:
                viewer_point = Point(viewer_lon, viewer_lat, srid=4326)
                reveal_radius = ExpressionWrapper(
                    F("unlock_radius_meters") * 1.5,
                    output_field=FloatField(),
                )
                visibility_q |= Q(location__dwithin=(viewer_point, reveal_radius))
            queryset = queryset.filter(visibility_q)

        serializer = TagSerializer(queryset, many=True, context=ctx)
        return Response(serializer.data)

    def retrieve(self, request, *args, **kwargs):
        tag = self.get_object()
        ctx = self.get_serializer_context()
        if not self._is_hidden_tag_visible(
            tag,
            request.user,
            ctx.get("unlocked_tag_ids", set()),
            ctx.get("viewer_lat"),
            ctx.get("viewer_lon"),
        ):
            return Response({"detail": "Not found."}, status=status.HTTP_404_NOT_FOUND)
        return Response(TagSerializer(tag, context=ctx).data)

    def create(self, request, *args, **kwargs):
        serializer = self.get_serializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        tag = serializer.save(creator=request.user)

        # If no circle_ids were explicitly passed, attach to the user's circles by default
        if not tag.circles.exists():
            user_circles = Circle.objects.filter(members=request.user)
            tag.circles.set(user_circles)

        # Post a celebratory system message to each shared Circle's group chat
        for circle in tag.circles.all():
            teaser_note = (
                f"📍 {request.user.profile.display_name or request.user.username} "
                f"tagged a new memory: '{tag.title}'"
                if tag.visibility == Tag.Visibility.TEASER
                else f"🤫 {request.user.profile.display_name or request.user.username} "
                f"hid a surprise memory somewhere in the world!"
            )
            CircleMessage.objects.create(
                circle=circle,
                sender=request.user,
                tag=tag if tag.visibility == Tag.Visibility.TEASER else None,
                text=teaser_note,
                is_system_event=True,
            )

        output = TagSerializer(tag, context=self.get_serializer_context()).data
        return Response(output, status=status.HTTP_201_CREATED)

    def update(self, request, *args, **kwargs):
        tag = self.get_object()
        if tag.creator_id != request.user.id and not request.user.is_staff:
            return Response(
                {"error": "Only the creator of a tag can edit it."},
                status=status.HTTP_403_FORBIDDEN,
            )
        partial = kwargs.pop("partial", False)
        serializer = self.get_serializer(tag, data=request.data, partial=partial)
        serializer.is_valid(raise_exception=True)
        tag = serializer.save()
        return Response(TagSerializer(tag, context=self.get_serializer_context()).data)

    def destroy(self, request, *args, **kwargs):
        tag = self.get_object()
        if tag.creator_id != request.user.id and not request.user.is_staff:
            return Response(
                {"error": "Only the creator of a tag can delete it."},
                status=status.HTTP_403_FORBIDDEN,
            )
        return super().destroy(request, *args, **kwargs)

    @action(detail=True, methods=["post"])
    def unlock(self, request, pk=None):
        """
        Geofence Gatekeeper Endpoint (`POST /api/tags/{id}/unlock/`).
        Requires `latitude` and `longitude` in the request body.
        Verifies the viewer is physically within `tag.unlock_radius_meters`
        of the Tag's coordinates. Once verified, creates a permanent `TagUnlock`
        record so the memory is unlocked on both Mobile and the End-User Web Portal!
        """
        tag = self.get_object()
        lat = request.data.get("latitude")
        lon = request.data.get("longitude")

        if lat is None or lon is None:
            return Response(
                {"error": "Current GPS latitude and longitude are required to unlock a tag."},
                status=status.HTTP_400_BAD_REQUEST,
            )

        try:
            viewer_lat, viewer_lon = parse_coordinates(lat, lon)
        except ValueError as exc:
            return Response(
                {"error": f"Invalid GPS coordinates: {exc}"},
                status=status.HTTP_400_BAD_REQUEST,
            )

        viewer_point = Point(viewer_lon, viewer_lat, srid=4326)
        postgis_dist = (
            Tag.objects.filter(pk=tag.pk)
            .annotate(distance=Distance("location", viewer_point))
            .values_list("distance", flat=True)
            .first()
        )
        distance_m = (
            round(float(postgis_dist.m), 2)
            if postgis_dist is not None
            else calculate_distance_meters(viewer_lat, viewer_lon, tag.latitude, tag.longitude)
        )
        if postgis_dist is not None:
            tag.distance = postgis_dist

        if distance_m > tag.unlock_radius_meters:
            if (
                tag.visibility == Tag.Visibility.HIDDEN
                and tag.creator_id != request.user.id
                and not request.user.is_staff
                and not TagUnlock.objects.filter(tag=tag, user=request.user).exists()
                and distance_m > (tag.unlock_radius_meters * 1.5)
            ):
                return Response({"detail": "Not found."}, status=status.HTTP_404_NOT_FOUND)
            logger.warning(
                f"GEOFENCE DENIED: User '{request.user.username}' attempted to unlock "
                f"'{tag.title}' from {distance_m:.1f}m away (required <= {tag.unlock_radius_meters}m)"
            )
            return Response(
                {
                    "unlocked": False,
                    "distance_meters": distance_m,
                    "unlock_radius_meters": tag.unlock_radius_meters,
                    "meters_remaining": round(distance_m - tag.unlock_radius_meters, 1),
                    "error": (
                        f"You are {distance_m:.0f}m away from '{tag.title}'. "
                        f"Walk within {tag.unlock_radius_meters}m to unlock this memory!"
                    ),
                },
                status=status.HTTP_403_FORBIDDEN,
            )

        unlock_obj, created = TagUnlock.objects.get_or_create(
            tag=tag,
            user=request.user,
            defaults={
                "unlock_latitude": viewer_lat,
                "unlock_longitude": viewer_lon,
                "distance_meters": distance_m,
            },
        )

        if created:
            for circle in tag.circles.all():
                CircleMessage.objects.create(
                    circle=circle,
                    sender=request.user,
                    tag=tag,
                    text=(
                        f"🔓 {request.user.profile.display_name or request.user.username} "
                        f"visited and unlocked '{tag.title}' ({distance_m:.0f}m from pin)!"
                    ),
                    is_system_event=True,
                )

        ctx = self.get_serializer_context()
        ctx["viewer_lat"] = viewer_lat
        ctx["viewer_lon"] = viewer_lon
        if "unlocked_tag_ids" in ctx:
            ctx["unlocked_tag_ids"].add(tag.id)

        return Response(
            {
                "unlocked": True,
                "newly_unlocked": created,
                "distance_meters": distance_m,
                "tag": TagSerializer(tag, context=ctx).data,
            }
        )

    @action(
        detail=True,
        methods=["post"],
        parser_classes=[MultiPartParser, FormParser],
    )
    def upload_media(self, request, pk=None):
        """
        Attach an image, audio recording/song, or video file to a Tag.
        Validates file types/image content and enforces the tag creator's storage quota.
        """
        tag = self.get_object()
        if tag.creator_id != request.user.id and not request.user.is_staff:
            return Response(
                {"error": "Only the tag creator can upload media to this tag."},
                status=status.HTTP_403_FORBIDDEN,
            )

        uploaded_file = request.FILES.get("file")
        if not uploaded_file:
            return Response(
                {"error": "No media file provided."},
                status=status.HTTP_400_BAD_REQUEST,
            )

        try:
            media_type = validate_uploaded_media(
                uploaded_file, request.data.get("media_type") or ""
            )
        except DjangoValidationError as exc:
            return Response(
                {"error": " ".join(exc.messages)},
                status=status.HTTP_400_BAD_REQUEST,
            )

        caption = (request.data.get("caption") or "").strip()
        raw_duration = request.data.get("duration_seconds")
        parsed_duration = None
        if raw_duration not in (None, ""):
            try:
                parsed_duration = int(raw_duration)
                if parsed_duration < 0:
                    raise ValueError("Duration must be non-negative.")
            except (TypeError, ValueError):
                return Response(
                    {"error": "duration_seconds must be a non-negative integer."},
                    status=status.HTTP_400_BAD_REQUEST,
                )

        # Ensure the tag creator has a profile, then lock it during quota check + write
        UserProfile.objects.get_or_create(user=tag.creator)
        with transaction.atomic():
            profile = UserProfile.objects.select_for_update().get(user=tag.creator)
            projected_bytes = profile.storage_used_bytes + uploaded_file.size
            quota_bytes = profile.storage_quota_mb * 1024 * 1024
            if projected_bytes > quota_bytes:
                return Response(
                    {
                        "error": (
                            f"Upload exceeds storage quota of {profile.storage_quota_mb} MB "
                            f"(currently using {profile.storage_used_mb} MB)."
                        )
                    },
                    status=status.HTTP_413_REQUEST_ENTITY_TOO_LARGE,
                )

            media = TagMedia.objects.create(
                tag=tag,
                media_type=media_type,
                file=uploaded_file,
                caption=caption,
                file_size_bytes=uploaded_file.size,
                duration_seconds=parsed_duration,
            )

        logger.info(
            f"Uploaded {media_type} ({uploaded_file.size} bytes) to Tag '{tag.title}' "
            f"by '{request.user.username}'"
        )
        return Response(
            TagMediaSerializer(media, context={"request": request}).data,
            status=status.HTTP_201_CREATED,
        )

    @action(
        detail=True,
        methods=["delete"],
        url_path="media/(?P<media_id>[^/.]+)",
    )
    def delete_media(self, request, pk=None, media_id=None):
        """Delete a media item from a Tag."""
        tag = self.get_object()
        if tag.creator_id != request.user.id and not request.user.is_staff:
            return Response(
                {"error": "Only the tag creator can remove media."},
                status=status.HTTP_403_FORBIDDEN,
            )
        try:
            parsed_media_id = uuid.UUID(str(media_id))
        except (ValueError, TypeError):
            return Response({"detail": "Not found."}, status=status.HTTP_404_NOT_FOUND)
        media = get_object_or_404(TagMedia, id=parsed_media_id, tag=tag)
        media.delete()
        return Response(status=status.HTTP_204_NO_CONTENT)
