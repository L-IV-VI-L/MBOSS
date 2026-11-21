"""显式发布工作台目录、受保护全权角色及超级账号成员。"""

from django.core.exceptions import ValidationError
from django.core.management.base import BaseCommand, CommandError
from django.db import DatabaseError

from apps.rbac.services.catalog import synchronize_catalog
from apps.rbac.services.declarations import CatalogError
from apps.rbac.services.registry import get_catalog


class Command(BaseCommand):
    help = "校验工作台声明；--apply 发布专用角色，--enable 同时启用业务模块及审计。"

    def add_arguments(self, parser):
        parser.add_argument("--apply", action="store_true")
        parser.add_argument("--enable", action="store_true")

    def handle(self, *args, **options):
        if options["enable"] and not options["apply"]:
            raise CommandError("--enable 需要同时指定 --apply。")
        try:
            catalog = get_catalog()
            if options["apply"]:
                synchronize_catalog(catalog, publish_workbench=True, enable_workbench=options["enable"])
                self.stdout.write(self.style.SUCCESS("工作台权限目录、全权角色和成员已同步。"))
            else:
                self.stdout.write(f"声明已校验，共 {len(catalog.modules)} 个模块。")
        except (CatalogError, ValidationError, DatabaseError) as error:
            raise CommandError("工作台发布失败，请核对目录兼容性及数据库迁移。") from error
