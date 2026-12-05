"""已发布班次换人。原人员从发布快照识别，候选须覆盖该项目直播间的完整班次。"""
from datetime import timedelta
from operator import itemgetter

from django.core.exceptions import ValidationError
from django.utils import timezone

from apps.rbac.api.business import positive_id
from apps.rbac.services.declarations import Ownership
from apps.rbac.services.policy import PolicyDenied
from .models import Shift
from .services.scheduling import _current_rows, _lock_shift, revise_shift
from .shift_candidates import PERSON_FIELDS, covered_staff, published_crew, require_staff_fields


ACTION = "replace_person"
REQUIRED = ("base_revision_no", "previous_employee_id", "change_reason")
CONTEXT = ("business_date","base_revision_no","project_room_id","planned_start_at","planned_end_at","status_code","pending_change_id")


def can_request(shift):
    return (shift.status_code == Shift.Status.PUBLISHED and shift.pending_change_id is None
            and shift.business_date >= timezone.localdate(timezone=timezone.get_default_timezone())-timedelta(days=3))


def fields_for(policy, shift):
    require_staff_fields(policy)
    policy.require_object("pm.project_room","view",shift.project_room)
    policy.require_object("pm.project","view",shift.project_room.project)
    if shift.project_room.status_code!="CONFIRMED":
        return []
    states = policy.read_fields("pm.shift","view",shift)
    if not all(states.get(key) == "PLAIN" for key in CONTEXT):
        raise PolicyDenied("field")
    writable = set(policy.object_write_fields("pm.shift",ACTION,shift,(*REQUIRED,*PERSON_FIELDS)))
    if not writable.issuperset(REQUIRED):
        raise PolicyDenied("field")
    return [field for field in PERSON_FIELDS if field in writable and states.get(field)=="PLAIN"]


def original_crew(policy, shift):
    if not can_request(shift):
        raise ValidationError("请选择可回改且没有待审申请的已发布班次。")
    fields = fields_for(policy,shift)
    snapshot = shift.release_items.filter(release__status_code="PUBLISHED",shift_revision_no=shift.current_revision_no
        ).order_by("-pk").values_list("published_snapshot",flat=True).first()
    if not snapshot or snapshot.get("project_version_id")!=shift.project_version_id:
        raise ValidationError("当前计划与发布版本无法对应，请刷新后核对。")
    owner = Ownership(department_id=shift.project_version.department_id if shift.project_version_id else None)
    policy.require_object("pm.project","view",owner)
    people = []
    for person in published_crew(policy,owner,snapshot):
        for field in fields:
            if field in person:
                row = {"field":field,"employee_id":person[field]}
                if "full_name" in person:
                    row["full_name"] = person["full_name"]
                people.append(row)
    return people


def check_original(policy, shift, field, old_id):
    if not any(p["field"]==field and p["employee_id"]==old_id for p in original_crew(policy,shift)):
        raise PolicyDenied()


def independent_review(policy,change,preview):
    replacement=change.after_snapshot.get("person_replacement")
    if not replacement:
        return True
    if change.created_by_id==policy.current_user().pk:
        return False
    return all(any(p.get(replacement["field"])==replacement[key] for p in preview[side].get("crew",[]))
               for side,key in (("before","previous_id"),("after","next_id")))


def submit_replacement(policy, shift, data, actor):
    shift = _lock_shift(shift.pk)
    shift.pending_change_id = shift.changes.filter(review_status_code="PENDING").values_list("pk",flat=True).first()
    policy.require_object("pm.shift","view",shift)
    policy.require_write_fields("pm.shift",ACTION,shift,data.keys())
    changed = set(PERSON_FIELDS).intersection(data)
    if len(changed)!=1:
        raise ValidationError("每张换人申请须选定一个原岗位和一名接替人员。")
    field = changed.pop()
    old_id,new_id = positive_id(data["previous_employee_id"]),positive_id(data[field])
    check_original(policy,shift,field,old_id)
    if old_id == new_id:
        raise ValidationError("接替人员与原排班人员相同。")
    role = PERSON_FIELDS[field]
    if not covered_staff(policy,shift.project_room,shift.planned_start_at,shift.planned_end_at,role=role,employee_id=new_id):
        raise PolicyDenied()
    rows = _current_rows(shift)
    for row in rows:
        if (row["employee_id"],row["role_code"])==(old_id,role):
            row.update(employee_id=new_id,member_id=None)
            break
    else:
        raise ValidationError("原班人员已变化，请刷新后重新选择。")
    # 旧计划可能有并列序号，更换工号后仍须保持第一、第二主播的原顺序及份额。
    if rows != sorted(rows,key=itemgetter("display_order","employee_id","role_code")):
        for index,row in enumerate(rows):
            row["display_order"] = index
    return revise_shift(shift_id=shift.pk,base_revision_no=positive_id(data["base_revision_no"]),participants=rows,
        reason=data["change_reason"],actor_id=actor,person_replacement={"field":field,"previous_id":old_id,"next_id":new_id})
