"""登记和确认专项事实，保留任用、来源版本及更正链。"""

from datetime import date
from decimal import Decimal, InvalidOperation
from hashlib import sha256
import json

from django.core.exceptions import ValidationError
from django.core.validators import DecimalValidator
from django.db import IntegrityError, transaction
from django.db.models import Exists, OuterRef
from django.utils import timezone

from apps.hr.models import Employee, Employment, RecordStatus
from apps.hr.special_event_models import RECRUITMENT_MILESTONES, SpecialEvent
from apps.infra.models import PrivateFile


TYPES = SpecialEvent.Type
RECRUITMENT_TYPES = {TYPES.RECRUITMENT_MILESTONE, TYPES.RECRUITMENT_OPTIMIZATION}
PERSONAL_TYPES = {TYPES.DESIGN_FIXED, TYPES.PRIVATE_DOMAIN, TYPES.TALENT, TYPES.MANUAL}
SOURCE_KEYS = ("source_system_code", "source_record_key", "source_version_key", "source_line_key")
FINANCE_FIELDS = ("received_reward_amount", "project_expense_amount", "pool_amount")
RELATION_FIELDS = ("recruited_employment_id", "beneficiary_employment_id")
REVIEW_FIELDS = (
    "event_type_code", "recruiter_employee_id", *RELATION_FIELDS, "occurred_on",
    "source_file_id", "source_reference", "event_description", *FINANCE_FIELDS,
)


def _text(value, field, maximum, *, required=False):
    if value is None and not required:
        return None
    if not isinstance(value, str) or len(value.strip()) > maximum or (required and not value.strip()):
        raise ValidationError({field: f"请填写符合长度要求的文本，最多 {maximum} 字。"})
    return value.strip() or None


def _id(value, field):
    if type(value) is not int or not 1 <= value <= 2**63 - 1:
        raise ValidationError({field: "请选择有效记录。"})
    return value


def _amount(value, field, *, allow_negative=False):
    """保留来源金额及空值，精度超限由录入方修正。"""
    if value is None:
        return None
    if isinstance(value, bool) or not isinstance(value, (Decimal, str, int)):
        raise ValidationError({field: "金额请使用十进制字符串、整数或 Decimal。"})
    try:
        result = Decimal(value)
        DecimalValidator(18, 2)(result)
    except (InvalidOperation, ValidationError) as error:
        raise ValidationError({field: "金额无效或超过允许的精度。"}) from error
    if not allow_negative and result < 0:
        raise ValidationError({field: "此项金额须为非负数。"})
    return result


def _source_key(system, record, line):
    identity = json.dumps([value.casefold() for value in (system, record, line)], ensure_ascii=False)
    return "source:" + sha256(identity.encode("utf-8")).hexdigest()


def _check_type_fields(values):
    kind = values["event_type_code"]
    if not isinstance(kind, str) or kind not in TYPES.values:
        raise ValidationError({"event_type_code": "请选择专项来源类型。"})
    days = values["milestone_days"]
    if kind == TYPES.RECRUITMENT_MILESTONE:
        if type(days) is not int or days not in RECRUITMENT_MILESTONES or values["recruited_employment_id"] is None:
            raise ValidationError({"milestone_days": "请选择被招聘人员的任用和 30、60 或 180 天阶段。"})
    elif days is not None:
        raise ValidationError({"milestone_days": "只有招聘里程碑可以填写阶段天数。"})
    if kind not in RECRUITMENT_TYPES and any(values[field] is not None for field in (
        "recruited_employment_id", "recruiter_employee_id", "recruitment_grade_code",
    )):
        raise ValidationError({"event_type_code": "被招聘任用、招聘归属和岗级只适用于招聘类来源。"})
    if kind != TYPES.FINANCE_REWARD and any(values[field] is not None for field in FINANCE_FIELDS):
        raise ValidationError({"event_type_code": "到账、项目支出和奖励池只适用于财务奖励来源。"})


