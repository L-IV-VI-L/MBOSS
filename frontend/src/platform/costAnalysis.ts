/** FIN-19 的金额均取自指定月报版本。公司范围和空值由服务端判断。 */
export type CostBucket = 'labor' | 'direct' | 'shared' | 'company' | 'pending'
export type CostAmount = string | null
export type CostAmounts = Partial<Record<CostBucket | 'total' | 'benchmark' | 'difference', CostAmount>> & {
  pending_complete?: boolean | null
}
export type MonthCost = CostAmounts & {
  month: string
  revision: number | null
  status: 'READY' | 'PENDING' | 'MISSING'
}
export type CostReport = {
  start_month: string
  end_month: string
  count: number
  company_visible: boolean
  departments: {id:number; name:string}[]
  totals: CostAmounts
  trend: MonthCost[]
  items: {code:string; label:string; amount:CostAmount}[]
  results: (CostAmounts & {project_id:number; project_name:string})[]
}
export type CostSource = {
  month: string
  revision: number
  project_id: number | null
  project_name: string | null
  bucket: CostBucket
  item: string
  label: string
  amount: CostAmount
  source_kind: string
  source_id: number | null
  source_revision: number | null
  link: null | {path:string; query:Record<string,string | number>}
}
export type SourceSelection = {
  title: string
  bucket?: CostBucket
  item?: string
  project_id?: number
  month?: string
  revision?: number
}
export const costLabels = {
  total:'已核对成本', labor:'项目人工', direct:'项目直接成本', shared:'项目共享费用',
  company:'公司承担', pending:'待归属', benchmark:'同范围月报成本', difference:'核对差额',
} as const
export const statusLabels = {READY:'已出表', PENDING:'有待核事项', MISSING:'尚未出表'} as const
export const projectBuckets = ['labor','direct','shared'] as const
