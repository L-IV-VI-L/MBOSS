"""覆盖 HR 自定义方案的试算、权限隔离、状态和真实数据库并发发布。"""

from concurrent.futures import ThreadPoolExecutor
from datetime import date
from decimal import Decimal
from threading import Barrier
from unittest import skipUnless
from django.core.exceptions import ValidationError
from django.db import close_old_connections, connection, connections
from django.test import Client, SimpleTestCase, TestCase, TransactionTestCase, override_settings

from apps.core.models import User
from apps.core.tests.test_authentication import FAST_HASHERS, PASSWORD, sign_in, submit
from apps.core.tests.workbench_role_fixtures import create_operator
from apps.hr.models import ProjectCommissionRule
from apps.hr.services.custom_commission_rules import publish_rule, resolve_project_rule, save_draft, trial_configuration
from apps.hr.services.performance import trial_plan_version
from apps.org.models import Department
from apps.pm.models import Client as BusinessClient, Project
from apps.rbac.services.catalog import synchronize_catalog
from apps.rbac.services.registry import get_catalog


API = "/api/hr/custom-commission-rules/"
MONTH = date(2026, 11, 1)
RIGHTS = {"hr.commission_scheme": "view create", "hr.scheme_choice": "view create", "pm.project": "view"}


def percentage(value="10"):
    return {"type": "PERCENT_OF", "input": "base", "percent": value}


def config(expression=None, source="PROJECT_GSV", mode="INDEPENDENT"):
    return {"inputs": [{"key": "base", "source": source}], "distribution": {"mode": mode},
            "calculation": expression if expression is not None else percentage()}


def tier(cutoff, low, high):
    return {"type": "PROGRESSIVE", "input": "base", "bands": [
        {"upper": cutoff, "percent": low}, {"upper": None, "percent": high},
    ]}


def southern():
    rule = config(source="PERSONAL_GSV")
    rule["inputs"].append({"key": "roi", "source": "ROI"})
    rule["calculation"] = {"type": "CONDITIONAL", "input": "roi", "branches": [
        {"upper": "2", "inclusive": False, "calculation": {"type": "FIXED", "amount": "0"}},
        {"upper": "2.2", "inclusive": True, "calculation": percentage("0.4")},
        {"upper": None, "calculation": tier("150000", "0.4", "0.8")},
    ]}
    return rule


def project_fixture(index, department):
    client, _ = BusinessClient.objects.get_or_create(client_code="C2026110079", defaults={
        "code_month": MONTH, "sequence_no": 79, "name": "样例客户",
        "create_request_key": "rule-client", "create_request_fingerprint": "a" * 64,
    })
    return Project.objects.create(client=client, department=department, starts_on=MONTH,
        project_code=f"P202611{index:04}", code_month=MONTH, sequence_no=index, name=f"样例项目{index}",
        create_request_key=f"ruleproj-{index}", create_request_fingerprint="b" * 64)


def draft(rule=None):
    return {"role_code": "HOST", "name": "主播提成", "effective_month": "2026-11",
            "configuration": rule or config(), "sample_inputs": {"base": "100000"}}


