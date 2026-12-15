"""工号生成和改号。所有姓名在本地转为首字母，不调用外部服务。"""

import re
import unicodedata
from datetime import date

from django.core.exceptions import ValidationError
from django.db import IntegrityError, transaction
from django.utils import timezone
from pypinyin import Style, lazy_pinyin

from apps.hr.models import EmployeeNumberChange, Employment


# 常用多音姓氏优先取姓氏读音，避免把单、仇等当成一般词语。
_SURNAME = {"单": "s", "仇": "q", "查": "z", "区": "o", "解": "x", "尉迟": "yc", "曾": "z",
            "乐": "y", "朴": "p", "翟": "z", "缪": "m", "盖": "g", "任": "r", "繁": "p"}


def number_base(full_name, hired_on):
    """日期取本次入职日。西文取每个单词的首字母，保留名称中的数字。"""
    name = unicodedata.normalize("NFKC", full_name).strip().lower()
    surname = name[:2] if name[:2] in _SURNAME else name[:1]
    first = _SURNAME.get(surname, "")
    if first:
        name = name[len(surname):]

    def initials(text):
        return [word[0] for word in re.findall(r"[a-z]+|[0-9]", text)]

    letters = lazy_pinyin(name, style=Style.FIRST_LETTER, errors=initials)
    short = (first + "".join(letters))[:96] or "x"
    day = hired_on if isinstance(hired_on, date) else date.fromisoformat(hired_on)
    return f"jg{short}{day:%Y%m%d}"


def numbered(base, index):
    return base if index == 1 else f"{base}-{index:02d}"


def is_generated_number(term):
    """完整基础号不得同时命中同日同缩写员工的 -02 等后缀号。"""
    return re.fullmatch(r"jg[a-z0-9]+[0-9]{8}(?:-[0-9]{2,})?", term, re.IGNORECASE) is not None


def occupied_numbers(numbers):
    """改号前用过的号码也永久占用，包含已离职及已撤销的任用。"""
    current = Employment.objects.filter(employee_no__in=numbers).values_list("employee_no", flat=True)
    previous = EmployeeNumberChange.objects.filter(previous_no__in=numbers).values_list("previous_no", flat=True)
    return {number.casefold() for number in (*current, *previous)}


def clean_number(employee_no):
    if (not isinstance(employee_no, str) or not employee_no.strip() or len(employee_no.strip()) > 128
            or any(ord(ch) < 32 for ch in employee_no)):
        raise ValidationError({"employee_no": "请填写 1 至 128 字的单行工号。"})
    return employee_no.strip()


@transaction.atomic
def change_employee_number(*, employment_id, employee_no, actor_id=None):
    """修改同一任用上的展示工号，历史快照和原导入凭据不变。"""
    from .employment import _lock_employment

    number = clean_number(employee_no)
    job = _lock_employment(employment_id)
    today = timezone.localdate()
    if (job.employee.latest_employment_id != job.pk or job.hired_on > today
            or (job.left_on is not None and job.left_on < today)):
        raise ValidationError({"employee_no": "仅可修改当前在职员工的工号。"})
    if number == job.employee_no:
        return job

    taken = "工号已在任用历史中使用，请更换工号。"
    if number.casefold() == job.employee_no.casefold() or occupied_numbers([number]):
        raise ValidationError({"employee_no": taken})
    previous = job.employee_no
    try:
        with transaction.atomic():
            EmployeeNumberChange.objects.create(
                employment=job, previous_no=previous, new_no=number, created_by_id=actor_id, updated_by_id=actor_id,
            )
            job.employee_no = number
            job.updated_by_id = actor_id
            job.save(update_fields=["employee_no", "updated_by", "updated_at"])
            # 并发改号若刚刚释放了该唯一键，仍须拒绝已经成为历史号的号码。
            if EmployeeNumberChange.objects.filter(previous_no=number).exists():
                raise ValidationError({"employee_no": taken})
    except IntegrityError as exc:
        if occupied_numbers([number]):
            raise ValidationError({"employee_no": taken}) from exc
        raise
    return job
