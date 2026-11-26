"""同一员工在重叠有效期间最多关联十个品牌项目，项目内兼岗不重复计数。"""
from collections import Counter, defaultdict
from datetime import date

from django.core.exceptions import ValidationError
from django.db.models import Q

from apps.pm.models import ConfirmationStatus, Project, ProjectMember


MAX_EMPLOYEE_PROJECTS = 10


class ProjectLimitReached(ValidationError):
    """可向经办人提示业务上限，不返回其他项目的身份或数量。"""


def check_project_capacity(employee_ids, project_id, start, end):
    """各写入口持有对应员工行锁后调用。只检查此次新增覆盖的区间。"""
    if not employee_ids:
        return
    rows = ProjectMember.objects.filter(employee_id__in=employee_ids, status_code=ConfirmationStatus.CONFIRMED)
    rows = rows.filter(Q(valid_to__isnull=True) | Q(valid_to__gt=start))
    rows = rows.filter(Q(project_room__isnull=True) | Q(project_room__status_code=ConfirmationStatus.CONFIRMED))
    rows = rows.exclude(project__status_code=Project.Status.ENDED, project__ends_on__isnull=True)
    if end is not None:
        rows = rows.filter(valid_from__lt=end)
    stop = end.toordinal() if end is not None else date.max.toordinal() + 1
    events = defaultdict(lambda: defaultdict(Counter))
    for person, brand, since, until, opened, closed, joined, left in rows.values_list(
        "employee_id", "project_id", "valid_from", "valid_to", "project__starts_on", "project__ends_on",
        "project_room__valid_from", "project_room__valid_to",
    ):
        first = max(start, since, opened, joined or since).toordinal()
        last = min(stop, until.toordinal() if until else stop, left.toordinal() if left else stop,
                   closed.toordinal() + 1 if closed else stop)
        if first < last:
            events[person][first][brand] += 1
            events[person][last][brand] -= 1
    for changes in events.values():
        active = Counter()
        for boundary in sorted(changes):
            active.update(changes[boundary])
            for brand in changes[boundary]:
                if not active[brand]:
                    del active[brand]
            if boundary < stop and project_id not in active and len(active) >= MAX_EMPLOYEE_PROJECTS:
                raise ProjectLimitReached("同一员工同一时段最多关联 10 个品牌项目。")
