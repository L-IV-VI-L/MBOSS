"""开票单按项目部门授权；原件的上传和读取分别声明。"""
from django.db.models import Q
from apps.rbac.services.declarations import ActionSpec, FieldClass, FieldSpec, MenuSpec, Ownership, OwnershipAdapter, ResourceSpec
from .invoice_models import Invoice

HEAD = ("project_id","business_period_month","settlement_period_month","issued_on","subject_code","issuer_name",
        "invoice_type","invoice_code","invoice_no","net_amount","tax_amount","gross_amount","source_record_key",
        "settlement_feedback_id","initial_adjustment_reason")
# 选定的结算版本随原发票留存，首次草稿只允许补改差异说明。
EDIT = tuple(k for k in HEAD if k not in ("project_id","settlement_feedback_id"))
AMEND = ("business_period_month","settlement_period_month","issued_on","issuer_name","net_amount","tax_amount","gross_amount","correction_reason")
EXCEPTION_REQUIRED = ("business_period_month","settlement_period_month","issued_on","invoice_no","gross_amount","exception_voucher")
EXCEPTION_OPTIONAL = ("invoice_code","net_amount","tax_amount")
TITLES = {"project_id":"项目","client_id":"客户","business_period_month":"业务月份","settlement_period_month":"结算月份",
          "issued_on":"开票日期","subject_code":"销方主体编码","issuer_name":"销方名称","buyer_name":"购方名称",
          "invoice_type":"票种","invoice_code":"发票代码","invoice_no":"发票号码","gross_amount":"价税合计","net_amount":"未税金额",
          "tax_amount":"税额","source_record_key":"来源单号","correction_reason":"更正原因","status_code":"状态",
          "revision_no":"版本","feedback_id":"项目开票反馈编号","original_file":"发票原件","original_name":"原件文件名","confirmed_at":"确认时间"}
TITLES.update(exception_origin_id="关联原票版本编号", exception_kind="票据办理类型", exception_voucher="冲红或重开凭据号",
              cancellation_on="原票作废或冲减生效日", cancellation_feedback_id="原票全额冲销反馈编号",
              correction_deadline="登记更正截止日（北京时间）")
TITLES.update(settlement_feedback_id="采用的结算版本编号", settlement_no="关联结算单号",
              settlement_revision_no="采用的结算版次", suggested_gross_amount="结算原单参考金额",
              remaining_invoice_amount="该结算剩余应开金额",
              initial_adjustment_reason="首次开票调额理由")
WRITABLE = {*HEAD,"correction_reason","original_file","exception_voucher","cancellation_on"}
INVOICE = ResourceSpec(
    "invoice","开票台账","finance.invoice.project_department.v1",
    OwnershipAdapter(lambda row:Ownership(department_id=row.project.department_id),
                     lambda target:Ownership(department_id=target["department_id"]),
                     department_filter=lambda ids:Q(project__department_id__in=ids),query_model=Invoice),
    scopes=frozenset(("ALL","DEPT","DEPT_AND_CHILD","CUSTOM")),
    actions=(ActionSpec("view","查看"),ActionSpec("create","登记开票",allows_write=True),
             ActionSpec("update","编辑草稿",allows_write=True),ActionSpec("void","作废草稿",allows_write=True,state_rule="仅开票草稿"),
             ActionSpec("confirm","确认开票",allows_write=True,state_rule="当前草稿校验后登记项目开票反馈"),
             ActionSpec("revise","更正开票",allows_write=True,state_rule="从当前已确认版本创建更正草稿"),
             ActionSpec("credit","另办冲红",allows_write=True,state_rule="超期凭据与被冲发票关联"),
             ActionSpec("reissue","凭红票重开",allows_write=True,state_rule="已确认红票关联新的实际开票"),
             ActionSpec("replace","凭作废证明全额换开",allows_write=True,state_rule="超期原票具备全额作废或冲减凭据且尚无冲红或换开"),
             ActionSpec("attach_original","归档原件",allows_write=True,state_rule="每版只归档一个原件"),
             ActionSpec("download","查看并打印发票原件")),
    fields=(FieldSpec("id","编号",FieldClass.PUBLIC),*tuple(FieldSpec(k,v,FieldClass.CONTROLLED,writable=k in WRITABLE) for k,v in TITLES.items())),
    menus=(MenuSpec("list","开票台账",path="/finance/invoices"),),
)
