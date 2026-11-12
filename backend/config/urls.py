"""只挂载已验收的平台入口；测试资源和未接入业务不注册正式路由。"""

from django.urls import include, path

urlpatterns = [
    path("api/infra/", include("apps.infra.api.urls")),
    path("api/core/", include("apps.core.api.urls")),
    path("api/rbac/", include("apps.rbac.api.urls")),
    path("api/org/", include("apps.org.api.urls")),
]
