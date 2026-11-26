"""正式工资标准的版本、金额、部门边界及撤权。"""
from datetime import timedelta

from django.test import Client, TestCase, override_settings
from django.utils import timezone
from apps.core.models import User
from apps.core.tests.test_authentication import FAST_HASHERS, PASSWORD, sign_in, submit
from apps.core.tests.workbench_role_fixtures import create_operator
from apps.hr.models import Assignment
from apps.hr.payroll_input_models import WageStandard
from apps.hr.services.employment import AssignmentDetails, hire_employee, transfer_assignment
from apps.hr.services.payroll_inputs import get_wage_standard_segments
from apps.hr.services.wage_entry import ITEMS
from apps.org.models import Department
from apps.rbac.models import Role
from apps.rbac.services.authorization import replace_authorizations
from apps.rbac.services.catalog import synchronize_catalog
from apps.rbac.services.registry import get_catalog


@override_settings(PASSWORD_HASHERS=FAST_HASHERS)
class WageEntryTests(TestCase):
    def setUp(self):
        self.admin = User.objects.create_superuser("wageAdmin", PASSWORD, must_change_password=False)
        self.catalog = get_catalog()
        synchronize_catalog(self.catalog, publish_workbench=True, enable_workbench=True)
        self.dept = Department.objects.create(code="A", name="运营")
        self.other = Department.objects.create(code="B", name="其他")
        self.today = timezone.localdate()
        self.hired = self.today - timedelta(days=90)
        self.job = hire_employee(full_name="工资样本", employee_no="W001", hired_on=self.hired,
            assignment=AssignmentDetails(self.dept.pk, "运营", "REGULAR"))
        self.assignment = self.job.assignments.get()
        self.url = f"/api/hr/employees/{self.assignment.pk}/wage-standards/"
        self.actor = self.operator(self.dept, "wageUser", "view create confirm")
        self.client = Client(enforce_csrf_checks=True)
        sign_in(self.client, self.actor.username)
        self.client.defaults["HTTP_IDEMPOTENCY_KEY"] = "standard-1"
        self.body = {"start": self.hired.isoformat(), "amounts": {code: str(i) for i, code in enumerate(ITEMS, 1)}}

    def operator(self, dept, username, actions):
        return create_operator(admin=self.admin, catalog=self.catalog, username=username, password=PASSWORD,
            department=dept, department_ids=(dept.pk,), rights={"hr.employee":"view","hr.wage_standard":actions},
            menus=("hr.employee",), read_fields={"hr.employee":{"full_name","employee_no","hired_on"}})

    def test_save_confirm_and_replace_keep_original_version_and_ciphertext(self):
        for _ in range(2):
            self.assertEqual(submit(self.client, self.url, self.body).status_code, 204)
        original = WageStandard.objects.get()
        self.assertEqual(original.items.count(), 9)
        self.assertNotIn(b"1.00", bytes(original.items.get(item_code="BASIC").amount_ciphertext))
        self.assertIsNone(self.client.get(self.url).json()["active"])
        self.assertEqual(submit(self.client, f"{self.url}{original.pk}/confirm/", {}).status_code, 204)
        active = self.client.get(self.url).json()["active"]
        self.assertEqual({i["code"]:i["policy"] for i in active["items"]}, {k:v[1] for k,v in ITEMS.items()})
        self.client.defaults["HTTP_IDEMPOTENCY_KEY"] = "standard-2"
        new = {"start":self.today.isoformat(), "amounts":{"BASIC":"200","MEAL":"0"}}
        self.assertEqual(submit(self.client,self.url,new).status_code,400)
        self.assertEqual(WageStandard.objects.count(),1)
        self.assertEqual(submit(self.client,self.url,{**new,"predecessor":original.pk,"reason":"调薪"}).status_code,204)
        self.assertEqual(self.client.get(self.url).json()["active"]["id"], original.pk)
        successor = WageStandard.objects.exclude(pk=original.pk).get()
        self.assertEqual(submit(self.client,f"{self.url}{successor.pk}/confirm/",{}).status_code,204)
        self.assertEqual(self.client.get(self.url).json()["active"]["id"],successor.pk)
        segments = get_wage_standard_segments(employee_id=self.job.employee_id,employment_id=self.job.pk,
            valid_from=self.hired,valid_to=self.today+timedelta(days=1))
        self.assertEqual([s.standard.pk for s in segments],[original.pk,successor.pk])

    def test_correct_draft_of_confirmed_standard_retains_both_sources(self):
        def save(key, payload):
            self.client.defaults["HTTP_IDEMPOTENCY_KEY"] = key
            return submit(self.client, self.url, payload).status_code

        def confirm(record):
            return submit(self.client, f"{self.url}{record.pk}/confirm/", {}).status_code

        self.assertEqual(save("base", self.body), 204)
        original = WageStandard.objects.get()
        self.assertEqual(confirm(original), 204)
        scheduled = {"start": self.today.isoformat(), "amounts": {"BASIC": "800"}, "reason": "调整标准",
                     "predecessor": original.pk, "predecessor_status": "CONFIRMED"}
        self.assertEqual(save("scheduled", scheduled), 204)
        draft = WageStandard.objects.latest("pk")
        change = scheduled | {"amounts": {"BASIC": "900"}, "reason": "更正录入",
                              "predecessor": draft.pk, "predecessor_status": "DRAFT"}
        self.assertEqual(save("fix", change), 204)
        self.assertEqual(save("fix", change), 204)
        newer = WageStandard.objects.latest("pk")
        self.assertEqual((newer.corrects_draft_id, newer.supersedes_id), (draft.pk, original.pk))
        self.assertEqual(confirm(draft), 400)
        self.assertEqual(save("other-fix", change), 400)
        self.assertEqual(WageStandard.objects.count(), 3)
        details = self.client.get(self.url).json()
        old = next(row for row in details["results"] if row["id"] == draft.pk)
        self.assertTrue(old["draft_replaced"])
        self.assertFalse(old["can_confirm"] or old["can_replace"])
        self.assertEqual(details["active"]["id"], original.pk)
        self.assertEqual(confirm(newer), 204)
        self.assertEqual(self.client.get(self.url).json()["active"]["id"], newer.pk)
        stale = change | {"predecessor": newer.pk}
        self.assertEqual(save("stale", stale), 400)
        segments = get_wage_standard_segments(employee_id=self.job.employee_id, employment_id=self.job.pk,
            valid_from=self.hired, valid_to=self.today + timedelta(days=1))
        self.assertEqual([segment.standard.pk for segment in segments], [original.pk, newer.pk])

    def test_restricted_actions_transfer_and_revocation(self):
        self.assertEqual(submit(self.client,self.url,self.body).status_code,204)
        original = WageStandard.objects.get()
        reader = self.operator(self.dept,"wageReader","view")
        sign_in(self.client, reader.username)
        self.assertFalse(self.client.get(self.url).json()["can_create"])
        self.assertEqual(submit(self.client,f"{self.url}{original.pk}/confirm/",{}).status_code,403)
        role = Role.objects.get(code=reader.username)
        replace_authorizations(actor=self.admin,catalog=self.catalog,role_id=role.pk,menus=(),grants=())
        self.assertEqual(self.client.get(self.url).status_code,403)
        # 已调往新部门，经理可以看新任职，仍不能据此读取或确认旧部门的草稿。
        transfer_assignment(employment_id=self.job.pk,effective_on=self.today,
                            assignment=AssignmentDetails(self.other.pk,"经理","REGULAR"))
        moved = Assignment.objects.get(employment=self.job,department=self.other)
        dest = f"/api/hr/employees/{moved.pk}/wage-standards/"
        outsider = self.operator(self.other,"wageOther","view create confirm")
        sign_in(self.client, outsider.username)
        self.assertEqual(self.client.get(dest).json()["count"],0)
        self.assertEqual(submit(self.client, dest, self.body).status_code,403)
        self.assertEqual(submit(self.client,f"{dest}{original.pk}/confirm/",{}).status_code,403)
