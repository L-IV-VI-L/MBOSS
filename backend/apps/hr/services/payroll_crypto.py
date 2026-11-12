"""薪资及绩效敏感载荷的 AES-256-GCM 封装。"""

import base64
import binascii
import json
import os
import re

from cryptography.exceptions import InvalidTag
from cryptography.hazmat.primitives.ciphers.aead import AESGCM
from django.conf import settings
from django.core.exceptions import ValidationError


MAGIC = b"MBPAY\x01"
NONCE_SIZE = 12
TAG_SIZE = 16
VERSION_PATTERN = re.compile(r"[A-Za-z0-9._-]{1,32}")


def _failure():
    # 密钥配置、密文和认证失败均使用固定文案，避免错误携带敏感载荷。
    return ValidationError("薪资敏感数据当前无法安全处理。")


def _configured(name):
    return getattr(settings, name, os.environ.get(name))


def _version(value):
    if not isinstance(value, str) or VERSION_PATTERN.fullmatch(value) is None:
        raise _failure()
    return value


def _reject_duplicate_pairs(pairs):
    values = dict(pairs)
    if len(values) != len(pairs):
        raise ValueError
    return values


def _key(version):
    keys = _configured("MBOSS_PAYROLL_KEYS")
    try:
        if isinstance(keys, str):
            keys = json.loads(keys, object_pairs_hook=_reject_duplicate_pairs)
        if not isinstance(keys, dict) or not isinstance(keys.get(version), str):
            raise ValueError
        decoded = base64.b64decode(keys[version], validate=True)
        if len(decoded) != 32:
            raise ValueError
        return decoded
    except (ValueError, binascii.Error, RecursionError):
        raise _failure() from None


def _validate_json(value):
    if value is None or isinstance(value, (str, bool, int)):
        return
    if isinstance(value, dict) and all(isinstance(key, str) for key in value):
        for item in value.values():
            _validate_json(item)
        return
    if isinstance(value, (list, tuple)):
        for item in value:
            _validate_json(item)
        return
    # 金额由调用方先转换为十进制字符串，防止二进制浮点进入敏感快照。
    raise ValueError


def _encoded(value):
    _validate_json(value)
    return json.dumps(value, sort_keys=True, separators=(",", ":"), ensure_ascii=False).encode("utf-8")


def _context(purpose, identity, version):
    if not isinstance(purpose, str) or not purpose.strip() or identity is None:
        raise ValueError
    return MAGIC + _encoded([purpose, identity, version])


def seal_payroll_payload(payload, *, purpose, identity):
    """使用活动密钥版本加密对象。业务用途和稳定记录身份纳入认证。"""
    if not isinstance(payload, dict):
        raise _failure()
    version = _version(_configured("MBOSS_PAYROLL_ACTIVE_KEY"))
    key = _key(version)
    try:
        nonce = os.urandom(NONCE_SIZE)
        cipher = AESGCM(key).encrypt(nonce, _encoded(payload), _context(purpose, identity, version))
    except (ValueError, TypeError, OverflowError, RecursionError):
        raise _failure() from None
    return MAGIC + nonce + cipher, version


def open_payroll_payload(ciphertext, key_version, *, purpose, identity):
    """按记录的密钥版本及相同业务身份认证后读取；解密错误禁止退回明文。"""
    if not isinstance(ciphertext, (bytes, bytearray, memoryview)):
        raise _failure()
    envelope = bytes(ciphertext)
    prefix = len(MAGIC)
    if not envelope.startswith(MAGIC) or len(envelope) < prefix + NONCE_SIZE + TAG_SIZE:
        raise _failure()
    version = _version(key_version)
    key = _key(version)
    try:
        data = AESGCM(key).decrypt(
            envelope[prefix:prefix + NONCE_SIZE], envelope[prefix + NONCE_SIZE:], _context(purpose, identity, version),
        )
        payload = json.loads(data, object_pairs_hook=_reject_duplicate_pairs)
        if not isinstance(payload, dict):
            raise ValueError
        _validate_json(payload)
    except (InvalidTag, ValueError, TypeError, OverflowError, RecursionError):
        raise _failure() from None
    return payload
