"""普通经办人仅在可办理的场次预识别截图；采用值仍由原业务表单确认。"""
from django.core.exceptions import ValidationError
from rest_framework.response import Response

from apps.infra.api.pagination import report_snapshot, validate_query
from apps.infra.services.authorization_audit import record_read
from apps.rbac.api.business import related
from apps.rbac.services.declarations import Ownership
from apps.rbac.services.policy import PolicyDenied, for_user
from .models import LiveSession
from .self_gsv_api import EntryImageForm
from .services.gsv_ocr_engine import OcrImageError, OcrUnavailable, recognize_lines
from .services.live_fact_versions import with_current_live_sessions
from .services.operating_ocr import metric_rows
from .services.self_gsv import prepare_image


class CapturePreview(EntryImageForm):
    """分开复核区间金额字段和原表办理权，OCR 不修改业务数据。"""
    resource_code = "pm.live_session"
    action_map = {"post":"register_funnel"}
    mode = "funnel"

    def available_fields(self, actor, pk):
        policy = for_user(actor)
        session = related(policy, "pm.live_session", with_current_live_sessions(
            LiveSession.objects.select_related("project_version","project_room__project")), pk=pk)
        fields = policy.read_fields("pm.live_session", "view", session)
        if fields.get("status_code") != "PLAIN":
            raise PolicyDenied("field")
        if self.mode == "funnel":
            if fields.get("funnel_source") != "PLAIN":
                raise PolicyDenied("field")
            policy.require_write_fields(self.resource_code, "register_funnel", session, ("funnel_source",))
            return ()
        department = session.project_version.department_id if session.project_version_id else session.project_room.project.department_id
        owner = policy.require_create(self.resource_code, {"ownership":Ownership(department_id=department)})
        policy.require_write_fields(self.resource_code,"create",owner,("session_id","interval_start_at","interval_end_at","source_reference"))
        allowed = policy.object_write_fields(self.resource_code, "create", owner, ("gmv","ad_spend"))
        if not allowed:
            raise PolicyDenied("field")
        return allowed

    def post(self, request, pk):
        validate_query(request)
        self.available_fields(request.user, pk)
        if set(request.data) != {"screenshot"} or len(request.FILES.getlist("screenshot")) != 1:
            raise ValidationError("请选择一张班次或漏斗截图。")
        image = prepare_image(request.FILES["screenshot"])
        try:
            lines = recognize_lines(image["content"])
        except OcrImageError:
            return Response({"detail":"截图无法识别，请换一张清晰的原图。"}, status=422)
        except OcrUnavailable:
            return Response({"detail":"本机 OCR 暂不可用，可手工核对或重试。"}, status=503)
        with report_snapshot():
            writable = self.available_fields(request.user, pk)
            rows = metric_rows(lines, self.mode, writable)
            record_read(actor=request.user, resource=self.resource_code, action="recognize", target=pk)
            return Response({"rows":rows, "filename":image["filename"], "sha256":image["sha256"]},
                            headers={"Cache-Control":"private, no-store"})


class IntervalPreview(CapturePreview):
    resource_code = "pm.live_interval"
    action_map = {"post":"create"}
    mode = "interval"
