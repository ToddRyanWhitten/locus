from django.urls import include, path
from rest_framework.routers import DefaultRouter
from rest_framework_simplejwt.views import TokenRefreshView

from .views import (
    CircleViewSet,
    TagViewSet,
    current_user_profile,
    healthz,
    login_user,
    register_user,
    serve_tag_media,
)

router = DefaultRouter()
router.register(r"circles", CircleViewSet, basename="circle")
router.register(r"tags", TagViewSet, basename="tag")

urlpatterns = [
    path("healthz/", healthz, name="healthz"),
    path("auth/register/", register_user, name="auth-register"),
    path("auth/login/", login_user, name="auth-login"),
    path("auth/refresh/", TokenRefreshView.as_view(), name="auth-refresh"),
    path("auth/me/", current_user_profile, name="auth-me"),
    path("media/<uuid:media_id>/", serve_tag_media, name="tag-media-serve"),
    path("", include(router.urls)),
]
