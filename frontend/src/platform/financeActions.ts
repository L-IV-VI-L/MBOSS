/** 财务办理入口按单据状态及服务端逐行动作展示，所有单据变更均使用请求标识。 */
import type {ActionCatalog} from './rowActions'

const reason = { correction_reason:'办理说明' }
const paymentLabels = {
  operating_mapping:'报销实付的报表归类',
  approved_line_no:'终审原单行号', paid_on:'实际付款日', payment_reference:'付款凭据号', paid_amount:'本次付款金额（元）',
  expense_category_code:'项目费用科目', payment_line_id:'付款行编号', share_amount:'该项目分摊金额（元）',
  payment_history:'实际付款与成本归属', approval_id:'终审记录编号', assignment:'费用归属', expense_input_id:'项目费用编号',
  allocation_id:'分摊版本编号', shares:'已确认项目份额', unallocated_amount:'待分配金额（元）', correction_reason:'归属依据',
}
const receiptFields = ['collection_amount','occurred_at','business_period_month','settlement_period_month','correction_reason']
const sign = (label:string) => ({label,fields:['correction_reason'],optional:['correction_reason'],labels:{correction_reason:'审批意见（选填）'},
  confirm:'请核对当前轮次的报销金额和明细后签审。'})
const actions:ActionCatalog = {
  'finance.manual_expense.menu.list': {
    void_draft:{label:'撤销草稿',fields:['correction_reason'],labels:{correction_reason:'撤销原因'},danger:true,
      confirm:'撤销后保留费用原单。已确认的前版继续有效，同一凭据行可从最新版本更正。'},
    match_payment:{label:'关联报销实付',fields:['reimbursement_payment_id','correction_reason'],
      labels:{reimbursement_payment_id:'对应报销实付',correction_reason:'核对说明'},
      confirm:'核对付款日期、总额和承担方。共享付款需核对本项目份额。保存后由财务确认费用更正版，同笔支出采用一次。'},
    confirm:{label:'确认费用原单',confirm:'请核对费用所属月、科目、金额及承担方。确认后，此版作为费用原单。'},
    revise:{label:'更正费用原单',fields:['period_month','expense_subject','amount','bearer_code','department_id','project_id','project_detail','rent_rooms','source_reference','correction_reason'],
      optional:['department_id','project_id','project_detail','rent_rooms'],clearable:['project_detail'],prefill:true},
  },
  'finance.income.menu.list': {
    void_draft:{label:'撤销草稿',fields:['correction_reason'],labels:{correction_reason:'撤销原因'},danger:true,
      confirm:'撤销后保留结算单号，已确认的前版继续有效。沿用此单号时请从最新版本更正。'},
    start_invoice:{label:'按结算开票'},
    confirm:{label:'确认结算收入',confirm:'确认后按实际结款日期和最终结款金额统计经营收入。缺少最终金额时显示待核对。'},
    revise:{label:'更正结算收入',fields:['business_period_month','settlement_period_month','settled_at','settlement_amount','net_settlement_amount','recognized_income_amount','source_reference','correction_reason'],
      optional:['settlement_amount','net_settlement_amount'],clearable:['settlement_amount','net_settlement_amount'],
      prefill:true,confirm:'更正草稿确认后替代原版，原结算记录可在台账查阅。'},
  },
  'finance.receivable.menu.list': {
    edit:{label:'编辑草稿',fields:['receivable_no','recognized_on','due_on','source_record_key','amount','settlement_feedback_id'],optional:['settlement_feedback_id'],prefill:true},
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
    detail:{label:'查看详情', detail:true, labels:paymentLabels},
    pay_line:{label:'登记实际付款',fields:['approved_line_no','paid_on','payment_reference','paid_amount','expense_category_code'],
      labels:paymentLabels,options:{expense_category_code:{TRAVEL:'差旅',DEPRECIATION:'折旧',ENTERTAINMENT:'招待',LOW_VALUE:'低值易耗',
        ACTOR:'演员',PROP:'道具',RENT:'租金',OTHER:'其他'}},confirm:'按终审明细行登记实际付款。成本归入付款月，分次付款分别登记银行凭据。'},
    share_payment:{label:'登记共享分摊',fields:['payment_line_id','project_id','share_amount','correction_reason'],labels:paymentLabels,
      confirm:'从详情选择待归属或共享的付款行。填写该项目累计分摊金额，其他项目份额保留。'},
    company_payment:{label:'确认公司承担',fields:['payment_line_id','correction_reason'],labels:paymentLabels,
      confirm:'请从详情核对待归属付款行。公司承担金额留在财务，不计入项目成本。'},
    edit:{label:'继续编辑',fields:['company_name','reimbursement_date','voucher_no','attachment_count','over_budget_reason','lines'],
      optional:['over_budget_reason'],prefill:true,detailPrefill:true},
    discard:{label:'删除草稿',danger:true,confirm:'确认删除从未提交的报销草稿？'},
    submit:{label:'提交审批',confirm:'提交后本轮从部门经理开始审批。'},
    withdraw:{label:'撤回',danger:true,fields:['correction_reason'],labels:reason,confirm:'撤回后需要重新提交，原轮次记录保留。'},
    send_back:{label:'退回修改',fields:['correction_reason'],labels:{correction_reason:'退回原因'},confirm:'确认退回申请人修改？'},
    dept_approve:sign('部门经理审批'),lead_approve:sign('分管领导审批'),finance_approve:sign('财务审批'),general_approve:sign('总经理审批'),
  },
}
export default actions
