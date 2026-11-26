"""工资标准及社保账单的登记、确认和受控读取。"""

from dataclasses import dataclass
from datetime import date, timedelta
from decimal import Decimal, InvalidOperation

from django.core.exceptions import ValidationError
from django.core.validators import DecimalValidator
from django.db import IntegrityError, transaction
from django.db.models import Max
from django.utils import timezone

from apps.hr.models import Employee, Employment, RecordStatus
from apps.hr.payroll_input_models import SOURCE_FIELDS, SocialInput, SocialInputItem, WageStandard, WageStandardItem
from apps.hr.services.employment import _lock_employee, _record_id
from apps.hr.services.payroll_crypto import open_payroll_payload, seal_payroll_payload
from apps.infra.models import PrivateFile
from kit.money import sum_money


@dataclass(frozen=True, slots=True)
class WageStandardSegment:
    """工资标准在请求期间内实际覆盖的左闭右开区间。"""

    standard: WageStandard
    valid_from: date
    valid_to: date


@dataclass(frozen=True, slots=True)
class SocialAmounts:
    """已登记账单金额，缺失值与确认零独立表达。"""

    contribution_base: Decimal | None
    personal_amount: Decimal | None
    employer_amount: Decimal | None


@dataclass(frozen=True, slots=True)
class SocialItemAmounts:
    """一个险种的一方账单事实。"""

    base_amount: Decimal | None
    rate: Decimal | None
    amount: Decimal


SOCIAL_FIELDS = ("contribution_base", "personal_amount", "employer_amount")
SOCIAL_ITEM_FIELDS = ("base_amount", "rate", "amount")
WAGE_ITEM_FIELDS = ("item_code", "item_name_snapshot", "attendance_policy_code", "display_order")


def _text(value, field, maximum, *, optional=False):
    if value is None and optional:
        return None
    if not isinstance(value, str) or len(value.strip()) > maximum or (not optional and not value.strip()):
        raise ValidationError({field: f"请填写符合要求的文本，最多 {maximum} 字。"})
    return value.strip() or None


def _code(value, field):
    return _text(_text(value, field, 32).upper(), field, 32)


def _decimal(value, field, *, required=False, digits=18, places=2):
    if value is None and not required:
        return None
    if isinstance(value, bool) or not isinstance(value, (str, int, Decimal)):
        raise ValidationError({field: "请填写十进制字符串、整数或 Decimal。"})
    try:
        number = Decimal(value)
        DecimalValidator(digits, places)(number)
    except (InvalidOperation, ValidationError) as error:
        raise ValidationError({field: "数值无效或超过允许精度。"}) from error
    if number < 0:
        raise ValidationError({field: "账单及标准数值须为非负数。"})
    return number.copy_abs() if number.is_zero() else number


def _encoded_amounts(values):
    return {key: format(value, "f") if value is not None else None for key, value in values.items()}


def _decoded_amounts(payload, fields):
    if set(payload) != set(fields) or any(value is not None and not isinstance(value, str) for value in payload.values()):
        raise ValidationError("薪资敏感数据当前无法安全处理。")
    return {
        key: _decimal(value, key, required=key == "amount", **({"digits": 12, "places": 8} if key == "rate" else {}))
        for key, value in payload.items()
    }


def _source_values(system, record, version, line, reference, file_id):
    if file_id is not None:
        _record_id(file_id, "source_file_id")
    return {
        "source_system_code": _code(system, "source_system_code"),
        "source_record_key": _text(record, "source_record_key", 128),
        "source_version_key": _text(version, "source_version_key", 64),
        "source_line_key": _text(line, "source_line_key", 64),
        "source_reference": _text(reference, "source_reference", 255, optional=True),
        "source_file_id": file_id,
    }


def _source_filter(values):
    return {key: values[key] for key in SOURCE_FIELDS}


def _same_metadata(record, values):
    return all(getattr(record, field) == value for field, value in values.items())


