"""客户建档和品牌项目首次提交。"""

from dataclasses import dataclass
from datetime import date, datetime, time, timedelta
from decimal import Decimal, InvalidOperation
from hashlib import sha256
import json

from django.core.exceptions import ValidationError
from django.core.validators import DecimalValidator
from django.db import IntegrityError, connection, transaction
from django.db.models import Q
from django.utils import timezone

from apps.hr.models import Employee
from apps.org.models import Department
from apps.pm.models import (
    Client,
    CodeSequence,
    ConfirmationStatus,
    LiveRoom,
    MonthlyTarget,
    Project,
    ProjectMember,
    ProjectRoom,
    ProjectTerms,
    ProjectVersion,
)
from apps.pm.services.member_limits import check_project_capacity
from kit import money


@dataclass(frozen=True, kw_only=True)
class ProjectOpening:
    """浏览器或受控导入端提交的建档资料和首月目标。"""

    client_id: int
    department_id: int
    name: str
    starts_on: date
    room_ids: tuple[int, ...]
    leader_id: int | None
    host_ids: tuple[int, ...]
    target_month: date
    target_gsv: Decimal | str
    target_settlement: Decimal | str
    target_roi: Decimal | str
    base_service_fee: Decimal | str
    ends_on: date | None = None
    status_code: str = Project.Status.ONGOING
    assessment_note: str = ""
    commission_rate: Decimal | str | None = None
    commission_amount: Decimal | str | None = None
    commission_note: str = ""
    room_staff: tuple[tuple[int, int, str], ...] = ()


def _text(value, label, maximum=None, *, required=False):
    if not isinstance(value, str):
        raise ValidationError(f"{label}须为文本。")
    value = value.strip()
    if required and not value:
        raise ValidationError(f"请填写{label}。")
    if maximum is not None and len(value) > maximum:
        raise ValidationError(f"{label}不能超过 {maximum} 个字符。")
    return value


def _number(value, label, max_digits, scale):
    try:
        number = money.d(value)
        if not number.is_finite() or number < 0:
            raise ValueError
        DecimalValidator(max_digits, scale)(number)
    except (InvalidOperation, TypeError, ValueError, ValidationError) as exc:
        raise ValidationError(f"{label}须为非负十进制数，最多 {scale} 位小数。") from exc
    return number.copy_abs() if number.is_zero() else number


def _ids(values, label, maximum):
    if not isinstance(values, (tuple, list)) or not 1 <= len(values) <= maximum:
        raise ValidationError(f"请选择 1 至 {maximum} 个{label}。")
    if any(type(value) is not int or value < 1 for value in values):
        raise ValidationError(f"请选择有效的{label}。")
    if len(set(values)) != len(values):
        raise ValidationError(f"{label}不能重复。")
    return sorted(values)


def _fingerprint(payload):
    """金额先转十进制字符串，供重试比较规范化的业务内容。"""
    text = json.dumps(payload, ensure_ascii=False, sort_keys=True, separators=(",", ":"))
    return sha256(text.encode("utf-8")).hexdigest()


def _existing(model, key, fingerprint):
    entry = model.objects.filter(create_request_key=key).first()
    if entry and entry.create_request_fingerprint != fingerprint:
        raise ValidationError("该建档请求已提交，不能用相同请求标识提交不同内容。")
    return entry


def _sequence(kind, month):
    # 先用单条写入语句建立月度序列，避免并发插入冲突后同时升级行锁。
    target = {}
    if connection.features.supports_update_conflicts_with_target:
        target["unique_fields"] = ["code_kind", "period_month"]
    CodeSequence.objects.bulk_create(
        [CodeSequence(code_kind=kind, period_month=month)],
        update_conflicts=True,
        update_fields=["code_kind"],
        **target,
    )
    return CodeSequence.objects.select_for_update().get(code_kind=kind, period_month=month)


