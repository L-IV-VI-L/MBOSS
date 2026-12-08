/** 两种财务看板共用的服务端数据和固定的图例；计算金额始终取后端结果。 */
export type AnalysisKind = 'income-invoice' | 'collections' | 'overview'
export type Metric = 'income'|'invoiced'|'difference'|'cash'|'refunds'|'net_cash'|'applied'|'unapplied'|'balance'|'labor'|'direct'|'shared'
export type Amounts = Partial<Record<Metric,string|null>>
export type ProjectAmounts = Amounts & {project_id:number;project_name:string}
export type Trend = Amounts & {period_month:string}
export type Report = {count:number;results:ProjectAmounts[];totals:Amounts;trend:Trend[];
  departments:{id:number;name:string}[];as_of?:string;start_month:string;end_month:string}
export type Source = {kind:string;label:string;on:string;amount:string|null;source_resource:string;source_id:number}
export type Originals = {project_name:string;project_id:number;count:number;results:Source[];as_of?:string}
const originalPaths:Record<string,string>={'finance.income':'/finance/income','finance.invoice':'/finance/invoices',
  'finance.receipt':'/finance/receipts','finance.receivable':'/finance/receivables'}
/** 报表和项目月结的原单均沿用获准财务菜单，不以卡片可见代替原单读取授权。 */
export function financeOriginal(row:Source,can:(code:string)=>boolean,asOf?:string){
  const path=originalPaths[row.source_resource]
  if(!path||!Number.isSafeInteger(row.source_id)||row.source_id<=0||!can(row.source_resource+'.menu.list'))return undefined
  const query:Record<string,string>={[row.source_resource==='finance.income'?'view_settlement':'view_original']:String(row.source_id)}
  if(row.source_resource==='finance.receivable'&&asOf)query.as_of=asOf
  return {path,query}
}
export const metricLabels:Record<Metric,string> = {
  income:'最终结款额',invoiced:'净开票额',difference:'结款减净开票',cash:'实际到账额',refunds:'退款额',
  net_cash:'净到账',applied:'净核销',unapplied:'截至日未核销',balance:'截至日应收余额',
  labor:'项目人工',direct:'项目直接成本',shared:'项目共享费用',
}
export const metricColors:Record<Metric,string> = {
  income:'var(--chart-1)',invoiced:'var(--chart-2)',difference:'var(--chart-3)',
  cash:'var(--chart-1)',refunds:'var(--chart-3)',net_cash:'var(--chart-1)',applied:'var(--chart-2)',
  unapplied:'var(--chart-3)',balance:'var(--chart-5)',
  labor:'var(--chart-1)',direct:'var(--chart-2)',shared:'var(--chart-3)',
}
export const incomeMetrics:Metric[]=['income','invoiced','difference']
export const overviewMetrics:Metric[]=['income','invoiced','cash','refunds']
export const collectionMetrics:Metric[]=['cash','refunds','net_cash','applied','unapplied','balance']
export function money(value:string|null|undefined) {
  if(value==null)return '待核'
  if(value==='***')return value
  const [whole,fraction]=value.split('.')
  return whole.replace(/\B(?=(\d{3})+(?!\d))/g,',')+(fraction===undefined?'':'.'+fraction)
}
