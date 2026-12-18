"""员工按业务月登记个人读数，经办核对截图及经营区间。"""

from datetime import date
from decimal import Decimal
from hashlib import sha256
import re

from django.core.exceptions import ValidationError
from django.core.files.uploadhandler import FileUploadHandler
from django.http import HttpResponse
from django.urls import include, path, reverse
from django.utils.http import content_disposition_header
from rest_framework.parsers import JSONParser, MultiPartParser
from rest_framework.response import Response

from apps.infra.api.pagination import report_snapshot, validate_query
from apps.infra.services.authorization_audit import record_change, record_read
from apps.rbac.api.base import ResourceAPIView
from apps.rbac.services.control import control_transaction
from apps.rbac.services.policy import PolicyDenied, for_user
from .models import LiveParticipant, PersonalGsvEntry, PersonalGsvImage
from .self_gsv_declaration import RESOURCE, WRITE
from .services import self_gsv as service
from .services.gsv_ocr_amounts import candidate_amounts
from .services.gsv_ocr_engine import OcrImageError, OcrUnavailable, recognize_lines


def allowed(check, *args):
    try:
        check(*args)
    except PolicyDenied:
        return False
    return True


def revision(value):
    if type(value) is int and 0 <= value < 2**31:
        return value
    if isinstance(value, str) and re.fullmatch(r"0|[1-9][0-9]{0,8}", value):
        return int(value)
    raise ValidationError("登记版本号无效。")


def entry_summary(entry):
    if entry is None:
        return None
    values = {key: getattr(entry, key) for key in ("id", "revision", "status")}
    for key in ("before", "after", "delta"):
        amount = getattr(entry, key)
        values[key] = format(amount, "f") if amount is not None else None
    for key in ("screenshot", "screenshot_after"):
        values[key + "_url"] = reverse("pm-self-gsv-image", args=(entry.pk, key)) if getattr(entry, key+"_id") else None
    return values


def review_info(context, row, entry):
    metrics, _, issue, token = service.review_state(context, row, entry)
    return ([{"id": m.pk, "start_at": m.interval_start_at.isoformat(), "end_at": m.interval_end_at.isoformat()}
             for m in metrics], issue, token)


class PersonalEntries(ResourceAPIView):
    resource_code = RESOURCE
    action_map = {"get": "view"}

    @report_snapshot()
    def get(self, request):
        validate_query(request, ("month", "mode"))
        mode, raw = request.query_params.get("mode", "self"), request.query_params.get("month", "")
        if mode not in {"self", "review"} or not re.fullmatch(r"[0-9]{4}-(?:0[1-9]|1[0-2])", raw) or raw.startswith("0000"):
            raise ValidationError("请选业务月与查看范围。")
        month = date.fromisoformat(raw + "-01")
        context = for_user(request.user)
        can_review = allowed(context.require_action, RESOURCE, "review")
        query = context.scope(RESOURCE, "view").filter(service.entries_for_month(month))
        if mode == "review":
            context.require_action(RESOURCE, "review")
            query = context.scope(RESOURCE, "review").filter(query).exclude(employee__account_id=request.user.pk)
        else:
            query = query.filter(employee__account_id=request.user.pk)
        rows, total, confirmed_total, all_amounts_visible = [], Decimal(0), Decimal(0), True
        for row in query.order_by("session__business_date", "joined_at", "pk"):
            if not allowed(service.require_read, context, row):
                all_amounts_visible = False
                continue
            versions = row.entry_versions
            head = versions[0] if versions else None
            if mode == "review" and (not head or head.status != "SUBMITTED" or head.created_by_id == request.user.pk):
                continue
            # 本人累计按每个参与段的最后一次正式提交；保存更正草稿时保留上次已提交额。
            last_submission = next((version for version in versions if version.submitted), None)
            if last_submission:
                total += last_submission.delta
            last_review = next((version for version in versions if version.reviewed_at is not None), None)
            stale = False
            if last_review:
                stale = not service.confirmation_current(row, last_review)
                if not stale:
                    confirmed_total += last_review.delta
            writable = mode == "self" and allowed(context.require_write_fields, RESOURCE, "create", row, WRITE)
            intervals, issue, token = review_info(context, row, head) if mode == "review" else ([], "", "")
            rows.append({
                "participant_id": row.pk, "project_name": row.session.project_version.project_name_snapshot,
                "room_name": row.session.project_room.room.name, "business_date": row.session.business_date.isoformat(),
                "joined_at": row.joined_at.isoformat(), "left_at": row.left_at.isoformat(), "role_code": row.role_code,
                "employee_name": row.employee.full_name, "entry": entry_summary(head), "can_write": writable,
                "history": [entry_summary(v) for v in versions[1:] if mode == "self" or v.submitted],
                "confirmation_stale": stale,
                "review_token": token,
                "can_review": mode == "review" and not issue, "intervals": intervals, "review_issue": issue,
            })
        if rows:
            record_read(actor=request.user, resource=RESOURCE, action="review" if mode == "review" else "view")
        show_total = mode == "self" and all_amounts_visible
        return Response({"rows": rows, "total_gsv": format(total, "f") if show_total else None,
                         "confirmed_gsv": format(confirmed_total, "f") if show_total else None,
                         "can_review": can_review})


