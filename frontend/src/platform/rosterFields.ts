/** 花名册的表单分组；实际可见字段由接口逐字段授权决定。 */
export function rosterDepartment(row: {department_id?:unknown; department_name?:string; department_name_snapshot?:string}) {
  if (!Number.isSafeInteger(row.department_id)) return '—'
  const identifier = '#' + row.department_id
  if (!row.department_name) return identifier
  const current = row.department_name + ' · ' + identifier
  if (!row.department_name_snapshot) return '现名 ' + current
  if (row.department_name_snapshot === row.department_name) return current
  return row.department_name_snapshot + '（现名 ' + row.department_name + '） · ' + identifier
}

const rosterAdditionalJobFields = ['job_title','grade_code','position_grade_level','manager_employee_id']
export const rosterGroups = [
  {name:'入职与任职', fields:['full_name','hired_on','department_id','position_id','employment_type_code',...rosterAdditionalJobFields]},
  {name:'试用安排', fields:['probation_months','probation_ends_on']},
  {name:'联系方式', fields:['mobile','home_address','emergency_contact_name','emergency_contact_phone']},
  {name:'证件登记', fields:['identity_type_code','identity_number']},
  {name:'员工档案核验', fields:['verified_birth_on','verified_sex','demographic_source_ref']},
]
export const rosterExtras = [...rosterAdditionalJobFields,...rosterGroups.slice(1).flatMap(group => group.fields)]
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
