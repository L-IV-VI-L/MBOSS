"""校验可信模块声明；仅在显式 --apply 时写入目录，不执行数据库迁移。"""

from django.core.exceptions import ValidationError
from django.core.management.base import BaseCommand, CommandError
from django.db import DatabaseError

from apps.infra.services.control_audit import record_control_failure
from apps.rbac.services.catalog import synchronize_catalog
from apps.rbac.services.declarations import CatalogError
from apps.rbac.services.registry import get_catalog


class Command(BaseCommand):
    """部署维护入口；默认模式允许在尚未建表的环境中检查声明。"""

    help = "检查模块权限声明；--apply 显式发布目录，默认不访问数据库。"
    requires_system_checks = []
    requires_migrations_checks = False

    def add_arguments(self, parser):
        """不接受客户端或命令行任意导入路径，配置由版本管理维护。"""
        parser.add_argument("--apply", action="store_true", help="将完整声明同步到已迁移数据库。")

    def handle(self, *args, **options):
        """先完整校验，再按显式参数发布；错误不打印声明全文或数据库详情。"""
        try:
            catalog = get_catalog()
        except CatalogError as error:
            if options["apply"]:
                record_control_failure("catalog.sync", "invalid")
            raise CommandError(str(error)) from error
        if not options["apply"]:
            self.stdout.write(f"声明校验通过：{len(catalog.modules)} 个模块、{len(catalog.resources)} 个资源；未访问数据库。")
            return
        try:
            result = synchronize_catalog(catalog)
        except CatalogError as error:
            raise CommandError(str(error)) from error
        except (ValidationError, DatabaseError) as error:
            raise CommandError("目录同步失败且已回滚；请核对目标数据库迁移和声明兼容性。") from error
        self.stdout.write(self.style.SUCCESS(
            f"同步完成：新增 {result.created}、更新 {result.updated}、未变 {result.unchanged}。已发布工作台会同步其专用角色，模块启停由控制面管理。"
        ))
