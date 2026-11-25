"""员工当前姓名、受限联系方式和证件登记。"""

import base64
import binascii
from hashlib import sha256
import hmac
import os
import re
import unicodedata

from django.conf import settings
from django.core.exceptions import ValidationError
from django.db import IntegrityError, transaction
from django.utils import timezone
from .identity_demographics import parse_resident_id

from apps.hr.models import EmployeePrivate
from apps.hr.services.employment import _lock_employee, _record_id
from apps.hr.services.payroll_crypto import open_payroll_payload, seal_payroll_payload


CONTACT_LIMITS = {"mobile": 32, "home_address": 255, "emergency_contact_name": 64, "emergency_contact_phone": 32}


def _text(value, field, maximum, *, required=False):
    if value is None and not required:
        return None
    if not isinstance(value, str) or len(value.strip()) > maximum or (required and not value.strip()):
        raise ValidationError({field: f"请填写符合要求的文本，最多 {maximum} 字。"})
    return value.strip() or None


def _contacts(values):
    if not isinstance(values, dict) or set(values) != set(CONTACT_LIMITS):
        raise ValidationError({"contacts": "请提供完整的联系方式表单。"})
    normalized = {field: _text(values[field], field, maximum) for field, maximum in CONTACT_LIMITS.items()}
    for field in ("mobile", "emergency_contact_phone"):
        number = normalized[field]
        if number is not None:
            digits = re.sub(r"[+ -]", "", number)
            if re.fullmatch(r"\+?[0-9][0-9 -]*[0-9]", number) is None or not 7 <= len(digits) <= 15:
                raise ValidationError({field: "请输入有效的联系号码。"})
    return normalized


def _lookup_key():
    setting = "MBOSS_HR_IDENTITY_LOOKUP_KEY"
    value = getattr(settings, setting, os.environ.get(setting))
    try:
        if not isinstance(value, str):
            raise ValueError
        key = base64.b64decode(value, validate=True)
        if len(key) != 32:
            raise ValueError
        return key
    except (ValueError, binascii.Error):
        raise ValidationError("证件资料当前无法安全处理。") from None


def _identity(identity_type, identity_number):
    code = unicodedata.normalize("NFKC", _text(identity_type, "identity_type_code", 32, required=True)).upper()
    number = unicodedata.normalize("NFKC", _text(identity_number, "identity_number", 128, required=True)).upper()
    if re.fullmatch(r"[A-Z0-9_]{1,32}", code) is None or re.fullmatch(r"[A-Z0-9][A-Z0-9-]{0,127}", number) is None:
        raise ValidationError("请核对证件类型编码和证件号码格式。")
    if code == "CN_ID" and parse_resident_id(number, timezone.localdate()) is None:
        raise ValidationError({"identity_number": "请核对居民身份证的 18 位号码、出生日期及末位校验码。"})
    # 独立查重密钥保持稳定，使同一证件在存储密钥轮换后仍能查重。
    digest = hmac.new(_lookup_key(), ("employee-identity:" + code + ":" + number).encode("ascii"), sha256).hexdigest()
    return code, number, digest


def read_employee_contacts(employee_id):
    """在明确选中的员工档案读取联系方式；任何认证失败均停止读取。"""
    private = EmployeePrivate.objects.filter(employee_id=_record_id(employee_id, "employee_id")).first()
    empty = dict.fromkeys(CONTACT_LIMITS)
    if private is None or private.contact_ciphertext is None:
        return empty
    values = open_payroll_payload(
        private.contact_ciphertext, private.contact_key_version,
        purpose="employee-contacts", identity=[employee_id],
    )
    if set(values) != set(CONTACT_LIMITS) or any(value is not None and not isinstance(value, str) for value in values.values()):
        raise ValidationError("员工联系方式当前无法安全读取。")
    return values


@transaction.atomic
def update_employee_profile(
    *, employee_id, full_name=None, contacts=None, identity_type_code=None, identity_number=None, actor_id=None,
):
    """更新选中的员工档案，证件号码仅写入认证密文及带密钥查重摘要。"""
    employee = _lock_employee(employee_id)
    if full_name is not None:
        new_name = _text(full_name, "full_name", 64, required=True)
        if employee.full_name != new_name:
            employee.full_name = new_name
            employee.updated_by_id = actor_id
            employee.save(update_fields=["full_name", "updated_by", "updated_at"])
    values = {}
    if contacts is not None:
        normalized = _contacts(contacts)
        if any(value is not None for value in normalized.values()):
            cipher, version = seal_payroll_payload(normalized, purpose="employee-contacts", identity=[employee.id])
        else:
            cipher, version = None, None
        values.update(contact_ciphertext=cipher, contact_key_version=version)
    if identity_type_code is not None or identity_number is not None:
        code, number, digest = _identity(identity_type_code, identity_number)
        cipher, version = seal_payroll_payload({"type": code, "number": number}, purpose="employee-identity", identity=[employee.id])
        values.update(
            identity_type_code=code, identity_ciphertext=cipher, identity_lookup_digest=digest,
            encryption_key_version=version,
        )
    if values:
        private = EmployeePrivate.objects.filter(employee=employee).first()
        if private is None:
            private = EmployeePrivate(employee=employee, created_by_id=actor_id)
        for field, value in values.items():
            setattr(private, field, value)
        private.updated_by_id = actor_id
        try:
            with transaction.atomic():
                private.save()
        except IntegrityError as error:
            digest = values.get("identity_lookup_digest")
            if digest and EmployeePrivate.objects.filter(identity_lookup_digest=digest).exclude(employee=employee).exists():
                raise ValidationError({"identity_number": "该证件已关联其他员工，请核对档案。"}) from error
            raise
    return employee
