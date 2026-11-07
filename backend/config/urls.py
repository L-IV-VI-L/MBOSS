from django.urls import include, path

urlpatterns = [
    path("api/infra/", include("apps.infra.api.urls")),
    path("api/core/", include("apps.core.api.urls")),
    path("api/rbac/", include("apps.rbac.api.urls")),
]
