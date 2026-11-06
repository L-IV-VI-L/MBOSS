from django.http import JsonResponse
from django.views.decorators.http import require_safe


@require_safe
def health(request):
    # 存活检查不访问数据库，也不公开内部版本或连接配置。
    response = JsonResponse({"status": "ok"})
    response["Cache-Control"] = "no-store"
    return response
