"""公司级财务报表的元数据、上传、发布、撤销及下载各自独立授权。"""
from apps.rbac.services.business_resources import form_resource
from apps.rbac.services.declarations import ActionSpec
from .income_declaration import with_list_menu
from .statement_models import FinancialStatement

RESOURCE = "finance.financial_statement"
WRITE = ("subject_code", "kind", "period_start", "period_end", "remark", "filename", "content")
FIELDS = {
    "id":"编号", "subject_code":"财务主体编码", "subject_name":"财务主体", "kind":"报表种类",
    "period_start":"起始日", "period_end":"截止日", "revision_no":"版本", "status":"发布状态",
    "remark":"版本说明", "filename":"原件名称", "content":"财报原件", "uploaded_at":"上传时间",
    "published_at":"发布时间", "withdrawn_at":"撤销时间", "withdraw_reason":"撤销原因",
}
STATEMENTS = with_list_menu(form_resource(
    "financial_statement", "财务报表归档", FinancialStatement, "/finance/financial-statements", FIELDS,
    writable=(*WRITE, "withdraw_reason"), extra_actions=(
        ActionSpec("publish", "发布财报", state_rule="仅当前草稿"),
        ActionSpec("withdraw", "撤销财报", allows_write=True, state_rule="撤销指定版本的访问，记录原因"),
        ActionSpec("download", "下载财报原件", state_rule="未撤销的获准版本"),
    ),
))