def _check_file(file_id):
    if file_id is not None and not PrivateFile.objects.filter(pk=file_id).exists():
        raise ValidationError({"source_file_id": "来源证据文件不存在。"})


def _period(start, end, *, end_required=False):
    if type(start) is not date or (end_required and end is None) or (end is not None and (
        type(end) is not date or end <= start
    )):
        raise ValidationError({"valid_to": "请选择有效的左闭右开日期区间。"})


def _month(value):
    if type(value) is not date or value.day != 1:
        raise ValidationError({"period_month": "归属月须为当月第一天。"})


def _employment(employee_id, employment_id):
    if employment_id is None:
        return None
    employment = Employment.objects.filter(
        pk=_record_id(employment_id, "employment_id"), employee_id=employee_id, status_code=RecordStatus.CONFIRMED,
    ).first()
    if employment is None:
        raise ValidationError({"employment_id": "请选择该员工已确认的任用。"})
    return employment


def _end_of_employment(employment):
    if employment is None or employment.left_on is None or employment.left_on == date.max:
        return None
    return employment.left_on + timedelta(days=1)


def _check_employment_dates(employment, start, end):
    if employment is None:
        return
    employment_end = _end_of_employment(employment)
    if start < employment.hired_on or (employment_end is not None and (
        start >= employment_end or (end is not None and end > employment_end)
    )):
        raise ValidationError({"employment_id": "标准或核算分段须落在所选任用的有效期间内。"})


def _lock_input(model, pk):
    pk = _record_id(pk, "record_id")
    employee_id = model.objects.filter(pk=pk).values_list("employee_id", flat=True).first()
    if employee_id is None:
        raise ValidationError({"record_id": "薪资输入记录不存在。"})
    _lock_employee(employee_id)
    return model.objects.select_for_update().get(pk=pk, employee_id=employee_id)


def _confirm(record, actor_id):
    record.status_code = RecordStatus.CONFIRMED
    record.confirmed_at = timezone.now()
    record.confirmed_by_id = actor_id
    record.updated_by_id = actor_id
    record.save(update_fields=("status_code", "confirmed_at", "confirmed_by", "updated_by", "updated_at"))
    return record


def _create_source_record(model, values, origin):
    try:
        with transaction.atomic():
            return model.objects.create(**values)
    except IntegrityError as error:
        if model.objects.filter(**origin).exists():
            raise ValidationError({"source_version_key": "该来源版本已对应另一条薪资输入。"}) from error
        raise


def _wage_identity(standard, item_code, policy):
    return [standard.employee_id, standard.employment_id, standard.version_no, item_code, policy]


def get_wage_standard_item_amount(item):
    """受控调用方按已固定的标准明细解密金额。"""
    payload = open_payroll_payload(
        item.amount_ciphertext, item.encryption_key_version, purpose="wage-standard-item",
        identity=_wage_identity(item.standard, item.item_code, item.attendance_policy_code),
    )
    return _decoded_amounts(payload, ("amount",))["amount"]


def _wage_items(items):
    if not isinstance(items, (list, tuple)) or not items:
        raise ValidationError({"items": "工资标准至少需要一条工资项目。"})
    rows = {}
    for item in items:
        if not isinstance(item, dict) or set(item) - {*WAGE_ITEM_FIELDS, "amount"}:
            raise ValidationError({"items": "工资标准明细格式无效。"})
        code = _code(item.get("item_code"), "item_code")
        policy = item.get("attendance_policy_code", WageStandardItem.AttendancePolicy.UNRESOLVED)
        order = item.get("display_order", 0)
        if not isinstance(policy, str) or policy not in WageStandardItem.AttendancePolicy.values:
            raise ValidationError({"attendance_policy_code": "请选择明确的出勤折算标记。"})
        if code in rows or type(order) is not int or not 0 <= order <= 2**31 - 1:
            raise ValidationError({"items": "同一标准的项目编码须唯一，排序须为非负整数。"})
        rows[code] = {
            "item_code": code, "item_name_snapshot": _text(item.get("item_name_snapshot"), "item_name_snapshot", 64),
            "attendance_policy_code": policy, "display_order": order,
            "amount": _decimal(item.get("amount"), "amount", required=True),
        }
    return rows