class FormulaTests(SimpleTestCase):
    def test_personal_gsv_six_decimals_hourly_and_branch_details(self):
        rule = config(tier("200000", "0.4", "1.2"), "PERSONAL_GSV")
        rule["inputs"][0]["minimum"] = "200000"
        with self.assertRaises(ValidationError):
            trial_configuration(rule, {"base": "199999.999999"})
        for gsv, amount in (("300000.416666", "2000.00"), ("300000.416667", "2000.01"), ("200000", "800.00")):
            self.assertEqual(trial_configuration(rule, {"base": gsv})["amount"], amount)
        hourly = config({"type": "HOURLY", "input": "base", "hourly_rate": "100"}, "HOURS")
        self.assertEqual(trial_configuration(hourly, {"base": "20"})["amount"], "2000.00")
        for roi, expected in (("1.9", "0.00"), ("2", "1200.00"), ("2.2", "1200.00"), ("2.3", "1800.00")):
            result = trial_configuration(southern(), {"base": "300000", "roi": roi})
            self.assertEqual(result["amount"], expected)
        self.assertEqual([Decimal(b["amount"]) for b in result["details"][0]["bands"]], [600, 1200])

    def test_independent_shared_ties_and_exact_tail(self):
        rows = [{"id": i, "rank": 1 if i < 3 else i} for i in (4, 3, 1, 2)]
        rule = config(source="PROJECT_SETTLEMENT", mode="EQUAL")
        result = trial_configuration(rule, {"base": "100000"}, rows)
        self.assertEqual([entry["amount"] for entry in result["shares"]], ["2500.00"] * 4)
        rule["distribution"]["rank"] = 1
        result = trial_configuration(rule, {"base": "100000"}, rows)
        self.assertEqual(result["shares"], [{"id": 1, "amount": "5000.00"}, {"id": 2, "amount": "5000.00"}])
        rule["distribution"] = {"mode": "INDEPENDENT"}
        self.assertEqual(trial_configuration(rule, {"base": "100000"}, rows)["total"], "40000.00")
        for mode in ("WEIGHTED", "EQUAL"):
            rule["distribution"] = {"mode": mode}
            equal = [{"id": i, "weight": "1"} for i in (9, 23, 1)]
            result = trial_configuration(rule, {"base": "100.10"}, equal)
            self.assertEqual(result["shares"], [{"id": 1, "amount": "3.34"}, {"id": 9, "amount": "3.34"}, {"id": 23, "amount": "3.33"}])
            with self.assertRaises(ValidationError):
                trial_configuration(rule, {"base": "100.10"}, [equal[0], equal[0]])

    def test_combination_uses_units_and_rejects_invalid_rate(self):
        rule = config({"type": "MUL", "left": {"type": "SUB", "left": {"type": "INPUT", "input": "base"},
            "right": {"type": "INPUT", "input": "spend"}}, "right": {"type": "MUL", "left": {"type": "RATIO", "percent": "4"},
            "right": {"type": "INPUT", "input": "done"}}}, "PROJECT_SETTLEMENT")
        rule["inputs"] += [{"key": "spend", "source": "PROJECT_AD_SPEND"}, {"key": "done", "source": "COMPLETION"}]
        self.assertEqual(trial_configuration(rule, {"base": "100000", "spend": "30000", "done": "0.8"})["amount"], "2240.00")
        for invalid in (config(percentage("101")), config(percentage(), "HOURS"),
                        config({"type": "DIV", "left": {"type": "INPUT", "input": "base"},
                                "right": {"type": "RATIO", "percent": "0"}})):
            with self.assertRaises(ValidationError):
                trial_configuration(invalid, {"base": "100"})

    def test_independent_rank_selects_each_persons_band(self):
        rule = config({"type": "CONDITIONAL", "input": "place", "branches": [
            {"upper": "1", "inclusive": True, "calculation": percentage("10")},
            {"upper": None, "calculation": percentage("5")},
        ]})
        rule["inputs"].append({"key": "place", "source": "RANK"})
        sample = {"base": "100000", "place": "1"}
        rows = [{"id": 10, "rank": 1}, {"id": 20, "rank": 2}]
        result = trial_configuration(rule, sample, rows)
        self.assertEqual(result["total"], "15000.00")
        self.assertEqual([(p["id"], p["amount"], p["details"][0]["rule"]) for p in result["shares"]],
                         [(10, "10000.00", "band1"), (20, "5000.00", "band2")])
        self.assertEqual(trial_configuration(rule, sample)["amount"], "10000.00")
        other_sample = trial_configuration(rule, {**sample, "place": "2"}, rows)
        self.assertEqual((other_sample["amount"], other_sample["total"]), ("5000.00", "15000.00"))
        with self.assertRaises(ValidationError):
            trial_configuration(rule, sample, [rows[0], {"id": 20}])
        rule["distribution"]["rank"] = 1
        self.assertEqual(trial_configuration(rule, sample, [*rows, {"id": 30, "rank": 1}])["total"], "10000.00")


