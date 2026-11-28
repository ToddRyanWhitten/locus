"""
Automated unit & integration tests for Locus Backend:
- Geofence unlock enforcement & NaN / out-of-range coordinate rejection
- Authenticated / HMAC-signed media delivery, HTTP Range streaming, and upload validation (anti-XSS)
- Cross-Circle IDOR protection, Circle admin role enforcement, and HIDDEN tag privacy
- Auth password validation, rate limiting, CORS configuration, and seed_demo production guard
"""

import io
import tempfile
from urllib.parse import urlparse

from django.contrib.auth.models import User
from django.core.cache import cache
from django.core.files.uploadedfile import SimpleUploadedFile
from django.core.management import call_command
from django.core.management.base import CommandError
from django.test import TestCase, override_settings
from PIL import Image
from rest_framework.test import APIClient

from core.media_security import sign_media_access
from core.models import Circle, CircleMembership, CircleMessage, Tag, TagMedia, TagUnlock


def _make_png_bytes(width: int = 8, height: int = 8) -> bytes:
    buf = io.BytesIO()
    Image.new("RGB", (width, height), color=(16, 185, 129)).save(buf, format="PNG")
    return buf.getvalue()


class GeofenceUnlockTests(TestCase):
    def setUp(self):
        cache.clear()
        self.client = APIClient()
        self.recorder = User.objects.create_user(username="dad", password="password123")
        self.viewer = User.objects.create_user(username="daughter", password="password123")

        self.circle = Circle.objects.create(name="Family", created_by=self.recorder)
        CircleMembership.objects.create(
            circle=self.circle, user=self.recorder, role=CircleMembership.Role.ADMIN
        )
        CircleMembership.objects.create(
            circle=self.circle, user=self.viewer, role=CircleMembership.Role.MEMBER
        )

        self.tag = Tag.objects.create(
            creator=self.recorder,
            title="Childhood Home",
            teaser_hint="Look for the oak tree",
            latitude=40.7128,
            longitude=-74.0060,
            unlock_radius_meters=50,
            story_text="Secret childhood story that requires standing here!",
        )
        self.tag.circles.add(self.circle)

    def test_locked_for_viewer_until_physically_visited(self):
        self.client.force_authenticate(user=self.viewer)

        # 1. Before visiting, story_text is None (locked)
        res = self.client.get(f"/api/tags/{self.tag.id}/")
        self.assertEqual(res.status_code, 200)
        self.assertFalse(res.data["is_unlocked"])
        self.assertIsNone(res.data["story_text"])

        # 2. Attempt unlock from 1,000 meters away -> Denied (403)
        far_res = self.client.post(
            f"/api/tags/{self.tag.id}/unlock/",
            {"latitude": 40.7228, "longitude": -74.0060},
            format="json",
        )
        self.assertEqual(far_res.status_code, 403)
        self.assertFalse(far_res.data["unlocked"])

        # 3. Attempt unlock from 10 meters away -> Permanently Unlocked (200)
        near_res = self.client.post(
            f"/api/tags/{self.tag.id}/unlock/",
            {"latitude": 40.71285, "longitude": -74.0060},
            format="json",
        )
        self.assertEqual(near_res.status_code, 200)
        self.assertTrue(near_res.data["unlocked"])
        self.assertEqual(
            near_res.data["tag"]["story_text"],
            "Secret childhood story that requires standing here!",
        )

        # 4. Subsequent GET on Web or Mobile (even without GPS coords) now stays unlocked!
        web_res = self.client.get(f"/api/tags/{self.tag.id}/")
        self.assertTrue(web_res.data["is_unlocked"])
        self.assertEqual(
            web_res.data["story_text"],
            "Secret childhood story that requires standing here!",
        )

    def test_unlock_rejects_nan_infinity_and_invalid_coordinates(self):
        self.client.force_authenticate(user=self.viewer)
        bad_payloads = [
            {"latitude": "nan", "longitude": "nan"},
            {"latitude": "inf", "longitude": -74.006},
            {"latitude": "-inf", "longitude": -74.006},
            {"latitude": 91.0, "longitude": 0.0},
            {"latitude": 40.0, "longitude": -181.0},
            {"latitude": True, "longitude": False},
            {"latitude": {"nested": 1}, "longitude": -74.0},
        ]
        for payload in bad_payloads:
            res = self.client.post(
                f"/api/tags/{self.tag.id}/unlock/", payload, format="json"
            )
            self.assertEqual(res.status_code, 400, f"Expected 400 for {payload}, got {res.status_code}")

        self.assertFalse(TagUnlock.objects.filter(tag=self.tag, user=self.viewer).exists())

    def test_create_tag_rejects_invalid_coordinates_and_radius(self):
        self.client.force_authenticate(user=self.recorder)
        res = self.client.post(
            "/api/tags/",
            {
                "title": "Bad Tag",
                "latitude": 120.0,
                "longitude": -74.0,
                "unlock_radius_meters": 0,
                "story_text": "nope",
            },
            format="json",
        )
        self.assertEqual(res.status_code, 400)


