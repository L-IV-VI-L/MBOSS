"""按最后活动时间清理个人会话，默认仅统计。"""
import os
from datetime import timedelta
from django.core.management.base import BaseCommand, CommandError
from django.db import transaction
from django.utils import timezone
from apps.assistant.models import Thread
from apps.rbac.services.control import control_transaction


class Command(BaseCommand):
    help = "按保留天数统计过期个人会话，显式指定 --apply 才删除。"

    def add_arguments(self, parser):
        parser.add_argument("--days", type=int)
        parser.add_argument("--apply", action="store_true")

    def handle(self, *args, **options):
        days = options["days"] if options["days"] is not None else os.getenv("MBOSS_ASSISTANT_RETENTION_DAYS")
        try:
            days = int(days)
            if days < 1:
                raise ValueError
            cutoff = timezone.now() - timedelta(days=days)
        except (ValueError, TypeError, OverflowError) as exc:
            raise CommandError("请用 --days 或 MBOSS_ASSISTANT_RETENTION_DAYS 指定有效的正整数天数。") from exc
        stale = Thread.objects.filter(updated_at__lt=cutoff)
        if not options["apply"]:
            self.stdout.write(f"预览：{stale.count()} 个过期会话。")
            return
        count = 0
        while True:
            with transaction.atomic(), control_transaction():
                ids = list(stale.select_for_update().order_by("pk").values_list("pk", flat=True)[:200])
                if not ids:
                    break
                _, rows = stale.filter(pk__in=ids).delete()
                count += rows.get(Thread._meta.label, 0)
        self.stdout.write(f"已清理 {count} 个过期会话。")
