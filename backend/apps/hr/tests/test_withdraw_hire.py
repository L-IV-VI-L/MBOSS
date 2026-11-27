"""撤销首次入职的身份确认、引用保护及历史留存。全部使用隔离测试样本。"""
from base64 import b64encode
from concurrent.futures import ThreadPoolExecutor
from datetime import timedelta
from io import BytesIO
from threading import Event
from unittest.mock import patch

from django.core.exceptions import ValidationError
from django.db import DatabaseError, close_old_connections, connection, connections, transaction
from django.test import Client, TestCase, TransactionTestCase, override_settings, skipUnlessDBFeature
from django.utils import timezone
from openpyxl import load_workbook

from apps.core.models import User
from apps.core.tests.test_authentication import FAST_HASHERS, PASSWORD, sign_in, submit
from apps.core.tests.workbench_role_fixtures import create_operator
from apps.finance.services.reimbursements import record_reimbursement
from apps.hr.models import Employee, EmployeePrivate, Employment, Position, RecordStatus
from apps.hr.payroll_input_models import WageStandard
from apps.hr.services.employment import AssignmentDetails, hire_employee, leave_employment, rehire_employee
from apps.hr.services.roster_import import build_roster_import_template
from apps.hr.services.withdraw_hire import UsedHire, withdraw_unused
from apps.infra.models import AuditLog
from apps.org.models import Department
from apps.pm.models import Client as Brand, Project, ProjectMember
from apps.pm.services.operations import record_project_member
from apps.rbac.services.catalog import synchronize_catalog
from apps.rbac.services.registry import get_catalog


@override_settings(PASSWORD_HASHERS=FAST_HASHERS, MBOSS_PAYROLL_ACTIVE_KEY="test",
                   MBOSS_PAYROLL_KEYS={"test":b64encode(b"x"*32).decode()}, MBOSS_HR_IDENTITY_LOOKUP_KEY=b64encode(b"y"*32).decode())