def _saved_wage_items(standard):
    return {
        item.item_code: {
            **{key: getattr(item, key) for key in WAGE_ITEM_FIELDS},
            "amount": get_wage_standard_item_amount(item),
        }
        for item in standard.items.all()
    }


def _confirmed_standards(employee_id):
    return list(WageStandard.objects.filter(
        employee_id=employee_id, status_code=RecordStatus.CONFIRMED,
    ).select_related("employment").order_by("valid_from", "version_no"))


def _effective_windows(records):
    cuts = {}
    for record in records:
        if record.supersedes_id is not None:
            cuts[record.supersedes_id] = min(record.valid_from, cuts.get(record.supersedes_id, record.valid_from))
    for record in records:
        ends = [end for end in (record.valid_to, _end_of_employment(record.employment), cuts.get(record.id)) if end is not None]
        end = min(ends) if ends else None
        if end is None or end > record.valid_from:
            yield record, record.valid_from, end


@dataclass(frozen=True, slots=True)
class _PreparedWageStandard:
    values: dict
    items: dict
    employment: Employment | None
    existing: WageStandard | None = None


def _prepare_wage_standard(
    *, employee_id, employment_id=None, valid_from, valid_to=None, items, source_system_code, source_record_key,
    source_version_key, source_line_key="ROOT", source_reference=None, source_file_id=None,
    supersedes_id=None, change_reason=None, lock_employee=False,
):
    _period(valid_from, valid_to)
    source = _source_values(source_system_code, source_record_key, source_version_key, source_line_key, source_reference, source_file_id)
    reason = _text(change_reason, "change_reason", 4000, optional=True)
    rows = _wage_items(items)
    if lock_employee:
        employee_id = _lock_employee(employee_id).pk
    else:
        employee_id = _record_id(employee_id, "employee_id")
        if not Employee.objects.filter(pk=employee_id).exists():
            raise ValidationError({"employee_id": "员工不存在。"})
    employment = _employment(employee_id, employment_id)
    draft_id = None
    if supersedes_id is not None:
        predecessor = WageStandard.objects.filter(
            pk=_record_id(supersedes_id, "supersedes_id"), employee_id=employee_id,
            status_code__in=(RecordStatus.CONFIRMED, RecordStatus.DRAFT),
        ).first()
        if predecessor is None or not reason or predecessor.employment_id not in (None, employment_id):
            raise ValidationError({"supersedes_id": "换版须选择该员工适用的前版并填写原因。"})
        if predecessor.status_code == RecordStatus.DRAFT:
            draft_id = predecessor.pk
            supersedes_id = predecessor.supersedes_id
    values = {
        **source, "employee_id": employee_id, "employment_id": employment_id, "valid_from": valid_from, "valid_to": valid_to,
        "supersedes_id": supersedes_id, "corrects_draft_id": draft_id, "change_reason": reason,
    }
    origin = _source_filter(source)
    existing = WageStandard.objects.filter(**origin).first()
    if existing is not None:
        if _same_metadata(existing, values) and _saved_wage_items(existing) == rows:
            return _PreparedWageStandard(values, rows, employment, existing)
        raise ValidationError({"source_version_key": "该来源版本已对应其他工资标准，请以新版本更正。"})
    if draft_id and WageStandard.objects.filter(corrects_draft_id=draft_id).exists():
        raise ValidationError({"supersedes_id": "该草稿已有更正版，请从最新草稿继续。"})
    _check_employment_dates(employment, valid_from, valid_to)
    _check_file(source_file_id)
    return _PreparedWageStandard(values, rows, employment)


