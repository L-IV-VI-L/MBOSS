"""每项日常办理独立授权。沟通、确认原票、付款与核账可以授予不同岗位。"""
from apps.rbac.services.business_resources import form_resource
from apps.rbac.services.declarations import ActionSpec
from .models import Receivable, Reimbursement
from .daily_models import InvoiceApplication, CashDay
from .income_declaration import with_list_menu


def action(key, label, rule):
    return ActionSpec(key, label, allows_write=True, state_rule=rule)


def resource(key, name, model, slug, dept, fields, writable, actions):
    return with_list_menu(form_resource(key,name,model,"/finance/"+slug,{"id":"记录编号",**fields},
        department_path=dept,writable=writable,extra_actions=actions))


APPLICATION = resource("invoice_application","开票申请与交付",InvoiceApplication,"invoice-applications","project.department_id",
    dict(project_id="品牌项目",buyer="购方抬头",amount="申请金额",wanted_on="要求开票日",invoice_no="实际票号",
         note="办理说明",recipient="收件人",channel="交付渠道",history="办理历史"),
    ("project_id","buyer","amount","wanted_on","invoice_no","note","recipient","channel"),
    (action("issue","核对原票","仅同品牌同抬头同金额的有效确认发票"),action("return_request","退回申请","等待开票或待交付"),
     action("resubmit","修改重提","仅已退回申请"),action("deliver","登记交付","已关联有效原票且已在外部完成交付")))

COLLECTION = resource("collection_follow","应收催收跟进",Receivable,"collection-follow","project.department_id",
    dict(owner="跟进负责人",note="沟通记录",promised_on="承诺付款日",next_on="下次跟进日",history="跟进历史"),
    ("owner","note","promised_on","next_on"),
    (action("assign","分派催收","应收仍有余额且负责人有该单跟进权"),action("follow","记录沟通","本人负责且应收仍有余额")))

PAYABLE = resource("payment_queue","今日待付",Reimbursement,"payment-queue","department_id",
    dict(planned_on="计划付款日",account_ref="支付账户",summary="终审行及剩余款"),("planned_on","account_ref"),
    (action("schedule","安排付款","当前终审行仍有余额"),action("pay","登记付款账户","关联实际付款原行及唯一支付账户")))

CASH = resource("cash_day","日终资金核对",CashDay,"cash-days","department_id",
    dict(account_ref="银行账户",day="业务日",opening="账面期初",bank_balance="银行期末余额",note="未达项及依据",
         summary="账户收支与差额",amount="支出金额",reference="付款凭据"),("account_ref","day","opening","bank_balance","note","amount","reference"),
    (action("reconcile","保存日终核对","复核账户全部在册来源以及当前版本"),action("debit","登记其他支出","同账户同凭据不重复入账")))
