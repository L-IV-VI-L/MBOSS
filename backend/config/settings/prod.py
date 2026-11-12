"""生产配置仅取进程环境；HTTPS 前置入口、回环 Waitress 和独立运行目录。"""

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
MBOSS_PRIVATE_FILE_ROOT = MEDIA_ROOT / "private-files"
SESSION_COOKIE_SECURE = True
CSRF_COOKIE_SECURE = True
SECURE_CONTENT_TYPE_NOSNIFF = True
X_FRAME_OPTIONS = "DENY"
# 首版进程只接受本机 HTTPS 前置入口；不信任 X-Forwarded-* 或 Forwarded。
SECURE_SSL_REDIRECT = True
SECURE_HSTS_SECONDS = 3600
SECURE_HSTS_INCLUDE_SUBDOMAINS = False
SECURE_HSTS_PRELOAD = False
LOGGING = {
    "version": 1,
    "disable_existing_loggers": False,
    "formatters": {"safe": {"()": "config.logging.OperationalFormatter"}},
    "handlers": {
        "console": {"class": "logging.StreamHandler", "formatter": "safe"},
        "file": {"class": "logging.handlers.RotatingFileHandler", "formatter": "safe",
                 "filename": str(MBOSS_LOG_ROOT / "application.log"), "maxBytes": 5 * 1024 * 1024,
                 "backupCount": 5, "encoding": "utf-8", "delay": True},
    },
    # 日志轮转限定单服务进程，不支持多个进程同时写此文件。
    "root": {"handlers": ["console", "file"], "level": "INFO"},
    "loggers": {"django.server": {"handlers": ["console", "file"], "level": "INFO", "propagate": False}},
}
