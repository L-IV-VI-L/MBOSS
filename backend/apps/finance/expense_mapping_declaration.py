"""财务维护报表科目的专用权限。只授权科目字典与配置，不授予任何付款金额的读取权。"""
from apps.rbac.services.business_resources import form_resource
from .income_declaration import with_list_menu
from .models import OperatingExpenseMapping

RESOURCE = "finance.expense_mapping"
WRITE = ("entity_name","source_key","effective_month","item_code","reason")
FIELDS = {"id":"配置原单", "entity_name":"凭据主体", "source_key":"原科目", "effective_month":"生效月份",
          "item_code":"报表项目", "reason":"设置依据", "revision_no":"配置版本", "history":"配置记录"}
EXPENSE_MAPPING = with_list_menu(form_resource("expense_mapping","经营报表科目",OperatingExpenseMapping,
    "/finance/expense-mappings",FIELDS,writable=WRITE))
