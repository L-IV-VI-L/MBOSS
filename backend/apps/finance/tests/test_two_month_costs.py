"""同一双岗员工、两项目跨两个月，从出勤工作簿到已归档的公司经营月报。"""

from django.core.management import call_command
from django.test import TestCase, override_settings

from apps.core.models import User
from apps.core.tests.test_authentication import FAST_HASHERS, PASSWORD, sign_in
from apps.pm.models import MonthResult
from apps.rbac.services.registry import get_catalog
from .two_month_cost_data import seed_two_month_costs


@override_settings(PASSWORD_HASHERS=FAST_HASHERS)
class TwoMonthCostTests(TestCase):
    def test_wages_shared_receipts_revision_and_cash_reconcile(self):
        admin = User.objects.create_superuser(
            "two_month_admin", PASSWORD, must_change_password=False
        )
        call_command("publish_workbench", apply=True, enable=True, verbosity=0)
        env = seed_two_month_costs(admin, get_catalog(), code="QA-F19-FLOW")
        self.assertEqual(
            (env["MBOSS_E2E_COST_START"], env["MBOSS_E2E_COST_END"]),
            ("2022-03", "2022-04"),
        )
        self.assertEqual(
            sign_in(
                self.client, env["MBOSS_E2E_COST_USER"], env["MBOSS_E2E_COST_PASSWORD"]
            ).status_code,
            200,
        )
        url = "/api/finance/analytics/costs/"
        dates = {
            "start_month": env["MBOSS_E2E_COST_START"],
            "end_month": env["MBOSS_E2E_COST_END"],
        }
        summary = self.client.get(url, dates)
        self.assertEqual(summary.status_code, 200, summary.content)
        data = summary.json()
        self.assertTrue(data["company_visible"])
        self.assertEqual(
            data["totals"],
            {
                "labor": "2300.00",
                "direct": "130.00",
                "shared": "150.00",
                "company": "70.00",
                "pending": "7.00",
                "pending_complete": True,
                "total": "2650.00",
                "benchmark": "2650.00",
                "difference": "0.00",
            },
        )
        self.assertEqual(
            [(r["revision"], r["status"]) for r in data["trend"]],
            [(2, "READY"), (1, "PENDING")],
        )
        self.assertEqual([r["total"] for r in data["results"]], ["1155.00", "1425.00"])
        # 两个月报版次的人工页分别打开当时的项目月结，原始版不会漂移到现版。
        project = data["results"][0]["project_id"]
        for revision, amount in ((1, "400.00"), (2, "600.00")):
            response = self.client.get(
                url + "sources/",
                {
                    **dates,
                    "month": dates["start_month"],
                    "revision": revision,
                    "bucket": "labor",
                    "project_id": project,
                },
            )
            self.assertEqual(response.status_code, 200, response.content)
            (source,) = response.json()["results"]
            close = MonthResult.objects.get(
                project_id=project, period_month="2022-03-01", revision_no=revision
            )
            self.assertEqual(
                (source["amount"], source["source_id"], source["source_revision"]),
                (amount, close.pk, revision),
            )
            self.assertEqual(source["link"]["path"], "/pm/month-results")
