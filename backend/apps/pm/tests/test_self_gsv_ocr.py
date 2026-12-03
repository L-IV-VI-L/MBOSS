"""校验 OCR 候选与截图的对应关系、本人权限和预识别不入账的边界。"""

from unittest.mock import patch

from django.core.files.uploadedfile import SimpleUploadedFile
from django.test import Client, SimpleTestCase, TestCase, override_settings

from apps.core.tests.test_authentication import FAST_HASHERS, sign_in
from apps.infra.models import AuditLog
from apps.pm.models import PersonalGsvEntry, PersonalGsvImage, PerformanceAttribution
from apps.pm.services.gsv_ocr_amounts import candidate_amounts
from apps.pm.services.gsv_ocr_engine import OcrImageError, OcrUnavailable
from apps.rbac.services.authorization import GrantRule, replace_authorizations
from apps.rbac.services.registry import get_catalog
from .test_self_gsv import PersonalGsvFixtures, png


def line(*words):
    """使用测试图片的像素坐标描述文本；避免依赖识别器返回的行顺序。"""
    return {"words": [dict(text=t, x=x, y=y, width=w, height=20) for t, x, y, w in words]}


class CandidateAmountTests(SimpleTestCase):
    def test_explicit_labels_and_units(self):
        for text, expected in (
            ("累 计 ＧＳＶ：￥１，２３４·５０元", ["1234.5"]), ("上播前GSV 0.00", ["0"]),
            ("GSV（万元）: 2.500001", ["25000.01"]), ("GSV: 0.123456789万", ["1234.56789"]),
            ("净成交金额（GSV）¥12.5", ["12.5"]), ("GSV(万元)2元", []),
            ("GMV:12345", []), ("退款金额：500", []), ("预计GSV:30", []),
            ("GSV完成率：85%", []), ("GSV:2.3%", []), ("净成交金额:400", []), ("GSV同比-10", []),
            ("GSV:1,23.45", []), ("GSV:0.1234567", []), ("GSV:10000000000000000", []),
            ("GSV:999999999999.9999999999万", ["9999999999999999.999999"]),
            ("GSV:-1", []), ("GSV:12,345.00/人", []), ("GSV:2026-11-03", []),
        ):
            with self.subTest(text=text):
                self.assertEqual(candidate_amounts([line((text, 0, 0, 120))]), expected)

    def test_layout_disambiguates_other_metrics_and_midpoint(self):
        # 引擎按列输出；数字的千分位、圆点和小数位可能是多个词。
        lines = [line(("累计GSV", 250, 10, 104)), line(("支付GMV", 20, 10, 111)),
                 line(("9", 21, 62, 12), ("，", 33, 62, 5), ("999", 38, 62, 35)),
                 line(("0", 252, 60, 12), ("·", 265, 60, 5), ("20", 272, 60, 21))]
        self.assertEqual(candidate_amounts(lines), ["0.2"])
        # GSV 和退款紧邻同一数字，两者同样可信，保留人工录入。
        self.assertEqual(candidate_amounts([line(("GSV", 20, 0, 40)), line(("1,000", 20, 30, 50)),
                                           line(("退款", 20, 60, 40))]), [])

    def test_multiple_valid_readings_and_duplicate_values(self):
        lines = [line(("上播前GSV", 20, 20, 90), ("600.00", 350, 20, 80)),
                 line(("累计退款", 20, 70, 90), ("8.99", 350, 70, 70)),
                 line(("下播时GSV", 20, 120, 90), ("999.01", 350, 120, 80)),
                 line(("GSV:999.010000", 20, 170, 180))]
        self.assertEqual(candidate_amounts(lines), ["600", "999.01"])


