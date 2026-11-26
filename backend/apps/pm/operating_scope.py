"""PM-06 经营原单的只读本人范围。排班、员工账号及来源场次全部由服务端解析。"""

from dataclasses import replace
from operator import attrgetter

from django.db.models import Q
from apps.pm.models import ShiftParticipant
from apps.rbac.services.declarations import Ownership


def scheduled_view(resource, shift_field, roles):
    """列表以班次子查询过滤，多人同班或同人多岗时同一原单只出现一次。"""

    def records(user_id):
        shifts = ShiftParticipant.objects.filter(employee__account_id=user_id, role_code__in=roles).values(
            "shift_id"
        )
        return Q(**{shift_field + "__in": shifts})

    return related_view(resource, records)


def related_view(resource, condition):
    return replace(
        resource,
        scopes=resource.scopes | {"SELF"},
        ownership_key="pm." + resource.key + ".operating_view.v2",
        adapter=replace(resource.adapter, self_view_filter=condition),
    )


def live_view(resource):
    """场控看明确挂到本人排班的场次与区间，主播只看自己的参与和业绩原单。"""
    paths = {
        "live_session": ("", "planned_shift_id"),
        "live_interval": ("session.", "session__planned_shift_id"),
        "participant": ("session.", None),
        "attribution": ("live_participant.session.", None),
    }
    prefix, shift_field = paths[resource.key]
    # 已确认实播采用当时项目版本的部门。未确认原单继续使用工作台原有部门范围。
    source_path = prefix + "project_version.department_id"
    lookup = source_path.replace(".", "__")
    adapter = resource.adapter

    def department(row):
        if row.status_code == "CONFIRMED":
            return Ownership(department_id=attrgetter(source_path)(row))
        return adapter.object_context(row)

    def departments(ids):
        return Q(status_code="CONFIRMED", **{lookup + "__in": ids}) | (
            ~Q(status_code="CONFIRMED") & adapter.department_filter(ids)
        )

    scoped = replace(
        resource, adapter=replace(adapter, object_context=department, department_filter=departments)
    )
    if shift_field:
        return scheduled_view(scoped, shift_field, ("CONTROL",))
    person = "live_participant__" if resource.key == "attribution" else ""
    return related_view(
        scoped, lambda user_id: Q(**{person + "employee__account_id": user_id, person + "role_code": "HOST"})
    )
