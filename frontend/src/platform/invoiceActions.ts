import type { ActionCatalog } from './rowActions'

export const invoiceLabels:Record<string,string> = {
  settlement_feedback_id:'关联结算版本编号', settlement_no:'结算原单号', settlement_revision_no:'结算版次',
  suggested_gross_amount:'建议开票金额（元）', initial_adjustment_reason:'首次调额理由',
  issued_on:'开票日期', subject_code:'销方主体编码', issuer_name:'销方名称', buyer_name:'购方名称',
  invoice_type:'票种', invoice_code:'发票代码', invoice_no:'发票号码', gross_amount:'价税合计（元）',
  net_amount:'不含税金额（元）', tax_amount:'税额（元）', correction_reason:'更正原因',
  feedback_id:'项目开票反馈编号', original_file:'发票原件', original_name:'原件文件名',
  exception_origin_id:'关联原票版本编号', exception_kind:'票据办理类型', exception_voucher:'冲红或重开凭据号',
  cancellation_on:'原票作废或冲减生效日', cancellation_feedback_id:'原票全额冲销反馈编号',
  correction_deadline:'登记更正截止日（北京时间）',
}
const amounts=['net_amount','tax_amount','gross_amount']
const exceptional=['business_period_month','settlement_period_month','issued_on','invoice_code','invoice_no',...amounts,'exception_voucher']
const editable=['business_period_month','settlement_period_month','issued_on','subject_code','issuer_name','invoice_type','invoice_code','invoice_no',...amounts,'initial_adjustment_reason','source_record_key','correction_reason']
const actions:ActionCatalog = {
  'finance.invoice.menu.list': {
    detail:{label:'查看详情',detail:true,labels:invoiceLabels},
    update:{label:'编辑草稿',fields:editable,optional:['net_amount','tax_amount','invoice_code','initial_adjustment_reason'],prefill:true,labels:invoiceLabels},
    confirm:{label:'确认开票',confirm:'请核对实际开具的发票号码、日期和价税合计。确认后会登记该项目的开票金额。'},
    void:{label:'作废草稿',danger:true,confirm:'作废后会保留这版草稿及其记录。'},
    revise:{label:'更正开票',fields:['business_period_month','settlement_period_month','issued_on','issuer_name',...amounts,'correction_reason'],
      optional:['net_amount','tax_amount'],prefill:true,labels:invoiceLabels,confirm:'填写更正原因后保存草稿。首次确认日为第 0 天，更正须在北京时间第 30 天结束前确认。'},
    credit:{label:'另办冲红',fields:exceptional,optional:['invoice_code','net_amount','tax_amount'],labels:invoiceLabels,
      confirm:'凭实际红票和凭据登记。冲红金额填写正数，确认后按负数计入项目开票。'},
    reissue:{label:'凭红票重开',fields:exceptional,optional:['invoice_code','net_amount','tax_amount'],labels:invoiceLabels,
      confirm:'填写实际重开的新票和凭据号。金额不得超过关联红票的实冲金额，原票、红票及新票分别保留。'},
    replace:{label:'凭作废证明全额换开',fields:[...exceptional,'cancellation_on'],optional:['invoice_code','net_amount','tax_amount'],
      labels:{...invoiceLabels,exception_voucher:'原票全额作废或冲减凭据号'},
      confirm:'填写原票全额作废或冲减凭据、生效日，以及实际新票的日期、票号和价税。确认新票时会按生效日冲销原票，并登记新票。'},
    attach_original:{label:'上传原件',confirm:'请选择本版本对应的 PDF、PNG 或 JPEG 发票原件。归档后可以查看并打印。'},
    print_original:{label:'打印原件'},
  },
}
export default actions
