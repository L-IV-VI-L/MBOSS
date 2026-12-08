"""品牌结算月内的客户交付；下载重新取授权，纯文本文件只采用冻结的对客白名单。"""
from django.core.exceptions import ValidationError
from django.db import transaction
from django.http import HttpResponse
from django.urls import path
from rest_framework.response import Response
from apps.infra.api.pagination import report_snapshot, validate_query
from apps.infra.services.authorization_audit import record_change, record_read
from apps.rbac.api.base import ResourceAPIView
from apps.rbac.services.control import control_transaction
from apps.rbac.services.declarations import Ownership
from apps.rbac.services.policy import PolicyDenied, for_user
from .client_delivery_declaration import RECEIPT, REPORT, RESOURCE
from .exception_declaration import RESOURCE as EXCEPTION
from .models import ClientDelivery
from .services.client_deliveries import (RELATIONS, can_open_report, downloadable, publication_basis, publish, receipt_member,
                                      save_receipt, scoped_result, writable)
from .services.exception_sources import can_read, month_value
from .workbench_params import request_key


def body(request, fields):
    validate_query(request)
    if not isinstance(request.data, dict) or request.data.keys() != set(fields):
        raise ValidationError("请核对本次提交字段。")
    return dict(request.data)


def version_row(policy, row):
    result = {"id": row.pk, "revision": row.revision_no, "source_revision": row.result.revision_no,
              "report": row.report, "created_at": row.created_at, "can_download": downloadable(policy, row)}
    if can_read(policy, RESOURCE, row, (RECEIPT,)):
        result["can_receive"] = writable(policy, row, "receipt", RECEIPT)
        result["can_dispute"] = result["can_receive"] and bool(receipt_member(policy, row))
        result["receipts"] = []
        for receipt in row.receipts.all():
            item = {"id": receipt.pk, "kind": receipt.kind, "note": receipt.note, "created_at": receipt.created_at}
            issue = getattr(receipt, "issue", None)
            if issue and can_read(policy, EXCEPTION, issue, ("id", "project_id", "month", "status")):
                item["exception_id"] = issue.pk
                item["exception_status"] = issue.status
            result["receipts"].append(item)
    return result


class DeliveryList(ResourceAPIView):
    """月结读者可以检查内嵌交付板块可用性；版本及按钮另外按专属业务授权返回。"""

    resource_code = "pm.month_result"
    action_map = {"get": "view"}

    @report_snapshot()
    def get(self, request, project, month):
        validate_query(request)
        month = month_value(month)
        try:
            result = scoped_result(self.policy, project, month)
        except PolicyDenied:
            return Response({"available": False})
        owner = Ownership(department_id=result.project_version.department_id)
        if not can_read(self.policy, RESOURCE, owner, (REPORT,)):
            return Response({"available": False})
        reports = ClientDelivery.objects.filter(project_id=project, period_month=month).select_related(*RELATIONS).prefetch_related(
            "receipts__issue").order_by("-revision_no")
        items = [version_row(self.policy, row) for row in reports if can_open_report(self.policy, row)]
        latest = reports[0] if reports else None
        may_publish = writable(self.policy, owner, "publish", REPORT) and (not latest or can_open_report(self.policy, latest))
        basis = publication_basis(self.policy, result) if may_publish else None
        record_read(actor=request.user, resource=RESOURCE, action="view", target=result.pk)
        return Response({"available": True, "versions": items, "may_publish": may_publish,
            "preview": {"report": basis[0], "basis": basis[2], "base_revision": latest.revision_no if latest else 0} if basis else None},
            headers={"Cache-Control": "private, no-store"})


class DeliveryPublish(ResourceAPIView):
    resource_code = RESOURCE
    action_map = {"post": "publish"}

    def post(self, request, project, month):
        data = body(request, ("fields", "next_steps", "base_revision", "basis"))
        month_date = month_value(month)
        key = request_key(request, f"{RESOURCE}.{project}.{month}.publish")
        with transaction.atomic(), control_transaction():
            row = publish(for_user(request.user), project, month_date, data, key)
            record_change(actor=request.user, resource=RESOURCE+".action.publish", action="policy.write", target=row)
            return Response({"id": row.pk, "revision": row.revision_no})


class DeliveryReceipt(ResourceAPIView):
    resource_code = RESOURCE
    action_map = {"post": "receipt"}

    def post(self, request, project, month, pk):
        data = body(request, ("kind", "note"))
        month_date = month_value(month)
        key = request_key(request, f"{RESOURCE}.{project}.{month}.{pk}.receipt")
        with transaction.atomic(), control_transaction():
            row = save_receipt(for_user(request.user), project, month_date, pk, data, key)
            record_change(actor=request.user, resource=RESOURCE+".action.receipt", action="policy.write", target=row)
            return Response({"id": row.pk})


class DeliveryDownload(ResourceAPIView):
    resource_code = RESOURCE
    action_map = {"get": "download"}

    @report_snapshot()
    def get(self, request, project, month, pk):
        validate_query(request)
        row = ClientDelivery.objects.select_related(*RELATIONS).filter(
            pk=pk, project_id=project, period_month=month_value(month)).first()
        if not row or not downloadable(self.policy, row):
            raise PolicyDenied("field")
        # 明确列举可下载字段。后续内嵌面板新增办理信息时不会自动进入客户文件。
        report = row.report
        lines = [f"{report['brand']} · {report['month']} 客户月报 V{row.revision_no}",
                 f"最终结款额（元）　{report['settlement_amount']}"]
        for key, title in (("target_gsv", "GSV 目标"), ("final_gsv", "确认 GSV")):
            if key in report:
                lines.append(f"{title}（元）　{report[key]}")
        lines.extend(("", "下月动作", report["next_steps"]))
        record_read(actor=request.user, resource=RESOURCE, action="download", target=row.pk)
        return HttpResponse("\ufeff" + "\r\n".join(lines), content_type="text/plain; charset=utf-8",
            headers={"Content-Disposition": f'attachment; filename="client-report-{project}-{month}-v{row.revision_no}.txt"',
                     "Cache-Control": "private, no-store", "X-Content-Type-Options": "nosniff"})


base = "projects/<int:project>/client-deliveries/<str:month>/"
urlpatterns = [path(base, DeliveryList.as_view()), path(base+"publish/", DeliveryPublish.as_view()),
               path(base+"<int:pk>/receipts/", DeliveryReceipt.as_view()), path(base+"<int:pk>/download/", DeliveryDownload.as_view())]
