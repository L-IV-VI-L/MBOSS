"""把个人实播读数按版本留存，复核后写入既有归因版本链。"""

import re
from decimal import Decimal
from hashlib import sha256
from zlib import crc32, decompressobj, error as ZlibError

from django.conf import settings
from django.core.exceptions import ValidationError
from django.db.models import Prefetch
from django.utils import timezone
from django.utils.crypto import salted_hmac
from rest_framework.exceptions import APIException

from apps.infra.services.private_files import filename, validate_content
from apps.pm.models import LiveParticipant, PersonalGsvEntry, PersonalGsvImage, PerformanceAttribution, SessionMetric
from apps.pm.self_gsv_declaration import FIELDS, RESOURCE, WRITE
from apps.pm.services.live_fact_versions import with_current_live_participants
from apps.pm.services.metrics import (
    _nonnegative, confirm_performance_attribution, record_performance_attribution,
    with_current_performance_attribution, with_current_session_metric,
)
from apps.pm.services.operations import _locked_session
from apps.pm.services.workbench_live import capture
from apps.rbac.services.declarations import Ownership
from apps.rbac.services.policy import PolicyDenied


class StaleEntry(APIException):
    status_code = 409


class LargeScreenshot(APIException):
    status_code = 413


def image_limit():
    """每张最多 4 MiB，两张加表单边界仍能通过生产服务的 10 MiB 请求上限。"""
    return min(settings.MBOSS_FILE_MAX_BYTES, 4 * 1024 * 1024)


def acceptable_dimensions(width, height):
    return width > 0 and height > 0 and width * height <= 32_000_000


def participants():
    """取当前已确认的主播和场控实际参与段，兼容来源事实更正。"""
    return with_current_live_participants(LiveParticipant.objects.select_related(
        "employee", "session__project_version", "session__project_room__room"
    ).filter(role_code__in=("HOST", "CONTROL"), left_at__isnull=False))


def entries_for_month(month):
    """预取登记元信息；列表查询不读取图片原件。"""
    return participants().filter(session__business_date__year=month.year, session__business_date__month=month.month
    ).prefetch_related(Prefetch("gsv_entries", queryset=PersonalGsvEntry.objects.order_by("-revision"),
                                to_attr="entry_versions"))


def confirmation_current(row, confirmed):
    """消耗更正可沿用个人 GSV 原单；原单或经营区间失效时暂停累计此前确认额。"""
    fields = ("metric_key", "gsv_source_capture_id")
    adopted = set(confirmed.attributions.values_list(*fields))
    current = with_current_performance_attribution(PerformanceAttribution.objects.filter(live_participant=row))
    return bool(adopted) and adopted == set(current.values_list(*fields))


def require_read(context, participant):
    """金额差和累计依赖原始字段；缺任一项明文权限时整段不纳入投影。"""
    states = context.read_fields(RESOURCE, "view", participant)
    if any(states.get(key) != "PLAIN" for key in FIELDS):
        raise PolicyDenied("field")


def require_reviewer(context, participant):
    context.require_object(RESOURCE, "review", participant)
    if participant.employee.account_id == context.current_user().pk:
        raise PolicyDenied()


def locked_participant(context, pk, action):
    """锁顺序与项目实播更正一致，在已有项目锁上重新检查实际参与身份。"""
    query = participants()
    if action == "create":
        query = query.filter(employee__account_id=context.current_user().pk)
    row = context.scope(RESOURCE, action).get(query, pk)
    _locked_session(row.session_id)
    row = context.scope(RESOURCE, action).get(query.select_for_update(), pk)
    require_read(context, row)
    if action == "create":
        context.require_write_fields(RESOURCE, action, row, WRITE)
    else:
        require_reviewer(context, row)
    return row


