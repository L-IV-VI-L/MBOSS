"""以正式登录、业务权限及归因来源验证个人登记和留图。"""

from base64 import b64decode
from concurrent.futures import ThreadPoolExecutor
from decimal import Decimal
from struct import pack
from threading import Barrier
from zlib import compress, crc32

from django.core.files.uploadedfile import SimpleUploadedFile
from django.db import close_old_connections, connections
from django.test import Client, TestCase, TransactionTestCase, override_settings

from apps.core.models import User
from apps.core.tests.test_authentication import FAST_HASHERS, PASSWORD, sign_in, submit
from apps.hr.tests.test_monthly_roi import MonthlyRoiFixtures
from apps.hr.tests import test_performance_inputs as source_fixture
from apps.hr.tests.test_custom_commission_month import END, MONTH, confirmed, publish, wages
from apps.hr.services.payroll import create_payroll_batch, payroll_line_amount, prepare_payroll
from apps.org.models import Department
from apps.pm.models import PersonalGsvEntry, PersonalGsvImage, PerformanceAttribution
from apps.pm.self_gsv_declaration import FIELDS, RESOURCE, WRITE
from apps.pm.services import self_gsv
from apps.pm.services.metrics import (
    confirm_performance_attribution, confirm_session_metric, record_performance_attribution, with_current_performance_attribution,
)
from apps.pm.services.workbench_live import register_interval
from apps.pm.services.operations import confirm_live_participant, record_live_participant, record_project_member
from apps.rbac.services.authorization import FieldRule, GrantRule, assign_role, create_role, replace_authorizations
from apps.rbac.services.catalog import synchronize_catalog
from apps.rbac.services.control import control_transaction
from apps.rbac.services.policy import for_user
from apps.rbac.services.registry import get_catalog


# 使用图像编码器生成的一像素 JPEG，用于真实格式和下载一致性测试。
JPEG = b64decode(
    "/9j/4AAQSkZJRgABAQEAYABgAAD/2wBDAAMCAgMCAgMDAwMEAwMEBQgFBQQEBQoHBwYIDAoMDAsKCwsN"
    "DhIQDQ4RDgsLEBYQERMUFRUVDA8XGBYUGBIUFRT/2wBDAQMEBAUEBQkFBQkUDQsNFBQUFBQUFBQUFBQU"
    "FBQUFBQUFBQUFBQUFBQUFBQUFBQUFBQUFBQUFBQUFBQUFBQUFBT/wAARCAABAAEDASIAAhEBAxEB/8QA"
    "HwAAAQUBAQEBAQEAAAAAAAAAAAECAwQFBgcICQoL/8QAtRAAAgEDAwIEAwUFBAQAAAF9AQIDAAQRBRIh"
    "MUEGE1FhByJxFDKBkaEII0KxwRVS0fAkM2JyggkKFhcYGRolJicoKSo0NTY3ODk6Q0RFRkdISUpTVFVW"
    "V1hZWmNkZWZnaGlqc3R1dnd4eXqDhIWGh4iJipKTlJWWl5iZmqKjpKWmp6ipqrKztLW2t7i5usLDxMXG"
    "x8jJytLT1NXW19jZ2uHi4+Tl5ufo6erx8vP09fb3+Pn6/8QAHwEAAwEBAQEBAQEBAQAAAAAAAAECAwQF"
    "BgcICQoL/8QAtREAAgECBAQDBAcFBAQAAQJ3AAECAxEEBSExBhJBUQdhcRMiMoEIFEKRobHBCSMzUvAV"
    "YnLRChYkNOEl8RcYGRomJygpKjU2Nzg5OkNERUZHSElKU1RVVldYWVpjZGVmZ2hpanN0dXZ3eHl6goOE"
    "hYaHiImKkpOUlZaXmJmaoqOkpaanqKmqsrO0tba3uLm6wsPExcbHyMnK0tPU1dbX2Nna4uPk5ebn6Onq"
    "8vP09fb3+Pn6/9oADAMBAAIRAxEAPwD8qqKKKAP/2Q=="
)


