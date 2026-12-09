"""统一登录后访问平台及已声明授权的业务接口。"""

from django.urls import include, path

urlpatterns = [
    path("api/assistant/", include("apps.assistant.urls")),
    path("api/hr/", include("apps.hr.urls")),
    path("api/pm/", include("apps.pm.urls")),
    path("api/finance/", include("apps.finance.urls")),
    path("api/infra/", include("apps.infra.api.urls")),
    path("api/core/", include("apps.core.api.urls")),
    path("api/rbac/", include("apps.rbac.api.urls")),
    path("api/org/", include("apps.org.api.urls")),
]
