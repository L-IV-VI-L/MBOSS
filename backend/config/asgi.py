import os
from django.core.asgi import get_asgi_application

os.environ.setdefault("DJANGO_SETTINGS_MODULE", "config.settings.prod")
application = get_asgi_application()

# 与 WSGI 共用同一月初出表任务。任务在独立线程中使用自己的数据库连接。
from apps.finance.services.report_schedule import start
start()
