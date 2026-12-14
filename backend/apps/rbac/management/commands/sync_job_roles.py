"""部署前预检和显式安装岗位，不接收账号、环境数据或自定义授权文件。"""

from django.core.exceptions import ValidationError
from django.core.management.base import BaseCommand, CommandError
from django.db import DatabaseError

from apps.rbac.services.declarations import CatalogError
from apps.rbac.services.job_provisioning import sync_job_roles
from apps.rbac.services.job_roles import JOBS


class Command(BaseCommand):
    """在目标库发布模块目录后执行，默认只读。"""

    help = "核验内置岗位及三个系统全功能角色。指定 --apply 时只补缺失项，不修改已有角色或分配账号。"

    def add_arguments(self, parser):
        parser.add_argument("--apply", action="store_true", help="使用控制锁和单个事务创建缺失的岗位。")

    def handle(self, *args, **options):
        try:
            missing = sync_job_roles(apply=options["apply"])
        except CatalogError as error:
            raise CommandError(str(error)) from error
        except (DatabaseError, ValidationError) as error:
            raise CommandError("岗位核验失败，未提交变更。请检查数据库迁移及权限目录。") from error
        label = "新增" if options["apply"] else "待新增"
        for job in JOBS:
            self.stdout.write(f"{label if job.code in missing else '已一致'}  {job.name}  {job.code}")
        self.stdout.write(f"{label} {len(missing)}，已一致 {len(JOBS) - len(missing)}，分配账号 0。")