class WithdrawHireTests(TestCase):
    base = "/api/hr/employees/"

    def setUp(self):
        self.admin = User.objects.create_superuser("withdraw-admin", PASSWORD, must_change_password=False)
        self.catalog = get_catalog()
        synchronize_catalog(self.catalog, publish_workbench=True, enable_workbench=True)
        self.client = Client(enforce_csrf_checks=True)
        self.assertEqual(sign_in(self.client, self.admin.username).status_code, 200)
        self.dept = Department.objects.create(code="WH", name="撤销样本部门")
        self.pos = Position.objects.create(department=self.dept, code="HOST", name="主播")
        self.day = timezone.localdate()
        self.details = AssignmentDetails(self.dept.pk, position_id=self.pos.pk, employment_type_code="REGULAR")

    def hire(self, **extra):
        return hire_employee(full_name="误建样本", hired_on=extra.pop("hired_on", self.day), assignment=self.details, **extra)

    def withdraw(self, job, password=PASSWORD):
        row = job.assignments.get()
        return submit(self.client, f"{self.base}{row.pk}/withdraw_hire/", {"password":password, "change_reason":"重复建档"})

    def test_first_hire_keeps_number_original_ciphertext_audit_and_allows_correct_registration(self):
        body = {"full_name":"误建样本", "hired_on":self.day.isoformat(), "department_id":self.dept.pk,
                "position_id":self.pos.pk, "employment_type_code":"REGULAR", "identity_type_code":"OTHER", "identity_number":"DEMO-WITHDRAW"}
        self.assertEqual(submit(self.client,self.base,body).status_code,204)
        job = Employment.objects.get()
        row = job.assignments.get()
        private = EmployeePrivate.objects.get()
        cipher = bytes(private.identity_ciphertext)
        self.assertEqual(submit(self.client,f"{self.base}{row.pk}/edit/",{"mobile":"13900000001"}).status_code,204)
        self.assertIn("withdraw_hire", self.client.get(self.base).json()["results"][0]["actions"])
        self.assertEqual(self.withdraw(job,"mistyped").status_code,400)
        with patch("apps.hr.services.withdraw_hire.record_change", side_effect=DatabaseError):
            self.assertEqual(self.withdraw(job).status_code,503)
        job.refresh_from_db()
        self.assertEqual(job.status_code,RecordStatus.CONFIRMED)
        self.assertEqual(self.withdraw(job).status_code,204)
        job.refresh_from_db()
        row.refresh_from_db()
        private.refresh_from_db()
        self.assertEqual((job.status_code,row.status_code,job.void_reason),(RecordStatus.VOID,RecordStatus.VOID,"重复建档"))
        self.assertEqual(job.employee.record_state_code,Employee.State.WITHDRAWN)
        self.assertEqual(bytes(private.identity_ciphertext),cipher)
        self.assertFalse(Employee.objects.filter(pk=job.employee_id).exists())
        self.assertEqual(self.client.get(self.base).json()["count"],0)
        self.assertEqual(self.client.get(self.base+"?employment_state=left").json()["count"],0)
        self.assertEqual(self.client.get(f"{self.base}{row.pk}/").status_code,403)
        self.assertEqual(self.withdraw(job).status_code,403)
        event = AuditLog.objects.get(resource_code="hr.employee.action.withdraw_hire")
        self.assertEqual((event.actor_id,event.target_id,event.detail),(self.admin.pk,str(row.pk),{"count":1}))
        self.assertEqual(submit(self.client,self.base,dict(body,full_name="正确登记")).status_code,204)
        self.assertNotEqual(Employment.objects.exclude(pk=job.pk).get().employee_no,job.employee_no)

    def test_only_ready_admin_can_recheck_and_wrong_password_is_throttled(self):
        job = self.hire()
        ordinary = create_operator(admin=self.admin,catalog=self.catalog,username="withdraw-hr",password=PASSWORD,
            department=self.dept,department_ids=(self.dept.pk,),rights={"hr.employee":"view withdraw_hire"},menus=("hr.employee",))
        self.assertEqual(sign_in(self.client, ordinary.username).status_code,200)
        self.assertNotIn("withdraw_hire", self.client.get(self.base).json()["results"][0].get("actions",[]))
        self.assertEqual(self.withdraw(job).status_code,403)
        self.assertEqual(sign_in(self.client, self.admin.username).status_code,200)
        for _ in range(5):
            self.assertEqual(self.withdraw(job,"mistyped").status_code,400)
        self.assertEqual(self.withdraw(job).status_code,429)
        self.assertEqual(AuditLog.objects.filter(action="auth.reauthenticate.failed", detail={"reason":"credentials"}).count(),5)
        job.refresh_from_db()
        self.assertEqual(job.status_code,RecordStatus.CONFIRMED)

    def test_draft_wage_hidden_project_relation_and_old_binding_each_block(self):
        wage_job, member_job, old_binding, applicant = [self.hire() for _ in range(4)]
        WageStandard.objects.create(employee_id=wage_job.employee_id,valid_from=self.day,version_no=1,
            source_system_code="TEST",source_record_key="mistake",source_version_key="1")
        month = self.day.replace(day=1)
        brand = Brand.objects.create(name="撤销样本",client_code="WH",code_month=month,sequence_no=1,
                                     create_request_key="wh",create_request_fingerprint="a"*64)
        project = Project.objects.create(name="撤销项目",client=brand,department=self.dept,starts_on=self.day,project_code="WH",
                                         code_month=month,sequence_no=1,create_request_key="wh",create_request_fingerprint="b"*64)
        ProjectMember.objects.create(project=project,employee_id=member_job.employee_id,role_code="HOST",
                                     valid_from=self.day,status_code=RecordStatus.DRAFT)
        user = User.objects.create_user("linked-staff", PASSWORD)
        prefix = self.base+str(old_binding.assignments.get().pk)+"/"
        self.assertEqual(submit(self.client,prefix+"bind_account/",{"account_id":user.pk}).status_code,204)
        self.assertEqual(submit(self.client,prefix+"unbind_account/",{"expected_account_id":user.pk}).status_code,204)
        reimbursement = dict(company_name="演练公司", department_id=self.dept.pk, applicant_id=applicant.employee_id,
            reimbursement_date=self.day, voucher_no="WH-01", request_key="withdraw-reimbursement", attachment_count=0,
            lines=[{"category_code":"MANAGEMENT","subcategory_code":"TRAVEL","description":"演练","invoice_count":0,"amount":"1.00"}])
        record_reimbursement(**reimbursement)
        for job in (wage_job,member_job,old_binding,applicant):
            self.assertEqual(self.withdraw(job).status_code,409)
            job.refresh_from_db()
            self.assertEqual(job.status_code,RecordStatus.CONFIRMED)
        clean = self.hire()
        self.assertEqual(self.withdraw(clean).status_code,204)
        with self.assertRaises(ValidationError):
            record_project_member(project_id=project.pk,employee_id=clean.employee_id,role_code="MANAGER",valid_from=self.day)
        with self.assertRaises(ValidationError):
            record_reimbursement(**dict(reimbursement, applicant_id=clean.employee_id, request_key="withdrawn-new", voucher_no="WH-02"))

    def test_excel_replay_preserves_withdrawal_and_rehire_is_ineligible(self):
        book = load_workbook(BytesIO(build_roster_import_template()))
        book.active.append(["line-01","导入误建",self.dept.code,self.pos.code,"REGULAR",self.day.isoformat()])
        out = BytesIO()
        book.save(out)
        book.close()
        params = {"source_record_key":"withdraw-test", "workbook_data":b64encode(out.getvalue()).decode()}
        prefix = self.base+"import/"
        preview = submit(self.client,prefix+"preflight/",params).json()
        self.assertTrue(preview["ok"],preview)
        send = dict(params,preview_token=preview["preview_token"])
        self.assertTrue(submit(self.client,prefix+"commit/",send).json()["committed"])
        self.assertEqual(self.withdraw(Employment.objects.get()).status_code,204)
        replay = submit(self.client,prefix+"commit/",send).json()
        self.assertFalse(replay["committed"])
        self.assertIn("已撤销", replay["rows"][0]["messages"][0])
        self.assertEqual(Employment.objects.count(),1)
        old = self.hire(hired_on=self.day-timedelta(days=6))
        leave_employment(employment_id=old.pk,left_on=self.day-timedelta(days=3))
        new = rehire_employee(employee_id=old.employee_id,hired_on=self.day,assignment=self.details)
        self.assertEqual(self.withdraw(new).status_code,409)

    def test_pending_first_hire_can_be_found_and_withdrawn(self):
        job = self.hire(hired_on=self.day+timedelta(days=3))
        self.assertEqual(self.client.get(self.base).json()["count"],0)
        from apps.hr.services.employee_profiles import update_employee_profile
        update_employee_profile(employee_id=job.employee_id,identity_type_code="CN_ID",identity_number="990000200003010024")
        entry = self.client.get(self.base+"?employment_state=pending&sex=F").json()["results"][0]
        self.assertEqual(entry["actions"],["withdraw_hire"])
        self.assertEqual(self.withdraw(job).status_code,204)
        self.assertEqual(self.client.get(self.base+"?employment_state=pending").json()["count"],0)


