from datetime import date

from django.test import TestCase, override_settings
from apps.core.tests.test_authentication import FAST_HASHERS, PASSWORD, sign_in, submit
from apps.core.tests.workbench_role_fixtures import create_operator
from apps.finance.expense_mapping_declaration import FIELDS, RESOURCE
from apps.finance.models import OperatingExpenseMapping
from apps.finance.services.expense_mappings import assigned_evidence
from apps.finance.tests import test_workbench
from apps.finance.tests.test_operating_expense_sources import manual, payment
from apps.rbac.services.registry import get_catalog


@override_settings(PASSWORD_HASHERS=FAST_HASHERS)
class ExpenseMappingTests(TestCase):
    setUp = test_workbench.FinanceWorkbenchTests.setUp
    endpoint = "/api/finance/expense-mappings/"

    def lookup(self,period,entity="示例公司",source="manual:OTHER"):
        return self.client.get(self.endpoint,{"entity_name":entity,"source_key":source,"period_month":period})

    def save(self, expected, period, code, key, status=200, **changes):
        data = dict(entity_name="示例公司",source_key="manual:OTHER",effective_month=period,item_code=code,
                    expected_revision=expected,request_key=key,reason="财务核对原科目归类")
        data.update(changes)
        res = submit(self.client,self.endpoint,data)
        self.assertEqual(res.status_code,status,res.content)
        return res.json()

    def test_effective_order_retry_backfill_and_entity_isolation(self):
        default = self.lookup("2026-09").json()
        self.assertIsNone(default["item_code"])
        first = self.save(0,"2026-10","MANAGEMENT_OTHER","first")
        self.assertEqual(self.save(0,"2026-10","MANAGEMENT_OTHER","first"),first)
        self.save(0,"2026-10","OFFICE","first",400)
        self.save(0,"2026-10","OFFICE","stale",400)
        self.save(1,"2027-01",None,"next")
        self.save(2,"2026-11","SALES_OTHER","backfill")
        newest = self.save(3,"2026-11","DOUYIN_ADS","correct")
        self.assertEqual(OperatingExpenseMapping.objects.count(),4)
        self.assertEqual(self.lookup("2026-10").json()["item_code"],"MANAGEMENT_OTHER")
        december = self.lookup("2026-12").json()
        self.assertEqual((december["adopted"]["id"],december["item_code"],december["history"]["count"]),
                         (newest["id"],"DOUYIN_ADS",4))
        self.assertIsNone(self.lookup("2027-02").json()["item_code"])
        self.assertIsNone(self.lookup("2026-12","其他公司").json()["item_code"])
        for period in ("now","26-11","2026-00","2026-11-03"):
            self.assertEqual(self.lookup(period).status_code,400)
        self.save(4,"2027-01",["missing"],"invalid",400)
        self.save(4,"2027-01","FAKE","unknown",400)
        self.save(4,"2027-01","OFFICE","blank",400,reason="　")

    def test_monthly_sources_use_configured_versions_and_skip_other_subjects(self):
        entity = "Demo Co"
        mapping = self.save(0,"2026-11","EQUIPMENT","first",entity_name="Ｄｅｍｏ Co",
                            source_key="reimbursement:MANAGEMENT:EQUIPMENT")
        origin = self.save(0,"2026-12","OFFICE","next",entity_name=entity,source_key="manual:HANDLING_FEE")
        cash = payment(category="EQUIPMENT")
        rows = [manual(), manual(2,month=date(2026,12,1)), manual(3,entity="Other")]
        result = assigned_evidence(entity=entity,period_month=date(2026,11,1),reimbursements=[cash],manual_versions=rows)
        self.assertEqual([(row.item_code,row.mapping_id) for row in result],[("EQUIPMENT",mapping["id"]),("HANDLING_FEE",None)])
        december, = assigned_evidence(entity=entity,period_month=date(2026,12,1),reimbursements=[cash],manual_versions=rows)
        self.assertEqual((december.item_code,december.mapping_id),("OFFICE",origin["id"]))

    def test_configuration_and_source_permissions_are_independent(self):
        allowed = set(FIELDS) - {"reason","history"}
        reader = create_operator(admin=self.admin,catalog=get_catalog(),username="finance_map_read",password=PASSWORD,
            rights={RESOURCE:"view"},menus=(RESOURCE,),department=self.department,department_ids=(),read_fields={RESOURCE:allowed})
        self.save(0,"2026-11","OFFICE","initial")
        sign_in(self.client,reader.username,PASSWORD)
        self.assertFalse(self.client.get(self.endpoint).json()["can_publish"])
        result = self.lookup("2026-11").json()
        self.assertNotIn("history",result)
        self.assertNotIn("reason",result["adopted"])
        self.assertEqual(result["item_code"],"OFFICE")
        self.save(1,"2026-12","OFFICE","forbidden",403)
        self.assertEqual(self.client.get("/api/finance/manual-expenses/").status_code,403)
