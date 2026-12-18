"""本人现场登记、共用交接点、运营核准和私有原图的正式工作台接口。"""

from datetime import date
import json

from django.core.exceptions import ValidationError
from django.http import HttpResponse
from django.urls import path
from django.utils import timezone
from django.utils.http import content_disposition_header
from rest_framework.parsers import JSONParser, MultiPartParser
from rest_framework.response import Response

from apps.infra.api.pagination import report_snapshot, validate_query
from apps.infra.services.authorization_audit import record_change, record_read
from apps.pm.models import DutyReading
from apps.pm.self_gsv_api import EntryImageForm, checked_content, revision
from apps.pm.self_gsv_declaration import RESOURCE
from apps.pm.services import duty_gsv, duty_readings, duty_tasks, duty_workspace, shift_registration
from apps.pm.services.gsv_ocr_engine import OcrImageError, OcrUnavailable
from apps.pm.services.self_gsv import prepare_image
from apps.rbac.api.base import ResourceAPIView
from apps.rbac.api.business import positive_id, projected_list
from apps.rbac.services.control import control_transaction
from apps.rbac.services.policy import PolicyDenied, for_user


def form_fields(request, required, optional=()):
    data = request.data
    if (not isinstance(data, dict) or not set(required) <= set(data)
        or set(data) - set(required) - set(optional)):
        raise ValidationError("请核对现场登记字段。")
    if hasattr(data, "getlist") and any(len(data.getlist(key)) != 1 for key in data):
        raise ValidationError("请勿重复填写同一字段。")
    return data


class DutyWorkspace(ResourceAPIView):
    """首页获取轻量入口，登记页读取本人工作台与授权范围内的运营待办。"""
    resource_code = RESOURCE
    action_map = {"get": "view"}

    @report_snapshot()
    def get(self, request):
        validate_query(request, ("month", "shift_id", "entry"))
        raw = request.query_params.get("month", timezone.localdate().strftime("%Y-%m"))
        try:
            month = date.fromisoformat(raw + "-01")
            if month.strftime("%Y-%m") != raw:
                raise ValueError()
        except (TypeError, ValueError) as exc:
            raise ValidationError("业务月无效。") from exc
        shift_id = request.query_params.get("shift_id")
        if shift_id is not None and (not shift_id.isascii() or not shift_id.isdecimal()
                                     or not 0 < len(shift_id) <= 18 or int(shift_id) <= 0):
            raise ValidationError("排班编号无效。")
        shift_id = int(shift_id) if shift_id else None
        entry = request.query_params.get("entry")
        if entry is not None and entry != "1":
            raise ValidationError("登记入口参数无效。")
        if entry:
            data = duty_workspace.shortcut(self.policy, shift_id)
        else:
            data = duty_workspace.workspace(self.policy, month, shift_id)
        record_read(actor=request.user, resource=RESOURCE, action="duty-workspace")
        return Response(data)


class SaveDutyReading(EntryImageForm):
    """现场读数提交前核对原图，事务内重新核验当班身份和版本。"""
    def post(self, request):
        validate_query(request)
        data = form_fields(request, ("task_key", "side", "at", "metric", "amount", "expected_revision"),
                           ("screenshot", "peer_key", "note"))
        duty_tasks.require_task(self.policy, duty_tasks.task_for(data["task_key"]), "create")
        if ("screenshot" in data) != ("screenshot" in request.FILES):
            raise ValidationError("截图格式不正确。")
        image = prepare_image(request.FILES["screenshot"]) if request.FILES else None
        values = {k:data[k] for k in data if k != "screenshot"}
        values["expected_revision"] = revision(values["expected_revision"])
        with control_transaction():
            changed = duty_readings.write(for_user(request.user), values, image)
            record_change(actor=request.user, action="policy.write", target=changed, resource=RESOURCE+".action.create")
        return Response(status=204)


class RecognizeDutyReading(EntryImageForm):
    """仅回传本人截图的两栏候选读数，登记由员工核对后单独提交。"""
    def post(self, request):
        from apps.pm.services.duty_ocr import recognize_payment_amounts

        validate_query(request)
        data = form_fields(request, ("task_key", "screenshot"))
        duty_tasks.require_task(self.policy, duty_tasks.task_for(data["task_key"]), "create")
        if set(request.FILES) != {"screenshot"}:
            raise ValidationError("请选择一张图片。")
        content = prepare_image(request.FILES["screenshot"])["content"]
        try:
            result = recognize_payment_amounts(content)
        except OcrImageError:
            return Response({"detail":"当前截图无法识别，可手工核对金额。"}, status=422)
        except OcrUnavailable:
            return Response({"detail":"本机识别暂不可用，可手工核对金额。"}, status=503)
        with report_snapshot():
            duty_tasks.require_task(for_user(request.user), duty_tasks.task_for(data["task_key"]), "create")
            record_read(actor=request.user, resource=RESOURCE, action="duty-recognize")
            return Response({"candidates":result})