class MediaSecurityTests(TestCase):
    def setUp(self):
        cache.clear()
        self.tmp_media = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp_media.cleanup)
        self.override = override_settings(MEDIA_ROOT=self.tmp_media.name, SERVE_MEDIA=True)
        self.override.enable()
        self.addCleanup(self.override.disable)

        self.client = APIClient()
        self.recorder = User.objects.create_user(username="dad", password="password123")
        self.viewer = User.objects.create_user(username="daughter", password="password123")
        self.outsider = User.objects.create_user(username="outsider", password="password123")
        self.staff = User.objects.create_user(
            username="adminuser", password="password123", is_staff=True
        )

        self.circle = Circle.objects.create(name="Family", created_by=self.recorder)
        CircleMembership.objects.create(
            circle=self.circle, user=self.recorder, role=CircleMembership.Role.ADMIN
        )
        CircleMembership.objects.create(
            circle=self.circle, user=self.viewer, role=CircleMembership.Role.MEMBER
        )

        self.tag = Tag.objects.create(
            creator=self.recorder,
            title="Old Porch",
            latitude=40.7128,
            longitude=-74.0060,
            unlock_radius_meters=50,
            story_text="Porch memories",
        )
        self.tag.circles.add(self.circle)

    def _upload_sample_png(self):
        self.client.force_authenticate(user=self.recorder)
        png_file = SimpleUploadedFile("porch.png", _make_png_bytes(), content_type="image/png")
        res = self.client.post(
            f"/api/tags/{self.tag.id}/upload_media/",
            {"file": png_file, "caption": "Porch", "media_type": "IMAGE"},
            format="multipart",
        )
        self.assertEqual(res.status_code, 201)
        return res.data

    def test_media_requires_authorization_and_supports_signed_url_and_range(self):
        media_data = self._upload_sample_png()
        media_obj = TagMedia.objects.get(id=media_data["id"])
        signed_path = urlparse(media_data["file_url"])
        self.assertTrue(signed_path.path.startswith("/api/media/"))
        self.assertIn("sig=", signed_path.query)

        # 1. Direct /media/ path is blocked for anonymous and non-staff users
        anon_client = APIClient()
        self.assertEqual(anon_client.get(media_obj.file.url).status_code, 403)
        self.client.force_authenticate(user=self.viewer)
        self.assertEqual(self.client.get(media_obj.file.url).status_code, 403)

        # Staff session user can access /media/ for Django Admin links, with nosniff
        staff_client = APIClient()
        staff_client.force_login(self.staff)
        staff_res = staff_client.get(media_obj.file.url)
        self.assertEqual(staff_res.status_code, 200)
        self.assertEqual(staff_res["X-Content-Type-Options"], "nosniff")
        self.assertGreater(len(b"".join(staff_res.streaming_content)), 0)

        # 2. Anonymous request to /api/media/<id>/ without sig -> 401
        self.assertEqual(anon_client.get(f"/api/media/{media_obj.id}/").status_code, 401)

        # 3. Locked viewer cannot access /api/media/<id>/ even when authenticated -> 403
        self.client.force_authenticate(user=self.viewer)
        self.assertEqual(self.client.get(f"/api/media/{media_obj.id}/").status_code, 403)

        # 4. Tampered signature -> 403
        self.assertEqual(
            anon_client.get(f"/api/media/{media_obj.id}/?sig=tampered:sig").status_code, 403
        )

        # 5. Unlock tag as viewer -> signed URL works WITHOUT Authorization header (for <img>/<audio>)
        unlock_res = self.client.post(
            f"/api/tags/{self.tag.id}/unlock/",
            {"latitude": 40.7128, "longitude": -74.0060},
            format="json",
        )
        self.assertEqual(unlock_res.status_code, 200)
        viewer_media_url = unlock_res.data["tag"]["media_items"][0]["file_url"]
        parsed_viewer_url = urlparse(viewer_media_url)
        full_url = f"{parsed_viewer_url.path}?{parsed_viewer_url.query}"

        img_res = anon_client.get(full_url)
        self.assertEqual(img_res.status_code, 200)
        self.assertEqual(img_res["Content-Type"], "image/png")
        self.assertEqual(img_res["X-Content-Type-Options"], "nosniff")
        self.assertEqual(img_res["Accept-Ranges"], "bytes")
        self.assertEqual(len(b"".join(img_res.streaming_content)), len(_make_png_bytes()))

        # 6. HTTP Range support returns 206 Partial Content
        range_res = anon_client.get(full_url, HTTP_RANGE="bytes=0-9")
        self.assertEqual(range_res.status_code, 206)
        self.assertEqual(len(b"".join(range_res.streaming_content)), 10)
        self.assertTrue(range_res["Content-Range"].startswith("bytes 0-9/"))

        # 7. Expired signature returns 403
        with override_settings(MEDIA_URL_TTL_SECONDS=-1):
            expired_res = anon_client.get(full_url)
            self.assertEqual(expired_res.status_code, 403)

        # 8. Revoking circle membership immediately invalidates even an unexpired signed URL
        CircleMembership.objects.filter(circle=self.circle, user=self.viewer).delete()
        revoked_res = anon_client.get(full_url)
        self.assertEqual(revoked_res.status_code, 403)

    def test_upload_rejects_xss_files_and_disguised_images(self):
        self.client.force_authenticate(user=self.recorder)

        html_file = SimpleUploadedFile(
            "evil.html", b"<script>alert(1)</script>", content_type="text/html"
        )
        res_html = self.client.post(
            f"/api/tags/{self.tag.id}/upload_media/", {"file": html_file}, format="multipart"
        )
        self.assertEqual(res_html.status_code, 400)

        svg_file = SimpleUploadedFile(
            "evil.svg", b"<svg onload='alert(1)'/>", content_type="image/svg+xml"
        )
        res_svg = self.client.post(
            f"/api/tags/{self.tag.id}/upload_media/",
            {"file": svg_file, "media_type": "IMAGE"},
            format="multipart",
        )
        self.assertEqual(res_svg.status_code, 400)

        fake_jpg = SimpleUploadedFile(
            "disguised.jpg", b"<html><script>alert(1)</script></html>", content_type="image/jpeg"
        )
        res_fake = self.client.post(
            f"/api/tags/{self.tag.id}/upload_media/",
            {"file": fake_jpg, "media_type": "IMAGE"},
            format="multipart",
        )
        self.assertEqual(res_fake.status_code, 400)

        # Invalid duration_seconds returns 400 rather than 500
        good_png = SimpleUploadedFile("ok.png", _make_png_bytes(), content_type="image/png")
        res_dur = self.client.post(
            f"/api/tags/{self.tag.id}/upload_media/",
            {"file": good_png, "duration_seconds": "not-an-int"},
            format="multipart",
        )
        self.assertEqual(res_dur.status_code, 400)

    def test_signature_bound_to_specific_media_id(self):
        media_data = self._upload_sample_png()
        other_png = SimpleUploadedFile("other.png", _make_png_bytes(), content_type="image/png")
        other_res = self.client.post(
            f"/api/tags/{self.tag.id}/upload_media/",
            {"file": other_png, "media_type": "IMAGE"},
            format="multipart",
        )
        self.assertEqual(other_res.status_code, 201)

        sig_for_first = sign_media_access(media_data["id"], self.recorder.id)
        anon_client = APIClient()
        res = anon_client.get(f"/api/media/{other_res.data['id']}/?sig={sig_for_first}")
        self.assertEqual(res.status_code, 403)


