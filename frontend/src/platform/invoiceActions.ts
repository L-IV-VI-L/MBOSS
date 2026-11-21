import type { ActionCatalog } from './rowActions'

export const invoiceLabels:Record<string,string> = {
  issued_on:'开票日期', subject_code:'销方主体编码', issuer_name:'销方名称', buyer_name:'购方名称',
  invoice_type:'票种', invoice_code:'发票代码', invoice_no:'发票号码', gross_amount:'价税合计（元）',
  net_amount:'不含税金额（元）', tax_amount:'税额（元）', correction_reason:'更正原因',
  feedback_id:'项目开票反馈编号', original_file:'发票原件', original_name:'原件文件名',
}
const amounts=['net_amount','tax_amount','gross_amount']
const editable=['business_period_month','settlement_period_month','issued_on','subject_code','issuer_name','invoice_type','invoice_code','invoice_no',...amounts,'source_record_key','correction_reason']
const actions:ActionCatalog = {
  'finance.invoice.menu.list': {
    detail:{label:'查看详情',detail:true,labels:invoiceLabels},
    update:{label:'编辑草稿',fields:editable,optional:['net_amount','tax_amount','invoice_code'],prefill:true,labels:invoiceLabels},
    confirm:{label:'确认开票',confirm:'请核对实际开具的发票号码、日期和价税合计。确认后会登记该项目的开票金额。'},
    void:{label:'作废草稿',danger:true,confirm:'作废后会保留这版草稿及其记录。'},
    revise:{label:'更正开票',fields:['business_period_month','settlement_period_month','issued_on','issuer_name',...amounts,'correction_reason'],
      optional:['net_amount','tax_amount'],prefill:true,labels:invoiceLabels,confirm:'填写更正原因后保存新版草稿，待确认后计入项目。'},
    attach_original:{label:'上传原件',confirm:'请选择本版本对应的 PDF、PNG 或 JPEG 发票原件。归档后可以查看并打印。'},
    print_original:{label:'打印原件'},
  },
}
export default actions