def _next_code(sequence, prefix):
    # 历史导入可能先于流水登记。持有月流水锁，只跳过从下一号起已占用的连续编号。
    model = Project if sequence.code_kind == CodeSequence.Kind.PROJECT else Client
    candidate = sequence.last_value + 1
    occupied = model.objects.filter(code_month=sequence.period_month, sequence_no__gte=candidate)
    for number in occupied.order_by("sequence_no").values_list("sequence_no", flat=True).iterator():
        if number != candidate:
            break
        candidate += 1
    sequence.last_value = candidate
    sequence.save(update_fields=["last_value", "updated_at"])
    return f"{prefix}{sequence.period_month:%Y%m}{sequence.last_value:04d}"


def create_client(*, request_key, name, short_name="", actor_id=None):
    """按创建月份生成客户编号，相同请求重试返回已提交客户。"""
    key = _text(request_key, "请求标识", 64, required=True)
    name = _text(name, "客户名称", 128, required=True)
    short_name = _text(short_name, "客户简称", 64)
    fingerprint = _fingerprint({"actor_id": actor_id, "name": name, "short_name": short_name})
    existing = _existing(Client, key, fingerprint)
    if existing:
        return existing

    month = timezone.localdate(timezone=timezone.get_default_timezone()).replace(day=1)
    try:
        with transaction.atomic():
            sequence = _sequence(CodeSequence.Kind.CLIENT, month)
            existing = _existing(Client, key, fingerprint)
            if existing:
                return existing
            return Client.objects.create(
                client_code=_next_code(sequence, "C"),
                code_month=month,
                sequence_no=sequence.last_value,
                create_request_key=key,
                create_request_fingerprint=fingerprint,
                name=name,
                short_name=short_name or None,
                created_by_id=actor_id,
                updated_by_id=actor_id,
            )
    except IntegrityError:
        existing = _existing(Client, key, fingerprint)
        if existing:
            return existing
        raise


def lock_available_project_rooms(room_ids, *, starts_on, ends_before, project_id=None):
    """在建档或换房事务内，按房间主键锁定并核对左闭右开有效期。"""
    rooms = list(LiveRoom.objects.select_for_update().filter(pk__in=room_ids, is_active=True).order_by("pk"))
    if len(rooms) != len(room_ids):
        raise ValidationError("所选直播间中有不可用记录。")
    overlaps = ProjectRoom.objects.filter(
        room_id__in=room_ids, status_code=ConfirmationStatus.CONFIRMED,
    ).filter(Q(valid_to__isnull=True) | Q(valid_to__gt=starts_on))
    if ends_before is not None:
        overlaps = overlaps.filter(valid_from__lt=ends_before)
    if project_id is not None:
        overlaps = overlaps.exclude(project_id=project_id)
    # MySQL 在可重复读取事务中也必须使用当前读，看到刚释放房间锁的绑定。
    occupied = set(overlaps.select_for_update().order_by("pk").values_list("room_id", flat=True))
    if occupied:
        codes = "、".join(room.room_code for room in rooms if room.pk in occupied)
        raise ValidationError({"room_ids": f"直播间 {codes} 在所选期间已由其他项目使用。"})