class AcknowledgeDuty(ResourceAPIView):
    """交接另一方对指定版本作出确认或登记差异。"""
    resource_code = RESOURCE
    action_map = {"post":"create"}
    parser_classes = (JSONParser,)

    def post(self, request, pk):
        validate_query(request)
        data = form_fields(request, ("expected_revision", "decision"), ("note",))
        with control_transaction():
            changed = duty_readings.acknowledge(for_user(request.user), pk, revision(data["expected_revision"]),
                                                data["decision"], data.get("note", ""))
            record_change(actor=request.user, action="policy.write", target=changed, resource=RESOURCE+".action.create")
        return Response(status=204)


class ReviewDuty(ResourceAPIView):
    """运营经办人在项目写锁内将个人端点关联已核准的实播参与段。"""
    resource_code = RESOURCE
    action_map = {"post":"review"}
    parser_classes = (JSONParser,)

    def post(self, request):
        validate_query(request)
        data = form_fields(request, ("task_key", "participant_id", "start_revision", "end_revision"))
        participant = data["participant_id"]
        if type(participant) is not int or not 0 < participant < 2**63:
            raise ValidationError("实际参与段无效。")
        with control_transaction():
            changed = duty_readings.review(for_user(request.user), data["task_key"], participant,
                                           revision(data["start_revision"]), revision(data["end_revision"]))
            record_change(actor=request.user, action="policy.write", target=changed, resource=RESOURCE+".action.review")
        return Response(status=204)


class DecideDutyGsv(ResourceAPIView):
    """经理在本人有权管理的项目部门核定个人差额，金额从原始两端读数计算。"""
    resource_code = RESOURCE
    action_map = {"post": duty_gsv.ACTION}
    parser_classes = (JSONParser,)

    def post(self, request, pk):
        validate_query(request)
        data = form_fields(request, ("decision",), ("reason",))
        if data["decision"] not in ("confirm", "return"):
            raise ValidationError("请选择确认或退回。")
        with control_transaction():
            result = duty_gsv.decide(self.policy, pk, data["decision"] == "confirm", data.get("reason", ""))
            record_change(actor=request.user, action="policy.write", target=result,
                          resource=f"{RESOURCE}.action.{duty_gsv.ACTION}")
        return Response(status=204)


class DutyImage(ResourceAPIView):
    """按指定版本及目前有效的人员和字段权限读取交接原图。"""
    resource_code = RESOURCE
    action_map = {"get":"view"}

    @report_snapshot()
    def get(self, request, pk):
        validate_query(request)
        row = DutyReading.objects.filter(pk=pk).first()
        if not row:
            raise PolicyDenied()
        attached = duty_readings.linked(row.point_id)
        if row.status == DutyReading.State.SINGLE:
            attached = [task for task in attached if task.pk == row.author_task_id]
        if not any(duty_tasks.can(self.policy, task, "view") or duty_tasks.can(self.policy, task, "review")
                   or duty_tasks.can(self.policy, task, duty_gsv.ACTION)
                   for task in attached):
            raise PolicyDenied()
        image = row.image
        response = HttpResponse(checked_content(image), content_type=image.media_type)
        response["Content-Disposition"] = content_disposition_header(False, image.filename)
        response["X-Content-Type-Options"] = "nosniff"
        response["Content-Security-Policy"] = "default-src 'none'; sandbox"
        response["Cache-Control"] = "private, no-store"
        record_read(actor=request.user, resource=RESOURCE, action="duty-image", target=pk)
        return response


class RegistrationForm(EntryImageForm):
    """仅场次入口允许持复核权的运营代填，旧的个人登记仍只限本人。"""
    action_map = {"get": "view", "post": "view"}

    def initial(self, request, *args, **kwargs):
        super().initial(request, *args, **kwargs)
        if request.method == "POST":
            # 先校验入口动作，具体班次及金额写权由 writable 按实际身份再次判断。
            try:
                self.policy.require_action(RESOURCE, "create")
            except PolicyDenied:
                self.policy.require_action(RESOURCE, "review")


