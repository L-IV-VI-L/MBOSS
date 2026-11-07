"""控制面写事务的统一锁入口；不代替发起人授权检查。"""

from contextlib import contextmanager

from django.db import connection, transaction

from apps.rbac.models import Module
from apps.rbac.services.declarations import CONTROL_MODULE, CatalogError


class ControlUnavailable(CatalogError):
    """平台锁未初始化或数据库不支持行锁，拒绝无锁变更。"""


@contextmanager
def control_transaction():
    """在事务内锁定固定平台行，调用方必须在锁内重新检查身份和授权。

    缺失载体时抛出 ControlUnavailable；不在普通写入口自动补建。
    所有后续服务应先取此锁，再按主键顺序锁业务目标。
    """
    if not connection.features.has_select_for_update:
        raise ControlUnavailable("当前数据库不支持控制面所需的行锁。")
    with transaction.atomic():
        try:
            control = Module.objects.select_for_update().get(code=CONTROL_MODULE)
        except Module.DoesNotExist as error:
            raise ControlUnavailable("平台控制锁尚未初始化。") from error
        if control.resources.exists():
            raise ControlUnavailable("保留的控制记录被资源目录占用。")
        yield control