class ScreenshotBounds(FileUploadHandler):
    """解析到文件首部即检查数量和槽位，超限正文在写入 Django 临时文件前中止。"""

    def __init__(self, request):
        super().__init__(request)
        self.received = set()

    def new_file(self, field_name, *args, **kwargs):
        if field_name not in {"screenshot", "screenshot_after"} or field_name in self.received:
            raise ValidationError("每个截图位置最多一张图片。")
        self.received.add(field_name)
        super().new_file(field_name, *args, **kwargs)

    def receive_data_chunk(self, raw_data, start):
        if start + len(raw_data) > service.image_limit():
            raise service.LargeScreenshot()
        return raw_data

    def file_complete(self, file_size):
        return None


class EntryImageForm(ResourceAPIView):
    """登记与预识别共用同一上传边界和本人权限。"""

    resource_code = RESOURCE
    action_map = {"post": "create"}
    parser_classes = (MultiPartParser,)
    max_images = 1

    def initial(self, request, *args, **kwargs):
        # 在 CSRF 可能读取 multipart 正文之前限制请求总量。单张原件仍按实际字节独立检查。
        if request.method == "POST":
            length = request.META.get("CONTENT_LENGTH", "")
            if not re.fullmatch(r"[0-9]{1,12}", str(length)) or int(length) > self.max_images * service.image_limit() + 65536:
                raise service.LargeScreenshot()
            request._request.upload_handlers.insert(0, ScreenshotBounds(request._request))
        super().initial(request, *args, **kwargs)

    def writable_participant(self, pk):
        actor = self.policy.current_user()
        row = self.policy.scope(RESOURCE, "create").get(service.participants().filter(employee__account_id=actor.pk), pk)
        service.require_read(self.policy, row)
        self.policy.require_write_fields(RESOURCE, "create", row, WRITE)
        return row


class SaveEntry(EntryImageForm):
    max_images = 2

    def post(self, request, pk):
        validate_query(request)
        fields = {"before", "after", "expected_revision", "submit"}
        image_fields = {"screenshot", "screenshot_after"}
        data, files = request.data, request.FILES
        if (set(data) - fields - image_fields or set(files) - image_fields or (set(data) & image_fields) != set(files)
            or any(len(data.getlist(key)) != 1 for key in data) or data.get("submit") not in {"0", "1"}):
            raise ValidationError("请核对登记字段。")
        values = {"before": data.get("before"), "after": data.get("after"),
                  "expected_revision": revision(data.get("expected_revision")), "submit": data["submit"] == "1"}
        if files:
            self.writable_participant(pk)
        images = {key: service.prepare_image(file) for key, file in files.items()}
        with control_transaction():
            entry = service.save_entry(for_user(request.user), pk, values, images)
            record_change(actor=request.user, action="policy.write", target=entry, resource=RESOURCE + ".action.create")
        return Response(status=204)


