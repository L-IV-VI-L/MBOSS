"""由项目月结工作台进入客户交付，生成、登记回执与下载分别授权。"""
from dataclasses import replace
from apps.rbac.services.business_resources import form_resource
from apps.rbac.services.declarations import ActionSpec
from .client_delivery_models import ClientDelivery

RESOURCE = "pm.client_delivery"
REPORT = "report"
RECEIPT = "receipt"
_base = form_resource("client_delivery", "客户月报交付", ClientDelivery, "/pm",
    {"id": "交付编号", REPORT: "对客月报与版本", RECEIPT: "客户回执与异议"},
    department_path="result.project_version.department_id", writable=(REPORT, RECEIPT),
    extra_actions=(ActionSpec("publish", "生成对客月报", allows_write=True, state_rule="来自当前已确认项目月结"),
                   ActionSpec("receipt", "登记客户回执", allows_write=True, state_rule="回执归属指定交付版本"),
                   ActionSpec("download", "下载对客月报", state_rule="具备该版全部对客字段和原单读取权")))
DELIVERY = replace(_base, menus=(), actions=tuple(a for a in _base.actions if a.key != "create"))
