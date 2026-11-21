/** 经办人核实当月全部项目来源并明确销售费用处理，然后发送确认。 */
import type { ActionCatalog } from './rowActions'
export const closeReviewLabels:Record<string,string> = {
  used_amount:'本版采用金额（元）',open_source:'原始依据',source_title:'来源台账',
  income_basis:'确认结算（原单、版本、金额）',labor_basis:'确认人工分摊批次',expense_basis:'费用及支付来源（元）',
  source_issue:'来源核对',source_digest:'本次核对版本',project_name:'项目',base_result_id:'前版月结编号',
  business_expense_ids:'主营费用来源编号',management_expense_ids:'管理费用来源编号',sales_expense_ids:'销售费用来源编号',
  cost_scope:'成本范围已核对',sales_treatment:'销售费用处理',source_document:'原单及行号',
}
export const closeReviewActions:ActionCatalog = {
  'pm.close_review.menu.manage':{
    close_month:{label:'确认项目月结',prefill:true,
      fields:['period_month','source_digest','business_expense_ids','management_expense_ids','sales_expense_ids',
              'cost_scope','sales_treatment','base_result_id','change_reason'],
      optional:['business_expense_ids','management_expense_ids','sales_expense_ids','base_result_id','change_reason'],
      options:{cost_scope:{CHECKED:'已逐项核对本月主营、管理及销售费用'},sales_treatment:{INCLUDE:'计入总成本',EXCLUDE:'单列销售费用'}},
    },
  },
}
