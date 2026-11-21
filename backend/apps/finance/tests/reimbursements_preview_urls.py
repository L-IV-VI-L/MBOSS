"""费用报销录入使用随机测试库的隔离预览入口。"""

from django.http import Http404
from django.urls import path

from apps.finance.models import REIMBURSEMENT_CATEGORY_CHOICES, REIMBURSEMENT_SUBCATEGORY_CHOICES, Reimbursement
from apps.finance.services.reimbursements import get_reimbursement, list_reimbursements, record_reimbursement
from apps.hr.models import Employee
from apps.org.models import Department
from apps.pm.models import Project
from apps.pm.tests.business_preview_urls import (
    PreviewRequestError, _body, _date, _id, _private_export_status, _query, preview_endpoint,
)


@preview_endpoint("GET")
def options(request):
    """只返回填写报销单所需的部门、员工、项目和科目。"""
    _query(request, set())
    return _private_export_status({
        "departments": list(Department.objects.filter(is_active=True).values("id", "name")),
        "employees": [
            {"id": row["id"], "name": row["full_name"]}
            for row in Employee.objects.order_by("full_name", "id").values("id", "full_name")
        ],
        "projects": list(Project.objects.order_by("name", "id").values("id", "name")),
        "categories": [{"code": code, "label": label} for code, label in REIMBURSEMENT_CATEGORY_CHOICES],
        "subcategories": [{"code": code, "label": label} for code, label in REIMBURSEMENT_SUBCATEGORY_CHOICES],
    })


@preview_endpoint("GET", "POST")
def collection(request):
    """按页回查已登记单据，或在一个请求内保存完整表单。"""
    if request.method == "GET":
        raw = _query(request, {"page"}).get("page", "1")
        if not raw.isascii() or not raw.isdecimal() or len(raw) > 10:
            raise PreviewRequestError(400)
        return _private_export_status(list_reimbursements(page=_id(int(raw))))
    data = _body(request, {
        "company_name", "department_id", "applicant_id", "reimbursement_date", "voucher_no",
        "attachment_count", "request_key", "lines",
    }, {"over_budget_reason"}, max_bytes=4 * 1024 * 1024)
    data["department_id"] = _id(data["department_id"])
    data["applicant_id"] = _id(data["applicant_id"])
    data["reimbursement_date"] = _date(data["reimbursement_date"])
    row = record_reimbursement(**data)
    return _private_export_status(get_reimbursement(row.pk))


@preview_endpoint("GET")
def detail(request, reimbursement_id):
    """按稳定 ID 回查登记时的主单和明细。"""
    _query(request, set())
    try:
        return _private_export_status(get_reimbursement(_id(reimbursement_id)))
    except Reimbursement.DoesNotExist as exc:
        raise Http404 from exc


urlpatterns = [
    path("api/preview/reimbursements/", collection),
    path("api/preview/reimbursements/options/", options),
    path("api/preview/reimbursements/<int:reimbursement_id>/", detail),
]