class AuthorizationSecurityTests(TestCase):
    def setUp(self):
        cache.clear()
        self.client = APIClient()
        self.owner = User.objects.create_user(username="owner", password="password123")
        self.member = User.objects.create_user(username="member", password="password123")
        self.outsider = User.objects.create_user(username="outsider", password="password123")

        self.circle = Circle.objects.create(name="Private Family", created_by=self.owner)
        CircleMembership.objects.create(
            circle=self.circle, user=self.owner, role=CircleMembership.Role.ADMIN
        )
        CircleMembership.objects.create(
            circle=self.circle, user=self.member, role=CircleMembership.Role.MEMBER
        )

        self.other_circle = Circle.objects.create(name="Outsider Circle", created_by=self.outsider)
        CircleMembership.objects.create(
            circle=self.other_circle, user=self.outsider, role=CircleMembership.Role.ADMIN
        )

    def test_cannot_attach_tag_to_unauthorized_circle(self):
        self.client.force_authenticate(user=self.outsider)
        before_msgs = CircleMessage.objects.filter(circle=self.circle).count()
        res = self.client.post(
            "/api/tags/",
            {
                "title": "Spam Tag",
                "latitude": 40.7128,
                "longitude": -74.006,
                "story_text": "Injected",
                "circle_ids": [str(self.circle.id)],
            },
            format="json",
        )
        self.assertEqual(res.status_code, 400)
        self.assertEqual(CircleMessage.objects.filter(circle=self.circle).count(), before_msgs)

    def test_non_admin_member_cannot_update_or_delete_circle(self):
        self.client.force_authenticate(user=self.member)
        patch_res = self.client.patch(
            f"/api/circles/{self.circle.id}/", {"name": "Hijacked"}, format="json"
        )
        self.assertEqual(patch_res.status_code, 403)

        del_res = self.client.delete(f"/api/circles/{self.circle.id}/")
        self.assertEqual(del_res.status_code, 403)
        self.assertTrue(Circle.objects.filter(id=self.circle.id).exists())

        # Circle admin CAN update and delete
        self.client.force_authenticate(user=self.owner)
        ok_patch = self.client.patch(
            f"/api/circles/{self.circle.id}/", {"name": "Renamed Family"}, format="json"
        )
        self.assertEqual(ok_patch.status_code, 200)

    def test_circle_message_cannot_link_foreign_or_hidden_or_invalid_tag(self):
        foreign_tag = Tag.objects.create(
            creator=self.outsider,
            title="Secret Outsider Tag",
            latitude=40.0,
            longitude=-74.0,
            story_text="secret",
        )
        foreign_tag.circles.add(self.other_circle)

        hidden_tag = Tag.objects.create(
            creator=self.owner,
            title="Hidden Surprise",
            latitude=40.0,
            longitude=-74.0,
            visibility=Tag.Visibility.HIDDEN,
            story_text="surprise",
        )
        hidden_tag.circles.add(self.circle)

        self.client.force_authenticate(user=self.member)
        # Foreign tag UUID -> 400
        res_foreign = self.client.post(
            f"/api/circles/{self.circle.id}/messages/",
            {"text": "probe", "tag_id": str(foreign_tag.id)},
            format="json",
        )
        self.assertEqual(res_foreign.status_code, 400)

        # Malformed tag_id -> 400 (not 500)
        res_bad = self.client.post(
            f"/api/circles/{self.circle.id}/messages/",
            {"text": "probe", "tag_id": "not-a-uuid"},
            format="json",
        )
        self.assertEqual(res_bad.status_code, 400)

        # Un-unlocked hidden tag -> 400
        res_hidden = self.client.post(
            f"/api/circles/{self.circle.id}/messages/",
            {"text": "probe", "tag_id": str(hidden_tag.id)},
            format="json",
        )
        self.assertEqual(res_hidden.status_code, 400)

    def test_hidden_tag_protected_on_retrieve_and_distant_unlock(self):
        hidden_tag = Tag.objects.create(
            creator=self.owner,
            title="Secret Spot",
            latitude=40.7128,
            longitude=-74.0060,
            unlock_radius_meters=50,
            visibility=Tag.Visibility.HIDDEN,
            story_text="Found me!",
        )
        hidden_tag.circles.add(self.circle)

        self.client.force_authenticate(user=self.member)
        # Out of range: hidden from list, retrieve (404), and distant unlock (404, no distance leak)
        list_res = self.client.get("/api/tags/")
        self.assertEqual(list_res.status_code, 200)
        self.assertEqual(len(list_res.data), 0)

        retrieve_res = self.client.get(f"/api/tags/{hidden_tag.id}/")
        self.assertEqual(retrieve_res.status_code, 404)

        far_unlock = self.client.post(
            f"/api/tags/{hidden_tag.id}/unlock/",
            {"latitude": 40.8, "longitude": -74.0},
            format="json",
        )
        self.assertEqual(far_unlock.status_code, 404)

        # Within 1.5x radius -> visible on retrieve with GPS
        nearby_retrieve = self.client.get(
            f"/api/tags/{hidden_tag.id}/?lat=40.7129&lng=-74.0060"
        )
        self.assertEqual(nearby_retrieve.status_code, 200)

        # Within unlock radius -> unlocks cleanly
        near_unlock = self.client.post(
            f"/api/tags/{hidden_tag.id}/unlock/",
            {"latitude": 40.7128, "longitude": -74.0060},
            format="json",
        )
        self.assertEqual(near_unlock.status_code, 200)
        self.assertTrue(near_unlock.data["unlocked"])


