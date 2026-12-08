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
from kit.mobile import is_mainland_mobile
from .identity_demographics import parse_resident_id, save_verified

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
    """只校验本次提交的联系方式，使未修改的历史号码仍可保留。"""
    normalized = {field: _text(value, field, CONTACT_LIMITS[field]) for field, value in values.items()}
    for field, label in (("mobile", "本人手机号"), ("emergency_contact_phone", "紧急联系人手机号")):
        number = normalized.get(field)
        if number is not None and not is_mainland_mobile(number):
            raise ValidationError({field: f"{label}请填写 11 位中国大陆手机号。"})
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
    *, employee_id, full_name=None, contacts=None, partial_contacts=False, identity_type_code=None, identity_number=None,
    verified=None, actor_id=None,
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
        if not isinstance(contacts, dict) or contacts.keys() - CONTACT_LIMITS.keys():
            raise ValidationError({"contacts": "联系方式字段无效。"})
        if not partial_contacts and contacts.keys() != CONTACT_LIMITS.keys():
            raise ValidationError({"contacts": "请提供完整的联系方式表单。"})
        normalized = _contacts(contacts)
        # 在同一员工锁内合并。未提交号码可能按旧口径登记，修改地址时完整保留原值。
        if contacts.keys() != CONTACT_LIMITS.keys():
            normalized = {**read_employee_contacts(employee.pk), **normalized}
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
    # 与更换证件、补录资料共用员工锁，避免并发更正覆盖另一字段的来源。
    new_resident_id = values.get("identity_type_code") == "CN_ID"
    if verified or new_resident_id:
        save_verified(employee, verified or {}, actor_id, new_resident_id=new_resident_id)
    return employee
