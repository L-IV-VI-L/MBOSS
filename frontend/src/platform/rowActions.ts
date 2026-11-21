/** 展示描述按模块维护，是否允许行操作始终由后端按记录返回。 */
import { closeReviewActions } from './closeReviewActions'
import { payrollProcessingActions } from './payrollProcessingActions'
import hrActions from './hrActions'
import pmActions from './pmActions'
import financeActions from './financeActions'
import invoiceActions from './invoiceActions'

export interface RowAction {
  label:string
  fields?:string[]
  optional?:string[]
  clearable?:string[]
  prefill?:boolean
  detailPrefill?:boolean
  detail?:boolean
  danger?:boolean
  confirm?:string
  labels?:Record<string,string>
  options?:Record<string,Record<string,string>>
}
export type ActionCatalog = Record<string,Record<string,RowAction>>
export const catalog:ActionCatalog = {...closeReviewActions,...payrollProcessingActions,...hrActions,...pmActions,...financeActions,...invoiceActions}
