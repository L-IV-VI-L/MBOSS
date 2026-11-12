"""公共协议跨越 DRF、Django 路由和 CSRF 边界，错误不能携带内部配置或输入值。"""

from django.core.exceptions import ValidationError
from django.db import DatabaseError
from django.test import SimpleTestCase, override_settings
from django.urls import include, path
from rest_framework import exceptions, permissions
from rest_framework.response import Response
from rest_framework.views import APIView


class FailureView(APIView):
    """只在测试 URLConf 注册的故障探针，不访问数据库或进入正式路由。"""
    permission_classes = [permissions.AllowAny]
    authentication_classes = []

    def get(self, request, kind):
        if kind == "database":
            raise DatabaseError("private SQL credential")
        if kind == "validation":
            raise ValidationError({"salary": "private stored salary"})
        if kind == "throttle":
            raise exceptions.Throttled(wait=17, detail="private source")
        if kind == "unknown":
            raise ValueError("private configuration")
        if kind == "body":
            return Response({"private": "untrusted error body"}, status=400)
        raise exceptions.NotAcceptable("private format")


urlpatterns = [
    path("api/protocol-probe/<str:kind>/", FailureView.as_view()),
    path("", include("config.urls")),
]


@override_settings(ROOT_URLCONF=__name__, ALLOWED_HOSTS=["testserver"])
class APIProtocolTests(SimpleTestCase):
    """无数据库可用时公共错误与进程存活仍能安全返回。"""

    def test_framework_404_is_safe_json_even_when_debug_is_enabled(self):
        for debug in (True, False):
            with self.subTest(debug=debug), override_settings(DEBUG=debug):
                response = self.client.get("/api/nonexistent-private-route/")
                self.assertEqual(response.status_code, 404)
                self.assertEqual(response.json()["code"], "not_found")
                self.assertNotIn("nonexistent", response.content.decode())
                self.assertEqual(response["Cache-Control"], "no-store")

    def test_health_method_rejection_keeps_allow_header_and_json_contract(self):
        response = self.client.post("/api/infra/health/")
        self.assertEqual(response.status_code, 405)
        self.assertEqual(response.json()["code"], "method_not_allowed")
        self.assertEqual(set(response["Allow"].split(", ")), {"GET", "HEAD"})

    def test_service_errors_hide_values_and_have_stable_status(self):
        for kind, status, code in (("database", 503, "service_unavailable"), ("validation", 400, "invalid_request"),
                                   ("unknown", 503, "service_unavailable"), ("body", 400, "invalid_request")):
            with self.subTest(kind=kind):
                response = self.client.get(f"/api/protocol-probe/{kind}/")
                self.assertEqual(response.status_code, status)
                self.assertEqual(set(response.json()), {"code", "detail"})
                self.assertEqual(response.json()["code"], code)
                self.assertNotIn("private", response.content.decode())
                self.assertNotIn("salary", response.content.decode())

    def test_throttle_retains_retry_after_without_exposing_original_reason(self):
        response = self.client.get("/api/protocol-probe/throttle/")
        self.assertEqual(response.status_code, 429)
        self.assertEqual(response["Retry-After"], "17")
        self.assertEqual(response.json()["code"], "rate_limited")
        self.assertNotIn("private", response.content.decode())

    def test_unsupported_accept_returns_json_without_debug_content(self):
        response = self.client.get("/api/protocol-probe/body/", HTTP_ACCEPT="text/html")
        self.assertEqual(response.status_code, 406)
        self.assertEqual(response.json()["code"], "not_acceptable")

    def test_anonymous_management_response_keeps_session_challenge(self):
        response = self.client.get("/api/rbac/roles/")
        self.assertEqual(response.status_code, 401)
        self.assertEqual(response["WWW-Authenticate"], "Session")
        self.assertEqual(response.json()["code"], "authentication_required")

    def test_liveness_and_head_remain_available_without_database(self):
        response = self.client.get("/api/infra/health/")
        self.assertEqual(response.json(), {"status": "ok"})
        response = self.client.head("/api/infra/health/")
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.content, b"")
