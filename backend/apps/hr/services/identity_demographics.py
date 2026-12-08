"""居民身份证优先，无有效身份证时按 HR 核验资料派生年龄、性别。"""
from datetime import date
import re

from django.core.exceptions import ValidationError
from django.db.models import OuterRef, Subquery
from django.utils import timezone

from ..models import EmployeeDemographicRevision, EmployeePrivate
from .payroll_crypto import open_payroll_payload, seal_payroll_payload


def completed_years(birth, on_date):
    return on_date.year - birth.year - ((on_date.month, on_date.day) < (birth.month, birth.day))


def parse_resident_id(number, on_date):
    """按 GB 11643 的日期、顺序码和 MOD 11-2 校验；无法派生的旧值保持未知。"""
    if not isinstance(number, str) or not re.fullmatch(r"[0-9]{17}[0-9X]", number):
        return None
    weights = (7, 9, 10, 5, 8, 4, 2, 1, 6, 3, 7, 9, 10, 5, 8, 4, 2)
    check = sum(int(digit) * weight for digit, weight in zip(number[:17], weights))
    if number[-1] != "10X98765432"[check % 11]:
        return None
    try:
        birth = date(int(number[6:10]), int(number[10:12]), int(number[12:14]))
    except ValueError:
        return None
    if birth > on_date:
        return None
    return {"age": completed_years(birth, on_date), "sex": "M" if int(number[16]) % 2 else "F"}


def resident_demographics(private, on_date):
    """损坏的密文报告读取失败；旧档案里校验不通过的号码缺少派生值。"""
    if private is None or private.identity_type_code != "CN_ID" or private.identity_ciphertext is None:
        return None
    payload = open_payroll_payload(private.identity_ciphertext, private.encryption_key_version,
                                   purpose="employee-identity", identity=[private.employee_id])
    if not isinstance(payload, dict) or payload.get("type") != "CN_ID" or not isinstance(payload.get("number"), str):
        raise ValidationError("员工证件资料当前无法安全读取。")
    return parse_resident_id(payload["number"], on_date)


def with_verified_revision(records):
    """列表只读每人的最新密文，避免逐人查询全部历史。"""
    latest = EmployeeDemographicRevision.objects.filter(private_id=OuterRef("pk")).order_by("-revision_no")
    return records.annotate(**{"demo_"+key: Subquery(latest.values(key)[:1]) for key in ("revision_no","ciphertext","key_version")})


def open_revision(employee_id, number, ciphertext, key_version):
    return open_payroll_payload(ciphertext, key_version, purpose="employee-demographics", identity=[employee_id, number])


def current_verified(private):
    if private is None:
        return {}
    if hasattr(private, "demo_revision_no"):
        return open_revision(private.employee_id, private.demo_revision_no, private.demo_ciphertext,
                             private.demo_key_version) if private.demo_revision_no else {}
    revision = private.demographic_revisions.order_by("-revision_no").first()
    return open_revision(private.employee_id, revision.revision_no, revision.ciphertext, revision.key_version) if revision else {}


def read_demographics(private, on_date):
    """字段获准后调用。某一字段缺少依据时继续保留未知。"""
    identity = resident_demographics(private, on_date)
    if identity is not None:
        return identity
    snapshot = current_verified(private)
    if not snapshot:
        return None
    birth = snapshot.get("verified_birth_on")
    return {"age": completed_years(date.fromisoformat(birth), on_date) if birth and birth <= on_date.isoformat() else None,
            "sex": snapshot.get("verified_sex")}


def append_revision(private, previous, payload, actor_id):
    """调用方已持有员工锁；每次核验、更正或身份证替代单独留存。"""
    number = previous.revision_no + 1 if previous else 1
    cipher, version = seal_payroll_payload(payload, purpose="employee-demographics", identity=[private.employee_id, number])
    return EmployeeDemographicRevision.objects.create(private=private, revision_no=number, ciphertext=cipher,
                                                      key_version=version, created_by_id=actor_id, updated_by_id=actor_id)


def save_verified(employee, data, actor_id, *, new_resident_id=False):
    """修改本次提交的字段，未提供的字段沿用原核验版本；材料索引必填。"""
    private = EmployeePrivate.objects.filter(employee=employee).first()
    previous = private.demographic_revisions.order_by("-revision_no").first() if private else None
    old = open_revision(employee.pk, previous.revision_no, previous.ciphertext, previous.key_version) if previous else {}
    if new_resident_id:
        if data:
            raise ValidationError("已登记有效居民身份证，该员工的年龄与性别按证件派生。")
        if old.get("verified_birth_on") or old.get("verified_sex"):
            append_revision(private, previous, {"verified_birth_on":None, "verified_sex":None,
                "source":"已改按居民身份证派生", "changed":["verified_birth_on","verified_sex"]}, actor_id)
        return
    if resident_demographics(private, timezone.localdate()) is not None:
        raise ValidationError("已登记有效居民身份证，该员工的年龄与性别按证件派生。")
    source = data.get("demographic_source_ref")
    changes = {field:data[field] for field in ("verified_birth_on","verified_sex") if field in data}
    if not changes or not isinstance(source, str) or not 1 <= len(source.strip()) <= 128:
        raise ValidationError("请填写要补录或更正的资料，并提供 1 至 128 字的核验材料索引。")
    birth = changes.get("verified_birth_on")
    if birth is not None:
        try:
            parsed = date.fromisoformat(birth)
            if parsed.isoformat() != birth or parsed > timezone.localdate():
                raise ValueError
        except (ValueError, TypeError) as exc:
            raise ValidationError("请选择有效且不晚于今天的出生日期。") from exc
    if changes.get("verified_sex") not in (None,"M","F"):
        raise ValidationError("请选择有效的核验性别。")
    changed = [field for field,value in changes.items() if value != old.get(field)]
    if not changed:
        # 值相同仍可据新材料重新核验。必须显式提交对应字段，不能只改索引。
        if source.strip() == old.get("source") or not any(value is not None for value in changes.values()):
            raise ValidationError("核验字段和材料均无变化，请核对原资料。")
        changed = [field for field,value in changes.items() if value is not None]
    if private is None:
        private = EmployeePrivate.objects.create(employee=employee, created_by_id=actor_id, updated_by_id=actor_id)
    append_revision(private, previous, {**old, **changes, "source":source.strip(), "changed":changed}, actor_id)


def verification_row(row):
    """返回本版实际核验的字段，保留其他字段原来的材料来源。"""
    payload = open_revision(row.private.employee_id, row.revision_no, row.ciphertext, row.key_version)
    return {"values": {k:payload.get(k) for k in payload["changed"]}, "source":payload["source"],
            "revision_no":row.revision_no, "actor_id":row.created_by_id, "verified_at":row.created_at}