@override_settings(PASSWORD_HASHERS=FAST_HASHERS)
class CustomRuleAPITests(TestCase):
    @classmethod
    def setUpTestData(cls):
        cls.department = Department.objects.create(code="rule", name="授权部门")
        cls.project = project_fixture(1, cls.department)
        cls.outside = project_fixture(2, Department.objects.create(code="other", name="其他部门"))
        cls.admin = User.objects.create_superuser("cr_admin", PASSWORD, must_change_password=False)
        synchronize_catalog(get_catalog(), publish_workbench=True, enable_workbench=True)

    def login(self, name, rights, fields=None):
        user = create_operator(admin=self.admin, catalog=get_catalog(), username=name, password=PASSWORD,
            department=self.department, department_ids=(self.department.pk,), rights=rights, menus=(), read_fields=fields)
        self.client = Client(enforce_csrf_checks=True)
        sign_in(self.client, user.username)

    def test_archive_draft_checks_author_revision_and_cannot_be_reopened(self):
        self.login("draft_writer", RIGHTS)
        data = draft() | {"project_id": self.project.pk}
        saved = submit(self.client, API, data).json()
        target = API + str(saved["id"])
        token = {"project_id": self.project.pk, "revision": saved["revision"]}
        self.assertTrue(saved["can_archive"])
        self.assertEqual(submit(self.client, target+"/archive/", token | {"revision": 7}).status_code, 400)
        writer = self.client
        self.login("draft_other", RIGHTS)
        self.assertEqual(submit(self.client, target+"/archive/", token).status_code, 403)
        self.assertEqual(submit(writer, target+"/archive/", token).status_code, 204)
        self.assertEqual(writer.get(API, {"project_id": self.project.pk}).json()["results"], [])
        self.assertEqual(submit(writer, target+"/publish/", token).status_code, 400)
        self.assertEqual(submit(writer, API, data | token | {"id": saved["id"]}).status_code, 400)

    def test_reopen_draft_revision_publish_and_matching(self):
        self.login("rule_writer", RIGHTS)
        data = draft(southern()) | {"project_id": self.project.pk, "sample_inputs": {"base": "300000", "roi": "2.3"}}
        data["configuration"]["editor_state"] = {"prior_hourly_rate": "100.00"}
        response = submit(self.client, API, data)
        self.assertEqual(response.status_code, 200, response.content)
        saved = response.json()
        page = self.client.get(API, {"project_id": self.project.pk, "page_size": 1}).json()
        self.assertTrue(page["can_edit"])
        self.assertEqual(page["results"], [saved])
        data |= {"id": saved["id"], "revision": saved["revision"], "name": "南方主播"}
        new = submit(self.client, API, data).json()
        self.assertEqual(new["configuration"], data["configuration"])
        self.assertEqual(submit(self.client, API, data).status_code, 400)
        trial = submit(self.client, API + "trial/", {key: data[key] for key in ("project_id", "configuration", "sample_inputs")})
        self.assertEqual(trial.json()["amount"], "1800.00")
        pub_url = API + str(saved["id"]) + "/publish/"
        response = submit(self.client, pub_url, {"project_id": self.project.pk, "revision": new["revision"]})
        self.assertEqual(response.status_code, 200, response.content)
        published = response.json()
        self.assertEqual(published["status"], "PUBLISHED")
        self.assertFalse(published["can_archive"])
        self.assertEqual(submit(self.client, API + str(saved["id"]) + "/archive/",
                                {"project_id": self.project.pk, "revision": published["revision"]}).status_code, 400)
        self.assertEqual(resolve_project_rule(self.project.pk, "HOST", MONTH).pk, saved["id"])
        self.assertIsNone(resolve_project_rule(self.project.pk, "OPERATOR", MONTH))
        self.assertIsNone(resolve_project_rule(self.outside.pk, "HOST", MONTH))
        self.assertEqual(str(trial_plan_version(version_id=published["plan_version_id"], inputs={
            "personal_gsv": "300000", "personal_month_roi": "2.3"})), "1800.00")
        self.assertEqual(submit(self.client, API, data | {"revision": published["revision"]}).status_code, 400)

    def test_read_only_hidden_fields_and_scope(self):
        self.login("rule_viewer", {key: "view" for key in RIGHTS})
        self.assertEqual(self.client.get(API+"project-options/").json()["results"], [{"id": self.project.pk, "name": self.project.name}])
        self.assertFalse(self.client.get(API, {"project_id": self.project.pk}).json()["can_edit"])
        self.assertEqual(self.client.get(API, {"project_id": self.outside.pk}).status_code, 403)
        self.assertEqual(submit(self.client, API, draft() | {"project_id": self.project.pk}).status_code, 403)
        self.login("rule_hidden", RIGHTS, {"hr.commission_scheme": ("plan_name",)})
        self.assertEqual(self.client.get(API, {"project_id": self.project.pk}).status_code, 403)
        self.assertEqual(submit(self.client, API+"trial/", {"project_id": self.project.pk, "configuration": config(),
                                                         "sample_inputs": {"base": "10000"}}).status_code, 403)

    def test_month_status_uses_published_project_and_role_across_pages(self):
        self.login("monthly-rule-reader", {key: "view" for key in RIGHTS})
        expected = {}
        for role, month, status in (("HOST", "2026-10", "HISTORICAL"), ("HOST", "2026-11", "CURRENT"),
                                    ("HOST", "2026-12", "FUTURE"), ("HOST", "2026-11", "DRAFT"),
                                    ("CONTROL", "2026-10", "CURRENT")):
            row = save_draft(project_id=self.project.pk, actor_id=None, data=draft() | {
                "role_code": role, "effective_month": month})
            if status != "DRAFT":
                publish_rule(project_id=self.project.pk, rule_id=row.pk, revision=row.revision, actor_id=None)
            expected[row.pk] = status
        query = {"project_id": self.project.pk, "period_month": "2026-11", "page_size": 1}
        seen = {}
        for number in range(1, len(expected) + 1):
            response = self.client.get(API, query | {"page": number})
            self.assertEqual(response.status_code, 200, response.content)
            row, = response.json()["results"]
            seen[row["id"]] = row["month_status"]
            self.assertFalse(row["can_review_month"])
        self.assertEqual(seen, expected)
        for invalid in ("", "2026-13", "2026-11-01", "0000-01"):
            self.assertEqual(self.client.get(API, query | {"period_month": invalid}).status_code, 400)

    def test_trial_only_sources_and_management_roles_fail_closed(self):
        for role, source, mode, rank in (("MANAGER", "PERSONAL_GSV", "INDEPENDENT", None),
                                         ("HOST", "COMPLETION", "INDEPENDENT", None)):
            rule = config(source=source, mode=mode)
            if rank is not None:
                rule["distribution"]["rank"] = rank
            saved = save_draft(project_id=self.project.pk, actor_id=self.admin.pk,
                               data=draft(rule) | {"role_code": role})
            with self.assertRaises(ValidationError):
                publish_rule(project_id=self.project.pk, rule_id=saved.pk, revision=saved.revision, actor_id=self.admin.pk)
            saved.refresh_from_db()
            self.assertIsNone(saved.plan_version_id)


@skipUnless(connection.vendor == "mysql", "真实行锁在隔离 MySQL 验证")
class ConcurrentPublishTests(TransactionTestCase):
    def test_competing_drafts_publish_one_effective_version(self):
        project = project_fixture(1, Department.objects.create(code="race", name="并发测试部门"))
        drafts = [save_draft(project_id=project.pk, actor_id=None, data=draft()) for _ in range(2)]
        barrier = Barrier(2)
        def attempt(rule_id):
            close_old_connections()
            try:
                barrier.wait(timeout=20)
                publish_rule(project_id=project.pk, rule_id=rule_id, revision=1, actor_id=None)
                return True
            except ValidationError:
                return False
            finally:
                connections.close_all()
        with ThreadPoolExecutor(max_workers=2) as workers:
            self.assertEqual(sorted(workers.map(attempt, [row.pk for row in drafts])), [False, True])
        self.assertEqual(ProjectCommissionRule.objects.filter(plan_version__isnull=False).count(), 1)
