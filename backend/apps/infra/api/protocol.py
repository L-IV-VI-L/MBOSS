"""公共 JSON 协议：成功负载保持兼容，失败仅返回固定安全码和说明。"""

import logging

from django.core.exceptions import PermissionDenied, ValidationError
from django.db import DatabaseError
from django.http import Http404, JsonResponse
from rest_framework import exceptions
from rest_framework.response import Response
from rest_framework.views import exception_handler as drf_exception_handler


ERRORS = {
    400: ("invalid_request", "请求内容不符合接口规则。"),
    401: ("authentication_required", "身份无效，请重新登录。"),
    403: ("access_denied", "资源不可用或无访问权限。"),
    404: ("not_found", "请求的接口或分页不存在。"),
    405: ("method_not_allowed", "接口不支持此请求方法。"),
    406: ("not_acceptable", "接口仅提供 JSON 响应。"),
    409: ("state_conflict", "记录状态与本次操作冲突。"),
    413: ("request_too_large", "请求内容过大。"),
    415: ("unsupported_media_type", "请求内容类型不受支持。"),
    429: ("rate_limited", "请求过于频繁，请稍后重试。"),
    500: ("internal_error", "服务执行失败，请稍后重试。"),
    503: ("service_unavailable", "服务暂不可用，请稍后重试。"),
}


def error_payload(status):
    """不回显异常文本、请求值、字段名或目标存在性，HTTP 状态决定稳定错误码。"""
    code, detail = ERRORS.get(status, ERRORS[500])
    return {"code": code, "detail": detail}


def exception_handler(exc, context):
    """保留框架重试及认证头，统一服务校验/数据库错误且不暴露 SQL。"""
    if isinstance(exc, ValidationError):
        exc = exceptions.ValidationError()
    elif isinstance(exc, DatabaseError):
        return Response(error_payload(503), status=503)
    elif not isinstance(exc, (exceptions.APIException, PermissionDenied, Http404)):
        # 不记录异常原文或堆栈局部值，避免业务敏感内容进入通用日志。
        logging.getLogger(__name__).error("API 执行失败，错误类型=%s", type(exc).__name__)
        return Response(error_payload(503), status=503)
    response = drf_exception_handler(exc, context)
    if response is not None:
        response.data = error_payload(response.status_code)
    return response


class APIResponseMiddleware:
    """覆盖 DRF 之外的 CSRF、路由和中间件错误，开发模式也不向 API 返回调试页。"""

    def __init__(self, get_response):
        self.get_response = get_response

    def __call__(self, request):
        response = self.get_response(request)
        if request.path.startswith("/api/"):
            if response.status_code >= 400:
                # 重新生成正文，移除旧正文长度；保留撤销会话 Cookie、Allow 和 Retry-After。
                normalized = JsonResponse(error_payload(response.status_code), status=response.status_code)
                for key, value in response.items():
                    if key.lower() not in {"content-type", "content-length", "content-encoding", "etag"}:
                        normalized[key] = value
                normalized.cookies = response.cookies
                response = normalized
            response["Cache-Control"] = "no-store"
        return response
