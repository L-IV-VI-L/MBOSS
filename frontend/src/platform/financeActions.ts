/** 财务办理入口按单据状态及服务端逐行动作展示，所有单据变更均使用请求标识。 */
import type {ActionCatalog} from './rowActions'

const reason = { correction_reason:'办理说明' }
const receiptFields = ['collection_amount','occurred_at','business_period_month','settlement_period_month','correction_reason']
const sign = (label:string) => ({label,fields:['correction_reason'],optional:['correction_reason'],labels:{correction_reason:'审批意见（选填）'},
  confirm:'请核对当前轮次的报销金额和明细后签审。'})
const actions:ActionCatalog = {
  'finance.receivable.menu.list': {
    edit:{label:'编辑草稿',fields:['receivable_no','recognized_on','due_on','source_record_key','amount'],prefill:true},
    complete:{label:'补齐资料',fields:['recognized_on','due_on','source_record_key'],prefill:true},
    void_draft:{label:'作废草稿',fields:['correction_reason'],labels:reason,danger:true,confirm:'作废后保留原单，不能再确认。'},
    correct_amount:{label:'更正应收金额',fields:['corrected_amount','effective_on','correction_reason'],
      labels:{...reason,corrected_amount:'更正后本金（元）',effective_on:'更正生效日期'},confirm:'原始本金保留，更正从指定日期起生效。'},
  },
  'finance.receipt.menu.list': {
    edit:{label:'修改草稿',fields:receiptFields,prefill:true,labels:reason},
    revise:{label:'更正回款',fields:receiptFields,prefill:true,labels:reason,confirm:'将生成新的回款草稿，需确认后生效。'},
    void_draft:{label:'作废草稿',fields:['correction_reason'],labels:reason,danger:true,confirm:'确认作废这笔回款草稿？'},
  },
  'finance.reimbursement.menu.list': {
    edit:{label:'继续编辑',fields:['company_name','reimbursement_date','voucher_no','attachment_count','over_budget_reason','lines'],
      optional:['over_budget_reason'],prefill:true,detailPrefill:true},
    discard:{label:'删除草稿',danger:true,confirm:'确认删除从未提交的报销草稿？'},
    submit:{label:'提交审批',confirm:'提交后本轮从部门经理开始审批。'},
    withdraw:{label:'撤回',fields:['correction_reason'],labels:reason,confirm:'撤回后需要重新提交，原轮次记录保留。'},
    send_back:{label:'退回修改',fields:['correction_reason'],labels:{correction_reason:'退回原因'},confirm:'确认退回申请人修改？'},
    dept_approve:sign('部门经理审批'),lead_approve:sign('分管领导审批'),finance_approve:sign('财务审批'),general_approve:sign('总经理审批'),
  },
}
export default actions
