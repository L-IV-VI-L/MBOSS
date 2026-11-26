"""项目经理按项目分管，项目负责人（PM）的人选来自同日生效的建档名单。"""

from django.core.exceptions import ValidationError
from django.db.models import Q
from apps.pm.models import ConfirmationStatus, ProjectMember

MANAGER = "PROJECT_MANAGER"
LEAD = "PROJECT_LEAD"


def overlapping_roles(project, start, stop=None):
    rows = ProjectMember.objects.filter(
        project=project,
        project_room__isnull=True,
        role_code__in=(MANAGER, LEAD),
        status_code=ConfirmationStatus.CONFIRMED,
    ).filter(Q(valid_to__isnull=True) | Q(valid_to__gt=start))
    return rows.filter(valid_from__lt=stop) if stop else rows


def check_manager(project, employee_id, start, stop):
    """同项目同期间只使用一位分管经理。员工不能在该项目同时充当自己的上级。"""
    rows = overlapping_roles(project, start, stop)
    if rows.filter(role_code=MANAGER).exists():
        raise ValidationError("该期间已有项目经理，请从原经理的记录办理更换。")
    if rows.filter(role_code=LEAD, employee_id=employee_id).exists():
        raise ValidationError("项目经理与本项目的负责人（PM）须为不同人员。")


def check_lead(project, employee_id, start, stop):
    if overlapping_roles(project, start, stop).filter(role_code=MANAGER, employee_id=employee_id).exists():
        raise ValidationError("所选人员在该期间已任本项目的项目经理。")