class AuthAndConfigSecurityTests(TestCase):
    def setUp(self):
        cache.clear()
        self.client = APIClient()

    def test_register_enforces_password_validators(self):
        res = self.client.post(
            "/api/auth/register/",
            {"username": "newuser", "email": "new@example.com", "password": "123"},
            format="json",
        )
        self.assertEqual(res.status_code, 400)
        self.assertFalse(User.objects.filter(username="newuser").exists())

        ok_res = self.client.post(
            "/api/auth/register/",
            {
                "username": "newuser",
                "email": "new@example.com",
                "password": "StrongFamilyPassword!2026",
            },
            format="json",
        )
        self.assertEqual(ok_res.status_code, 201)

    def test_login_is_rate_limited(self):
        # Default auth throttle is 10/minute; 11th request should return 429
        statuses = []
        for _ in range(11):
            r = self.client.post(
                "/api/auth/login/",
                {"username": "nobody", "password": "wrong"},
                format="json",
            )
            statuses.append(r.status_code)
        self.assertIn(429, statuses)

    def test_cors_blocks_untrusted_origins_and_credentials(self):
        res = self.client.get(
            "/api/auth/me/",
            HTTP_ORIGIN="https://evil.example.com",
        )
        self.assertNotIn("Access-Control-Allow-Origin", res)
        self.assertNotIn("Access-Control-Allow-Credentials", res)

    def test_seed_demo_refuses_to_run_when_debug_false_without_force(self):
        with override_settings(DEBUG=False):
            with self.assertRaises(CommandError):
                call_command("seed_demo")


