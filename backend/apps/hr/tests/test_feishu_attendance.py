"""模拟飞书工作日经普通台账生成可计薪出勤，校验来源边界、复核与重送。"""
from copy import deepcopy
from datetime import date
from decimal import Decimal
from django.core.exceptions import ValidationError
from django.test import TestCase, override_settings
from apps.core.tests.test_authentication import FAST_HASHERS, PASSWORD, submit
from apps.core.tests.workbench_role_fixtures import create_operator
from apps.hr.models import AttendanceMonth, PayrollBatch
from apps.hr.services.payroll import create_payroll_batch, payroll_line_amount, prepare_payroll
from apps.hr.services.payroll_inputs import confirm_wage_standard, record_wage_standard
from apps.hr.tests import test_attendance_workbench as wb
from apps.hr.tests.feishu_attendance_data import simulated_response


@override_settings(PASSWORD_HASHERS=FAST_HASHERS)
class FeishuAttendanceTests(TestCase):
    setUp, enter = wb.AttendanceWorkbenchTests.setUp, wb.AttendanceWorkbenchTests.enter
    month = date(2026,11,1)
    def body(self):
        return {"assignment_id":self.assignment.pk,"period_month":"2026-11-01",
                "response":simulated_response(self.job.employee_no,self.month)}

    def call(self, action, body, status=200):
        response=submit(self.client,wb.URL+"feishu/"+action+"/",body)
        self.assertEqual(response.status_code,status,response.content)
        return response.json()

    def decisions(self, response):
        return {r["day"]:{"units":r["suggested"] or "0.5","reason":"" if r["suggested"] is not None else "查班表和补签记录"}
                for r in response["days"]}

    def test_duplicate_midnight_missing_clock_review_to_payroll_and_new_version(self):
        body=self.body()
        payload=self.call("preview",body)
        days=payload["days"]
        self.assertEqual([d["suggested"] for d in days],["1",None,"1"])
        self.assertEqual(days[-1]["entries"][0]["segments"][0]["out"]["time"],"2026-12-01T02:00:00+08:00")
        self.assertEqual(len(days[0]["entries"]),1)
        data={**body,"required_units":"3","base_id":None,"days":self.decisions(payload)}
        invalid=deepcopy(data)
        invalid["days"]["2026-11-02"]["reason"]=""
        self.call("apply",invalid,400)
        self.assertFalse(AttendanceMonth.objects.exists())
        saved=self.call("apply",data)
        self.assertEqual(saved,self.call("apply",data))
        row=AttendanceMonth.objects.get()
        self.assertEqual((row.evidence.count(),row.credited_units, row.status_code),(3,Decimal("2.500"),"DRAFT"))
        old_url=f"{wb.URL}{row.pk}/feishu-evidence/"
        self.assertEqual(self.client.get(old_url).json()["days"][1]["reason"],"查班表和补签记录")
        confirm_wage_standard(record_wage_standard(employee_id=self.job.employee_id,employment_id=self.job.pk,valid_from=self.month,
            items=[{"item_code":"BASIC","item_name_snapshot":"基础工资","amount":"6000","attendance_policy_code":"PRORATE"}],
            source_system_code="MANUAL",source_record_key="FEISHU-WAGE",source_version_key="1").pk)
        batch=create_payroll_batch(batch_code="FS-202611",period_month=self.month,business_period_start=self.month,
            business_period_end=date(2026,12,1),batch_kind_code=PayrollBatch.Kind.REGULAR)
        with self.assertRaises(ValidationError):
            prepare_payroll(batch_id=batch.pk,employment_id=self.job.pk,attendance_id=row.pk)
        self.assertEqual(submit(self.client,f"{wb.URL}{row.pk}/confirm/",{}).status_code,204)
        with override_settings(MBOSS_FEISHU_SIMULATION=False):
            self.assertNotIn("sync_feishu",self.client.get(wb.URL).json())
            self.call("preview",body,403)
            with self.assertRaisesMessage(ValidationError,"正式工资须采用正式考勤依据"):
                prepare_payroll(batch_id=batch.pk,employment_id=self.job.pk,attendance_id=row.pk)
        payroll=prepare_payroll(batch_id=batch.pk,employment_id=self.job.pk,attendance_id=row.pk)
        self.assertEqual(payroll.attendance_month_id,row.pk)
        self.assertEqual(Decimal(payroll_line_amount(payroll.lines.get(line_code="ATTENDANCE"))),Decimal("5000.00"))
        fixed={**body,"response":simulated_response(self.job.employee_no,self.month,corrected=True)}
        new_preview=self.call("preview",fixed)
        new_data={**fixed,"required_units":"3","days":self.decisions(new_preview),"adjustment_reason":"飞书补正下班打卡"}
        self.call("apply",{**new_data,"base_id":None},400)
        revised=self.call("apply",{**new_data,"base_id":new_preview["base_id"]})
        new=AttendanceMonth.objects.get(pk=revised["id"])
        self.assertEqual((new.supersedes_id,new.credited_units),(row.pk,Decimal("3.000")))
        self.assertEqual(self.client.get(old_url).json()["days"][1]["units"],"0.500")

    def test_errors_do_not_materialize_zeroes_or_leak_another_employee(self):
        body=self.body()
        outcomes=[{"code":19001}, {"code":0,"data":{"user_task_results":[]}},
            {"code":0,"data":{"user_task_results":[],"unauthorized_user_ids":[self.job.employee_no]}},
            simulated_response("DIFFERENT-PERSON",self.month)]
        conflict=deepcopy(body["response"])
        conflict["data"]["user_task_results"][1]["records"][0]["check_in_record"]["check_time"]="1000000000"
        outcomes.append(conflict)
        for response in outcomes:
            result=self.call("preview",{**body,"response":response})
            self.assertIn("issue",result)
            self.assertEqual(result["days"],[])
        self.assertFalse(AttendanceMonth.objects.exists())

    def test_out_of_scope_and_hidden_employee_number_deny_preview_and_evidence(self):
        body=self.body()
        payload=self.call("preview",body)
        row=self.call("apply",{**body,"days":self.decisions(payload),"required_units":"3","base_id":None})
        for dept,username,fields in ((self.second,"fs-outsider",None),(self.first,"fs-masked",{"hr.employee":{"full_name"}})):
            rights={"hr.attendance_month":"view create revise sync_feishu","hr.employee":"view"}
            user=create_operator(admin=self.root,catalog=self.catalog,username=username,password=PASSWORD,department=dept,
                department_ids=(dept.pk,),rights=rights,menus={"hr.attendance_month"},read_fields=fields)
            self.enter(user);self.call("preview",body,403)
            if dept==self.second:
                self.assertEqual(self.client.get(f"{wb.URL}{row['id']}/feishu-evidence/").status_code,403)

    def test_creator_replays_original_but_changed_source_requires_revise(self):
        rights={"hr.attendance_month":"view create sync_feishu","hr.employee":"view"}
        user=create_operator(admin=self.root,catalog=self.catalog,username="fs-create-only",password=PASSWORD,department=self.first,
            department_ids=(self.first.pk,),rights=rights,menus={"hr.attendance_month"})
        self.enter(user)
        body=self.body()
        preview=self.call("preview",body)
        data={**body,"required_units":"3","base_id":None,"days":self.decisions(preview)}
        row=self.call("apply",data)
        self.assertEqual(row,self.call("apply",data))
        replay=self.call("preview",body)
        self.assertEqual(replay["previous_review"]["days"]["2026-11-02"],{"units":"0.500","reason":"查班表和补签记录"})
        self.call("apply",{**data,"required_units":"4","base_id":row["id"],"adjustment_reason":"调整应出勤"},403)
        self.assertEqual(AttendanceMonth.objects.count(),1)
