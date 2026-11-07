"""禁止框架默认创建流程绕过本项目控制面事务和审计。"""

from django.core.management.base import BaseCommand, CommandError


class Command(BaseCommand):
    """同名覆盖 Django 命令，只提供受控维护入口的指引。"""

    def handle(self, *args, **options):
        raise CommandError("请使用 bootstrap_admin 受控初始化或恢复超级账号。")