def _save_prepared_wage_standard(prepared, *, actor_id=None):
    if prepared.existing is not None:
        return prepared.existing
    values = prepared.values
    previous = WageStandard.objects.filter(employee_id=values["employee_id"]).aggregate(highest=Max("version_no"))["highest"] or 0
    standard = _create_source_record(WageStandard, {
        **values, "version_no": previous + 1, "created_by_id": actor_id, "updated_by_id": actor_id,
    }, _source_filter(values))
    details = []
    for row in prepared.items.values():
        item_data = {key: row[key] for key in WAGE_ITEM_FIELDS}
        cipher, key_version = seal_payroll_payload(
            _encoded_amounts({"amount": row["amount"]}), purpose="wage-standard-item",
            identity=_wage_identity(standard, row["item_code"], row["attendance_policy_code"]),
        )
        details.append(WageStandardItem(
            **item_data, standard=standard, amount_ciphertext=cipher, encryption_key_version=key_version,
            created_by_id=actor_id, updated_by_id=actor_id,
        ))
    WageStandardItem.objects.bulk_create(details)
    return standard


@transaction.atomic
def record_wage_standard(
    *, employee_id, employment_id=None, valid_from, valid_to=None, items, source_system_code, source_record_key,
    source_version_key, source_line_key="ROOT", source_reference=None, source_file_id=None,
    supersedes_id=None, change_reason=None, actor_id=None, check_windows_on_create=False,
):
    """登记完整标准草稿。交互登记提前检查有效期，同一来源重送仍返回原版。"""
    prepared = _prepare_wage_standard(
        employee_id=employee_id, employment_id=employment_id, valid_from=valid_from, valid_to=valid_to,
        items=items, source_system_code=source_system_code, source_record_key=source_record_key,
        source_version_key=source_version_key, source_line_key=source_line_key, source_reference=source_reference,
        source_file_id=source_file_id, supersedes_id=supersedes_id, change_reason=change_reason, lock_employee=True,
    )
    standard = _save_prepared_wage_standard(prepared, actor_id=actor_id)
    if check_windows_on_create and prepared.existing is None:
        _check_wage_standard_windows(standard, _confirmed_standards(employee_id))
    return standard


def _check_wage_standard_windows(standard, records):
    """用当前确认标准验证加入一版后的有效期间，供预检及正式确认共用。"""
    if standard.corrects_draft_id and any(r.corrects_draft_id == standard.corrects_draft_id for r in records):
        raise ValidationError({"supersedes_id": "同一草稿只能登记一份直接更正版。"})
    if standard.supersedes_id is not None:
        prior = next((entry for entry in _effective_windows(records) if entry[0].id == standard.supersedes_id), None)
        if prior is None or prior[0].employment_id not in (None, standard.employment_id) or (
            standard.valid_from < prior[1] or (prior[2] is not None and standard.valid_from > prior[2])
        ):
            raise ValidationError({"supersedes_id": "前版或替换起始日已变化，请核对当前标准。"})
    windows = list(_effective_windows([*records, standard]))
    _, start, end = next(row for row in windows if row[0].id == standard.id)
    if any(
        record.id != standard.id and (end is None or other_start < end) and (other_end is None or start < other_end)
        for record, other_start, other_end in windows
    ):
        raise ValidationError({"valid_from": "该员工的已确认工资标准适用期存在重叠。"})


@transaction.atomic
def confirm_wage_standard(standard_id, *, actor_id=None):
    """确认工资标准，仅允许经明确换版或相邻期间保持适用区间唯一。"""
    standard = _lock_input(WageStandard, standard_id)
    if standard.status_code == RecordStatus.CONFIRMED:
        _saved_wage_items(standard)
        return standard
    if WageStandard.objects.filter(corrects_draft_id=standard.pk).exists():
        raise ValidationError({"standard_id": "该草稿已有更正版，请核对新版本。"})
    if standard.status_code != RecordStatus.DRAFT or not _saved_wage_items(standard):
        raise ValidationError({"standard_id": "请选择有完整明细的工资标准草稿。"})
    employment = _employment(standard.employee_id, standard.employment_id)
    _check_employment_dates(employment, standard.valid_from, standard.valid_to)
    _check_wage_standard_windows(standard, _confirmed_standards(standard.employee_id))
    return _confirm(standard, actor_id)


