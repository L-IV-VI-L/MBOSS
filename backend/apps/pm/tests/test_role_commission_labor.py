"""场控在两个项目的确认提成各归本项目，其他工资只按去重项目数分一次。"""
from decimal import Decimal
from django.core.exceptions import ValidationError
from django.test import TestCase
from django.utils import timezone

from apps.hr.services.employee_costs import confirm_employee_month_cost, prepare_employee_month_cost
from apps.hr.services.employment import hire_employee
from apps.hr.services.payroll import create_payroll_batch, prepare_payroll, confirm_payroll_gross
from apps.hr.services.payroll_inputs import record_social_input, confirm_social_input
from apps.hr.tests import test_performance_inputs as inputs_fixture
from apps.hr.tests.test_custom_commission_month import MONTH, END, confirmed, publish, wages
from apps.pm.models import LiveRoom, ProjectMember, ProjectRoom
from apps.pm.services.allocations import get_confirmed_project_allocations
from apps.pm.services.count_shares import project_basis, review, save_count_share
from apps.pm.services.operations import record_project_member


def seed_controller(fixture):
    """两间直播间的工资经原有绩效与工资流程产生，可在浏览器核对来源。"""
    job = hire_employee(full_name="跨项目场控", employee_no="TEST-COST-CONTROL", hired_on=MONTH, assignment=fixture.assignment)
    room_b = ProjectRoom.objects.create(project=fixture.projects[1], room=LiveRoom.objects.create(room_code="COST-B", name="场控乙间"),
        valid_from=MONTH, status_code="CONFIRMED", confirmed_at=timezone.now())
    items = []
    for room, metric, percent in zip((fixture.room, room_b), fixture.metrics, ("10","6"), strict=True):
        member = record_project_member(project_id=room.project_id, project_room_id=room.pk,
            employee_id=job.employee_id, role_code="CONTROL", valid_from=MONTH)
        metric.final_gsv = Decimal("10000")
        metric.save(update_fields=("final_gsv",))
        publish(member, percent)
        items.append(confirmed(member).pk)
    batch = create_payroll_batch(batch_code="TWO-CONTROL", period_month=MONTH, business_period_start=MONTH,
                                 business_period_end=END)
    gross = confirm_payroll_gross(prepare_payroll(batch_id=batch.pk, employment_id=job.pk,
        attendance_id=wages(job,"6000.00").pk, performance_ids=items, performance_merge_basis="两项目各自计提").pk)
    social = confirm_social_input(record_social_input(employee_id=job.employee_id, period_month=MONTH,
        source_system_code="FINANCE", source_record_key="test-ctrl-social", source_version_key="1",
        personal_amount="0", employer_amount="0").pk)
    return confirm_employee_month_cost(prepare_employee_month_cost(employee_id=job.employee_id, period_month=MONTH,
        payroll_record_ids=[gross.pk], social_input_id=social.pk).pk)


class RoleCommissionLaborTests(TestCase):
    def test_project_personal_share_reconciles_with_confirmed_payroll(self):
        class Fixture:
            pass
        inputs_fixture.PerformanceInputTests.setUpTestData.__func__(Fixture)
        cost = seed_controller(Fixture)
        parts = project_basis(cost, "CONTROLLER", [])
        result = review(cost, "CONTROLLER", [], *parts)
        self.assertEqual((result["cost_amount"],result["noncommission_cost"]), ("7600.00","6000.00"))
        self.assertEqual([(p["commission"],p["suggested"]) for p in result["projects"]],
                         [("1000.00","4000.00"),("600.00","3600.00")])
        data = {"basis":result["basis"], "change_reason":"实际提成归属原项目",
                "lines":[{"project_id":p.pk} for p in Fixture.projects]}
        confirmed_batch = save_count_share(cost,data,result,None)
        self.assertEqual(save_count_share(cost,data,result,None).pk,confirmed_batch.pk)
        actual = [get_confirmed_project_allocations(batch_id=confirmed_batch.pk,project_id=p.pk,
                    period_month=MONTH)[0].allocated_amount for p in Fixture.projects]
        self.assertEqual(actual,[Decimal("4000"),Decimal("3600")])
        # 月中改任时仍然要把各项目自己的提成保留下来；总金额相等也不能挪给另一项目。
        ProjectMember.objects.filter(employee_id=cost.employee_id,project=Fixture.projects[0]).update(valid_from=MONTH.replace(day=2))
        manual = review(cost, 'CONTROLLER', [], *project_basis(cost,'CONTROLLER',[]))
        self.assertTrue(manual['manual'])
        wrong = {**data, 'basis':manual['basis'], 'lines':[
            {'project_id':Fixture.projects[0].pk, 'amount':'900.00'},
            {'project_id':Fixture.projects[1].pk, 'amount':'6700.00'}]}
        with self.assertRaisesMessage(ValidationError, '须包含本项目已计薪提成'):
            save_count_share(cost,wrong,manual,None)
