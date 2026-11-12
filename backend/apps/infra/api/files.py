"""文件 HTTP 适配：原始二进制上传、受限元数据和仅附件下载。"""

import re
from urllib.parse import unquote

from django.core.exceptions import ValidationError
from django.http import FileResponse
from rest_framework.exceptions import UnsupportedMediaType
from rest_framework.response import Response

from apps.infra.api.pagination import APIPagination
from apps.core.authentication import AccountSessionAuthentication
from apps.infra.services import private_files
from apps.infra.services.authorization_audit import record_denial
from apps.rbac.api.base import ManagementAPIView
from apps.rbac.services.policy import PolicyDenied


class FileSessionAuthentication(AccountSessionAuthentication):
    """CSRF 使用原始 Django POST 视图，避免 DRF 为二进制正文启动解析器。"""

    def enforce_csrf(self, request):
        # 二进制没有表单 token，仍完整校验 Cookie、Header、Origin 和 Referer。
        if request.method == "POST" and request.content_type != "application/octet-stream":
            raise UnsupportedMediaType(request.content_type)
        super().enforce_csrf(request._request)


class FilesView(ManagementAPIView):
    """上传不隐含元信息读取，成功仅返回 204；分页仍需独立 view。"""
    paginated = True
    authentication_classes = [FileSessionAuthentication]

    def handle_exception(self, exc):
        """超限固定为 413，不输出底层文件名或路径。"""
        if isinstance(exc, private_files.FileTooLarge):
            record_denial(actor=getattr(self.request, "_user", None))
            return Response({"detail": "文件超过大小限制。"}, status=413)
        return super().handle_exception(exc)

    def get(self, request):
        pagination = APIPagination()
        page = pagination.paginate_queryset(private_files.rows(actor=request.user), request)
        response = pagination.get_paginated_response([private_files.output(actor=request.user, row=row) for row in page])
        response.data["can_upload"] = private_files.can_upload(actor=request.user)
        return response

    def post(self, request):
        if request.content_type != "application/octet-stream":
            raise UnsupportedMediaType(request.content_type)
        raw_name = request.headers.get("X-File-Name", "")
        raw_length = request.headers.get("Content-Length", "")
        if not re.fullmatch(r"[0-9]{1,12}", raw_length) or re.search(r"%(?![0-9a-fA-F]{2})", raw_name):
            raise ValidationError("上传协议无效。")
        try:
            name = unquote(raw_name, encoding="utf-8", errors="strict")
        except UnicodeError as error:
            raise ValidationError("文件名编码无效。") from error
        # 不访问 request.data，避免 multipart/JSON 解析在服务鉴权前处理大正文。
        private_files.upload(actor=request.user, name=name, stream=request._request, length=int(raw_length))
        return Response(status=204)


class FileView(ManagementAPIView):
    """单个元信息和逻辑撤销；不提供物理删除、重命名或归属转移。"""

    def get(self, request, pk):
        row = private_files.rows(actor=request.user).filter(pk=pk).first()
        if row is None:
            raise PolicyDenied()
        return Response(private_files.output(actor=request.user, row=row))

    def delete(self, request, pk):
        private_files.revoke(actor=request.user, pk=pk)
        return Response(status=204)


class FileDownloadView(ManagementAPIView):
    """始终附件输出，浏览器不得按用户内容嗅探成可执行页面。"""

    def get(self, request, pk):
        source, name = private_files.download(actor=request.user, pk=pk)
        response = FileResponse(source, as_attachment=True, filename=name, content_type="application/octet-stream")
        response["X-Content-Type-Options"] = "nosniff"
        response["Cache-Control"] = "no-store"
        return response