@override_settings(PASSWORD_HASHERS=FAST_HASHERS)
class RecognizeScreenshotTests(PersonalGsvFixtures, TestCase):
    def setUp(self):
        self.client = Client(enforce_csrf_checks=True)
        self.assertEqual(sign_in(self.client, username=self.user.username).status_code, 200)

    def post(self, data, participant=None, *, save=False):
        pk = (participant or self.participant).pk
        token = self.client.get("/api/core/auth/csrf/").json()["csrf_token"]
        url = f"{self.root}{pk}/" + ("" if save else "recognize/")
        return self.client.post(url, data, HTTP_X_CSRFTOKEN=token)

    def photo(self, gray=0):
        return SimpleUploadedFile("模拟.png", png(gray), content_type="image/png")

    @patch("apps.pm.self_gsv_api.recognize_lines")
    def test_preview_is_not_a_registration_and_only_returns_amounts(self, recognize):
        recognize.return_value = [line(("累计GSV:0", 0, 0, 70)), line(("其他资料", 0, 60, 70))]
        response = self.post({"screenshot": self.photo()})
        self.assertEqual(response.status_code, 200, response.content)
        self.assertEqual(response.json(), {"candidates": ["0"]})
        recognize.assert_called_once_with(png())
        self.assertEqual((PersonalGsvEntry.objects.count(), PersonalGsvImage.objects.count(), PerformanceAttribution.objects.count()), (0, 0, 0))
        self.assertEqual(AuditLog.objects.filter(resource_code="pm.self_gsv", detail__operation="recognize").get().detail,
                         {"operation": "recognize"})

    @patch("apps.pm.self_gsv_api.recognize_lines")
    def test_saved_image_requires_current_slot_and_revision(self, recognize):
        self.assertEqual(self.post({"expected_revision": "0", "submit": "0", "screenshot_after": self.photo(17)}, save=True).status_code, 204)
        saved = {"slot": "screenshot_after", "expected_revision": "1"}
        recognize.return_value = [line(("退款金额88", 10, 10, 100))]
        self.assertEqual(self.post(saved).json(), {"candidates": []})
        recognize.assert_called_once_with(png(17))
        self.assertEqual(self.post(saved | {"slot": "screenshot"}).status_code, 400)
        self.assertEqual(self.post(saved | {"expected_revision": "0"}).status_code, 409)
        self.assertEqual(self.post(saved | {"screenshot": self.photo()}).status_code, 400)
        self.assertEqual(self.post(saved | {"entry_id": 35}).status_code, 400)
        # 在本机识别期间更新留存版本，响应应当要求员工重新核对原图。
        def replace_image(_content):
            self.assertEqual(self.post({"expected_revision": "1", "submit": "0", "screenshot_after": self.photo(36)}, save=True).status_code, 204)
            return [line(("GSV:123", 0, 0, 90))]
        recognize.side_effect = replace_image
        result = self.post(saved)
        self.assertEqual(result.status_code, 409)
        self.assertNotIn("candidates", result.json())

    @patch("apps.pm.self_gsv_api.recognize_lines")
    def test_requires_current_own_writable_segment_before_and_after_ocr(self, recognize):
        self.assertEqual(self.post({"screenshot": self.photo()}, self.control).status_code, 403)
        recognize.assert_not_called()
        def revoke(_content):
            replace_authorizations(actor=self.admin, catalog=get_catalog(), role_id=self.role.pk, grants=())
            return [line(("GSV:999", 0, 0, 75))]
        recognize.side_effect = revoke
        result = self.post({"screenshot": self.photo()})
        self.assertEqual(result.status_code, 403)
        self.assertNotIn("candidates", result.json())
        self.assertFalse(PersonalGsvImage.objects.exists())

    @patch("apps.pm.self_gsv_api.recognize_lines")
    def test_file_validation_and_unavailable_engine(self, recognize):
        self.assertEqual(self.post({"screenshot": SimpleUploadedFile("无效.png", b"not a picture")}).status_code, 400)
        self.assertEqual(self.post({"screenshot": [self.photo(), self.photo()]}).status_code, 400)
        with override_settings(MBOSS_FILE_MAX_BYTES=16):
            self.assertEqual(self.post({"screenshot": self.photo()}).status_code, 413)
        recognize.assert_not_called()
        recognize.side_effect = OcrImageError
        self.assertEqual(self.post({"screenshot": self.photo()}).status_code, 422)
        recognize.side_effect = OcrUnavailable
        self.assertEqual(self.post({"screenshot": self.photo()}).status_code, 503)
        self.assertFalse(PersonalGsvEntry.objects.exists())

    @patch("apps.pm.self_gsv_api.recognize_lines")
    def test_reviewer_and_partial_employee_grants_cannot_recognize(self, recognize):
        # 全权复核账号仍不能代表员工识别另一个人的留存图；先按真实员工保存一条草稿。
        self.assertEqual(self.post({"expected_revision": "0", "submit": "0", "screenshot": self.photo()}, save=True).status_code, 204)
        saved = {"slot": "screenshot", "expected_revision": "1"}
        self.assertEqual(sign_in(self.client, username=self.admin.username).status_code, 200)
        self.assertEqual(self.post(saved).status_code, 403)
        self.assertEqual(sign_in(self.client, username=self.user.username).status_code, 200)
        for key in ("view", "create"):
            grants = []
            for action, grant in zip(("view", "create"), self.grants):
                fields = tuple(f for f in grant.fields if action != key or not f.code.endswith(".screenshot"))
                grants.append(GrantRule(f"pm.self_gsv.action.{action}", "SELF", fields=fields))
            replace_authorizations(actor=self.admin, catalog=get_catalog(), role_id=self.role.pk, grants=tuple(grants))
            self.assertEqual(self.post(saved).status_code, 403)
        recognize.assert_not_called()