def reading(value):
    """输入按现有经营指标16位整数和6位小数处理，保留未知与零的区别。"""
    if value in (None, ""):
        return None
    if not isinstance(value, str) or not re.fullmatch(r"[0-9]{1,16}(?:\.[0-9]{1,6})?", value):
        raise ValidationError("请填非负十进制读数，最多六位小数。")
    return _nonnegative(value, "reading")


def _png_structure(data):
    """检查 PNG 块、尺寸、校验和及压缩流完整性，分块计数以限制解压内存。"""
    pos, seen_header, seen_data = 8, False, False
    stream = decompressobj()
    expanded = 0
    expected, budget = None, 0
    while pos + 12 <= len(data):
        size = int.from_bytes(data[pos:pos+4])
        end = pos + 8 + size
        if end + 4 > len(data) or crc32(data[pos+4:end]) != int.from_bytes(data[end:end+4]):
            return False
        kind = data[pos+4:pos+8]
        if not seen_header:
            if kind != b"IHDR" or size != 13:
                return False
            width, height = (int.from_bytes(data[i:i+4]) for i in (pos+8, pos+12))
            depth, color, compression, filtering, interlace = data[pos+16:pos+21]
            depths = {0: (1, 2, 4, 8, 16), 2: (8, 16), 3: (1, 2, 4, 8), 4: (8, 16), 6: (8, 16)}
            if (not acceptable_dimensions(width, height) or depth not in depths.get(color, ())
                or compression or filtering or interlace not in (0, 1)):
                return False
            bits = depth * {0: 1, 2: 3, 3: 1, 4: 2, 6: 4}[color]
            expected = height * (1 + (width * bits + 7) // 8) if not interlace else None
            # 隔行格式至多七遍，每行至多额外一个滤波字节和一个字节对齐填充。
            budget = expected if expected is not None else (width * height * bits + 7) // 8 + 14 * height
            seen_header = True
        elif kind == b"IDAT" and size:
            seen_data = True
            try:
                for index in range(pos + 8, end, 16384):
                    part = data[index:min(index + 16384, end)]
                    while part:
                        expanded += len(stream.decompress(part, min(65536, budget - expanded + 1)))
                        if expanded > budget or stream.unused_data:
                            return False
                        part = stream.unconsumed_tail
            except ZlibError:
                return False
        elif kind == b"IEND":
            return (seen_data and stream.eof and expanded > 0 and (expected is None or expanded == expected)
                    and size == 0 and end + 4 == len(data))
        pos = end + 4
    return False


def _jpeg_structure(data, *, registration=False):
    # 沿标记长度核对帧头和扫描起点，拒绝伪扩展名及截断文件，无需解码图片像素。
    pos, frame = 2, False
    while pos + 4 <= len(data) and data[pos] == 255:
        pos += 1
        while pos < len(data) and data[pos] == 255:
            pos += 1
        if pos + 3 > len(data):
            return False
        marker = data[pos]
        size = int.from_bytes(data[pos+1:pos+3])
        if size < 2 or pos + 1 + size > len(data):
            return False
        if marker in (192, 193, 194, 195, 197, 198, 199, 201, 202, 203, 205, 206, 207):
            frame = size >= 8 and acceptable_dimensions(*(int.from_bytes(data[i:i+2]) for i in (pos+4, pos+6)))
        if marker == 218:
            start = pos + 1 + size
            if not frame or size < 6 or start >= len(data) - 2:
                return False
            if data.endswith(b"\xff\xd9"):
                return True
            # 部分微信传来的 JPG 在完整结束标志后附带 24 字节二进制尾段。
            # 只为场次原图识别此结构，不切掉凭证字节，也不接受任意后缀或截断图。
            return (registration and start < len(data) - 26
                    and data.find(b"\xff\xd9", start) == len(data) - 26
                    and data[-20:-16] == bytes(4) and any(data[-24:-20])
                    and any(byte > 127 for byte in data[-16:]))
        pos += size + 1
    return False


def prepare_image(upload, *, registration=False):
    """按实收字节核对格式、尺寸、长度和摘要，在请求进入数据库写锁前完成图片处理。"""
    name = filename(upload.name)
    if name.rsplit(".", 1)[-1].lower() not in {"jpg", "jpeg", "png"}:
        raise ValidationError("仅接受 PNG 或 JPEG 截图。")
    limit = image_limit()
    if upload.size > limit:
        raise LargeScreenshot()
    data = upload.read(limit + 1)
    if len(data) > limit:
        raise LargeScreenshot()
    media = validate_content(name, data)
    if not (_png_structure(data) if media == "image/png" else _jpeg_structure(data, registration=registration)):
        raise ValidationError("截图文件不完整。")
    return {"filename": name, "content": data, "media_type": media, "sha256": sha256(data).hexdigest()}


def save_entry(context, pk, data, files):
    row = locked_participant(context, pk, "create")
    latest = row.gsv_entries.order_by("-revision").first()
    revision = latest.revision if latest else 0
    if revision != data["expected_revision"]:
        raise StaleEntry()
    before, after = reading(data.get("before")), reading(data.get("after"))
    if before is not None and after is not None and after < before:
        raise ValidationError("下播读数不能小于上播读数。")
    images = {}
    for key in ("screenshot", "screenshot_after"):
        images[key + "_id"] = PersonalGsvImage.objects.create(**files[key]).pk if key in files else getattr(latest, key + "_id", None)
    if before is None and after is None and not any(images.values()):
        raise ValidationError("请至少填写一项读数或上传截图。")
    if data["submit"] and (before is None or after is None or not any(images.values())):
        raise ValidationError("提交需要两项读数和至少一张截图。")
    return PersonalGsvEntry.objects.create(
        participant=row, revision=revision + 1, before=before, after=after, submitted=data["submit"],
        created_by_id=context.current_user().pk, **images,
    )


def review_intervals(row):
    """只允许业务区间无重叠无缺口地覆盖个人段；多区间的实际拆分金额由经办录入。"""
    metrics = list(with_current_session_metric(SessionMetric.objects.filter(
        session_id=row.session_id, interval_start_at__lt=row.left_at, interval_end_at__gt=row.joined_at,
    )).order_by("interval_start_at", "pk"))
    cursor = row.joined_at
    for metric in metrics:
        if metric.interval_start_at != cursor:
            break
        cursor = metric.interval_end_at
    else:
        if cursor == row.left_at:
            return metrics, ""
    return metrics, "请先在「场次经营区间」确认经营区间，按此人实际上下播时刻完整覆盖，中间不得留空。"


def portion_amounts(entry, metrics, portions):
    if len(metrics) == 1 and portions is None:
        return {metrics[0].pk: entry.delta}
    if not isinstance(portions, list) or len(portions) != len(metrics):
        raise ValidationError("请逐区间核对金额。")
    amounts = {}
    for item in portions:
        if not isinstance(item, dict) or set(item) != {"interval_id", "amount"} or type(item["interval_id"]) is not int:
            raise ValidationError("区间或金额无效。")
        amount = reading(item["amount"])
        if amount is None:
            raise ValidationError("区间金额待填写。")
        amounts[item["interval_id"]] = amount
    if set(amounts) != {metric.pk for metric in metrics} or sum(amounts.values(), Decimal(0)) != entry.delta:
        raise ValidationError("区间及合计必须与本人登记匹配。")
    return amounts


def authorize_attribution(context, row, prior):
    """新建、沿原链更正和最终确认均使用既有归因资源的动作与字段权限。"""
    resource = "pm.attribution"
    if prior is None:
        target = context.require_create(resource, {"ownership": Ownership(department_id=row.session.project_version.department_id)})
        context.require_write_fields(resource, "create", target,
                                     ("participant_id", "session_metric_id", "personal_gsv", "source_reference"))
    else:
        context.require_write_fields(resource, "revise", prior,
                                     ("session_metric_id", "personal_gsv", "source_reference", "correction_reason"))


def review_state(context, row, entry, *, enforce=False):
    """以当前经营区间、原归因头和登记版生成预览指纹。定位信息由登记资源的 segment 字段授权。"""
    require_read(context, row)
    require_reviewer(context, row)
    metrics, issue = review_intervals(row)
    priors = {}
    if not issue:
        try:
            context.require_action("pm.attribution", "confirm")
            for metric in metrics:
                prior = PerformanceAttribution.objects.filter(
                    live_participant=row, metric_key=metric.metric_key).order_by("-revision_no").first()
                authorize_attribution(context, row, prior)
                if prior and prior.status_code != "CONFIRMED":
                    issue = "已有待核对的个人归因，请先处理该区间的归因版本。"
                    break
                priors[metric.pk] = prior
        except PolicyDenied:
            if enforce:
                raise
            issue = "当前账号缺少此段对应的个人归因新建、更正或确认权限。"
    identity = [str(row.pk), str(entry.pk), str(entry.revision)]
    identity.extend(f"{mid}/{prior.pk if prior else 0}" for mid, prior in priors.items())
    token = salted_hmac("pm.self_gsv.review", "|".join(identity), algorithm="sha256").hexdigest() if not issue else ""
    return metrics, priors, issue, token


def apply_interval(context, row, entry, metric, amount, prior):
    actor_id = context.current_user().pk
    note = f"个人 GSV 登记 #{entry.pk}，版本 {entry.revision}，经办核对截图。"
    source = capture(row.session, metric.interval_start_at, metric.interval_end_at, f"SELF_GSV:{entry.pk}:{metric.pk}",
                     note, actor_id, participant=row, gsv=amount)
    # 只替换个人 GSV 原单，不覆盖既有手工 GMV、主播分摊方法或个人消耗。
    record = record_performance_attribution(
        live_participant_id=row.pk, session_metric_id=metric.pk, actor_id=actor_id, gsv_source_capture_id=source.pk,
        attribution_method_code=prior.attribution_method_code if prior else "MANUAL",
        attributed_gmv=prior.calculation_snapshot.get("gmv_input") if prior else None,
        attributed_ad_spend=prior.attributed_ad_spend if prior else None, attribution_note=note,
        supersedes_id=prior.pk if prior else None, correction_reason=note if prior else None,
    )
    context.require_object("pm.attribution", "confirm", record)
    return confirm_performance_attribution(record.pk, actor_id=actor_id)


def confirm_entry(context, pk, revision, token, portions):
    row = locked_participant(context, pk, "review")
    entry = row.gsv_entries.order_by("-revision").first()
    if not entry or entry.revision != revision or not entry.submitted:
        raise StaleEntry()
    if entry.created_by_id == context.current_user().pk:
        raise PolicyDenied()
    if entry.reviewed_at is not None:
        # 仅完全相同的已成功确认可重送；不得把其他区间拆分伪报为已经保存。
        history = list(entry.attributions.select_related("session_metric"))
        if token == entry.confirmation_token and portion_amounts(entry, [a.session_metric for a in history], portions) == {
            a.session_metric_id: a.attributed_gsv for a in history
        }:
            return entry
        raise StaleEntry()
    metrics, priors, issue, expected = review_state(context, row, entry, enforce=True)
    if issue or token != expected:
        raise StaleEntry()
    amounts = portion_amounts(entry, metrics, portions)
    for metric in metrics:
        entry.attributions.add(apply_interval(context, row, entry, metric, amounts[metric.pk], priors[metric.pk]))
    entry.reviewed_at = timezone.now()
    entry.reviewed_by_id = context.current_user().pk
    entry.confirmation_token = expected
    entry.save(update_fields=("reviewed_at", "reviewed_by", "confirmation_token"))
    return entry