@override_settings(PASSWORD_HASHERS=FAST_HASHERS)
class WithdrawHireRaceTests(TransactionTestCase):
    @skipUnlessDBFeature("has_select_for_update")
    def test_reimbursement_and_withdrawal_cannot_both_commit(self):
        """两种提交顺序均使用独立 MySQL 连接，后到者等待持锁方提交再判定。"""
        admin = User.objects.create_superuser("withdraw-race", PASSWORD, must_change_password=False)
        dept = Department.objects.create(code="WR", name="并发撤销样本")
        pos = Position.objects.create(department=dept, code="HOST", name="主播")
        today = timezone.localdate()
        def expense(job):
            return record_reimbursement(company_name="演练公司", department_id=dept.pk, applicant_id=job.employee_id,
                reimbursement_date=today,voucher_no="WH-"+str(job.pk),request_key="race-"+str(job.pk),attachment_count=0,
                lines=[{"category_code":"MANAGEMENT","subcategory_code":"TRAVEL","description":"演练","amount":"1.00"}])
        def withdraw(job):
            withdraw_unused(job.assignments.get(), admin, "重复建档")
        def competing(operation, job, locking):
            close_old_connections()
            def watch(execute, sql, params, many, context):
                if "FROM `hr_employee`" in sql and "FOR UPDATE" in sql.upper():
                    locking.set()
                return execute(sql, params, many, context)
            try:
                with connection.execute_wrapper(watch):
                    operation(job)
            finally:
                connections.close_all()
        with ThreadPoolExecutor(max_workers=1) as workers:
            for first, second, rejection, result in (
                (expense, withdraw, UsedHire, RecordStatus.CONFIRMED),
                (withdraw, expense, ValidationError, RecordStatus.VOID),
            ):
                job = hire_employee(full_name="并发样本",hired_on=today,
                    assignment=AssignmentDetails(dept.pk, position_id=pos.pk, employment_type_code="REGULAR"))
                locking = Event()
                with transaction.atomic():
                    first(job)
                    pending = workers.submit(competing, second, job, locking)
                    self.assertTrue(locking.wait(10), "后到的办理须先请求同一员工行锁")
                with self.assertRaises(rejection):
                    pending.result(timeout=10)
                job.refresh_from_db()
                self.assertEqual(job.status_code, result)
