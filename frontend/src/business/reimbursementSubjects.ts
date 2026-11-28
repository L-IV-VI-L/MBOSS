/** 原图明确列出的二级科目排在前面。其余选项保留给原表单和历史草稿。 */
type Subject = {value:string; label:string}
export type SubjectGroup = {label:string; options:Subject[]}

const primary:Record<string,{label:string; codes:string[]}> = {
  MANAGEMENT:{label:'管理费用明细', codes:['EQUIPMENT','TRAVEL','ENTERTAINMENT','RENT_UTILITIES_RENOVATION',
    'BENEFITS','OFFICE','LIVE_PROPS_PURCHASE','OTHER']},
  FINANCIAL:{label:'财务费用明细', codes:['HANDLING_FEE','FINANCIAL_INTEREST']},
}

export function groupSubjects(category:string|undefined, available:Subject[]):SubjectGroup[]|undefined {
  const group = category && primary[category]
  if (!group) return undefined
  const byCode = new Map(available.map(option => [option.value, option]))
  const preferred = group.codes.flatMap(code => byCode.get(code) ?? [])
  if (!preferred.length) return undefined
  const others = available.filter(option => !group.codes.includes(option.value))
  return [{label:group.label, options:preferred}, ...(others.length ? [{label:'其他可选科目', options:others}] : [])]
}