def _check_references(values):
    """先锁员工再读取任用，和离职、再入职采用相同锁顺序。"""
    requested = {field: values[field] for field in RELATION_FIELDS if values[field] is not None}
    employment_ids = set(requested.values())
    owners = dict(Employment.objects.filter(pk__in=employment_ids).values_list("pk", "employee_id"))
    recruiter = values["recruiter_employee_id"]
    employee_ids = set(owners.values())
    if recruiter is not None:
        employee_ids.add(recruiter)
    employees = set(Employee.objects.select_for_update().filter(pk__in=employee_ids).order_by("pk").values_list("pk", flat=True))
    if recruiter is not None and recruiter not in employees:
        raise ValidationError({"recruiter_employee_id": "招聘归属员工不存在。"})
    employments = {
        row.pk: row for row in Employment.objects.select_for_update().filter(
            pk__in=employment_ids, status_code=RecordStatus.CONFIRMED,
        ).order_by("pk")
    }
    day = values["occurred_on"]
    for field, employment_id in requested.items():
        employment = employments.get(employment_id)
        if employment is None or day < employment.hired_on or (employment.left_on is not None and day > employment.left_on):
            raise ValidationError({field: "请选择覆盖事实发生日的已确认任用。"})
    beneficiary = employments.get(values["beneficiary_employment_id"])
    if beneficiary is not None and recruiter is not None and beneficiary.employee_id != recruiter:
        raise ValidationError({"beneficiary_employment_id": "招聘奖励归属任用须属于招聘归属人。"})
    file_id = values["source_file_id"]
    if file_id is not None and not PrivateFile.objects.filter(pk=file_id).exists():
        raise ValidationError({"source_file_id": "来源证据文件不存在。"})


def _unresolved(values):
    if not any(values[field] for field in ("source_reference", "event_description", "source_file_id")):
        return {"source_reference": "请填写可复核的来源单据、事实说明或证据引用。"}
    kind = values["event_type_code"]
    if kind == TYPES.RECRUITMENT_MILESTONE and values["recruiter_employee_id"] is None:
        return {"recruiter_employee_id": "请明确招聘里程碑的招聘归属员工。"}
    if kind in PERSONAL_TYPES and values["beneficiary_employment_id"] is None:
        return {"beneficiary_employment_id": "请明确个人专项所归任用。"}
    if kind == TYPES.FINANCE_REWARD and all(values[field] is None for field in FINANCE_FIELDS):
        return {"received_reward_amount": "请录入可复核的到账、支出或已提供的奖励池金额。"}
    return None


def _locked_events(event_key):
    """锁住同一逻辑事件的首版，使修订和确认串行。"""
    records = SpecialEvent.objects.filter(event_key=event_key)
    records.select_for_update().filter(revision_no=1).first()
    return records


def _existing_source(values):
    existing = SpecialEvent.objects.filter(**{field: values[field] for field in SOURCE_KEYS}).first()
    if existing and not all(getattr(existing, field) == value for field, value in values.items()):
        raise ValidationError({"source_version_key": "此来源版本已对应不同的专项事实，请使用新版本更正。"})
    return existing


