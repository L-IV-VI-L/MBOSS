"""期间比较分别核验正式月报、收入台账和已确认项目月度目标的范围与金额读权。"""
from django.core.exceptions import ValidationError
from django.urls import path
from rest_framework.response import Response
from apps.infra.api.pagination import report_snapshot, validate_query
from apps.infra.services.authorization_audit import record_read
from apps.rbac.api.base import ResourceAPIView
from apps.rbac.services.policy import PolicyDenied
from .models import Project
from .revenue_board_api import PROJECT_FIELDS, query_field
from .services.board_progress import board_progress
from .workbench_params import report_months


class BoardProgress(ResourceAPIView):
    resource_code = "pm.month_metric"
    action_map = {"get":"view"}

    @report_snapshot()
    def get(self, request):
        income=self.resource_code=="pm.revenue_board"
        allowed=("project_name","department_name","project_status") if income else ("project_name","department_name")
        validate_query(request,("period_month","end_month",*allowed))
        months=report_months(request)
        self.policy.require_query_fields(self.resource_code,"view",
            ("project_id","period_month","recognized_income" if income else "final_gsv"))
        self.policy.require_query_fields("pm.monthly_target","view",("project_id","period_month","status_code","is_effective",
            "target_settlement" if income else "target_gsv"))
        self.policy.require_query_fields("pm.project","view",("id",))
        if income:
            self.policy.require_query_fields("finance.income","view",("project_id","settled_at","status_code","settlement_amount"))
        fields={key for key in allowed if query_field(self.policy,self.resource_code,key) and
                query_field(self.policy,"pm.project",PROJECT_FIELDS[key])}
        filters={}
        for key in allowed:
            if key not in request.query_params:
                continue
            if key not in fields:
                raise PolicyDenied("field")
            value=request.query_params[key].strip()
            if not value or len(value)>128 or (key=="project_status" and value not in Project.Status.values):
                raise ValidationError("请选择有效的查询条件。")
            filters[key]=value
        data=board_progress(self.policy,"income" if income else "gsv",months,filters,fields)
        record_read(actor=request.user,resource=self.resource_code,action="view")
        return Response(data,headers={"Cache-Control":"private, no-store"})


urlpatterns=[
    path("monthly-metrics/progress/",BoardProgress.as_view()),
    path("revenue-board/progress/",BoardProgress.as_view(resource_code="pm.revenue_board")),
]
