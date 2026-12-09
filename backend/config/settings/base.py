"""平台公共配置；凭证来自环境，API 默认拒绝，写事务由受控服务管理。"""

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
    # 排在框架 auth 前，确保受控命令覆盖默认 createsuperuser/changepassword。
    "apps.core.apps.CoreConfig",
    "django.contrib.auth",
    "django.contrib.sessions",
    "rest_framework",
    "apps.org.apps.OrgConfig",
    "apps.rbac.apps.RbacConfig",
    "apps.infra.apps.InfraConfig",
    # 业务应用先注册模型和迁移，正式接口仍按准入流程挂载。
    "apps.hr.apps.HrConfig",
    "apps.pm.apps.PmConfig",
    "apps.finance.apps.FinanceConfig",
    "apps.assistant",
]
# 仅启用自定义身份认证后端，框架权限不作为业务授权来源。
AUTH_USER_MODEL = "core.User"
AUTHENTICATION_BACKENDS = ["apps.core.authentication.AccountBackend"]
# 仅配置受版本管理的 ModuleSpec 导入路径；启动时不自动同步、启用或授权。
MBOSS_MODULE_DECLARATIONS = (
    "apps.rbac.declaration.MODULE", "apps.infra.declaration.MODULE",
    "apps.hr.declaration.MODULE", "apps.pm.declaration.MODULE", "apps.finance.declaration.MODULE",
    "apps.assistant.declaration.MODULE",
)
MIDDLEWARE = [
    # 最外层统一 API 错误，包含匿名 CSRF 和开发模式路由失败；不影响非 API 页面。
    "apps.infra.api.protocol.APIResponseMiddleware",
    "django.middleware.security.SecurityMiddleware",
    "django.contrib.sessions.middleware.SessionMiddleware",
    "django.middleware.common.CommonMiddleware",
    "django.middleware.csrf.CsrfViewMiddleware",
    "django.contrib.auth.middleware.AuthenticationMiddleware",
    "apps.core.middleware.AccountSessionMiddleware",
    "apps.pm.transfer_middleware.EffectiveProjectDepartments",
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
        # 关键写服务自行管理 durable 事务，不在请求外围套另一层事务。
        "ATOMIC_REQUESTS": False,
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
# 私有文件仅通过受控下载返回；单请求上限不代表部署层并发/流量限制。
MBOSS_PRIVATE_FILE_ROOT = MEDIA_ROOT / "private-files"
MBOSS_FILE_MAX_BYTES = 10 * 1024 * 1024
MBOSS_FILE_TTL_SECONDS = 7 * 24 * 60 * 60
REST_FRAMEWORK = {
    "EXCEPTION_HANDLER": "apps.infra.api.protocol.exception_handler",
    "DEFAULT_PAGINATION_CLASS": "apps.infra.api.pagination.APIPagination",
    "DEFAULT_RENDERER_CLASSES": ["rest_framework.renderers.JSONRenderer"],
    "DEFAULT_AUTHENTICATION_CLASSES": ["apps.core.authentication.AccountSessionAuthentication"],
    # 只有显式接入统一资源基类的模块继续授权检查，IsAuthenticated 不等于业务权。
    "DEFAULT_PERMISSION_CLASSES": ["apps.core.permissions.DenyUnintegratedBusinessAccess"],
    "UNAUTHENTICATED_USER": None,
    "COERCE_DECIMAL_TO_STRING": True,
}
# 首版同源部署，数据库会话只存身份版本，不存角色快照；有效期固定为八小时。
SESSION_ENGINE = "django.contrib.sessions.backends.db"
SESSION_COOKIE_AGE = 8 * 60 * 60
SESSION_SAVE_EVERY_REQUEST = False
SESSION_COOKIE_HTTPONLY = True
SESSION_COOKIE_SAMESITE = "Lax"
CSRF_COOKIE_HTTPONLY = True
CSRF_COOKIE_SAMESITE = "Lax"
CSRF_FAILURE_VIEW = "apps.core.api.views.csrf_failure"
AUTH_PASSWORD_VALIDATORS = [
    {"NAME": "django.contrib.auth.password_validation.UserAttributeSimilarityValidator", "OPTIONS": {"user_attributes": ["username", "display_name"]}},
    {"NAME": "django.contrib.auth.password_validation.MinimumLengthValidator", "OPTIONS": {"min_length": 12}},
    {"NAME": "django.contrib.auth.password_validation.CommonPasswordValidator"},
    {"NAME": "django.contrib.auth.password_validation.NumericPasswordValidator"},
]
LOGGING = {
    "version": 1,
    "disable_existing_loggers": False,
    "handlers": {"console": {"class": "logging.StreamHandler"}},
    "root": {"handlers": ["console"], "level": "INFO"},
}
