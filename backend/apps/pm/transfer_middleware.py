"""在鉴权和部门过滤之前使已到期的转部门指令生效，包括停机后首次业务请求。"""

from django.apps import apps


class EffectiveProjectDepartments:
    def __init__(self, get_response):
        self.get_response = get_response

    def __call__(self, request):
        if (
            request.path.startswith(("/api/pm/", "/api/finance/", "/api/hr/"))
            and request.user.is_authenticated
            and apps.is_installed("apps.pm")
        ):
            from .services.department_transfers import apply_due_transfers

            apply_due_transfers()
        return self.get_response(request)
