import os
from django.core.wsgi import get_wsgi_application

os.environ.setdefault("DJANGO_SETTINGS_MODULE", "config.settings.prod")
application = get_wsgi_application()

# 只在实际 HTTP 服务入口启动月报，迁移、导出及管理命令导入 Django 时不会启动线程。
from apps.finance.services.report_schedule import start
start()