def effective_standard_ids_on(jobs, on):
    """批量取指定任用当天唯一有效的版本。与工资核算共用换版截点，兼容未绑定任用的旧标准。"""
    if not jobs:
        return {}
    by_employee = {}
    for job in jobs:
        by_employee.setdefault(job.employee_id, []).append(job.pk)
    records = WageStandard.objects.filter(
        employee_id__in=by_employee, status_code=RecordStatus.CONFIRMED, valid_from__lte=on,
    ).select_related("employment")
    matches = {}
    for standard, start, end in _effective_windows(list(records)):
        if end is not None and end <= on:
            continue
        for job_id in by_employee[standard.employee_id]:
            if standard.employment_id in (None, job_id):
                # 历史重叠与核算服务一致，歧义时不任取金额。
                matches[job_id] = standard.pk if job_id not in matches else None
    return matches


def get_wage_standard_segments(*, employee_id, employment_id, valid_from, valid_to):
    """只返回完整覆盖所请求区间的确认标准段，按实际生效期顺序排列。"""
    _period(valid_from, valid_to, end_required=True)
    _record_id(employee_id, "employee_id")
    employment = _employment(employee_id, employment_id)
    _check_employment_dates(employment, valid_from, valid_to)
    cursor = valid_from
    result = []
    for standard, start, end in _effective_windows(_confirmed_standards(employee_id)):
        if standard.employment_id not in (None, employment_id) or start >= valid_to or (end is not None and end <= valid_from):
            continue
        covered_from, covered_to = max(start, valid_from), min(end, valid_to) if end is not None else valid_to
        if covered_from != cursor:
            raise ValidationError({"valid_from": "核算期间的已确认工资标准缺失或重叠。"})
        result.append(WageStandardSegment(standard, covered_from, covered_to))
        cursor = covered_to
    if cursor != valid_to:
        raise ValidationError({"valid_from": "核算期间未被已确认工资标准完整覆盖。"})
    return tuple(result)



def _social_identity(record):
    return [record.employee_id, record.period_month.isoformat(), record.revision_no, record.detail_level_code]


def get_social_input_amounts(record):
    """读取该账单版本的三项已登记金额。"""
    payload = open_payroll_payload(
        record.amounts_ciphertext, record.encryption_key_version, purpose="social-input",
        identity=_social_identity(record),
    )
    return SocialAmounts(**_decoded_amounts(payload, SOCIAL_FIELDS))


def get_social_input_item_amounts(item):
    """读取账单一个险种一方的已登记基数、费率和金额。"""
    payload = open_payroll_payload(
        item.amounts_ciphertext, item.encryption_key_version, purpose="social-input-item",
        identity=[*_social_identity(item.social_input), item.insurance_code, item.payer_code],
    )
    return SocialItemAmounts(**_decoded_amounts(payload, SOCIAL_ITEM_FIELDS))


def _social_items(items):
    if not isinstance(items, (tuple, list)):
        raise ValidationError({"items": "社保明细须为列表。"})
    rows = {}
    for item in items:
        if not isinstance(item, dict) or set(item) - {"insurance_code", "payer_code", *SOCIAL_ITEM_FIELDS}:
            raise ValidationError({"items": "社保账单分项格式无效。"})
        insurance = _code(item.get("insurance_code"), "insurance_code")
        payer = _code(item.get("payer_code"), "payer_code")
        key = (insurance, payer)
        if payer not in SocialInputItem.Payer.values or key in rows:
            raise ValidationError({"items": "同一险种和缴费方只能登记一条分项。"})
        rows[key] = SocialItemAmounts(
            base_amount=_decimal(item.get("base_amount"), "base_amount"),
            rate=_decimal(item.get("rate"), "rate", digits=12, places=8),
            amount=_decimal(item.get("amount"), "amount", required=True),
        )
    return rows


