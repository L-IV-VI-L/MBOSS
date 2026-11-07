"""会话版本与绝对有效期检查，不保存跨请求权限快照。"""

from time import time

from django.contrib.auth import SESSION_KEY, logout


SESSION_VERSION = "mboss_auth_version"
SESSION_DEADLINE = "mboss_auth_deadline"


class AccountSessionMiddleware:
    """必须位于 AuthenticationMiddleware 后，每次读取当前账号状态。"""

    def __init__(self, get_response):
        self.get_response = get_response

    def __call__(self, request):
        if SESSION_KEY in request.session:
            user = request.user
            version = request.session.get(SESSION_VERSION)
            deadline = request.session.get(SESSION_DEADLINE)
            if (
                not user.is_authenticated
                or type(version) is not int
                or version != user.auth_version
                or type(deadline) is not int
                or deadline <= time()
            ):
                logout(request)
        return self.get_response(request)
