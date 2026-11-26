"""同一项目的转部门办理串行执行，项目历史事实继续引用原来采用的快照。"""

from datetime import datetime, time

from django.core.exceptions import ValidationError
from django.db import transaction
from django.db.models import Q
from django.utils import timezone
from apps.org.models import Department
from apps.pm.models import (
    Project,
    ProjectDepartmentTransfer,
    ProjectVersion,
    ScheduleRelease,
    SettlementFeedback,
)
from apps.rbac.services.declarations import Ownership
from apps.rbac.services.policy import PolicyDenied
from .health_review import actor_memberships
from .operations import _required_text

Status = ProjectDepartmentTransfer.Status
OPEN = (Status.PENDING, Status.APPROVED)


def _lock_project(pk):
    return Project.objects.select_for_update().select_related("department").get(pk=pk)


def transfer_date(project, day):
    if (
        project.status_code != Project.Status.ONGOING
        or day < project.starts_on
        or (project.ends_on and day > project.ends_on)
    ):
        raise ValidationError("转部门日期须在存续项目的有效期内。")


@transaction.atomic
def propose_transfer(*, policy, project_id, target, effective_on, reason, expected_revision, request_key):
    project = _lock_project(project_id)
    actor = policy.current_user()
    member = actor_memberships(project, actor.pk, timezone.localdate()).get("MANAGER")
    if not member:
        raise PolicyDenied("scope")
    reason = _required_text(reason, "转部门原因", 4000)
    previous = (
        ProjectDepartmentTransfer.objects.filter(request_key=request_key)
        .select_related("source_version")
        .first()
    )
    if previous:
        if (
            previous.project_id,
            previous.submitted_by_id,
            previous.to_department_id,
            previous.effective_on,
            previous.reason,
            previous.source_version.revision_no,
        ) == (project.pk, actor.pk, target.pk, effective_on, reason, expected_revision):
            return previous
        raise ValidationError("提交标识已用于另一份提报。")
    if not target.is_active or target.pk == project.department_id:
        raise ValidationError("请选择当前所属部门以外的有效部门。")
    transfer_date(project, effective_on)
    if expected_revision != project.current_revision_no:
        raise ValidationError("项目已变更，请刷新后重新提报。")
    if project.department_transfers.filter(status_code__in=OPEN).exists():
        raise ValidationError("该项目已有待复核或待生效的转部门记录。")
    return project.department_transfers.create(
        from_department_id=project.department_id,
        to_department=target,
        submit_member=member,
        submitted_by=actor,
        effective_on=effective_on,
        reason=reason,
        request_key=request_key,
        source_version=project.versions.get(revision_no=expected_revision),
    )


def require_reviewer(policy, transfer, action):
    """复核人须对两个实际部门分别有本动作及所需字段权限。目标来自已锁定的提报单。"""
    actor = policy.current_user()
    if transfer.submitted_by_id == actor.pk or transfer.submit_member.employee.account_id == actor.pk:
        raise PolicyDenied("scope")
    fields = ["transfer_id"] if action == "approve_transfer" else ["transfer_id", "transfer_review_note"]
    for department in (transfer.from_department_id, transfer.to_department_id):
        target = Ownership(department_id=department)
        policy.require_write_fields("pm.project", action, target, fields)


def _timeline(project, item):
    """找出指定日到当前版本的连续属性区间。旧事实可以继续用主键读取当初的属性版本。"""
    boundary = datetime.combine(item.effective_on, time.min, tzinfo=timezone.get_default_timezone())
    versions = list(
        ProjectVersion.timeline.select_for_update()
        .filter(project=project)
        .filter(Q(effective_to_at__isnull=True) | Q(effective_to_at__gt=boundary))
        .order_by("effective_from_at", "revision_no")
    )
    if (
        not versions
        or versions[-1].revision_no != project.current_revision_no
        or versions[-1].effective_to_at is not None
    ):
        raise ValidationError("缺少连续的项目版本，请核对项目档案。")
    if (
        versions[0].effective_from_at > boundary
        and timezone.localdate(versions[0].effective_from_at) != project.starts_on
    ):
        raise ValidationError("指定日期缺少原部门的有效项目版本。")
    if any(row.department_id != item.from_department_id for row in versions):
        raise ValidationError("指定日期跨越另一次部门变更，请核对转出部门和日期。")
    if any(before.effective_to_at != after.effective_from_at for before, after in zip(versions, versions[1:])):
        raise ValidationError("项目版本日期有缺口或重叠，请核对后再办理。")
    return boundary, versions