def png(gray=0, *, width=1, height=1, encoded=None):
    """生成可解码的 1×1 灰度 PNG，便于复核替换前后的原件。"""
    def chunk(kind, data):
        return pack(">I", len(data)) + kind + data + pack(">I", crc32(kind + data))
    return (b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", pack(">IIBBBBB", width, height, 8, 0, 0, 0, 0))
            + chunk(b"IDAT", compress(bytes([0, gray])) if encoded is None else encoded) + chunk(b"IEND", b""))


class PersonalGsvFixtures(MonthlyRoiFixtures):
    root = "/api/pm/self-gsv/"

    @classmethod
    def setUpTestData(cls):
        super().setUpTestData()
        cls.admin = User.objects.create_superuser("gsvreview", PASSWORD, must_change_password=False)
        cls.user = User.objects.create_user("gsvhost", PASSWORD, must_change_password=False)
        cls.other = User.objects.create_user("gsvcontrol", PASSWORD, must_change_password=False)
        cls.host.employee.account = cls.user
        cls.host.employee.save(update_fields=["account"])
        cls.manager.employee.account = cls.other
        cls.manager.employee.save(update_fields=["account"])
        member = record_project_member(project_id=cls.room.project_id, project_room_id=cls.room.pk, role_code="CONTROL",
                                       employee_id=cls.manager.employee_id, valid_from=cls.host.hired_on)
        cls.control = confirm_live_participant(record_live_participant(
            session_id=cls.session.pk, employee_id=cls.manager.employee_id, member_id=member.pk, role_code="CONTROL",
            joined_at=cls.start, left_at=cls.end).pk)
        catalog = get_catalog()
        synchronize_catalog(catalog, publish_workbench=True, enable_workbench=True)
        cls.role = create_role(actor=cls.admin, catalog=catalog, code="personal_gsv", name="个人登记")
        fields = tuple(FieldRule(f"{RESOURCE}.field.{key}", "PLAIN") for key in FIELDS if key != "id")
        writes = tuple(FieldRule(f"{RESOURCE}.field.{key}", can_write=True) for key in WRITE)
        cls.grants = (GrantRule(f"{RESOURCE}.action.view", "SELF", fields=fields),
                      GrantRule(f"{RESOURCE}.action.create", "SELF", fields=writes))
        replace_authorizations(actor=cls.admin, catalog=catalog, role_id=cls.role.pk, grants=cls.grants)
        for user in (cls.user, cls.other):
            assign_role(actor=cls.admin, catalog=catalog, role_id=cls.role.pk, user_id=user.pk)


