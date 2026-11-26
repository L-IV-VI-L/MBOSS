"""项目负责人提报健康灯；本项目当前的另一位部门经理确认后生成正式项目版本。"""
from django.core.exceptions import ValidationError
from django.db import transaction
from django.db.models import Q
from django.utils import timezone
from apps.hr.models import Employment, RecordStatus
from apps.rbac.services.policy import PolicyDenied
from ..models import ConfirmationStatus, HealthCode, ProjectHealthRequest
from .operations import _project_lock, _required_text
from .project_lifecycle import _available_day, _current_version, revise_project


def actor_memberships(project, account_id, day):
    """取今天仍在任用中、且登录账号已绑定的项目级角色。角色结束日排他，离职日含当日。"""
    employees = Employment.objects.filter(employee__account_id=account_id, status_code=RecordStatus.CONFIRMED,
                                          hired_on__lte=day).filter(Q(left_on__isnull=True) | Q(left_on__gte=day))
    members = project.members.filter(employee_id__in=employees.values("employee_id"), project_room__isnull=True,
                                     role_code__in=("PROJECT_LEAD", "MANAGER"), valid_from__lte=day,
                                     status_code=ConfirmationStatus.CONFIRMED)
    return {member.role_code: member for member in members.filter(Q(valid_to__isnull=True) | Q(valid_to__gt=day))
            .order_by("valid_from", "pk")}


def eligible_reviewer(member, account_id, pending):
    """换绑账号或同人兼任负责人、部门经理，都不得复核自己的提报。"""
    return (member is not None and pending is not None and pending.submitted_by_id != account_id
            and pending.submit_member.employee_id != member.employee_id)


@transaction.atomic
def propose_health(*, project_id, actor_id, proposed_code, reason, expected_revision, request_key):
    project = _project_lock(project_id)
    day = timezone.localdate()
    member = actor_memberships(project, actor_id, day).get("PROJECT_LEAD")
    if member is None:
        raise PolicyDenied("scope")
    reason = _required_text(reason, "提报原因", 4000)
    if proposed_code not in HealthCode.values:
        raise ValidationError("请选择绿灯、黄灯或红灯。")
    previous = ProjectHealthRequest.objects.filter(request_key=request_key).select_related("source_version").first()
    if previous:
        if (previous.project_id, previous.submitted_by_id, previous.proposed_code, previous.reason,
                previous.source_version.revision_no) == (project.pk, actor_id, proposed_code, reason, expected_revision):
            return previous
        raise ValidationError("本次提交标识已使用，请核对提报内容。")
    _available_day(project, day)
    version = _current_version(project, expected_revision)
    if project.health_code == proposed_code:
        raise ValidationError("所选灯色已生效。")
    if project.health_requests.filter(status_code=ProjectHealthRequest.Status.PENDING).exists():
        raise ValidationError("本项目已有待复核提报，请先处理原提报。")
    return ProjectHealthRequest.objects.create(project=project, source_version=version, proposed_code=proposed_code,
        reason=reason, submitted_by_id=actor_id, submit_member=member, request_key=request_key)


@transaction.atomic
def review_health(*, project_id, actor_id, request_id, approve, note=""):
    project = _project_lock(project_id)
    when = timezone.now()
    day = timezone.localdate(when)
    member = actor_memberships(project, actor_id, day).get("MANAGER")
    item = project.health_requests.select_related("submit_member", "source_version").filter(pk=request_id).first()
    if not eligible_reviewer(member, actor_id, item):
        raise PolicyDenied("scope")
    target = ProjectHealthRequest.Status.APPROVED if approve else ProjectHealthRequest.Status.REJECTED
    note = "" if approve else _required_text(note, "驳回原因", 4000)
    if item.status_code != ProjectHealthRequest.Status.PENDING:
        if item.status_code == target and item.reviewed_by_id == actor_id and item.review_note == note:
            return item
        raise ValidationError("这份提报已处理，请刷新后核对结果。")
    if approve:
        _available_day(project, day)
        if (project.health_code, project.department_id) != (item.source_version.health_code, item.source_version.department_id):
            raise ValidationError("项目健康度或所属部门已变化，请驳回后重新提报。")
        item.applied_version = revise_project(project_id=project.pk, expected_revision_no=project.current_revision_no,
            effective_at=when, change_reason=item.reason, health_code=item.proposed_code, actor_id=actor_id)
    item.status_code, item.reviewed_by_id, item.review_member = target, actor_id, member
    item.reviewed_at, item.review_note = when, note
    item.save(update_fields=("status_code", "reviewed_by", "review_member", "reviewed_at", "review_note", "applied_version", "updated_at"))
    return item
