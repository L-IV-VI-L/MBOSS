"""仅从可校验的居民身份证载荷派生年龄、性别。返回值不包含证件号或出生日期。"""
from datetime import date
import re

from django.core.exceptions import ValidationError

from .payroll_crypto import open_payroll_payload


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
    years = on_date.year - birth.year - ((on_date.month, on_date.day) < (birth.month, birth.day))
    return {"age": years, "sex": "M" if int(number[16]) % 2 else "F"}


def read_demographics(private, on_date):
    """只在调用方校验派生字段读取权限后解密；损坏的密文须报告读取失败。"""
    if private is None or private.identity_type_code != "CN_ID" or private.identity_ciphertext is None:
        return None
    payload = open_payroll_payload(private.identity_ciphertext, private.encryption_key_version,
                                   purpose="employee-identity", identity=[private.employee_id])
    if not isinstance(payload, dict) or payload.get("type") != "CN_ID" or not isinstance(payload.get("number"), str):
        raise ValidationError("员工证件资料当前无法安全读取。")
    return parse_resident_id(payload["number"], on_date)
