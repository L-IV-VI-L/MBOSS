import os
from django.core.exceptions import ImproperlyConfigured
from .base import *  # noqa: F403
from config.env import absolute_path, required

# 生产配置只读取服务进程环境，绝不隐式使用本地 .env。
DEBUG = False
ALLOWED_HOSTS = [host.strip() for host in required("DJANGO_ALLOWED_HOSTS").split(",") if host.strip()]
if not ALLOWED_HOSTS or "*" in ALLOWED_HOSTS:
    raise ImproperlyConfigured("Production requires explicit DJANGO_ALLOWED_HOSTS")
if len(SECRET_KEY) < 50 or len(set(SECRET_KEY)) < 5 or SECRET_KEY.startswith("django-insecure-"):
    raise ImproperlyConfigured("Production requires a strong DJANGO_SECRET_KEY")
MBOSS_RUNTIME_ROOT = absolute_path("MBOSS_RUNTIME_ROOT", required("MBOSS_RUNTIME_ROOT"))
MEDIA_ROOT = MBOSS_RUNTIME_ROOT / "uploads"
MBOSS_EXPORT_ROOT = MBOSS_RUNTIME_ROOT / "exports"
MBOSS_LOG_ROOT = MBOSS_RUNTIME_ROOT / "logs"
STATIC_ROOT = MBOSS_RUNTIME_ROOT / "static"
SESSION_COOKIE_SECURE = True
CSRF_COOKIE_SECURE = True
SECURE_CONTENT_TYPE_NOSNIFF = True
X_FRAME_OPTIONS = "DENY"
# HTTPS 终止位置尚待服务器部署方案确认，不预设代理信任头。
