/** 在月度结果及经营看板共用来源复核的展示口径。 */
export type ReviewField = 'recognized_income_amount' | 'selected_income_amount' | 'business_cost' |
  'labor_cost' | 'management_cost' | 'sales_expense' | 'total_cost' | 'profit_amount'

export interface MonthResultSourceReview {
  requires_source_review?: boolean
  source_review_reasons?: { code: string; message: string; component_codes: string[] }[]
  source_review_fields?: ReviewField[]
  requires_expense_review?: boolean
  expense_review_reasons?: string[]
}

export function sourceReviewStatus(record: MonthResultSourceReview) {
  const reasons = record.source_review_reasons ?? []
  if (reasons.length && reasons.every(reason => reason.code === 'SHARED_ALLOCATION_REVISED')) return '共享费用待复核'
  if (record.requires_source_review) return '采用来源待复核'
  return record.requires_expense_review ? '共享费用待复核' : undefined
}

export function sourceReviewMessages(record: MonthResultSourceReview) {
  return record.source_review_reasons?.map(reason => reason.message) ?? record.expense_review_reasons ?? []
}

export function sourceReviewAffects(record: MonthResultSourceReview, field: ReviewField) {
  return record.source_review_fields?.includes(field) ??
    (!!record.requires_expense_review && (field === 'total_cost' || field === 'profit_amount'))
}