def _social_ready(detail, totals, rows):
    """分项来自账单；仅校验加总，不推算缴费额或用明细补缺失合计。"""
    if detail == SocialInput.DetailLevel.TOTAL_ONLY:
        if rows:
            raise ValidationError({"items": "仅合计账单不能同时保存险种分项。"})
    elif detail == SocialInput.DetailLevel.ITEMIZED:
        if not rows:
            raise ValidationError({"items": "分项账单至少需要一个实际险种分项。"})
        complete = True
        for payer, total in (
            (SocialInputItem.Payer.PERSONAL, totals.personal_amount),
            (SocialInputItem.Payer.EMPLOYER, totals.employer_amount),
        ):
            values = [line.amount for (_, code), line in rows.items() if code == payer]
            if total is None and values:
                complete = False
            if total is not None and sum_money(values) != total:
                raise ValidationError({"items": "实际分项的金额合计须与账单该缴费方的总额一致。"})
        if not complete:
            return False
    else:
        raise ValidationError({"detail_level_code": "请选择账单明细级别。"})
    return totals.personal_amount is not None or totals.employer_amount is not None


def _has_social_evidence(record):
    return record.source_system_code == "FINANCE" or record.source_reference is not None or record.source_file_id is not None


def _saved_social_items(record):
    return {
        (item.insurance_code, item.payer_code): get_social_input_item_amounts(item)
        for item in record.items.select_related("social_input").all()
    }


@dataclass(frozen=True, slots=True)
class _PreparedSocialInput:
    """已核对的账单事实，重送时指向实际保存的版本。"""

    values: dict
    totals: SocialAmounts
    items: dict[tuple[str, str], SocialItemAmounts]
    existing: SocialInput | None = None

    @property
    def status_code(self):
        return self.existing.status_code if self.existing is not None else self.values["status_code"]


def _prepare_social_input(
    *, employee_id, period_month, source_system_code, source_record_key, source_version_key, source_line_key="ROOT",
    source_reference=None, source_file_id=None, detail_level_code=SocialInput.DetailLevel.TOTAL_ONLY,
    contribution_base=None, personal_amount=None, employer_amount=None, items=(), supersedes_id=None,
    change_reason=None, lock_employee=False,
):
    """只核对账单与现有版本。提交调用方负责持有对应员工行锁。"""
    _month(period_month)
    detail = _code(detail_level_code, "detail_level_code")
    rows = _social_items(items)
    totals = SocialAmounts(
        contribution_base=_decimal(contribution_base, "contribution_base"),
        personal_amount=_decimal(personal_amount, "personal_amount"),
        employer_amount=_decimal(employer_amount, "employer_amount"),
    )
    ready = _social_ready(detail, totals, rows)
    source = _source_values(source_system_code, source_record_key, source_version_key, source_line_key, source_reference, source_file_id)
    reason = _text(change_reason, "change_reason", 4000, optional=True)
    if supersedes_id is not None:
        _record_id(supersedes_id, "supersedes_id")
        if not reason:
            raise ValidationError({"change_reason": "更正账单须填写原因。"})
    if lock_employee:
        employee_id = _lock_employee(employee_id).pk
    else:
        employee_id = _record_id(employee_id, "employee_id")
        if not Employee.objects.filter(pk=employee_id).exists():
            raise ValidationError({"employee_id": "员工不存在。"})
    values = {
        **source, "employee_id": employee_id, "period_month": period_month, "detail_level_code": detail,
        "supersedes_id": supersedes_id, "change_reason": reason,
    }
    origin = _source_filter(source)
    existing = SocialInput.objects.filter(**origin).first()
    if existing is not None:
        if _same_metadata(existing, values) and get_social_input_amounts(existing) == totals and _saved_social_items(existing) == rows:
            return _PreparedSocialInput(values, totals, rows, existing)
        raise ValidationError({"source_version_key": "该来源版本已对应其他社保事实，请以新版本更正。"})
    _check_file(source_file_id)
    latest = SocialInput.objects.filter(employee_id=employee_id, period_month=period_month).order_by("-revision_no").first()
    if supersedes_id != (latest.id if latest else None):
        raise ValidationError({"supersedes_id": "请在该员工该月的当前社保账单版本上更正。"})
    values["revision_no"] = latest.revision_no + 1 if latest else 1
    values["status_code"] = RecordStatus.DRAFT if ready and _has_social_evidence(SocialInput(**values)) else RecordStatus.INCOMPLETE
    return _PreparedSocialInput(values, totals, rows)


