from django.urls import include, path

urlpatterns = [path("api/infra/", include("apps.infra.api.urls"))]
