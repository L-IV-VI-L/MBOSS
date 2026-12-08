import type { LocationQuery, RouteLocationNormalizedLoaded, RouteLocationRaw } from 'vue-router'

const incomeLedger = '/finance/project-income'
const collections = '/finance/collections-analysis'
const amountReports = new Set(['/finance', '/finance/income-invoice-analysis', collections])
const reportPaths = new Set([...amountReports, incomeLedger, '/finance/cost-analysis'])

/** 只读取已提交到本页地址的单值条件。输入框里的草稿和原单编号不跟随菜单跳转。 */
export function reportQueryValue(query:LocationQuery, key:string):string {
  const value = query[key]
  return typeof value === 'string' ? value : ''
}

export function financeReportLink(from:RouteLocationNormalizedLoaded, path:string):RouteLocationRaw {
  if (path==='/finance' && from.query.from_overview==='1' && ['/finance/income','/finance/invoices','/finance/receipts'].includes(from.path)) {
    const query:Record<string,string>={}
    for(const key of ['start_month','end_month','department_id','page','page_size']){
      const value=reportQueryValue(from.query,key)
      if(value)query[key]=value
    }
    const name=reportQueryValue(from.query,'overview_filter')
    if(name)query.project_name=name
    return {path,query}
  }
  if (!reportPaths.has(from.path) || !reportPaths.has(path)) return path
  if (path === from.path) return from.fullPath

  const query:Record<string,string> = {}
  const start = reportQueryValue(from.query, 'start_month')
  if (start) {
    query.start_month = start
    query.end_month = reportQueryValue(from.query, 'end_month') || start
  }
  const keys = ['project_name']
  // 票款看板按当前项目部门查询。月收入台账用业务月归属，成本看板另按报表版本归集。
  if (amountReports.has(from.path) && amountReports.has(path)) keys.push('department_id')
  if ([incomeLedger, collections].includes(from.path) && [incomeLedger, collections].includes(path)) keys.push('as_of')
  for (const key of keys) {
    const value = reportQueryValue(from.query, key)
    if (value) query[key] = value
  }
  return {path, query}
}