@transaction.atomic
def record_special_event(
    *, event_type_code, period_month, occurred_on, source_system_code, source_record_key, source_version_key,
    source_line_key="ROOT", source_reference=None, source_file_id=None, recruited_employment_id=None,
    recruiter_employee_id=None, beneficiary_employment_id=None, milestone_days=None, recruitment_grade_code=None,
    received_reward_amount=None, project_expense_amount=None, pool_amount=None, manual_amount=None,
    event_description=None, supersedes_id=None, correction_reason=None, actor_id=None,
):
    """保存原始事实或更正版本。精确重送返回原记录，金额为显式来源值。"""
    if type(period_month) is not date or period_month.day != 1:
        raise ValidationError({"period_month": "归属月须为当月第一天。"})
    if type(occurred_on) is not date:
        raise ValidationError({"occurred_on": "请填写事实发生日期。"})
    source_system = _text(source_system_code, "source_system_code", 32, required=True).upper()
    _text(source_system, "source_system_code", 32, required=True)
    source_record = _text(source_record_key, "source_record_key", 128, required=True)
    source_line = _text(source_line_key, "source_line_key", 64, required=True)
    reason = _text(correction_reason, "correction_reason", 4000)
    if (supersedes_id is None) != (reason is None):
        raise ValidationError({"correction_reason": "更正须选择当前前版并填写原因。"})
    values = {
        "event_type_code": event_type_code, "period_month": period_month, "occurred_on": occurred_on,
        "source_system_code": source_system, "source_record_key": source_record, "source_line_key": source_line,
        "source_version_key": _text(source_version_key, "source_version_key", 64, required=True),
        "source_reference": _text(source_reference, "source_reference", 255),
        "source_file_id": source_file_id,
        "recruited_employment_id": recruited_employment_id,
        "recruiter_employee_id": recruiter_employee_id,
        "beneficiary_employment_id": beneficiary_employment_id,
        "milestone_days": milestone_days,
        "recruitment_grade_code": _text(recruitment_grade_code, "recruitment_grade_code", 32),
        "received_reward_amount": _amount(received_reward_amount, "received_reward_amount"),
        "project_expense_amount": _amount(project_expense_amount, "project_expense_amount"),
        "pool_amount": _amount(pool_amount, "pool_amount", allow_negative=True),
        "manual_amount": _amount(manual_amount, "manual_amount", allow_negative=True),
        "event_description": _text(event_description, "event_description", 4000),
        "supersedes_id": supersedes_id, "remark": reason,
    }
    for field in (*RELATION_FIELDS, "recruiter_employee_id", "source_file_id", "supersedes_id"):
        if values[field] is not None:
            _id(values[field], field)
    _check_type_fields(values)
    if event_type_code == TYPES.RECRUITMENT_MILESTONE:
        event_key = f"recruitment:{recruited_employment_id}:{milestone_days}"
    else:
        event_key = _source_key(source_system, source_record, source_line)
    values["event_key"] = event_key

    events = _locked_events(event_key)
    existing = _existing_source(values)
    if existing:
        return existing
    previous = events.order_by("-revision_no").first()
    if supersedes_id != (previous.pk if previous else None):
        raise ValidationError({"supersedes_id": "专项事实已存在或已有更新版本，请在当前版本上更正。"})
    _check_references(values)
    revision = previous.revision_no + 1 if previous else 1
    try:
        with transaction.atomic():
            return SpecialEvent.objects.create(
                **values, revision_no=revision,
                status_code=RecordStatus.INCOMPLETE if _unresolved(values) else RecordStatus.DRAFT,
                created_by_id=actor_id, updated_by_id=actor_id,
            )
    except IntegrityError as error:
        # 不同源同时上报同一招聘阶段时，数据库唯一键兜底并回读。
        existing = _existing_source(values)
        if existing:
            return existing
        if events.filter(revision_no=revision).exists():
            raise ValidationError({"supersedes_id": "专项事实已存在或已有更新版本，请刷新后核对。"}) from error
        raise


@transaction.atomic
def confirm_special_event(event_id, *, actor_id=None):
    """确认当前专项来源事实，更正前的版本供历史复核。"""
    event_id = _id(event_id, "event_id")
    event_key = SpecialEvent.objects.filter(pk=event_id).values_list("event_key", flat=True).first()
    if event_key is None:
        raise ValidationError({"event_id": "专项事实不存在。"})
    events = _locked_events(event_key)
    event = events.get(pk=event_id)
    if event.status_code == RecordStatus.CONFIRMED:
        return event
    if event.status_code not in (RecordStatus.DRAFT, RecordStatus.INCOMPLETE) or events.filter(
        revision_no__gt=event.revision_no,
    ).exists():
        raise ValidationError({"event_id": "请确认仍可处理的当前专项版本。"})
    values = {field: getattr(event, field) for field in REVIEW_FIELDS}
    incomplete = _unresolved(values)
    if incomplete:
        raise ValidationError(incomplete)
    _check_references(values)
    event.status_code = RecordStatus.CONFIRMED
    event.confirmed_at = timezone.now()
    event.confirmed_by_id = actor_id
    event.updated_by_id = actor_id
    event.save(update_fields=("status_code", "confirmed_at", "confirmed_by", "updated_by", "updated_at"))
    return event


def confirmed_special_events():
    """查询每项来源当前已确认的版本，未确认更正保留原生效版本。"""
    events = SpecialEvent.objects.filter(status_code=RecordStatus.CONFIRMED)
    newer = events.filter(event_key=OuterRef("event_key"), revision_no__gt=OuterRef("revision_no"))
    return events.filter(~Exists(newer))

