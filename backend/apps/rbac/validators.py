"""权限目录编码校验；仅约束声明格式，不代替请求授权与事务校验。"""

from django.core.validators import RegexValidator


# 显示名称允许中文；稳定编码只使用小写标识，避免大小写、连字符及空白造成歧义。
IDENTIFIER_PATTERN = r"[a-z][a-z0-9_]*"
identifier_validator = RegexValidator(
    regex=rf"\A{IDENTIFIER_PATTERN}\Z",
    message="编码须以小写字母开头，且仅包含小写字母、数字和下划线。",
    code="invalid_identifier",
)
resource_code_validator = RegexValidator(
    regex=rf"\A{IDENTIFIER_PATTERN}\.{IDENTIFIER_PATTERN}\Z",
    message="资源编码须为 module.resource，两段均使用小写标识。",
    code="invalid_resource_code",
)
permission_code_validator = RegexValidator(
    regex=rf"\A{IDENTIFIER_PATTERN}\.{IDENTIFIER_PATTERN}\.(menu|action|field)\.{IDENTIFIER_PATTERN}\Z",
    message="权限编码须为 module.resource.kind.key，kind 仅支持 menu、action、field。",
    code="invalid_permission_code",
)