class RegistrationPreview(RegistrationForm):
    """仅回传本班截图中的经营金额候选，原图随核对后的登记单另行提交。"""

    def post(self, request, pk):
        from apps.pm.services.gsv_ocr_engine import recognize_lines
        from apps.pm.services.operating_ocr import registration_rows

        validate_query(request)
        shift_registration.writable(self.policy, pk)
        form_fields(request, ("screenshot",))
        if set(request.FILES) != {"screenshot"}:
            raise ValidationError("请选择原始截图。")
        image = prepare_image(request.FILES["screenshot"], registration=True)
        try:
            lines = recognize_lines(image["content"], registration=True)
        except (OcrImageError, OcrUnavailable):
            return Response({"detail":"当前未能识别，请手工核对金额。提交时仍会留存原图。"}, status=422)
        with report_snapshot():
            shift_registration.writable(for_user(request.user), pk)
            rows = registration_rows(lines)
            record_read(actor=request.user, resource=RESOURCE, action="registration-recognize", target=pk)
            return Response({"rows":rows, "filename":image["filename"], "sha256":image["sha256"]},
                            headers={"Cache-Control":"private, no-store"})


class RegistrationImage(ResourceAPIView):
    """读取原图须经过登记单的权限核对和摘要校验。"""
    resource_code = RESOURCE
    action_map = {"get":"view"}

    @report_snapshot()
    def get(self, request, pk, slot):
        validate_query(request)
        image = shift_registration.evidence(self.policy, pk, slot)
        response = HttpResponse(checked_content(image), content_type=image.media_type)
        response["Content-Disposition"] = content_disposition_header(False, image.filename)
        response["X-Content-Type-Options"] = "nosniff"
        response["Content-Security-Policy"] = "default-src 'none'; sandbox"
        response["Cache-Control"] = "private, no-store"
        record_read(actor=request.user, resource=RESOURCE, action="registration-image", target=pk)
        return response


class Registrations(RegistrationForm):
    """按业务月读场次。写入时以发布人员与最新版本为准。"""
    parser_classes = (JSONParser, MultiPartParser)
    max_images = 2

    @projected_list
    def get(self, request):
        validate_query(request, ("month",))
        raw = request.query_params.get("month", timezone.localdate().strftime("%Y-%m"))
        try:
            month = date.fromisoformat(raw + "-01")
            if month.strftime("%Y-%m") != raw or month.year == 9999:
                raise ValueError()
        except ValueError as exc:
            raise ValidationError("请选择有效的业务月份。") from exc
        result = shift_registration.workspace(self.policy, month)
        record_read(actor=request.user, resource=RESOURCE, action="shift-registrations")
        return Response(result)

    def post(self, request):
        validate_query(request)
        fields = ("shift_id", "revision", "registration_id", "actual_start", "actual_end", "entries")
        images = {}
        if request.content_type.startswith("multipart/"):
            form = form_fields(request, ("registration",), shift_registration.SLOTS)
            if set(form) - {"registration"} != set(request.FILES):
                raise ValidationError("请检查登记截图。")
            try:
                data = json.loads(form["registration"])
            except (ValueError, TypeError, RecursionError) as exc:
                raise ValidationError("请检查登记内容。") from exc
            if not isinstance(data, dict) or set(data) != set(fields):
                raise ValidationError("请核对本班登记字段。")
            shift_registration.writable(self.policy, positive_id(data["shift_id"]))
            images = {key:prepare_image(upload, registration=True) for key,upload in request.FILES.items()}
        else:
            data = form_fields(request, fields)
        with control_transaction():
            row = shift_registration.submit(for_user(request.user), data, images)
            action = "create" if row.control.employee.account_id == request.user.pk else "review"
            record_change(actor=request.user, action="policy.write", target=row, resource=RESOURCE+".action."+action)
        return Response(status=204)


class ReviewRegistration(ResourceAPIView):
    """仅运营核准成功才写入实播事实。"""
    resource_code = RESOURCE
    action_map = {"post": "review"}
    parser_classes = (JSONParser,)

    def post(self, request, pk):
        validate_query(request)
        data = form_fields(request, ("decision",), ("note",))
        with control_transaction():
            row = shift_registration.review(for_user(request.user), pk, data["decision"], data.get("note", ""))
            record_change(actor=request.user, action="policy.write", target=row, resource=RESOURCE+".action.review")
        return Response(status=204)


urlpatterns = [
    path("registrations/", Registrations.as_view()),
    path("registrations/<int:pk>/recognize/", RegistrationPreview.as_view()),
    path("registrations/<int:pk>/image/<str:slot>/", RegistrationImage.as_view(), name="pm-registration-image"),
    path("registrations/<int:pk>/review/", ReviewRegistration.as_view()),
    path("", DutyWorkspace.as_view()),
    path("readings/", SaveDutyReading.as_view()),
    path("recognize/", RecognizeDutyReading.as_view()),
    path("readings/<int:pk>/ack/", AcknowledgeDuty.as_view()),
    path("readings/<int:pk>/image/", DutyImage.as_view(), name="pm-duty-image"),
    path("review/", ReviewDuty.as_view()),
    path("reviews/<int:pk>/gsv/", DecideDutyGsv.as_view()),
]
