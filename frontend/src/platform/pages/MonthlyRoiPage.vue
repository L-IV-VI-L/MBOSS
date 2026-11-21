<script setup lang="ts">
/** HR 经办人对照已确认实播核对一个任用、房间角色和方案的整月绩效。 */
import { computed, onMounted, ref, watch } from 'vue'
import { allPages, errorMessage, request } from '../api'
import { formatDateTime } from '../../shared/dateTime'
defineOptions({ inheritAttrs:false })

type Member = { id: number; employee_name?: string; room_name?: string; role_name?: string }
type Choice = { id: number; number?: string; name?: string; version?: number }
type Fact = { participant_id: number; session_id: number; business_date: string; joined_at: string; left_at: string;
  attributions: { attribution_id: number; revision_no: number; current: boolean; session_metric_id: number }[] }
type Issue = { code: string; message: string; participant_id: number | null; attribution_id: number | null }
type Review = { status?: string; personal_gsv?: string | null; personal_ad_spend?: string | null; roi?: string | null; version?: string;
  actions?: string[]; evidence?: { participants: Fact[]; issues: Issue[] };
  plan_inputs?:{code:string; value:string; unit_code:string; source_version_ids:number[]}[];
  history?: { adopted: boolean; input_id: number | null; result_id: number | null; result_status: string | null;
    rows: {input_id:number; revision:number; status:string; attribution_ids:number[]}[] } }
const api = '/api/hr/monthly-roi/'
const now = new Date()
const month = ref(`${now.getFullYear()}-${String(now.getMonth() + 1).padStart(2, '0')}`)
const members = ref<Member[]>([]), jobs = ref<Choice[]>([]), plans = ref<Choice[]>([])
const memberId = ref<number>(), jobId = ref<number>(), planId = ref<number>()
const report = ref<Review>(), reason = ref(''), error = ref(''), notice = ref(''), pending = ref(false), loading = ref(false)
let lookupVersion = 0, reviewVersion = 0
const names: Record<string,string> = { COMPLETE:'已核全', INCOMPLETE:'待补齐', ZERO_SPEND:'合计消耗为零，ROI 无法计算',
  DRAFT:'草稿', CONFIRMED:'已确认' }
const metrics:Record<string,string> = {personal_gmv:'个人 GMV',session_interval_roi:'区间 ROI',project_gmv:'项目 GMV',
  project_gsv:'项目 GSV',project_ad_spend:'项目消耗',target_gsv:'GSV 目标',target_settlement:'结款目标',target_roi:'ROI 目标'}
const canConfirm = computed(() => report.value?.actions?.includes('confirm') === true
  && (!report.value.history?.input_id || reason.value.trim().length > 0))
const status = computed(() => report.value?.status ? names[report.value.status] || report.value.status : '')
const query = () => new URLSearchParams({ period_month:month.value, employment_id:String(jobId.value), member_plan_id:String(planId.value) })
function amount(value: string | null | undefined) {
  if (value == null || value === '***') return value ?? '—'
  return value.includes('.') ? value.replace(/0+$/, '').replace(/\.$/, '') : value
}
async function loadChoices() {
  const version = ++lookupVersion
  ++reviewVersion
  jobs.value = []; plans.value = []; jobId.value = undefined; planId.value = undefined
  report.value = undefined; reason.value = ''; error.value = ''; notice.value = ''; loading.value = false
  if (!memberId.value || !month.value) return
  loading.value = true
  try {
    const row = await request<{ choices:{employments:Choice[]; plans:Choice[]} }>(
      `${api}${memberId.value}/?period_month=${encodeURIComponent(month.value)}`)
    if (version !== lookupVersion) return
    jobs.value = row.choices.employments; plans.value = row.choices.plans
    if (jobs.value.length === 1) jobId.value = jobs.value[0].id
    if (plans.value.length === 1) planId.value = plans.value[0].id
  } catch (cause) { if (version === lookupVersion) error.value = errorMessage(cause) }
  finally { if (version === lookupVersion) loading.value = false }
}
async function loadReport() {
  const version = ++reviewVersion
  report.value = undefined; reason.value = ''; error.value = ''
  if (!jobId.value || !planId.value || !memberId.value || !month.value) return
  loading.value = true
  try {
    const result = await request<Review>(`${api}${memberId.value}/?${query()}`)
    if (version === reviewVersion) report.value = result
  } catch (cause) { if (version === reviewVersion) error.value = errorMessage(cause) }
  finally { if (version === reviewVersion) loading.value = false }
}
async function confirm() {
  if (pending.value || !canConfirm.value || !report.value?.version) return
  pending.value = true; error.value = ''; notice.value = ''
  try {
    await request(`${api}${memberId.value}/confirm/`, 'POST', { period_month:month.value, employment_id:jobId.value,
      member_plan_id:planId.value, version:report.value.version, ...(reason.value.trim() ? { reason:reason.value.trim() } : {}) })
    await loadReport()
    notice.value = '整月绩效已确认。'
  } catch (cause) { error.value = errorMessage(cause) + ' 请刷新核对来源后再办理。' }
  finally { pending.value = false }
}
onMounted(async () => {
  try { members.value = await allPages<Member>(api) } catch (cause) { error.value = errorMessage(cause) }
})
watch([month, memberId], loadChoices)
watch([jobId, planId], loadReport)
</script>

