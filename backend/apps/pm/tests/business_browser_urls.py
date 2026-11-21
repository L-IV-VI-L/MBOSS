"""只在业务浏览器夹具中挂载业务页面、静态产物和隔离 API。"""

from pathlib import Path

from django.conf import settings
from django.http import FileResponse, Http404
from django.urls import include, path
from django.views.decorators.http import require_safe


@require_safe
def preview_asset(request, asset="business-preview.html"):
    if not getattr(settings, "MBOSS_BUSINESS_PREVIEW", False):
        raise Http404
    root = Path(settings.MBOSS_BUSINESS_PREVIEW_DIST).resolve()
    source = (root / asset).resolve()
    content_types = {".html": "text/html", ".js": "text/javascript", ".css": "text/css"}
    if not source.is_relative_to(root) or source.suffix not in content_types or not source.is_file():
        raise Http404
    response = FileResponse(source.open("rb"), content_type=content_types[source.suffix])
    response["Cache-Control"] = "no-store"
    return response


@require_safe
def preview_bundle(request, filename):
    return preview_asset(request, f"assets/{filename}")


urlpatterns = [
    path("", preview_asset),
    path("assets/<str:filename>", preview_bundle),
    path("", include("apps.pm.tests.business_preview_urls")),
    path("", include("apps.pm.tests.schedule_preview_urls")),
    path("", include("apps.pm.tests.operating_preview_urls")),
    path("", include("apps.pm.tests.live_correction_impact_preview_urls")),
    path("", include("apps.pm.tests.monthly_metrics_preview_urls")),
    path("", include("apps.pm.tests.attendance_preview_urls")),
    path("", include("apps.pm.tests.hr_achievement_preview_urls")),
    path("", include("apps.pm.tests.finance_preview_urls")),
    path("", include("apps.finance.tests.receivables_preview_urls")),
    path("", include("apps.finance.tests.reimbursements_preview_urls")),
    path("", include("apps.pm.tests.performance_preview_urls")),
    path("", include("apps.pm.tests.special_event_preview_urls")),
    path("", include("apps.pm.tests.performance_results_preview_urls")),
    path("", include("apps.pm.tests.payroll_inputs_preview_urls")),
    path("", include("apps.pm.tests.payroll_preview_urls")),
    path("", include("apps.pm.tests.project_lifecycle_preview_urls")),
    path("", include("apps.pm.tests.employee_cost_preview_urls")),
    path("", include("apps.pm.tests.month_results_preview_urls")),
    path("", include("apps.pm.tests.project_overview_preview_urls")),
    path("", include("apps.pm.tests.allocation_preview_urls")),
    path("", include("apps.pm.tests.catalog_preview_urls")),
    path("", include("apps.pm.tests.employee_profiles_preview_urls")),
    path("", include("apps.pm.tests.employee_project_history_preview_urls")),
    path("", include("apps.pm.tests.roster_import_preview_urls")),
    path("", include("apps.pm.tests.metric_capture_import_preview_urls")),
    path("", include("apps.pm.tests.workbook_import_preview_urls")),
]