def _save_prepared_social_input(prepared, *, actor_id=None):
    if prepared.existing is not None:
        return prepared.existing
    values, totals = prepared.values, prepared.totals
    draft = SocialInput(**values)
    cipher, key_version = seal_payroll_payload(
        _encoded_amounts({field: getattr(totals, field) for field in SOCIAL_FIELDS}),
        purpose="social-input", identity=_social_identity(draft),
    )
    record = _create_source_record(SocialInput, {
        **values, "amounts_ciphertext": cipher, "encryption_key_version": key_version,
        "created_by_id": actor_id, "updated_by_id": actor_id,
    }, _source_filter(values))
    details = []
    for (insurance, payer), amounts in prepared.items.items():
        cipher, key_version = seal_payroll_payload(
            _encoded_amounts({field: getattr(amounts, field) for field in SOCIAL_ITEM_FIELDS}),
            purpose="social-input-item", identity=[*_social_identity(record), insurance, payer],
        )
        details.append(SocialInputItem(
            social_input=record, insurance_code=insurance, payer_code=payer,
            amounts_ciphertext=cipher, encryption_key_version=key_version, created_by_id=actor_id, updated_by_id=actor_id,
        ))
    SocialInputItem.objects.bulk_create(details)
    return record


@transaction.atomic
def record_social_input(
    *, employee_id, period_month, source_system_code, source_record_key, source_version_key, source_line_key="ROOT",
    source_reference=None, source_file_id=None, detail_level_code=SocialInput.DetailLevel.TOTAL_ONLY,
    contribution_base=None, personal_amount=None, employer_amount=None, items=(), supersedes_id=None,
    change_reason=None, actor_id=None,
):
    """登记社保账单真实来源或带原因的新版。空值和确认零按原样保留。"""
    prepared = _prepare_social_input(
        employee_id=employee_id, period_month=period_month, source_system_code=source_system_code,
        source_record_key=source_record_key, source_version_key=source_version_key, source_line_key=source_line_key,
        source_reference=source_reference, source_file_id=source_file_id, detail_level_code=detail_level_code,
        contribution_base=contribution_base, personal_amount=personal_amount, employer_amount=employer_amount,
        items=items, supersedes_id=supersedes_id, change_reason=change_reason, lock_employee=True,
    )
    return _save_prepared_social_input(prepared, actor_id=actor_id)


@transaction.atomic
def confirm_social_input(social_input_id, *, actor_id=None):
    """确认当前来源版本，可逐项校验金额及账单证据。"""
    record = _lock_input(SocialInput, social_input_id)
    totals = get_social_input_amounts(record)
    if record.status_code == RecordStatus.CONFIRMED:
        return record
    if record.status_code not in (RecordStatus.DRAFT, RecordStatus.INCOMPLETE) or record.revisions.exists():
        raise ValidationError({"social_input_id": "请选择可处理的最新社保账单版本。"})
    if not _has_social_evidence(record) or not _social_ready(record.detail_level_code, totals, _saved_social_items(record)):
        raise ValidationError({"social_input_id": "请补齐实际账单依据和应有合计后确认。"})
    return _confirm(record, actor_id)


def get_confirmed_social_input(*, employee_id, period_month):
    """返回该人月当前已确认的账单版本，无记录时保留缺失。"""
    _record_id(employee_id, "employee_id")
    _month(period_month)
    return SocialInput.objects.filter(
        employee_id=employee_id, period_month=period_month, status_code=RecordStatus.CONFIRMED,
    ).order_by("-revision_no").first()

