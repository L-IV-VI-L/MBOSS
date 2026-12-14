"""组织主档共用的取号逻辑，由调用方在保存主档的同一事务内调用。"""

from django.core.exceptions import ValidationError
from django.db.models import Q

from apps.org.models import CatalogCodeSequence


def next_catalog_code(*, scope, prefix, records):
    """锁住当前流水；records 覆盖整个唯一性范围，包含停用行和旧版手填编码。"""
    sequence, _ = CatalogCodeSequence.objects.select_for_update().get_or_create(scope=scope)
    number = sequence.last_value + 1
    code = f"{prefix}{number:04d}"
    # 通常只需按索引核对下一个编号。遇到旧库的连续占号，批量读取，避免逐号查库。
    if records.filter(code__in=(code, code.lower())).exists():
        matching = records.filter(Q(code__startswith=prefix) | Q(code__startswith=prefix.lower()))
        occupied = {value.upper() for value in matching.values_list("code", flat=True)}
        while code in occupied:
            number += 1
            code = f"{prefix}{number:04d}"
    if number >= 2**63:
        raise ValidationError("主档编码流水已用完。")
    sequence.last_value = number
    sequence.save(update_fields=["last_value"])
    return code
