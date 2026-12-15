/** 岗位和组织使用稳定编码；员工业务变更沿用生效日期，已确认工资通过补差追溯。 */
import type { ActionCatalog } from './rowActions'
import { rosterExtras } from './rosterFields'

const catalog = {
  edit: { label:'编辑', fields:['name'], prefill:true },
  disable: { label:'停用', danger:true, confirm:'确认停用本记录？已有的任用及业务历史将保留。' },
  enable: { label:'启用', confirm:'确认启用本记录？' },
  delete: { label:'删除', danger:true, confirm:'确认删除这条误建记录？系统将核查引用，已使用的记录请停用。' },
}
const hrActions:ActionCatalog = {
  'hr.wage_entry.menu.manage': {
    void_draft:{label:'撤销草稿',fields:['reason'],labels:{reason:'撤销原因'},danger:true,
      confirm:'撤销后保留原单，草稿不能再确认。如需沿用原单行号，请从最新版本更正奖扣。'},
    revise:{label:'更正奖扣',fields:['entry_kind','entry_amount','reason'],confirm:'提交后将生成新草稿，请核对金额并重新确认。'},
    confirm:{label:'确认奖扣',confirm:'核对员工、月份、金额及原单行号后确认。确认后可在工资试算中选用。'},
  },
  'hr.performance_adjustment.menu.manage': {
    void_draft:{label:'撤销草稿',fields:['reason'],labels:{reason:'撤销原因'},danger:true,
      confirm:'撤销后这笔调整不会进入工资，原绩效不变。需要调整时请重新登记。'},
    confirm:{label:'确认调整',confirm:'请核对原绩效和本次增减。确认后按可发放月份进入工资核算。'},
  },
  'hr.attendance_month.menu.manage': {
    confirm:{label:'确认出勤',confirm:'请核对所属月份、单位、计薪实际出勤量和来源依据。确认后工资试算可采用此版本。'},
    revise:{label:'更正出勤',fields:['unit_code','required_units','credited_units','rest_units','source_reference','adjustment_reason'],
      optional:['credited_units','rest_units'],prefill:true},
  },
  'hr.department.menu.manage': { ...catalog, reparent:{
    label:'调整上级', fields:['parent_id'], optional:['parent_id'], prefill:true, labels:{parent_id:'上级部门（留空为顶级部门）'},
  }},
  'hr.position.menu.manage': { ...catalog, edit: { label:'编辑', fields:['name','default_grade_level'],
    optional:['name','default_grade_level'], clearable:['default_grade_level'], prefill:true } },
  'hr.employee.menu.manage': {
    bind_account:{label:'绑定登录账号',fields:['account_id','expected_account_id'],optional:['expected_account_id']},
    unbind_account:{label:'解除账号绑定',fields:['expected_account_id'],danger:true},
    edit:{ label:'编辑档案', fields:['full_name',...rosterExtras], optional:['full_name',...rosterExtras], labels:{employee_no:'新工号'}, detailPrefill:true },
    transfer:{ label:'调岗', fields:['department_id','position_id','position_grade_level','effective_on','change_reason'],
      optional:['position_grade_level','change_reason'], labels:{department_id:'调入部门',position_id:'调入岗位',change_reason:'调岗说明'} },
    regularize:{ label:'转正', fields:['effective_on','employee_no','change_reason'], optional:['employee_no','change_reason'], labels:{employee_no:'正式工号',change_reason:'转正说明'} },
    leave:{ label:'办理离职', fields:['left_on','change_reason'], optional:['change_reason'], labels:{left_on:'最后在职日',change_reason:'离职原因'} },
    rehire:{ label:'再入职', fields:['department_id','position_id','position_grade_level','hired_on','employment_type_code'], optional:['position_grade_level'] },
    withdraw_hire:{label:'撤销误建入职',fields:['change_reason'],danger:true},
  },
  'hr.payroll.menu.manage': {
    detail:{ label:'明细与来源', detail:true, labels:{
      business_period_start:'计薪开始日',business_period_end:'计薪结束日（不含）',batch_kind_code:'批次类型',
      gross_amount:'确认应发（元）',personal_social_amount:'本笔实扣个人社保（元）',tax_amount:'本笔采用个税（元）',net_amount:'确认实发（元）',
      wage_entry_reference:'奖扣原单行号',wage_entry_reason:'奖扣依据',payroll_lines:'工资明细及来源',supplements:'已登记补差',line_no:'行号',category_code:'工资项目',amount:'金额（元）',
      wage_standard_id:'工资标准来源',performance_item_id:'绩效结果来源',adjustment_id:'调整记录来源',
      supplement_month:'补差入账月份',adjustment_amount:'补差金额（元）',reason:'补差依据',source_record_key:'补差原单号',
    }},
    supplement:{ label:'登记补差草稿', fields:['supplement_month','adjustment_amount','source_record_key','reason'],
      labels:{supplement_month:'补差入账月份',adjustment_amount:'补差金额（元，可为负）',source_record_key:'补差原单号',reason:'补差依据'} },
  },
}
export default hrActions
