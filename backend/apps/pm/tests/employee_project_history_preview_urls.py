"""隔离预览中的员工项目角色历史，只读取项目管理原关系。"""

from django.urls import path

from apps.hr.services.employee_project_history import list_employee_project_history
from apps.pm.tests.business_preview_urls import PreviewRequestError, _id, _private_export_status, _query, preview_endpoint


def _identifier(value):
    if not value.isascii() or not value.isdecimal() or len(value) > 19:
        raise PreviewRequestError(400)
    return _id(int(value))


@preview_endpoint("GET")
def employee_project_history(request, employee_id):
    query = _query(request, {"employment_id", "window", "page"})
    result = list_employee_project_history(
        employee_id=_id(employee_id), employment_id=_identifier(query.get("employment_id", "")),
        window=query.get("window", "ALL"), page=_identifier(query.get("page", "1")),
    )
    if result is None:
        raise PreviewRequestError(404)
    return _private_export_status(result)


urlpatterns = [path("api/preview/employee-profiles/<int:employee_id>/project-roles/", employee_project_history)]