<template>
  <section class="roi-page" aria-labelledby="roi-title">
    <h1 id="roi-title">整月绩效核对</h1>
    <div class="roi-filters">
      <label>业务月<input v-model="month" type="month" :disabled="pending" /></label>
      <label>直播间成员<select v-model="memberId" :disabled="pending">
        <option :value="undefined">选择成员、房间与角色</option><option v-for="m in members" :key="m.id" :value="m.id">
          {{ [m.employee_name, m.room_name, m.role_name].filter(Boolean).join(' · ') || '成员 #' + m.id }}</option>
      </select></label>
      <label>员工任用<select v-model="jobId" :disabled="pending || !jobs.length">
        <option :value="undefined">选择任用</option><option v-for="j in jobs" :key="j.id" :value="j.id">工号 {{ j.number }} · 任用 #{{ j.id }}</option>
      </select></label>
      <label>适用方案<select v-model="planId" :disabled="pending || !plans.length">
        <option :value="undefined">选择方案</option><option v-for="p in plans" :key="p.id" :value="p.id">{{ p.name }} · 版本 #{{ p.version }}</option>
      </select></label>
    </div>
    <p v-if="error" role="alert">{{ error }}</p>
    <p v-if="notice" role="status">{{ notice }}</p>
    <p v-if="loading" role="status">正在核对来源…</p>
    <p v-else-if="memberId && month && !error && (!jobs.length || !plans.length)">所选月份缺少适用的任用或直播间月绩效方案。</p>
    <template v-if="report">
      <div class="roi-summary">
        <div v-if="'roi' in report"><small>个人月 ROI</small><strong>{{ amount(report.roi) }}</strong></div>
        <div v-if="'personal_gsv' in report"><small>个人 GSV（元）</small><b>{{ amount(report.personal_gsv) }}</b></div>
        <div v-if="'personal_ad_spend' in report"><small>个人消耗（元）</small><b>{{ amount(report.personal_ad_spend) }}</b></div>
      </div>
      <p v-if="status">{{ status }}<span v-if="report.history?.adopted"> · 已确认采用</span></p>
      <ul v-if="report.evidence?.issues.length"><li v-for="(i,k) in report.evidence.issues" :key="k">
        <span v-if="i.participant_id">参与段 #{{ i.participant_id }}　</span>
        <span v-if="i.attribution_id">归因 #{{ i.attribution_id }}　</span>{{ i.message }}</li></ul>
      <h2 v-if="report.evidence">实际参与与归因</h2>
      <p v-for="item in report.plan_inputs" :key="item.code">{{ metrics[item.code] || item.code }}　{{ amount(item.value) }}
        {{ item.unit_code === 'CNY' ? '元' : '' }} · 来源版本 {{ item.source_version_ids.join('、') }}</p>
      <div v-if="report.evidence" class="roi-table" tabindex="0" role="region" aria-label="实际参与与归因明细">
        <table><thead><tr><th>业务日</th><th>场次 / 参与段</th><th>实际上播时段</th><th>归因与区间版本</th></tr></thead>
          <tbody><tr v-for="f in report.evidence.participants" :key="f.participant_id"><td>{{ f.business_date }}</td>
            <td>#{{ f.session_id }} / #{{ f.participant_id }}</td><td>{{ formatDateTime(f.joined_at) }} 至 {{ formatDateTime(f.left_at) }}</td>
            <td><div v-for="a in f.attributions" :key="a.attribution_id">#{{ a.attribution_id }}（第 {{ a.revision_no }} 版）· 经营区间 #{{ a.session_metric_id }}{{ a.current ? '' : ' · 待复核' }}</div>
              <span v-if="!f.attributions.length">待登记归因</span></td></tr></tbody></table>
      </div>
      <details v-if="report.history?.rows.length"><summary>已采用的版本</summary>
        <p v-for="h in report.history.rows" :key="h.input_id">输入 #{{ h.input_id }} · 第 {{ h.revision }} 版 · {{ names[h.status] || h.status }} · 归因 {{ h.attribution_ids.join('、') || '待补' }}</p>
        <p v-if="report.history.result_id">绩效结果 #{{ report.history.result_id }} · {{ names[report.history.result_status || ''] }}</p>
      </details>
      <div class="roi-footer"><a-button :disabled="pending || loading" @click="loadReport">刷新核对</a-button>
        <template v-if="report.actions?.includes('confirm')"><label v-if="report.history?.input_id">更正原因
          <input v-model="reason" maxlength="500" :disabled="pending" /></label>
          <a-button type="primary" :loading="pending" :disabled="!canConfirm" @click="confirm">{{ report.history?.input_id ? '确认更正' : '确认整月绩效' }}</a-button>
        </template></div>
    </template>
  </section>
</template>

<style scoped>
.roi-page{max-width:100%;min-width:0;padding:clamp(12px,2vw,28px);background:var(--surface,#fff)}
h1{margin:0 0 20px}h2{font-size:18px;margin:24px 0 12px}
.roi-filters{display:grid;grid-template-columns:repeat(auto-fit,minmax(min(100%,180px),1fr));gap:12px}
label{display:grid;gap:5px;font-weight:500}select,input{min-height:36px;min-width:0;width:100%;padding:5px 9px;background:var(--surface,#fff);color:inherit;border:1px solid var(--border,#bbb);border-radius:4px;font:inherit}
.roi-summary,.roi-footer{display:flex;align-items:end;flex-wrap:wrap;gap:16px 32px;margin:20px 0 12px}.roi-summary div{display:grid;gap:4px}
.roi-summary strong{font-size:28px}.roi-summary b{font-size:20px}.roi-summary strong,.roi-summary b{font-variant-numeric:tabular-nums;overflow-wrap:anywhere}
.roi-table{max-width:100%;overflow:auto}table{border-collapse:collapse;width:100%;font-size:14px}th,td{text-align:left;padding:9px 12px;border-bottom:1px solid var(--border,#ddd);vertical-align:top}
th{white-space:nowrap}details{margin:18px 0}summary{cursor:pointer}p[role=alert]{color:var(--danger,#982821)}
</style>