class RecognizeScreenshot(EntryImageForm):
    """只预览候选金额。识别在事务外执行，回传前再检查授权和留存图版本。"""

    @staticmethod
    def current_entry(row, expected):
        entry = row.gsv_entries.order_by("-revision").first()
        if not entry or entry.revision != expected:
            raise service.StaleEntry()
        return entry

    def post(self, request, pk):
        validate_query(request)
        row = self.writable_participant(pk)
        fields, files = request.data, request.FILES
        if any(len(fields.getlist(key)) != 1 for key in fields):
            raise ValidationError("请选择一张要识别的截图。")
        expected = None
        if set(fields) == {"screenshot"} and set(files) == {"screenshot"}:
            content = service.prepare_image(files["screenshot"])["content"]
        elif not files and set(fields) == {"slot", "expected_revision"} and fields["slot"] in {"screenshot", "screenshot_after"}:
            expected = revision(fields["expected_revision"])
            entry = self.current_entry(row, expected)
            image = getattr(entry, fields["slot"])
            if not image:
                raise ValidationError("当前登记中尚无此截图。")
            content = checked_content(image)
        else:
            raise ValidationError("请选择本人要识别的截图。")
        try:
            amounts = candidate_amounts(recognize_lines(content))
        except OcrImageError:
            return Response({"detail": "当前截图无法识别，可更换图片或手工填写。"}, status=422)
        except OcrUnavailable:
            return Response({"detail": "本机识别暂不可用，可稍后重试或手工填写。"}, status=503)
        # 处理期间员工可能已换账号、撤权，或原时段/原图已发生更正。
        with report_snapshot():
            current = self.writable_participant(pk)
            if expected is not None:
                self.current_entry(current, expected)
            record_read(actor=request.user, resource=RESOURCE, action="recognize", target=pk)
            return Response({"candidates": amounts})


def checked_content(image):
    """下载与识别前均验证旧版截图的原始摘要。"""
    content = bytes(image.content)
    if sha256(content).hexdigest() != image.sha256:
        raise ValidationError("留存截图的摘要校验失败。")
    return content


class ReviewEntry(ResourceAPIView):
    resource_code = RESOURCE
    action_map = {"post": "review"}
    parser_classes = (JSONParser,)

    def post(self, request, pk):
        validate_query(request)
        if not isinstance(request.data, dict) or set(request.data) - {"expected_revision", "review_token", "portions"}:
            raise ValidationError("请核对复核字段。")
        expected = revision(request.data.get("expected_revision"))
        with control_transaction():
            entry = service.confirm_entry(for_user(request.user), pk, expected, request.data.get("review_token"), request.data.get("portions"))
            record_change(actor=request.user, action="policy.write", target=entry, resource=RESOURCE + ".action.review")
        return Response(status=204)


class EntryImage(ResourceAPIView):
    """原件按登记版本读取，始终重查当前员工账号与项目部门授权。"""
    resource_code = RESOURCE
    action_map = {"get": "view"}

    @report_snapshot()
    def get(self, request, entry_id, slot):
        validate_query(request)
        if slot not in {"screenshot", "screenshot_after"}:
            raise PolicyDenied()
        context = for_user(request.user)
        entry = PersonalGsvEntry.objects.filter(pk=entry_id).first()
        if not entry:
            raise PolicyDenied()
        row = context.scope(RESOURCE, "view").get(LiveParticipant.objects.select_related(
            "employee", "session__project_version"), entry.participant_id)
        service.require_read(context, row)
        if row.employee.account_id != request.user.pk:
            service.require_reviewer(context, row)
            if not entry.submitted:
                raise PolicyDenied()
        image = PersonalGsvImage.objects.filter(pk=getattr(entry, slot + "_id")).first()
        if image is None:
            raise PolicyDenied()
        content = checked_content(image)
        record_read(actor=request.user, resource=RESOURCE, action="screenshot", target=entry.pk)
        response = HttpResponse(content, content_type=image.media_type)
        response["Content-Disposition"] = content_disposition_header(False, image.filename)
        response["X-Content-Type-Options"] = "nosniff"
        response["Content-Security-Policy"] = "default-src 'none'; sandbox"
        return response


urlpatterns = [
    path("", PersonalEntries.as_view()),
    path("duty/", include("apps.pm.duty_api")),
    path("<int:pk>/", SaveEntry.as_view()),
    path("<int:pk>/recognize/", RecognizeScreenshot.as_view()),
    path("<int:pk>/review/", ReviewEntry.as_view()),
    path("versions/<int:entry_id>/<str:slot>/", EntryImage.as_view(), name="pm-self-gsv-image"),
]
