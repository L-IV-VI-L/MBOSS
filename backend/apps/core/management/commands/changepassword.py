"""阻止框架命令绕过本项目凭证版本、强制改密及审计。"""

from django.core.management.base import BaseCommand, CommandError


class Command(BaseCommand):
    """普通账号使用受保护重置接口，紧急超级账号使用恢复命令。"""

    def handle(self, *args, **options):
        raise CommandError("请使用受保护密码重置接口；紧急超级账号使用 bootstrap_admin --recover。")