def create_project(*, request_key, opening: ProjectOpening, actor_id=None):
    """一次提交品牌项目、历史快照、直播间、项目人员、条款和本月目标。"""
    key = _text(request_key, "请求标识", 64, required=True)
    name = _text(opening.name, "项目名称", 128, required=True)
    assessment = _text(opening.assessment_note, "考核标准")
    room_ids = _ids(opening.room_ids, "直播间", 20)
    # 允许先建档再配人；已选的建档人员仍逐个验证，房间数量规则保持原样。
    host_ids = [] if opening.host_ids in ([], ()) else _ids(opening.host_ids, "项目主播", 5)
    # 只落库本次明确分配的房间和角色，旧接口及导入仍可只建立项目名单。
    staff = set()
    for room_id, employee_id, role in opening.room_staff:
        if (type(room_id) is not int or room_id not in room_ids or type(employee_id) is not int
                or employee_id < 1 or role not in ("HOST", "CONTROL")
                or (role == "HOST" and employee_id not in host_ids)):
            raise ValidationError("请核对直播间、项目主播和场控的分配。")
        staff.add((room_id, employee_id, role))
    if len(staff) != len(opening.room_staff):
        raise ValidationError("同一直播间的人员角色不能重复。")
    if staff and opening.status_code != Project.Status.ONGOING:
        raise ValidationError("只有进行中的项目可以分配直播间人员。")
    for value, label in (
        (opening.client_id, "客户"),
        (opening.department_id, "所属部门"),
    ):
        _ids((value,), label, 1)
    if opening.leader_id is not None:
        _ids((opening.leader_id,), "项目负责人", 1)
    if type(opening.starts_on) is not date or type(opening.target_month) is not date:
        raise ValidationError("请填写项目开始日期和目标月份。")
    if opening.ends_on is not None and (
        type(opening.ends_on) is not date
        or opening.ends_on < opening.starts_on
        or opening.ends_on == date.max
    ):
        raise ValidationError("项目结束日期无效。")
    if opening.status_code not in Project.Status.values:
        raise ValidationError("请选择存续或结束状态。")
    if opening.status_code == Project.Status.ENDED and opening.ends_on is None:
        raise ValidationError("结束的项目须填写最后一个业务日。")

    target_gsv = _number(opening.target_gsv, "GSV 目标", 22, 6)
    target_settlement = _number(opening.target_settlement, "结款目标", 18, 2)
    target_roi = _number(opening.target_roi, "ROI 目标", 22, 6)
    base_fee = _number(opening.base_service_fee, "基础服务费", 18, 2)
    commission_rate = (
        None if opening.commission_rate is None
        else _number(opening.commission_rate, "佣金率", 12, 8)
    )
    commission_amount = (
        None if opening.commission_amount is None
        else _number(opening.commission_amount, "佣金金额", 18, 2)
    )
    commission_note = _text(opening.commission_note, "佣金约定")
    representations = (
        commission_rate is not None,
        commission_amount is not None,
        bool(commission_note),
    )
    if sum(representations) != 1:
        raise ValidationError("请填写一种佣金约定，可选择比例、金额或原文。")
    commission_kind = next(
        kind for kind, selected in zip(
            (ProjectTerms.CommissionKind.RATE, ProjectTerms.CommissionKind.AMOUNT, ProjectTerms.CommissionKind.TEXT),
            representations,
        ) if selected
    )

    targets = {
        "gsv": format(target_gsv, ".6f"),
        "settlement": format(target_settlement, ".2f"),
        "roi": format(target_roi, ".6f"),
    }
    fingerprint = _fingerprint({
        "actor_id": actor_id,
        "client_id": opening.client_id,
        "department_id": opening.department_id,
        "name": name,
        "starts_on": opening.starts_on.isoformat(),
        "ends_on": opening.ends_on.isoformat() if opening.ends_on else None,
        "status_code": opening.status_code,
        "assessment": assessment,
        "room_ids": room_ids,
        "leader_id": opening.leader_id,
        "host_ids": host_ids,
        **({"room_staff": sorted(staff)} if staff else {}),
        "target_month": opening.target_month.isoformat(),
        "targets": targets,
        "base_service_fee": format(base_fee, ".2f"),
        "commission_rate": None if commission_rate is None else format(commission_rate, ".8f"),
        "commission_amount": None if commission_amount is None else format(commission_amount, ".2f"),
        "commission_note": commission_note,
    })
    existing = _existing(Project, key, fingerprint)
    if existing:
        return existing

    now = timezone.now()
    business_tz = timezone.get_default_timezone()
    today = timezone.localdate(now, business_tz)
    month = today.replace(day=1)
    if opening.target_month != month:
        raise ValidationError("请重新核对本月目标月份后提交建档。")

    try:
        with transaction.atomic():
            sequence = _sequence(CodeSequence.Kind.PROJECT, month)
            existing = _existing(Project, key, fingerprint)
            if existing:
                return existing
            if not Client.objects.filter(pk=opening.client_id, status_code=Client.Status.ACTIVE).exists():
                raise ValidationError("所选客户不可用。")
            department = Department.objects.filter(pk=opening.department_id, is_active=True).first()
            if department is None:
                raise ValidationError("所选部门不可用。")
            lock_available_project_rooms(
                room_ids, starts_on=opening.starts_on,
                ends_before=opening.ends_on + timedelta(days=1) if opening.ends_on else None,
            )
            roster = [(employee_id, "HOST", "主播") for employee_id in host_ids]
            if opening.leader_id is not None:
                roster.insert(0, (opening.leader_id, "PROJECT_LEAD", "项目负责人"))
            employee_ids = {employee_id for employee_id, _, _ in roster}
            employee_ids.update(person for _, person, _ in staff)
            available_employees = Employee.objects.select_for_update().filter(
                pk__in=employee_ids, record_state_code=Employee.State.ACTIVE,
            ).order_by("pk").values_list("pk", flat=True)
            if set(available_employees) != employee_ids:
                raise ValidationError("所选人员中有不可用档案。")

            audit = {"created_by_id": actor_id, "updated_by_id": actor_id}
            confirmed = {
                **audit,
                "status_code": ConfirmationStatus.CONFIRMED,
                "confirmed_by_id": actor_id,
                "confirmed_at": now,
            }
            interval = {
                "valid_from": opening.starts_on,
                "valid_to": opening.ends_on + timedelta(days=1) if opening.ends_on else None,
            }
            project = Project.objects.create(
                client_id=opening.client_id, department=department, name=name,
                project_code=_next_code(sequence, "P"), code_month=month,
                sequence_no=sequence.last_value, create_request_key=key,
                create_request_fingerprint=fingerprint, starts_on=opening.starts_on,
                ends_on=opening.ends_on, status_code=opening.status_code,
                assessment_note=assessment or None, **audit,
            )
            ProjectVersion.objects.create(
                project=project, revision_no=1, department=department,
                department_name_snapshot=department.name, project_name_snapshot=name,
                project_status_code=project.status_code, assessment_note=assessment or None,
                effective_from_at=datetime.combine(opening.starts_on, time.min, tzinfo=business_tz),
                recorded_at=now, **audit,
            )
            ProjectRoom.objects.bulk_create([
                ProjectRoom(project=project, room_id=room_id, **interval, **confirmed)
                for room_id in room_ids
            ])
            check_project_capacity(employee_ids, project.pk, interval["valid_from"], interval["valid_to"])
            members = [
                ProjectMember(
                    project=project, employee_id=employee_id, role_code=role,
                    role_name_snapshot=label, **interval, **confirmed,
                )
                for employee_id, role, label in roster
            ]
            if staff:
                # MySQL 批量新增不回填主键，按本项目重新读取绑定，禁止跨项目引用。
                from .operations import ROOM_ROLE_NAMES
                links = dict(ProjectRoom.objects.filter(project=project).values_list("room_id", "pk"))
                members.extend(ProjectMember(
                    project=project, project_room_id=links[room_id], employee_id=person, role_code=role,
                    role_name_snapshot=ROOM_ROLE_NAMES[role], **interval, **confirmed,
                ) for room_id, person, role in sorted(staff))
            ProjectMember.objects.bulk_create(members)
            ProjectTerms.objects.create(
                project=project, revision_no=1, base_service_fee=base_fee,
                commission_kind_code=commission_kind, commission_rate=commission_rate,
                commission_amount=commission_amount, commission_note=commission_note or None,
                **interval, **confirmed,
            )
            MonthlyTarget.objects.create(
                project=project, period_month=month, submitted_on=today,
                target_gsv=target_gsv, target_settlement=target_settlement, target_roi=target_roi,
                original_budget_payload={"source": "MANUAL", "values": targets}, **confirmed,
            )
            return project
    except IntegrityError:
        # 跨月请求可能竞争不同序列行，唯一请求键仍保证只落一份档案。
        existing = _existing(Project, key, fingerprint)
        if existing:
            return existing
        raise
