const sources:Record<string,Record<string,string>>={
  '/pm/close-reviews':{income_basis:'结算收入',expense_basis:'经营费用',labor_basis:'项目人工',base_result_id:'已确认月结'},
  '/pm/labor-shares':{allocation_batch_id:'人工分摊',cost_id:'人员月成本',payroll_versions:'工资核算',social_versions:'社保账单'},
  '/hr/payroll-runs':{attendance_id:'月度出勤',wage_sources:'工资标准',performance_ids:'绩效结果',adjustment_ids:'绩效调整',social_input_id:'社保账单',tax_input_id:'税额反馈'},
  '/hr/employee-costs':{payroll_record_ids:'工资核算',social_input_id:'社保账单'},
}
export function sourceTitle(path:string,field:string){return sources[path]?.[field]}
export function amountSources(path:string,field:string,row:Record<string,unknown>){
  if(row[field]==null || row[field]==='***')return []
  if(path==='/hr/employee-costs' && field==='cost_amount')return ['payroll_record_ids','social_input_id'].filter(k=>row[k]!=null && row[k]!=='' && row[k]!=='***')
  if(path!=='/hr/payroll-runs' || !['gross_amount','net_amount'].includes(field))return []
  const keys=field==='net_amount'?['attendance_id','wage_sources','performance_ids','adjustment_ids','social_input_id','tax_input_id']:['attendance_id','wage_sources','performance_ids','adjustment_ids']
  return keys.filter(k=>row[k]!=null && row[k]!=='' && row[k]!=='***')
}
