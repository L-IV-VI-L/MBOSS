"""工作台的误建清理与生效期调整。调用方先按对象授权并开启写事务。"""
from django.core.exceptions import ValidationError
from django.db.models import Q
from django.utils import timezone

from apps.pm.models import Client, ConfirmationStatus, LiveParticipant, LiveRoom, ProjectMember, Shift, ShiftParticipant
from .operations import _project_lock, _required_text, record_project_member
from .project_lifecycle import _active, _available_day, _cut_relation, _cut_room, _midnight, replace_project_rooms


def referenced(record):
    """核对所有已建模的反向外键，包含没有公开反查名的历史与跨模块引用。"""
    for relation in record._meta.get_fields(include_hidden=True):
        if relation.auto_created and (relation.one_to_many or relation.one_to_one):
            if relation.related_model._base_manager.filter(**{relation.field.attname:record.pk}).exists():
                return True
    return False


def catalog_change(row, action, data, actor_id):
    if action == "delete":
        if referenced(row):
            raise ValidationError("已有业务记录引用此档案。")
        key = row.pk
        row.delete()
        row.pk = key  # 供同一事务的审计保留原档案编号。
        return
    fields = []
    if action == "edit":
        for field in data:
            value = data[field]
            if value is not None and not isinstance(value, str):
                raise ValidationError("名称须为文本。")
            if field == "name":
                value = _required_text(value, field, row._meta.get_field(field).max_length)
            else:
                value = (value or "").strip() or None
            setattr(row, field, value)
            fields.append(field)
    elif isinstance(row, Client):
        row.status_code = Client.Status.ACTIVE if action == "enable" else Client.Status.INACTIVE
        fields.append("status_code")
    else:
        if action == "disable" and row.project_links.filter(status_code=ConfirmationStatus.CONFIRMED).filter(
            Q(valid_to__isnull=True) | Q(valid_to__gt=timezone.localdate())
        ).exists():
            raise ValidationError("请先结束或更换仍有效的房间绑定。")
        row.is_active = action == "enable"
        fields.append("is_active")
    row.updated_by_id = actor_id
    row.full_clean()
    row.save(update_fields=[*fields, "updated_by", "updated_at"])


def room_change(row, effective_on, reason, new_room, actor_id):
    """替换选中的一个房间，其他房间继续沿用，排他截止日与原换房服务一致。"""
    project = _project_lock(row.project_id)
    _available_day(project, effective_on)
    active = _active(project.room_links, effective_on)
    if not active.filter(pk=row.pk).exists():
        raise ValidationError("绑定在所选日期已失效。")
    if new_room is None:
        _cut_room(row, effective_on, reason, actor_id)
    else:
        if active.filter(room_id=new_room).exists():
            raise ValidationError("所选房间已绑定本项目。")
        remaining = list(active.exclude(pk=row.pk).values_list("room_id", flat=True))
        replace_project_rooms(project_id=project.pk, effective_on=effective_on, room_ids=[*remaining,new_room],
                              change_reason=reason, actor_id=actor_id)


def member_change(row, effective_on, reason, employee_id, role_code, actor_id):
    """结束原角色并按需建立后继。边界后的已计划班次和实播需要先复核。"""
    project = _project_lock(row.project_id)
    _available_day(project, effective_on)
    if not _active(ProjectMember.objects.filter(pk=row.pk), effective_on).exists():
        raise ValidationError("成员关系在该日不生效。")
    if employee_id is not None and row.project_room_id is None and row.role_code == "PROJECT_MANAGER" and role_code != "PROJECT_MANAGER":
        raise ValidationError("更换项目经理时须保留项目经理岗位。")
    if (employee_id, role_code) == (row.employee_id, row.role_code):
        raise ValidationError("请选择新的员工或角色。")
    boundary = _midnight(effective_on)
    if ShiftParticipant.objects.filter(member=row, shift__planned_end_at__gt=boundary).exclude(
        shift__status_code=Shift.Status.CANCELLED
    ).exists() or LiveParticipant.objects.filter(member=row).exclude(status_code=ConfirmationStatus.VOID).filter(
        Q(left_at__isnull=True) | Q(left_at__gt=boundary)
    ).exists():
        raise ValidationError("生效日之后仍有排班或实播。")
    previous_end = row.valid_to
    _cut_relation(row,effective_on,reason,actor_id,reason_field="exit_reason")
    if employee_id is not None:
        record_project_member(project_id=project.pk, project_room_id=row.project_room_id, employee_id=employee_id,
                              role_code=role_code, valid_from=effective_on, valid_to=previous_end, actor_id=actor_id)
