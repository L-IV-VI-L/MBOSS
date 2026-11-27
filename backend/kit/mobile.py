"""账号和人事登记共用的中国大陆手机号码格式。"""
import re


def is_mainland_mobile(value):
    """由业务入口处理空值，这里仅匹配完整的 11 位 ASCII 数字。"""
    return isinstance(value, str) and re.fullmatch(r"1[3-9][0-9]{9}", value) is not None
