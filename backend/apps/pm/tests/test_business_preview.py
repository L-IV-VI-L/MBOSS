"""验证预览路由的隔离边界、CSRF 和请求输入。"""

import re
from datetime import date
from types import SimpleNamespace
from unittest.mock import patch

from django.conf import settings
from django.test import Client, SimpleTestCase, TestCase, override_settings

from apps.org.models import Department
from apps.pm.tests.business_preview_urls import MAX_BODY_BYTES, MAX_ROWS


PREVIEW_URLCONF = "apps.pm.tests.business_preview_urls"
TEST_DATABASE = "mboss_model_test_0123456789ab"


class BusinessPreviewBoundaryTests(SimpleTestCase):
    def test_regular_application_does_not_mount_preview(self):
        self.assertEqual(self.client.get("/api/preview/options/").status_code, 404)

    @override_settings(ROOT_URLCONF=PREVIEW_URLCONF)
    def test_route_still_needs_explicit_opt_in(self):
        with patch.dict(settings.DATABASES["default"], NAME=TEST_DATABASE):
            self.assertEqual(self.client.get("/api/preview/options/").status_code, 404)

    @override_settings(ROOT_URLCONF=PREVIEW_URLCONF, MBOSS_BUSINESS_PREVIEW=True)
    def test_preview_rejects_ordinary_database_and_non_loopback_request(self):
        with patch.dict(settings.DATABASES["default"], NAME="mboss_dev"):
            self.assertEqual(self.client.get("/api/preview/options/").status_code, 404)
        with patch.dict(settings.DATABASES["default"], NAME=TEST_DATABASE):
            response = self.client.get("/api/preview/options/", REMOTE_ADDR="192.0.2.5")
        self.assertEqual(response.status_code, 404)

    @override_settings(ROOT_URLCONF=PREVIEW_URLCONF, MBOSS_BUSINESS_PREVIEW=True)
    def test_post_checks_csrf_and_rejects_unknown_or_unbounded_inputs(self):
        client = Client(enforce_csrf_checks=True)
        path = "/api/preview/employees/"
        with patch.dict(settings.DATABASES["default"], NAME=TEST_DATABASE):
            self.assertEqual(client.get(path).status_code, 405)
            self.assertEqual(client.post(path, "{}", content_type="application/json").status_code, 403)
            token = client.get("/api/core/auth/csrf/").json()["csrf_token"]
            for data, status, code in (
                ('{"unknown":true}', 400, "invalid_request"),
                ('{"employee_no":"OLD","employee_no":"NEW"}', 400, "invalid_request"),
                ('{"name":"' + "x" * MAX_BODY_BYTES + '"}', 413, "request_too_large"),
            ):
                with self.subTest(status=status):
                    response = client.post(path, data, content_type="application/json", HTTP_X_CSRFTOKEN=token)
                    self.assertEqual(response.status_code, status)
                    self.assertEqual(response.json()["code"], code)

    @override_settings(ROOT_URLCONF=PREVIEW_URLCONF, MBOSS_BUSINESS_PREVIEW=True)
    def test_project_binding_passes_explicit_exclusive_end_to_service(self):
        client = Client(enforce_csrf_checks=True)
        token = client.get("/api/core/auth/csrf/").json()["csrf_token"]
        binding = SimpleNamespace(
            pk=3, plan_version=SimpleNamespace(version_no=2),
            trial_snapshot={"samples": [{"actual": "1.20"}]},
        )
        with (
            patch.dict(settings.DATABASES["default"], NAME=TEST_DATABASE),
            patch(f"{PREVIEW_URLCONF}.confirm_member_plan", return_value=binding) as confirm,
        ):
            response = client.post(
                "/api/preview/bindings/",
                {"version_id": 4, "scope_code": "PROJECT", "scope_id": 5, "role_code": "MANAGER",
                 "valid_from": "2026-11-01", "valid_to": "2026-12-01",
                 "samples": [{"inputs": {"gsv": "100"}, "expected": "1.20"}]},
                content_type="application/json",
                HTTP_X_CSRFTOKEN=token,
            )
        self.assertEqual(response.status_code, 201)
        self.assertEqual(response.json(), {"id": 3, "version_no": 2, "actual": "1.20"})
        self.assertEqual(confirm.call_args.kwargs["valid_to"], date(2026, 12, 1))

    @override_settings(ROOT_URLCONF=PREVIEW_URLCONF, MBOSS_BUSINESS_PREVIEW=True)
    def test_hire_requires_department_and_position_and_returns_generated_number(self):
        client = Client(enforce_csrf_checks=True)
        token = client.get("/api/core/auth/csrf/").json()["csrf_token"]
        employment = SimpleNamespace(pk=4, employee_id=8, employee_no="jgslyg20261101")
        data = {
            "full_name": "示例员工",
            "hired_on": "2026-11-01",
            "department_id": 2,
            "position_id": 3,
            "employment_type_code": "FULL_TIME",
        }
        request = {"content_type": "application/json", "HTTP_X_CSRFTOKEN": token}
        with (
            patch.dict(settings.DATABASES["default"], NAME=TEST_DATABASE),
            patch(f"{PREVIEW_URLCONF}.hire_employee", return_value=employment) as hire,
        ):
            self.assertEqual(
                client.post("/api/preview/employees/", {**data, "employee_no": "MANUAL"}, **request).status_code,
                400,
            )
            self.assertEqual(
                client.post("/api/preview/employees/", {**data, "position_id": None}, **request).status_code,
                400,
            )
            response = client.post("/api/preview/employees/", data, **request)
        self.assertEqual(response.status_code, 201)
        self.assertEqual(response.json(), {"id": 4, "employee_id": 8, "employee_no": "jgslyg20261101"})
        hire.assert_called_once()
        self.assertNotIn("employee_no", hire.call_args.kwargs)
        assignment = hire.call_args.kwargs["assignment"]
        self.assertEqual((assignment.department_id, assignment.position_id), (2, 3))

    @override_settings(ROOT_URLCONF=PREVIEW_URLCONF, MBOSS_BUSINESS_PREVIEW=True)
    def test_position_registration_uses_department_identity(self):
        client = Client(enforce_csrf_checks=True)
        token = client.get("/api/core/auth/csrf/").json()["csrf_token"]
        position = SimpleNamespace(pk=3, department_id=2, code="HOST", name="主播")
        with (
            patch.dict(settings.DATABASES["default"], NAME=TEST_DATABASE),
            patch(f"{PREVIEW_URLCONF}.create_position", return_value=position) as create,
        ):
            response = client.post(
                "/api/preview/positions/",
                {"department_id": 2, "code": "HOST", "name": "主播"},
                content_type="application/json",
                HTTP_X_CSRFTOKEN=token,
            )
        self.assertEqual(response.status_code, 201)
        self.assertEqual(response.json(), {"id": 3, "department_id": 2, "code": "HOST", "name": "主播"})
        create.assert_called_once_with(department_id=2, code="HOST", name="主播")