class FunctionalBugRegressionTests(TestCase):
    def setUp(self):
        cache.clear()
        self.client = APIClient()
        self.user = User.objects.create_user(
            username="tester", password="StrongPassword!2026", is_staff=True
        )
        self.circle = Circle.objects.create(name="Chat Circle", created_by=self.user)
        CircleMembership.objects.create(
            circle=self.circle, user=self.user, role=CircleMembership.Role.ADMIN
        )

    def test_circle_messages_returns_newest_150_in_chronological_order(self):
        from datetime import timedelta
        from django.utils import timezone

        base_time = timezone.now() - timedelta(minutes=200)
        # Create 160 messages with distinct timestamps; endpoint should return #10..#159 ascending
        msgs = [
            CircleMessage(circle=self.circle, sender=self.user, text=f"msg-{i}")
            for i in range(160)
        ]
        created = CircleMessage.objects.bulk_create(msgs)
        for i, m in enumerate(created):
            m.created_at = base_time + timedelta(seconds=i)
        CircleMessage.objects.bulk_update(created, ["created_at"])

        self.client.force_authenticate(user=self.user)
        res = self.client.get(f"/api/circles/{self.circle.id}/messages/")
        self.assertEqual(res.status_code, 200)
        self.assertEqual(len(res.data), 150)
        self.assertEqual(res.data[0]["text"], "msg-10")
        self.assertEqual(res.data[-1]["text"], "msg-159")

    def test_jwt_refresh_endpoint_issues_new_access_token(self):
        login_res = self.client.post(
            "/api/auth/login/",
            {"username": "tester", "password": "StrongPassword!2026"},
            format="json",
        )
        self.assertEqual(login_res.status_code, 200)
        refresh_token = login_res.data["refresh"]

        refresh_res = self.client.post(
            "/api/auth/refresh/",
            {"refresh": refresh_token},
            format="json",
        )
        self.assertEqual(refresh_res.status_code, 200)
        self.assertIn("access", refresh_res.data)

        me_client = APIClient()
        me_client.credentials(HTTP_AUTHORIZATION=f"Bearer {refresh_res.data['access']}")
        me_res = me_client.get("/api/auth/me/")
        self.assertEqual(me_res.status_code, 200)
        self.assertEqual(me_res.data["username"], "tester")

    def test_admin_log_viewer_handles_invalid_and_extreme_limit_param(self):
        self.client.force_login(self.user)
        bad_res = self.client.get("/admin/operations/logs/?limit=notanumber")
        self.assertEqual(bad_res.status_code, 200)
        self.assertEqual(bad_res.context["line_limit"], 250)

        huge_res = self.client.get("/admin/operations/logs/?limit=999999")
        self.assertEqual(huge_res.status_code, 200)
        self.assertEqual(huge_res.context["line_limit"], 2000)

        zero_res = self.client.get("/admin/operations/logs/?limit=-5")
        self.assertEqual(zero_res.status_code, 200)
        self.assertEqual(zero_res.context["line_limit"], 1)
