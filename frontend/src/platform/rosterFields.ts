/** 花名册的表单分组；实际可见字段由接口逐字段授权决定。 */
import { isMainlandMobile } from '../shared/mobile'

export function rosterDepartment(row: {department_id?:unknown; department_name?:string; department_name_snapshot?:string}) {
  if (!Number.isSafeInteger(row.department_id)) return '—'
  const identifier = '#' + row.department_id
  if (!row.department_name) return identifier
  const current = row.department_name + ' · ' + identifier
  if (!row.department_name_snapshot) return '现名 ' + current
  if (row.department_name_snapshot === row.department_name) return current
  return row.department_name_snapshot + '（现名 ' + row.department_name + '） · ' + identifier
}

export const hireRequired = ['full_name','hired_on','department_id','position_id','employment_type_code']
export const employeeNumberHint = '自动工号为 jg + 姓名拼音首字母（小写）+ 入职日期（年月日）。例如张三于 2026 年 12 月 15 日入职，工号为 jgzs20261215，重号依次加 -02、-03。'
const rosterAdditionalJobFields = ['job_title','grade_code','position_grade_level','manager_employee_id']
const optionalJobFields = ['employee_no',...rosterAdditionalJobFields]
export const rosterGroups = [
  {name:'入职与任职', fields:[...hireRequired,...optionalJobFields]},
  {name:'试用安排', fields:['probation_months','probation_ends_on']},
  {name:'联系方式', fields:['mobile','home_address','emergency_contact_name','emergency_contact_phone']},
  {name:'证件登记', fields:['identity_type_code','identity_number']},
  {name:'员工档案核验', fields:['verified_birth_on','verified_sex','demographic_source_ref']},
]
// 入职时先完成五项建档资料。补充称谓不参与岗位匹配，不复制岗位名称。
export const hireGroups = [
  {name:'入职信息', fields:hireRequired},
  {name:'任职补充', fields:optionalJobFields},
  ...rosterGroups.slice(1),
]
export const hirePlaceholders:Record<string,string> = {
  employee_no:'已有工号请填写，留空自动生成',
  department_id:'请选择部门', position_id:'请选择该部门的岗位', employment_type_code:'请选择用工类型',
  job_title:'与岗位相同时留空', grade_code:'如 P3', position_grade_level:'默认采用岗位设置',
  demographic_source_ref:'档案编号或存放位置',
}

/** 只检查当前可见的入职字段。证件可整组留空，档案核验允许只有一项有依据。 */
export function checkHire(form:Record<string,unknown>, visible:string[], label:(field:string)=>string) {
  const value = (k:string) => visible.includes(k) ? String(form[k] ?? '').trim() : ''
  const required = new Set(hireRequired)
  if (value('identity_type_code') || value('identity_number')) {
    required.add('identity_type_code')
    required.add('identity_number')
  }
  const verified = ['verified_birth_on','verified_sex'].filter(k=>visible.includes(k))
  const hasVerified = verified.some(k=>value(k))
  if (hasVerified) required.add('demographic_source_ref')
  const errors:Record<string,string> = {}
  for (const field of visible) {
    const v = value(field)
    if (required.has(field) && !v) {
      const choose = ['department_id','position_id','employment_type_code','identity_type_code'].includes(field)
      errors[field] = (choose ? '请选择' : '请填写') + label(field) + '。'
    } else if (field==='demographic_source_ref' && v && !hasVerified) {
      errors[field] = '请同时补充' + verified.map(label).join('或') + '。'
    } else if (field==='demographic_source_ref' && Array.from(v).length>128) {
      errors[field] = '核验材料索引最多 128 字。'
    } else if (['mobile','emergency_contact_phone'].includes(field) && v && !isMainlandMobile(v)) {
      errors[field] = label(field) + '请填写 11 位中国大陆手机号。'
    } else if (field==='probation_ends_on' && v && value('hired_on') && v<value('hired_on')) {
      errors[field] = '预计试用结束日不能早于入职日期。'
    }
  }
  return {required,errors}
}
export const rosterExtras = [...optionalJobFields,...rosterGroups.slice(1).flatMap(group => group.fields)]
export const rosterDetailGroups = [
  {name:'入职与任职',fields:['full_name','employee_no','hired_on','department_id','position_name','employment_type_code',...rosterAdditionalJobFields]},
  {name:'任用日期',fields:['probation_months','probation_ends_on','regularized_on','left_on','leave_reason']},
  rosterGroups[2], {name:'年龄与性别',fields:['identity_type_code','age','sex','verified_birth_on','verified_sex']},
]
export const rosterLabels = {
  default_grade_level:'默认岗级',
  job_title:'职务', grade_code:'职级', position_grade_level:'岗级', manager_employee_id:'直属上级',
  probation_months:'试用期（月）', probation_ends_on:'预计试用结束日', regularized_on:'实际转正日', leave_reason:'离职原因',
  mobile:'手机号码', home_address:'家庭住址', emergency_contact_name:'紧急联系人', emergency_contact_phone:'紧急联系电话',
  identity_type_code:'证件类型', identity_number:'证件号码', age:'年龄（周岁）', sex:'性别',
  verified_birth_on:'核验出生日期', verified_sex:'核验性别', demographic_source_ref:'核验材料索引',
}
