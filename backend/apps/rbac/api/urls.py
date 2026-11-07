"""只注册本人导航，测试资源永不挂载正式路由。"""

from django.urls import path

from apps.rbac.api.views import MenusView


urlpatterns = [path("menus/", MenusView.as_view())]
