"""可信主机维护入口：隐藏交互输入凭证，不接受命令行密码。"""

import sys
import warnings
from getpass import GetPassWarning, getpass

from django.core.exceptions import ValidationError
from django.core.management.base import BaseCommand, CommandError
from django.db import DatabaseError

from apps.core.services.accounts import initialize_admin
from apps.rbac.services.declarations import CatalogError


class Command(BaseCommand):
    """首次初始化或显式恢复控制面账号，操作会写入目标数据库。"""

    help = "受控初始化超级账号；--recover 显式恢复既有超级账号。"

    def add_arguments(self, parser):
        parser.add_argument("--username", required=True, help="目标登录名。")
        parser.add_argument("--recover", action="store_true", help="恢复既有超级账号，撤销其旧会话。")

    def handle(self, *args, **options):
        if not sys.stdin.isatty():
            raise CommandError("需在支持隐藏输入的交互终端执行，未进行账号操作。")
        try:
            with warnings.catch_warnings():
                # 终端不能隐藏输入时禁止退化为明文输入。
                warnings.simplefilter("error", GetPassWarning)
                password = getpass("设置密码：")
                confirmation = getpass("再次输入：")
        except (EOFError, KeyboardInterrupt, GetPassWarning) as error:
            raise CommandError("未完成隐藏凭证输入，未执行账号操作。") from error
        if password != confirmation:
            raise CommandError("两次输入不一致。")
        try:
            initialize_admin(username=options["username"], password=password, recover=options["recover"])
        except (ValidationError, DatabaseError, CatalogError) as error:
            raise CommandError("账号操作失败；请核对迁移、控制锁、初始化条件和密码强度。") from error
        self.stdout.write("账号操作完成，首次登录必须改密；操作已审计。")
