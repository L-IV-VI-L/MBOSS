/** 工资试算、确认和修订均通过正式工作台行权限和可写字段集合呈现。 */
import type { ActionCatalog } from './rowActions'

export const payrollProcessingLabels: Record<string,string> = {
  assignment_id:'计薪任职编号', performance_ids:'采用绩效编号', adjustment_ids:'采用奖扣编号', performance_merge_basis:'绩效合并依据',
  gross_amount:'应发金额（元）', gross_confirmed_at:'应发确认时间', wage_sources:'工资标准版本', attendance_id:'采用出勤编号',
  social_input_id:'单位及个人社保版本编号', tax_input_id:'应发对应税额版本编号', tax_amount:'个税金额（元）',
  payroll_record_ids:'确认应发记录编号', prior_cost_id:'被更正人员成本编号', cost_amount:'人员月成本（元）',
  cost_version:'人员成本版本', cost_id:'确认的人员成本编号', allocated_amount:'项目承担人工（元）',
  allocation_batch_id:'采用分摊批次', numerator:'本项目权重', denominator:'分摊总权重',
  personnel_group_code:'分摊人员分类', method_code:'分摊方式',
  payroll_versions:'应发来源版本', social_versions:'单位社保来源版本', prior_batch_id:'被更正分摊批次编号',
  remainder_project_id:'尾差承担项目', change_reason:'更正原因', incomplete_reason:'待补原因',
  needs_review:'来源待复核', expected_account_id:'原绑定账号编号', account_id:'登录账号',
}
/** 只从本行获准的分摊方式确定计量单位。十进制权重直接去尾零。 */
export function laborWeight(value:unknown, method:unknown) {
  if (value === undefined || value === null) return '—'
  if (typeof value !== 'string' || !/^\d+(\.\d+)?$/.test(value)) return String(value)
  const trimmed = value.includes('.') ? value.replace(/0+$/, '').replace(/\.$/, '') : value
  if (method === 'LIVE_TIME') return trimmed + ' 秒'
  if (['PROJECT_COUNT','DEPT_PROJECT_COUNT','COMPANY_PROJECT_COUNT'].includes(String(method))) return trimmed + ' 个项目'
  return trimmed
}

export const payrollProcessingActions: ActionCatalog = {
  'hr.payroll_run.menu.manage': {
    confirm_gross:{label:'确认应发',confirm:'请核对本行采用的工资、出勤和绩效版本。'},
    register_tax:{label:'回填个税',fields:['tax_amount','source_record_key'],labels:{source_record_key:'财务税款来源单号'},
      confirm:'按这张已确认应发的工资单填写财务反馈。财务确认税额为零时填 0。'},
    confirm_net:{label:'确认实发',fields:['social_input_id','tax_input_id'],prefill:true},
    revise:{label:'更正试算',fields:['change_reason','performance_ids','adjustment_ids','performance_merge_basis'],
      optional:['performance_ids','adjustment_ids','performance_merge_basis']},
  },
  'hr.employee_cost.menu.manage':{confirm_cost:{label:'确认成本',confirm:'请核对采用的应发工资及单位社保版本。'}},
}
