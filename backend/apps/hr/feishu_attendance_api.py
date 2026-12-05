"""HR 核对飞书模拟响应的入口。保存时重新解析来源并逐次核验本期任用和出勤版本。"""
from django.conf import settings
from django.core.exceptions import ValidationError
from django.db import transaction
from rest_framework.response import Response

from apps.infra.api.pagination import validate_query
from apps.infra.services.authorization_audit import record_change, record_read
from apps.rbac.api.base import ResourceAPIView
from apps.rbac.api.business import check_target, positive_id, related
from apps.rbac.services.control import control_transaction
from apps.rbac.services.declarations import Ownership
from apps.rbac.services.policy import PolicyDenied, for_user
from .attendance_declaration import REQUIRED, RESOURCE
from .attendance_models import AttendanceMonth
from .models import Assignment, Employee, RecordStatus
from .services import feishu_attendance as feishu
from .services.attendance_ownership import month_department
from .services.attendance_workbench import enrolled_in_month
from .services.payroll_processing import whole_month


FIELDS = ("period_month", "employee_no", "unit_code", "required_units", "credited_units", "source_reference",
          "feishu_evidence", "revision_no", "status_code")


def readable(policy, record):
    fields = policy.read_fields(RESOURCE,"view",record)
    return all(fields.get(key) == "PLAIN" for key in FIELDS)


class FeishuAttendance(ResourceAPIView):
    resource_code = RESOURCE
    action_map = {"post":"sync_feishu"}
    save_review = False

    def post(self, request):
        validate_query(request)
        if not getattr(settings,"MBOSS_FEISHU_SIMULATION",False):
            raise PolicyDenied("action")
        with control_transaction():
            policy = for_user(request.user)
            data = request.data
            allowed = {"period_month","assignment_id","response"}
            if self.save_review:
                allowed |= {"base_id","required_units","days","adjustment_reason"}
            if not isinstance(data,dict) or set(data) - allowed:
                raise ValidationError("飞书出勤请求包含无法识别的字段。")
            month = whole_month(data.get("period_month"))
            def selected_assignment():
                return related(policy,"hr.employee",Assignment.objects.select_related("employment").filter(
                    status_code=RecordStatus.CONFIRMED),pk=positive_id(data.get("assignment_id")))
            assignment = selected_assignment()
            job = assignment.employment
            # 与手录出勤共用员工锁，防止核对人保存时已经转岗或另有新版。
            if self.save_review:
                Employee.objects.select_for_update().get(pk=job.employee_id)
                assignment = selected_assignment()
                job = assignment.employment
            employee_fields = policy.read_fields("hr.employee","view",assignment)
            if any(employee_fields.get(k)!="PLAIN" for k in ("employee_no","hired_on","left_on","effective_on")):
                raise PolicyDenied("field")
            enrolled_in_month(assignment,month)
            department_id = month_department(Assignment,job,month)
            owner = Ownership(department_id=department_id)
            policy.require_object(RESOURCE,"sync_feishu",owner)
            if not readable(policy,owner):
                raise PolicyDenied("field")
            previous = AttendanceMonth.objects.filter(employment=job,employee_id=job.employee_id,period_month=month).order_by("-revision_no").first()
            def require_revision():
                policy.require_write_fields(RESOURCE,"revise",previous,(*REQUIRED,"credited_units","adjustment_reason"))
                policy.require_write_fields(RESOURCE,"revise",owner,(*REQUIRED,"credited_units","adjustment_reason"))
            if previous:
                if not readable(policy,previous):
                    raise PolicyDenied("field")
            try:
                check_target(policy,RESOURCE,department_id,dict.fromkeys(("assignment_id","period_month",*REQUIRED,"credited_units")))
            except PolicyDenied:
                if not previous:
                    raise
                require_revision()
            try:
                days = feishu.working_days(data.get("response"),job,month)
            except ValidationError as error:
                if self.save_review:
                    raise
                return Response({"issue": error.messages[0], "days":[]},headers={"Cache-Control":"private, no-store"})
            if self.save_review:
                row = feishu.save_review(job,month,days,data,previous,request.user.pk,require_revision=require_revision)
                policy.require_object(RESOURCE,"view",row)
                record_change(actor=request.user,resource=RESOURCE,action="policy.write",target=row)
                result = {"id":row.pk,"revision_no":row.revision_no,"status_code":row.status_code}
            else:
                record_read(actor=request.user,resource=RESOURCE,action="preview_feishu",target=assignment.pk)
                result = {"employee_no":job.employee_no,"days":days,"base_id":previous.pk if previous else None,
                          "previous_review":feishu.previous_review(previous,days)}
        return Response(result, headers={"Cache-Control":"private, no-store"})


class FeishuEvidence(ResourceAPIView):
    resource_code = RESOURCE
    action_map = {"get":"view"}

    def get(self,request,pk):
        validate_query(request)
        with transaction.atomic():
            row = related(self.policy,RESOURCE,AttendanceMonth.objects.all(),pk=pk)
            if not readable(self.policy,row):
                raise PolicyDenied("field")
            days = feishu.saved_days(row)
            record_read(actor=request.user,resource=RESOURCE,action="feishu_evidence",target=row.pk)
        return Response({"days":days},headers={"Cache-Control":"private, no-store"})
