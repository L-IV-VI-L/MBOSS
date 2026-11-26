"""保存花名册补充资料，任用、任职和受限档案使用各自的存储边界。"""
from datetime import date

from django.core.exceptions import ValidationError
from django.db import transaction

from .employee_profiles import read_employee_contacts, update_employee_profile
from .employment import _lock_employee, _lock_employment, _position_grade_level, record_probation_plan
from ..models import Assignment
from ..workbench_specs import ASSIGNMENT_PROFILE, CONTACT_PROFILE, PROBATION_PROFILE


@transaction.atomic
def save_roster_profile(row, data, actor_id):
    """只修改本次提交的字段；任一校验失败同时撤销本次所有写入。"""
    job = _lock_employment(row.employment_id)
    if set(ASSIGNMENT_PROFILE).intersection(data):
        current = Assignment.objects.select_for_update().get(pk=row.pk)
        for field in ASSIGNMENT_PROFILE:
            if field not in data:
                continue
            value = data[field]
            if field == "position_grade_level":
                value = _position_grade_level(value)
            elif field == "manager_employee_id" and value == job.employee_id:
                raise ValidationError("直属上级不能是员工本人。")
            elif field == "manager_employee_id" and value is not None:
                _lock_employee(value)
            elif field in ("job_title", "grade_code") and value is not None:
                if not isinstance(value, str):
                    raise ValidationError("职务和职级须填写文本。")
                value = value.strip() or None
            setattr(current, field, value)
        current.updated_by_id = actor_id
        current.full_clean()
        current.save(update_fields=[*(key for key in ASSIGNMENT_PROFILE if key in data), "updated_by", "updated_at"])
    if set(PROBATION_PROFILE).intersection(data):
        end = job.probation_ends_on
        if "probation_ends_on" in data and (end := data["probation_ends_on"]) is not None:
            try:
                end = date.fromisoformat(end)
            except (TypeError, ValueError) as exc:
                raise ValidationError("请选择有效的预计试用结束日。") from exc
        record_probation_plan(employment_id=job.pk, probation_months=data.get("probation_months", job.probation_months),
                              probation_ends_on=end, actor_id=actor_id)
    contacts = None
    if set(CONTACT_PROFILE).intersection(data):
        # 同一密文内可能含本次未获准编辑的其他字段。在员工锁内合并，保留未提交值。
        contacts = read_employee_contacts(job.employee_id)
        contacts.update({key: data[key] for key in CONTACT_PROFILE if key in data})
    if "full_name" in data and (not isinstance(data["full_name"], str) or not data["full_name"].strip()):
        raise ValidationError("请填写姓名。")
    if "identity_number" in data or "identity_type_code" in data:
        if not data.get("identity_number") or not data.get("identity_type_code"):
            raise ValidationError("登记或更换证件时请同时填写证件类型和号码。")
    update_employee_profile(employee_id=job.employee_id, full_name=data.get("full_name"), contacts=contacts,
                            identity_type_code=data.get("identity_type_code"), identity_number=data.get("identity_number"),
                            actor_id=actor_id)
