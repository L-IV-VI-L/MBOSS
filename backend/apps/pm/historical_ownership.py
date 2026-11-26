"""已确认单据可继续按原部门查询，旧数据或未确认单据按关联项目的部门授权。"""

from dataclasses import replace
from operator import attrgetter

from django.db.models import Q
from apps.rbac.services.declarations import Ownership


def with_frozen_department(resource, field):
    """对象与列表共用同一逻辑。冻结值优先，缺失的早期记录沿用资源原有范围。"""
    base = resource.adapter
    query_field = field.replace(".", "__")

    def ownership(row):
        try:
            department = attrgetter(field)(row)
        except AttributeError:
            department = None
        return Ownership(department_id=department) if department is not None else base.object_context(row)

    def scope(departments):
        return Q(**{query_field + "__in": departments}) | (
            Q(**{query_field + "__isnull": True}) & base.department_filter(departments)
        )

    return replace(
        resource,
        ownership_key=resource.ownership_key + "." + query_field,
        adapter=replace(base, object_context=ownership, department_filter=scope),
    )