def _apply(project, item, when):
    transfer_date(project, item.effective_on)
    if (
        project.department_id != item.from_department_id
        or not Department.objects.filter(pk=item.to_department_id, is_active=True).exists()
    ):
        raise ValidationError("转出部门已变化或转入部门已停用。")
    boundary, versions = _timeline(project, item)
    # 早期发布记录尚无部门列，在改动主档之前保存上一次实际可见的部门。
    SettlementFeedback.objects.filter(
        project=project, status_code="CONFIRMED", confirmed_department_id__isnull=True
    ).update(confirmed_department_id=project.department_id)
    ScheduleRelease.objects.filter(
        project=project, published_at__isnull=False, published_department_id__isnull=True
    ).update(published_department_id=project.department_id)
    number = project.current_revision_no
    first = None
    for old in versions:
        start, stop = max(boundary, old.effective_from_at), old.effective_to_at
        if old.effective_from_at < start:
            ProjectVersion.objects.filter(pk=old.pk).update(effective_to_at=start)
        else:
            ProjectVersion.objects.filter(pk=old.pk).update(superseded_for_attribution=True)
        number += 1
        new = ProjectVersion.objects.create(
            project=project,
            revision_no=number,
            effective_from_at=start,
            effective_to_at=stop,
            department=item.to_department,
            department_name_snapshot=item.to_department.name,
            project_name_snapshot=old.project_name_snapshot,
            project_status_code=old.project_status_code,
            health_code=old.health_code,
            grade_code=old.grade_code,
            assessment_note=old.assessment_note,
            change_reason=item.reason if first is None else old.change_reason,
            recorded_at=when,
            created_by_id=item.reviewed_by_id,
        )
        if first is None:
            first = new
    project.department_id, project.current_revision_no = item.to_department_id, number
    project.updated_by_id = item.reviewed_by_id
    project.save(update_fields=("department", "current_revision_no", "updated_by", "updated_at"))
    item.status_code, item.applied_at, item.applied_version = Status.APPLIED, when, first


@transaction.atomic
def review_transfer(*, policy, project_id, transfer_id, approve, note=""):
    project = _lock_project(project_id)
    item = (
        project.department_transfers.select_related("submit_member__employee", "to_department")
        .filter(pk=transfer_id)
        .first()
    )
    if item is None:
        raise PolicyDenied("scope")
    require_reviewer(policy, item, "approve_transfer" if approve else "reject_transfer")
    actor = policy.current_user()
    note = "" if approve else _required_text(note, "驳回原因", 4000)
    if item.status_code != Status.PENDING:
        if (
            item.reviewed_by_id == actor.pk
            and item.review_note == note
            and (
                item.status_code in (Status.APPROVED, Status.APPLIED)
                if approve
                else item.status_code == Status.REJECTED
            )
        ):
            return item
        raise ValidationError("转部门提报已处理，请刷新。")
    when = timezone.now()
    item.reviewed_by, item.reviewed_at, item.review_note = actor, when, note
    item.status_code = Status.APPROVED if approve else Status.REJECTED
    if approve:
        transfer_date(project, item.effective_on)
        if project.department_id != item.from_department_id or not item.to_department.is_active:
            raise ValidationError("转出或转入部门已变化，请驳回后重新提报。")
        if item.effective_on <= timezone.localdate(when):
            _apply(project, item, when)
    item.save()
    return item


@transaction.atomic
def apply_project_due(project_id, when=None):
    """先锁品牌再读取指令。并发查询、服务重启及重复执行均只生效一次。"""
    when = when or timezone.now()
    project = _lock_project(project_id)
    item = (
        project.department_transfers.select_related("to_department")
        .filter(status_code=Status.APPROVED, effective_on__lte=timezone.localdate(when))
        .first()
    )
    if not item:
        return
    try:
        with transaction.atomic():
            _apply(project, item, when)
    except ValidationError as error:
        # 已批准后项目可能结束或目标部门停用。保留变动原因，可另行提报。
        item.status_code, item.lapse_reason = Status.LAPSED, " ".join(error.messages)
    item.save()


def apply_due_transfers():
    """启动后及每次正式业务访问前补办已到期批准单，停机跨日也可恢复。"""
    now = timezone.now()
    due = ProjectDepartmentTransfer.objects.filter(
        status_code=Status.APPROVED, effective_on__lte=timezone.localdate(now)
    )
    for pk in due.order_by("project_id").values_list("project_id", flat=True).distinct():
        apply_project_due(pk, now)
