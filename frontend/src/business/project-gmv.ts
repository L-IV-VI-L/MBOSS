/** 确认月报的 GMV、来源和复核状态由后端返回。 */
export interface GmvSource {
  id: number; revision_no: number; source_system_code: string; source_record_key: string
  source_version_key: string; source_line_key: string; no_live_invalidated: boolean; live_fact_invalidated: boolean
}
export interface GmvValue {
  gmv: string | null
  gmv_status: 'CONFIRMED' | 'NEEDS_REVIEW' | 'MISSING' | 'OUTSIDE_PERIOD' | 'MASKED' | 'UNAVAILABLE'
  gmv_source: GmvSource | null
}
export const gmvStatus: Record<GmvValue['gmv_status'], string> = {
  CONFIRMED: '已确认', NEEDS_REVIEW: '待复核', MISSING: '缺少确认 GMV', OUTSIDE_PERIOD: '项目未生效',
  MASKED: '金额已脱敏', UNAVAILABLE: '暂无可展示金额',
}
