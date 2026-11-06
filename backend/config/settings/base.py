import os
from pathlib import Path
from config.env import absolute_path, required

BACKEND_DIR = Path(__file__).resolve().parents[2]
PROJECT_DIR = BACKEND_DIR.parent
SECRET_KEY = required("DJANGO_SECRET_KEY")
DEBUG = False
ALLOWED_HOSTS = []
INSTALLED_APPS = [
    "django.contrib.contenttypes",
    "django.contrib.auth",
    "rest_framework",
    "apps.core.apps.CoreConfig",
    "apps.org.apps.OrgConfig",
    "apps.rbac.apps.RbacConfig",
    "apps.infra.apps.InfraConfig",
]
# 自定义用户模型先于首次迁移配置；登录与策略引擎仍后置。
AUTH_USER_MODEL = "core.User"
AUTHENTICATION_BACKENDS = []
MIDDLEWARE = [
    "django.middleware.security.SecurityMiddleware",
    "django.middleware.common.CommonMiddleware",
    "django.middleware.csrf.CsrfViewMiddleware",
    "django.middleware.clickjacking.XFrameOptionsMiddleware",
]
ROOT_URLCONF = "config.urls"
WSGI_APPLICATION = "config.wsgi.application"
ASGI_APPLICATION = "config.asgi.application"
DATABASES = {
    "default": {
        "ENGINE": "django.db.backends.mysql",
        "NAME": required("DB_NAME"),
        "USER": required("DB_USER"),
        "PASSWORD": required("DB_PASSWORD"),
        "HOST": required("DB_HOST"),
        "PORT": required("DB_PORT"),
        "CONN_MAX_AGE": 0,
        "TEST": {"NAME": os.environ.get("DB_TEST_NAME", "test_mboss_dev")},
        "OPTIONS": {
            "charset": "utf8mb4",
            "connect_timeout": 5,
            "init_command": "SET sql_mode='STRICT_TRANS_TABLES'",
        },
    }
}
DEFAULT_AUTO_FIELD = "django.db.models.BigAutoField"
LANGUAGE_CODE = "zh-hans"
TIME_ZONE = "Asia/Shanghai"
USE_I18N = True
USE_TZ = True
MBOSS_RUNTIME_ROOT = absolute_path("MBOSS_RUNTIME_ROOT", PROJECT_DIR / "var")
MEDIA_ROOT = MBOSS_RUNTIME_ROOT / "uploads"
MBOSS_EXPORT_ROOT = MBOSS_RUNTIME_ROOT / "exports"
MBOSS_LOG_ROOT = MBOSS_RUNTIME_ROOT / "logs"
STATIC_ROOT = MBOSS_RUNTIME_ROOT / "static"
STATIC_URL = "/static/"
# 上传文件不挂公开路由；下载鉴权在 BASE-10 实现。
REST_FRAMEWORK = {
    "DEFAULT_AUTHENTICATION_CLASSES": [],
    "DEFAULT_PERMISSION_CLASSES": ["rest_framework.permissions.IsAuthenticated"],
    "UNAUTHENTICATED_USER": None,
    "COERCE_DECIMAL_TO_STRING": True,
}
LOGGING = {
    "version": 1,
    "disable_existing_loggers": False,
    "handlers": {"console": {"class": "logging.StreamHandler"}},
    "root": {"handlers": ["console"], "level": "INFO"},
}