@override_settings(PASSWORD_HASHERS=FAST_HASHERS)
class PersonalGsvTests(PersonalGsvFixtures, TestCase):
    def setUp(self):
        self.client = Client(enforce_csrf_checks=True)
        self.login(self.user)

    def login(self, user):
        self.assertEqual(sign_in(self.client, username=user.username).status_code, 200)

    def listing(self, mode="self"):
        return self.client.get(self.root, {"month": "2026-11", "mode": mode})

    def register(self, rev=0, *, participant=None, **kwargs):
        pk = (participant or self.participant).pk
        token = self.client.get("/api/core/auth/csrf/").json()["csrf_token"]
        return self.client.post(f"{self.root}{pk}/", {"submit": "1", "before": "0", "after": "30",
                                "expected_revision": str(rev), **kwargs}, HTTP_X_CSRFTOKEN=token)

    def review(self, rev, *, participant=None, **kwargs):
        pk = (participant or self.participant).pk
        if "review_token" not in kwargs:
            listing = self.listing("review")
            for row in listing.json().get("rows", []):
                if row["participant_id"] == pk and row["entry"]["revision"] == rev:
                    self.last_review_token = row["review_token"]
            kwargs["review_token"] = getattr(self, "last_review_token", "")
        return submit(self.client, f"{self.root}{pk}/review/", {"expected_revision": rev, **kwargs})

    def photo(self, value=0):
        return SimpleUploadedFile("shot.png", png(value), content_type="image/png")

    def test_pending_zero_history_scope_and_revocation(self):
        row, = self.listing().json()["rows"]
        self.assertEqual((row["participant_id"], row["role_code"], row["entry"]), (self.participant.pk, "HOST", None))
        self.assertEqual(self.register(submit="0", before="0", after="").status_code, 204)
        self.assertIsNone(self.listing().json()["rows"][0]["entry"]["delta"])
        self.assertEqual(self.register(1, after="0", screenshot_after=self.photo()).status_code, 204)
        saved = self.listing().json()["rows"][0]["entry"]
        self.assertEqual(Decimal(saved["delta"]), 0)
        self.assertTrue(saved["screenshot_after_url"])
        self.assertEqual(self.register(1, screenshot=self.photo(10)).status_code, 409)
        self.assertEqual(PersonalGsvImage.objects.count(), 1)
        self.assertEqual(self.register(2, screenshot_after=self.photo(50)).status_code, 204)
        newer = self.listing().json()
        self.assertEqual(Decimal(newer["total_gsv"]), 30)
        self.assertEqual(newer["rows"][0]["history"][0], saved)
        self.assertEqual(self.client.get(saved["screenshot_after_url"]).content, png())
        self.assertEqual(self.register(3, submit="0", before="12", after="").status_code, 204)
        self.assertEqual(Decimal(self.listing().json()["total_gsv"]), 30)
        self.login(self.other)
        self.assertEqual(self.listing().json()["rows"][0]["role_code"], "CONTROL")
        self.assertEqual(self.client.get(saved["screenshot_after_url"]).status_code, 403)
        self.assertEqual(self.register(4, screenshot=self.photo()).status_code, 403)
        self.assertEqual(self.register(participant=self.control, screenshot=self.photo()).status_code, 204)
        self.assertEqual(self.listing("review").status_code, 403)
        replace_authorizations(actor=self.admin, catalog=get_catalog(), role_id=self.role.pk, grants=())
        self.login(self.user)
        self.assertEqual(self.client.get(saved["screenshot_after_url"]).status_code, 403)

    def test_image_and_amount_validation_are_atomic(self):
        self.assertEqual(self.register().status_code, 400)
        self.assertEqual(self.register(before="11", after="10", screenshot=self.photo()).status_code, 400)
        self.assertEqual(self.register(after="1.0000001", screenshot=self.photo()).status_code, 400)
        self.assertEqual(self.register(after="-1", screenshot=self.photo()).status_code, 400)
        self.assertEqual(self.register(employee_id=self.manager.employee_id).status_code, 400)
        for image in (SimpleUploadedFile("a.jpg", png()), SimpleUploadedFile("b.png", png()[:-5]),
                      SimpleUploadedFile("c.svg", b"<svg/>"), SimpleUploadedFile("d.png", png(width=20000, height=20000)),
                      SimpleUploadedFile("e.png", png(encoded=compress(bytes(64000)))),
                      SimpleUploadedFile("f.png", png(encoded=compress(b"\0\1")[:-2]))):
            self.assertEqual(self.register(screenshot=image).status_code, 400)
        with override_settings(MBOSS_FILE_MAX_BYTES=16):
            self.assertEqual(self.register(screenshot=self.photo()).status_code, 413)
        too_large = SimpleUploadedFile("large.jpg", JPEG + bytes(4 * 1024 * 1024))
        self.assertEqual(self.register(screenshot=too_large).status_code, 413)
        self.assertEqual(self.register(screenshot=[self.photo(), self.photo(10)]).status_code, 400)
        self.assertFalse(PersonalGsvImage.objects.exists())
        self.assertFalse(PersonalGsvEntry.objects.exists())

    def test_department_review_and_hidden_amount_do_not_expose_images_or_totals(self):
        self.assertEqual(self.register(screenshot=self.photo()).status_code, 204)
        url = self.listing().json()["rows"][0]["entry"]["screenshot_url"]
        dept = Department.objects.create(code="outside_ops", name="其他部门")
        catalog = get_catalog()
        scope = (dept.pk,)
        fields = self.grants[0].fields
        outsider = create_role(actor=self.admin, catalog=catalog, code="outside_gsv", name="其他部门复核")
        grants = (GrantRule(RESOURCE + ".action.view", "CUSTOM", scope, fields),
                  GrantRule(RESOURCE + ".action.review", "CUSTOM", scope))
        replace_authorizations(actor=self.admin, catalog=catalog, role_id=outsider.pk, grants=grants)
        assign_role(actor=self.admin, catalog=catalog, role_id=outsider.pk, user_id=self.other.pk)
        self.login(self.other)
        self.assertEqual(self.listing("review").json()["rows"], [])
        self.assertEqual(self.review(1).status_code, 403)
        self.assertEqual(self.client.get(url).status_code, 403)
        hidden = tuple(field for field in fields if not field.code.endswith(".after"))
        replace_authorizations(actor=self.admin, catalog=catalog, role_id=self.role.pk, grants=(
            GrantRule(RESOURCE + ".action.view", "SELF", fields=hidden),))
        self.login(self.user)
        cropped = self.listing().json()
        self.assertEqual((cropped["rows"], cropped["total_gsv"]), ([], None))
        self.assertEqual(self.client.get(url).status_code, 403)

    def test_review_replaces_only_personal_gsv_and_honors_historical_payroll(self):
        old = source_fixture.PerformanceInputTests._attribution(self, attributed_ad_spend="12")[1]
        adopted = self.adopt([old])
        self.assertEqual(self.register(before="100.000001", after="130.000002", screenshot=self.photo(),
                                       screenshot_after=self.photo(44)).status_code, 204)
        self.assertEqual(self.review(1).status_code, 403)
        self.login(self.admin)
        self.assertTrue(self.listing().json()["can_review"])
        self.assertEqual(self.listing().json()["rows"], [])
        queued, = self.listing("review").json()["rows"]
        self.assertEqual((queued["can_review"], queued["review_issue"]), (True, ""))
        self.assertEqual(self.client.get(queued["entry"]["screenshot_url"]).content, png())
        # 复核人打开页面后，原渠道更正了归因；不能使用旧预览覆盖这次更正。
        old = confirm_performance_attribution(record_performance_attribution(
            live_participant_id=self.participant.pk, session_metric_id=old.session_metric_id,
            attribution_method_code="HOST_SHARE", attributed_ad_spend="12", gsv_source_capture_id=old.gsv_source_capture_id,
            supersedes_id=old.pk, correction_reason="核对原始依据", attribution_note="原渠道确认依据",
        ).pk)
        self.assertEqual(self.review(1, review_token=queued["review_token"]).status_code, 409)
        self.assertEqual(self.review(1).status_code, 204)
        self.assertEqual(self.review(1).status_code, 204)
        entry = PersonalGsvEntry.objects.get()
        new = entry.attributions.get()
        self.assertEqual(new.supersedes_id, old.pk)
        self.assertEqual((new.attributed_gsv, new.attributed_ad_spend), (Decimal("30.000001"), Decimal(12)))
        self.assertEqual(new.attributed_gmv, old.attributed_gmv)
        self.assertEqual(new.attribution_method_code, old.attribution_method_code)
        self.assertEqual(list(with_current_performance_attribution(PerformanceAttribution.objects.all())), [new])
        self.assertEqual(Decimal(self.coverage()["personal_gsv"]), Decimal("30.000001"))
        adopted.refresh_from_db()
        self.assertEqual(adopted.personal_gsv, old.attributed_gsv)
        self.assertFalse(self.listing("review").json()["rows"])
        self.login(self.user)
        self.assertEqual(Decimal(self.listing().json()["confirmed_gsv"]), Decimal("30.000001"))
        self.assertEqual(self.register(1, after="77", screenshot=self.photo(99)).status_code, 204)
        self.assertEqual(Decimal(self.listing().json()["confirmed_gsv"]), Decimal("30.000001"))
        self.assertEqual(PersonalGsvEntry.objects.get(revision=1).attributions.get(), new)
        self.login(self.admin)
        self.assertEqual(self.review(1).status_code, 409)
        self.assertEqual(self.review(2).status_code, 204)
        self.assertEqual(Decimal(self.coverage()["personal_gsv"]), Decimal(77))
        changed = PersonalGsvEntry.objects.get(revision=2).attributions.get()
        confirm_performance_attribution(record_performance_attribution(
            live_participant_id=self.participant.pk, session_metric_id=changed.session_metric_id,
            attribution_method_code="HOST_SHARE", attributed_ad_spend="12", gsv_source_capture_id=old.gsv_source_capture_id,
            supersedes_id=changed.pk, correction_reason="原渠道换回旧单", attribution_note="更换个人 GSV 依据",
        ).pk)
        self.login(self.user)
        result = self.listing().json()
        self.assertTrue(result["rows"][0]["confirmation_stale"])
        self.assertEqual((Decimal(result["total_gsv"]), Decimal(result["confirmed_gsv"])), (77, 0))

    def test_multi_interval_amounts_must_reconcile_without_partial_confirm(self):
        self.assertEqual(self.register(screenshot=self.photo()).status_code, 204)
        self.login(self.admin)
        self.assertTrue(self.listing("review").json()["rows"][0]["review_issue"])
        self.assertEqual(self.review(1).status_code, 409)
        one = self.segment(1, "1", "1")
        two = self.segment(2, "2", "2")
        ids = (one.session_metric_id, two.session_metric_id)
        bad = [{"interval_id": ids[0], "amount": "10"}, {"interval_id": ids[1], "amount": "19.9"}]
        self.assertEqual(self.review(1, portions=bad).status_code, 400)
        self.assertEqual(self.review(1).status_code, 400)
        self.assertEqual(PerformanceAttribution.objects.count(), 2)
        good = [bad[0], {"interval_id": ids[1], "amount": "20"}]
        self.assertEqual(self.review(1, portions=good).status_code, 204)
        self.assertEqual(Decimal(self.coverage()["personal_gsv"]), 30)
        self.assertEqual(Decimal(self.coverage()["personal_ad_spend"]), 3)

    def test_one_jpeg_produces_a_new_attribution_without_imputing_spend(self):
        # 为尚未采用任何计薪方案的场控开通第一版自定义提成，主播仍沿用其已有 ROI 方案。
        self.login(self.other)
        file = SimpleUploadedFile("读数.jpg", JPEG, content_type="image/jpeg")
        self.assertEqual(self.register(screenshot=file, participant=self.control).status_code, 204)
        self.login(self.admin)
        metric = confirm_session_metric(register_interval(
            self.session, self.start, self.end, {"gmv": "200", "source_reference": "场次原单"},
            "self-gsv-original", self.admin.pk,
        ).pk)
        self.assertEqual(self.review(1, participant=self.control).status_code, 204)
        new = PerformanceAttribution.objects.get()
        self.assertEqual((new.session_metric_id, new.attributed_gsv, new.attributed_ad_spend), (metric.pk, 30, None))
        publish(self.control.member, "10", source="PERSONAL_GSV")
        item = confirmed(self.control.member)
        batch = create_payroll_batch(batch_code="SELF-GSV", period_month=MONTH,
                                     business_period_start=MONTH, business_period_end=END)
        payroll = prepare_payroll(batch_id=batch.pk, employment_id=self.manager.pk,
                                  attendance_id=wages(self.manager).pk, performance_ids=[item.pk])
        self.assertEqual(Decimal(payroll_line_amount(payroll.lines.get(line_code="PERFORMANCE"))), Decimal("3"))
        self.login(self.other)
        original = self.client.get(self.listing().json()["rows"][0]["entry"]["screenshot_url"])
        self.assertEqual((original.status_code, original["Content-Type"], original.content), (200, "image/jpeg", JPEG))


@override_settings(PASSWORD_HASHERS=FAST_HASHERS)
class PersonalGsvConcurrencyTests(PersonalGsvFixtures, TransactionTestCase):
    def test_two_writers_of_the_same_expected_version(self):
        """两条独立数据库连接争写同一版本，只能有一条成功。"""
        self.setUpTestData()
        actor_id, participant_id = self.user.pk, self.participant.pk
        ready = Barrier(2)

        def save(value):
            close_old_connections()
            try:
                actor = User.objects.get(pk=actor_id)
                ready.wait(timeout=15)
                with control_transaction():
                    self_gsv.save_entry(for_user(actor), participant_id, {
                        "expected_revision": 0, "before": value, "after": "", "submit": False,
                    }, {})
                return "saved"
            except self_gsv.StaleEntry:
                return "stale"
            finally:
                connections.close_all()

        with ThreadPoolExecutor(max_workers=2) as pool:
            self.assertCountEqual(pool.map(save, ("1", "2")), ["saved", "stale"])
        self.assertEqual(PersonalGsvEntry.objects.get().revision, 1)
