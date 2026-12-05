"""在 MBOSS Web 服务存续期间按上海自然月出表，服务重启时补齐遗漏月份。"""
from datetime import datetime, time, timedelta
import logging
from threading import Lock, Thread
from time import sleep

from django.db import connections
from django.utils import timezone

from .company_reports import generate_due

_lock = Lock()
_worker = None


def run():
    """每次用线程自己的连接，正常时在月初零点唤醒；临时数据库故障一分钟后重试。"""
    log = logging.getLogger(__name__)
    while True:
        try:
            generate_due()
            now = timezone.localtime()
            following = (now.date().replace(day=28)+timedelta(days=4)).replace(day=1)
            boundary = datetime.combine(following,time.min,tzinfo=timezone.get_default_timezone())
            delay = max(1,min(3600,(boundary-now).total_seconds()))
        except Exception as exc:
            log.error("公司经营月报暂未生成，稍后重试（%s）",type(exc).__name__)
            delay = 60
        finally:
            connections.close_all()
        sleep(delay)


def start():
    """多进程或维护重启重复唤醒时，数据库事务与月份版本唯一约束保证只保存一份。"""
    global _worker
    with _lock:
        if _worker is None or not _worker.is_alive():
            _worker = Thread(target=run,name="mboss-company-reports",daemon=True)
            _worker.start()
