"""组装正式业务表单的权限声明。业务模块显式给出字段、受支持的部门归属和路由。"""

from operator import attrgetter

from django.db.models import Q

from .declarations import ActionSpec, FieldClass, FieldSpec, MenuSpec, Ownership, OwnershipAdapter, ResourceSpec


def form_resource(key, name, model, path, fields, *, department_path=None, writable=(), masked=(), extra_actions=()):
    """可写字段均受控；创建时只信任服务端校验关联后传入的 Ownership。"""
    actions = (ActionSpec("view", "查看"),)
    if writable:
        actions += (ActionSpec("create", "新增", allows_write=True),)
    if department_path:
        lookup = department_path.replace(".", "__") + "__in"
        adapter = OwnershipAdapter(
            lambda row: Ownership(department_id=attrgetter(department_path)(row)),
            lambda target: target["ownership"], department_filter=lambda ids: Q(**{lookup: ids}),
            query_model=model,
        )
        scopes = frozenset({"ALL", "DEPT", "DEPT_AND_CHILD", "CUSTOM"})
    else:
        adapter = OwnershipAdapter(lambda row: Ownership(), lambda target: Ownership(), query_model=model)
        scopes = frozenset({"ALL"})
    return ResourceSpec(
        key=key, name=name, ownership_key=f"{model._meta.db_table}.{department_path or 'global'}.v1",
        adapter=adapter, scopes=scopes, actions=actions + extra_actions,
        fields=tuple(FieldSpec(field, label, FieldClass.PUBLIC if field == "id" else FieldClass.CONTROLLED,
                               writable=field in writable, masker=_mask if field in masked else None)
                     for field, label in fields.items()),
        menus=(MenuSpec("manage", name, path=path),),
    )


def _mask(value):
    return "***" if value is not None else None
