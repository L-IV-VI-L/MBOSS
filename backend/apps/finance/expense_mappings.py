"""经营报表科目工作台。可按主体、月份和原科目查询当时的归类和决定依据。"""
from datetime import date
from functools import lru_cache
from django.core.exceptions import ValidationError
from rest_framework.response import Response

from apps.rbac.api.business import projected_list
from apps.infra.api.pagination import APIPagination, validate_query
from apps.infra.services.authorization_audit import record_change, record_read
from apps.pm.services.operations import _required_text
from apps.rbac.api.base import ResourceAPIView
from apps.rbac.services.control import control_transaction
from apps.rbac.services.declarations import Ownership
from apps.rbac.services.policy import PolicyDenied, for_user
from .expense_mapping_declaration import RESOURCE, WRITE
from .models import OperatingExpenseMapping
from .services import expense_mappings as mappings
from .workbench import _data


def month(value):
    try:
        result = date.fromisoformat(value + "-01")
        if result.isoformat()[:7] != value or result.year < 1000 or result >= date(9999,12,1):
            raise ValueError
        return result
    except (TypeError,ValueError):
        raise ValidationError("请输入有效的年、月。") from None


def read_access(policy):
    target = Ownership()
    policy.require_object(RESOURCE,"view",target)
    states = policy.read_fields(RESOURCE,"view",target)
    if any(states[key] != "PLAIN" for key in ("id","entity_name","source_key","effective_month","item_code","revision_no")):
        raise PolicyDenied("field")
    return states


def payload(policy, record):
    return policy.project(RESOURCE,"view",record,{"id":record.pk, "effective_month":record.effective_month.isoformat()[:7],
        "item_code":record.item_code or None,"revision_no":record.revision_no,"reason":record.reason})


def source_labels(policy):
    """原单上的归类受独立配置查看权约束，同一详情内的同主体同月只读取一次。"""
    try:
        read_access(policy)
    except PolicyDenied:
        return None
    lookup = lru_cache(maxsize=32)(mappings.MonthMappings)
    return lambda entity,period,source:lookup(entity,period).decision(source).label()


class ExpenseMappings(ResourceAPIView):
    resource_code = RESOURCE
    action_map = {"get":"view","post":"create"}

    @projected_list
    def get(self, request):
        states = read_access(self.policy)
        query = request.query_params
        required = ("entity_name","source_key","period_month")
        pager = APIPagination()
        pager.allowed_query_params = (*pager.allowed_query_params,*required)
        validate_query(request,pager.allowed_query_params)
        if not query:
            capabilities = self.policy.create_capabilities(RESOURCE,WRITE)
            return Response({"sources":mappings.CATALOG,"items":mappings.ITEMS,
                "can_publish":states["reason"]=="PLAIN" and capabilities["can_create"] and set(WRITE)<=set(capabilities["create_fields"])})
        if not all(key in query for key in required):
            raise ValidationError("请选择凭据主体、原科目和查询月份。")
        entity = _required_text(query["entity_name"],"entity_name",128)
        source = query["source_key"]
        if source not in mappings.CATALOG:
            raise ValidationError("请选择可用的原科目。")
        period = month(query["period_month"])
        decision = mappings.MonthMappings(entity,period).decision(source)
        records = OperatingExpenseMapping.objects.filter(entity_key=mappings.entity_key(entity),source_key=source).order_by("-revision_no")
        head = records.values_list("revision_no",flat=True).first() or 0
        result = {"entity_name":entity, "source_key":source, "period_month":period.isoformat()[:7],
                  "item_code":decision.item, "expected_revision":head,
                  "adopted":payload(self.policy,decision.record) if decision.record else None}
        if states["history"]=="PLAIN":
            result["history"] = pager.get_paginated_response([payload(self.policy,row) for row in pager.paginate_queryset(records,request)]).data
        record_read(actor=request.user,resource=RESOURCE,action="monthly_mapping")
        response = Response(result)
        response["Cache-Control"] = "private, no-store"
        return response

    def post(self, request):
        validate_query(request)
        data = _data(request,(*WRITE,"expected_revision","request_key"))
        entity = _required_text(data["entity_name"],"entity_name",128)
        reason = _required_text(data["reason"],"reason",255)
        key = _required_text(data["request_key"],"request_key",64)
        with control_transaction():
            policy = for_user(request.user)
            states = read_access(policy)
            if states["reason"] != "PLAIN":
                raise PolicyDenied("field")
            target = policy.require_create(RESOURCE,{"ownership":Ownership()})
            policy.require_write_fields(RESOURCE,"create",target,WRITE)
            row, created = mappings.publish(entity,data["source_key"],month(data["effective_month"]),data["item_code"],
                reason,data["expected_revision"],key,request.user)
            if created:
                record_change(actor=request.user,resource=RESOURCE,action="policy.write",target=row)
        return Response({"id":row.pk,"revision_no":row.revision_no})
