"""本人菜单只反映显式导航授权，不返回任何业务数据。"""

from rest_framework.response import Response

from apps.rbac.api.base import AuthorizationAPIView
from apps.rbac.services.policy import for_user


class MenusView(AuthorizationAPIView):
    """模块关闭或撤销菜单授权后，后续请求立即反映当前结果。"""

    def get(self, request):
        return Response({"menus": for_user(request.user).menus()})