@override_settings(ROOT_URLCONF=PREVIEW_URLCONF, MBOSS_BUSINESS_PREVIEW=True)
class DepartmentPreviewTests(TestCase):
    path = "/api/preview/departments/"

    def setUp(self):
        database_name = settings.DATABASES["default"]["NAME"]
        self.enterContext(patch(f"{PREVIEW_URLCONF}.PREVIEW_DATABASE", re.compile(re.escape(database_name))))
        self.client = Client(enforce_csrf_checks=True)
        self.token = self.client.get("/api/core/auth/csrf/").json()["csrf_token"]

    def _post(self, data):
        return self.client.post(self.path, data, content_type="application/json", HTTP_X_CSRFTOKEN=self.token)

    def test_records_department_hierarchy_and_lists_inactive_entries(self):
        parent = self._post({"code": "HQ", "name": " 总部 "})
        self.assertEqual(parent.status_code, 201)
        self.assertEqual(parent.json(), {
            "id": parent.json()["id"], "code": "HQ", "name": "总部", "parent_id": None,
            "is_active": True, "sort_order": 0,
        })
        child = self._post({
            "code": "OPS", "name": "运营部", "parent_id": parent.json()["id"],
            "sort_order": 2147483647, "is_active": False,
        })
        self.assertEqual(child.status_code, 201)
        self.assertEqual(child.json(), {
            "id": child.json()["id"], "code": "OPS", "name": "运营部", "parent_id": parent.json()["id"],
            "is_active": False, "sort_order": 2147483647,
        })
        self.assertEqual(self.client.get(self.path).json(), {"departments": [parent.json(), child.json()]})
        choices = self.client.get("/api/preview/options/").json()["departments"]
        self.assertEqual(choices, [{"id": parent.json()["id"], "code": "HQ", "name": "总部"}])

    def test_department_list_does_not_omit_entries_after_option_limit(self):
        Department.objects.bulk_create([
            Department(code=f"D{number}", name="部门") for number in range(MAX_ROWS + 1)
        ])
        departments = self.client.get(self.path).json()["departments"]
        self.assertEqual(len(departments), MAX_ROWS + 1)

    def test_rejects_invalid_parent_sort_order_and_inactive_flag(self):
        for fields in (
            {"parent_id": 0}, {"parent_id": 1}, {"parent_id": "1"}, {"parent_id": True},
            {"sort_order": -1}, {"sort_order": True}, {"sort_order": "0"}, {"sort_order": 2147483648},
            {"is_active": 0}, {"is_active": "false"},
        ):
            with self.subTest(fields=fields):
                response = self._post({"code": "INVALID", "name": "无效部门", **fields})
                self.assertEqual(response.status_code, 400)
        self.assertFalse(Department.objects.exists())
