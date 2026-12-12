<script setup lang="ts">
import { formatDecimal } from '../shared/decimal'
/** 按已确认收费窗口录入预估依据，并查看独立复核版本。 */
import { formatBeijingDateTime } from '../shared/dateTime'
import { computed, ref, watch } from 'vue'
import { ApiError, errorMessage, request } from '../platform/api'

interface ProjectOption { id: number; name: string; project_code: string }
interface Window { starts_on: string; ends_before: string }
interface Terms {
  id: number; revision_no: number; reference: string | null; base_service_fee: string | null
  settlement_rate: string | null; commission_rate: string | null; commission_amount: string | null; methods: string[]
}
interface Segment extends Window { key: string; terms: Terms[]; coverage_issue: string | null }
interface GsvSource { id: number; revision_no: number; period_month: string; final_gsv: string; confirmation_note: string | null }
interface Inputs {
  service_fee_amount?: string; service_fee_basis?: string; method?: string
  basis_amount?: string; basis_reference?: string; gsv_source_id?: number
}
interface ResultLine extends Segment {
  input: Inputs; gsv_source: GsvSource | null; applied_rate: string | null
  raw_variable_charge: string | null; estimated_amount: string | null; issues: string[]
}
interface Calculation {
  window: Window | null; segments: ResultLine[]; estimated_amount: string | null; issues: string[]; calculation_version: string
}
interface Summary {
  id: number; revision_no: number; supersedes_id: number | null; status_code: string; estimated_amount: string | null
  segment_count: number; is_latest: boolean; correction_reason: string | null; confirmed_at: string | null
}
interface Detail extends Summary { snapshot: Calculation }
interface Context { layout: { window: Window | null; segments: Segment[] }; layout_token: string; gsv_sources: GsvSource[]; items: Summary[] }
interface VersionRef { id: number; revision_no: number; status_code: string }
interface PenaltySource extends VersionRef {
  project_penalty: string | null; source_system_code: string; source_record_key: string
  source_version_key: string; source_line_key: string; source_reference: string | null
}
interface PenaltyReview {
  period_month: string; review_status: string; estimate: VersionRef & { estimated_amount: string | null }
  current_confirmed_estimate: VersionRef | null; pending_estimate: VersionRef | null
  penalty_source: PenaltySource | null; pending_penalty_source: VersionRef | null
  adjusted_estimated_amount: string | null
}

const props = defineProps<{ projects: ProjectOption[]; defaultMonth: string }>()
const endpoint = '/api/preview/finance-sources/revenue-estimates/'
const methods: Record<string, string> = {
  SETTLEMENT_RATE: '按条款结款率', COMMISSION_RATE: '按条款佣金率', FIXED_COMMISSION: '按条款固定佣金',
}
const statuses: Record<string, string> = {
  DRAFT: '预估草稿', INCOMPLETE: '待补齐', CONFIRMED: '已复核预估', VOID: '已作废',
}
const issueLabels: Record<string, string> = {
  NO_PROJECT_WINDOW: '该月无有效经营期间。', MISSING_TERMS: '该段缺少已确认收费条款。',
  OVERLAPPING_TERMS: '该段存在重叠的已确认收费条款。', UNRESOLVED_TERMS: '该条款的计费方式仍待核对。',
  MISSING_SERVICE_FEE_BASIS: '请填写服务费折算额及依据。', MISSING_OR_UNAVAILABLE_METHOD: '请选择条款中明确的计费方式。',
  MISSING_CHARGE_BASIS: '请填写计费基数或折算佣金额及依据。', GSV_SOURCE_CHANGED: '已确认 GSV 来源已变化，请重新选择。',
  GSV_BASE_EXCEEDED: '各段采用的基数合计超过同一 GSV 来源的确认值。', ESTIMATE_LIMIT: '预估金额超出可保存范围。',
}
const penaltyIssues: Record<string, string> = {
  ESTIMATE_UNCONFIRMED: '所选收入预估尚未复核。',
  ESTIMATE_SUPERSEDED: '所选预估已有更新的已复核版本，原金额可在快照中查看。',
  ESTIMATE_NEEDS_REVIEW: '所选预估的项目期间、收费条款或 GSV 依据已变化，请更正并复核预估。',
  PENALTY_SOURCE_MISSING: '本月缺少已确认的月度财务输入。',
  PENALTY_UNRECORDED: '本月已确认的月度财务输入未录入项目扣罚。',
  PENALTY_NEGATIVE: '本月已确认的项目扣罚为负值，金额口径待核。',
}
const historyColumns = [
  { key: 'revision', title: '预估版本', width: 120 }, { key: 'segments', title: '收费段数', dataIndex: 'segment_count', width: 100 },
  { key: 'amount', title: '预估金额（元）', dataIndex: 'estimated_amount', width: 145 }, { key: 'status', title: '状态', width: 130 },
  { key: 'actions', title: '操作', width: 360 },
]
const projectId = ref<number>()
const month = ref(props.defaultMonth)
const context = ref<Context>()
const draft = ref<Record<string, Inputs>>({})
const calculation = ref<Calculation>()
const calculationInput = ref('')
const detail = ref<Detail>()
const penaltyReview = ref<PenaltyReview>()
const predecessor = ref<Summary>()
const correctionReason = ref('')
const action = ref<'load' | 'trial' | 'save' | 'detail' | 'confirm' | 'penalty'>()
const failure = ref('')
const notice = ref('')
let scopeVersion = 0
let requestIdentity: { content: string; key: string } | undefined

const projectOptions = computed(() => props.projects.map(item => ({ value: item.id, label: `${item.name} · ${item.project_code}` })))
const gsvOptions = computed(() => context.value?.gsv_sources.map(item => ({
  value: item.id, label: `${item.period_month.slice(0, 7)} · V${item.revision_no} · GSV ${item.final_gsv}`,
})) ?? [])
const inputs = computed(() => (context.value?.layout.segments ?? []).filter(segment => !segment.coverage_issue)
  .map(segment => ({ segment_key: segment.key, ...draft.value[segment.key] })))
const activeCalculation = computed(() => calculationInput.value === JSON.stringify(inputs.value) ? calculation.value : undefined)
const canSave = computed(() => !!activeCalculation.value && !!context.value?.layout.window
  && (!context.value.items.length || !!predecessor.value) && (!predecessor.value || !!correctionReason.value.trim()))

watch(() => props.defaultMonth, value => { if (!month.value) month.value = value })
watch([projectId, month], () => {
  scopeVersion += 1
  context.value = undefined
  calculation.value = undefined
  detail.value = undefined
  penaltyReview.value = undefined
  predecessor.value = undefined
  correctionReason.value = ''
  requestIdentity = undefined
  failure.value = ''
  notice.value = ''
})

const cash = (value: string | null | undefined) => value == null ? '待补齐' : `¥${formatDecimal(value)}`
const dates = (value: Window) => `${value.starts_on} 至 ${value.ends_before}（不含）`

function resetDraft(data: Context, snapshot?: Calculation) {
  const previous = new Map(snapshot?.segments.map(item => [item.key, item.input]))
  const validGsvIds = new Set(data.gsv_sources.map(item => item.id))
  draft.value = Object.fromEntries(data.layout.segments.filter(item => !item.coverage_issue).map(item => {
    const input = { ...previous.get(item.key) }
    if (input.gsv_source_id != null && !validGsvIds.has(input.gsv_source_id)) {
      // 已换版的 GSV 不能被沿用为新版本中的手工基数。
      input.gsv_source_id = undefined
      input.basis_amount = undefined
      input.basis_reference = undefined
    }
    return [item.key, input]
  }))
  calculation.value = undefined
  requestIdentity = undefined
}

function contextUrl() {
  const query = new URLSearchParams({ project_id: String(projectId.value), period_month: month.value + '-01' })
  return endpoint + '?' + query
}

async function queryContext() {
  if (!projectId.value || !month.value || action.value) return
  const generation = scopeVersion
  action.value = 'load'
  failure.value = ''
  notice.value = ''
  try {
    const data = await request<Context>(contextUrl())
    if (generation !== scopeVersion) return
    context.value = data
    predecessor.value = undefined
    correctionReason.value = ''
    resetDraft(data)
  } catch (error) {
    if (generation === scopeVersion) failure.value = errorMessage(error)
  } finally {
    action.value = undefined
  }
}

function selectMethod(segment: Segment, method: string) {
  const row = draft.value[segment.key]
  if (!row) return
  if (row.method === 'FIXED_COMMISSION' || method === 'FIXED_COMMISSION') {
    row.basis_amount = undefined
    row.basis_reference = undefined
    row.gsv_source_id = undefined
  }
  row.method = method
}

function selectGsvSource(segment: Segment, source: number | undefined) {
  const row = draft.value[segment.key]
  if (!row || row.gsv_source_id === source) return
  row.gsv_source_id = source
  row.basis_amount = undefined
  row.basis_reference = undefined
}

function estimateBody() {
  return {
    project_id: projectId.value, period_month: month.value + '-01', layout_token: context.value?.layout_token, inputs: inputs.value,
  }
}

async function trial() {
  if (!context.value || action.value) return
  action.value = 'trial'
  failure.value = ''
  notice.value = ''
  try {
    const body = estimateBody()
    calculation.value = await request<Calculation>(endpoint + 'calculate/', 'POST', body)
    calculationInput.value = JSON.stringify(body.inputs)
  } catch (error) {
    failure.value = errorMessage(error)
  } finally {
    action.value = undefined
  }
}

async function save() {
  if (!canSave.value || !context.value || action.value) return
  const body = { ...estimateBody(), supersedes_id: predecessor.value?.id,
    correction_reason: predecessor.value ? correctionReason.value.trim() : undefined }
  const content = JSON.stringify(body)
  if (requestIdentity?.content !== content) requestIdentity = { content, key: crypto.randomUUID() }
  action.value = 'save'
  failure.value = ''
  notice.value = ''
  try {
    const result = await request<Summary>(endpoint, 'POST', { ...body, request_key: requestIdentity.key })
    context.value.items = [result, ...context.value.items.filter(row => row.id !== result.id).map(row => ({ ...row, is_latest: false }))]
    predecessor.value = undefined
    correctionReason.value = ''
    notice.value = `预估 V${result.revision_no} 已保存 · ${result.estimated_amount == null ? '待补齐' : cash(result.estimated_amount)}`
  } catch (error) {
    failure.value = errorMessage(error)
  } finally {
    action.value = undefined
  }
}

async function showRecord(record: Summary, revise = false) {
  if (action.value || !context.value) return
  action.value = 'detail'
  failure.value = ''
  try {
    const [data, latestContext] = await Promise.all([
      request<Detail>(`${endpoint}${record.id}/?project_id=${projectId.value}`),
      revise ? request<Context>(contextUrl()) : undefined,
    ])
    if (latestContext) {
      const latest = latestContext.items.find(row => row.is_latest)
      context.value = latestContext
      if (latest?.id !== record.id) {
        predecessor.value = undefined
        resetDraft(latestContext)
        failure.value = '已有较新的预估版本，请从最新版本更正。'
        return
      }
      predecessor.value = latest
      correctionReason.value = ''
      resetDraft(latestContext, data.snapshot)
    } else detail.value = data
  } catch (error) {
    failure.value = errorMessage(error)
  } finally {
    action.value = undefined
  }
}

async function confirm(record: Summary) {
  if (action.value || !context.value) return
  action.value = 'confirm'
  failure.value = ''
  notice.value = ''
  try {
    const result = await request<Summary>(`${endpoint}${record.id}/confirm/`, 'POST', { project_id: projectId.value })
    context.value.items = context.value.items.map(row => row.id === result.id ? result : row)
    notice.value = `预估 V${result.revision_no} 已复核 · ${cash(result.estimated_amount)}`
  } catch (error) {
    failure.value = error instanceof ApiError && error.status === 400
      ? '当前预估无法复核。请按最新收费分段和依据登记更正。' : errorMessage(error)
  } finally {
    action.value = undefined
  }
}

async function showPenaltyReview(record: Summary) {
  if (action.value || !projectId.value) return
  const scope = scopeVersion
  action.value = 'penalty'
  failure.value = ''
  try {
    const result = await request<PenaltyReview>(`${endpoint}${record.id}/penalty-review/?project_id=${projectId.value}`)
    if (scope === scopeVersion) penaltyReview.value = result
  } catch (error) {
    if (scope === scopeVersion) failure.value = errorMessage(error)
  } finally {
    action.value = undefined
  }
}
</script>

<template>
  <a-alert v-if="failure" type="error" class="business-alert" show-icon role="alert" :message="failure" />
  <a-alert v-if="notice" type="success" class="business-alert" show-icon role="status" :message="notice" />
  <a-form class="business-row revenue-filter" layout="vertical" :colon="false" :disabled="!!action" @submit="queryContext">
    <a-form-item label="品牌项目" html-for="estimate-project">
      <a-select id="estimate-project" v-model:value="projectId" aria-label="品牌项目" :options="projectOptions"
        show-search option-filter-prop="label" placeholder="选择品牌项目" />
    </a-form-item>
    <a-form-item label="预估月份" html-for="estimate-month">
      <a-input id="estimate-month" v-model:value="month" type="month" />
    </a-form-item>
    <a-button class="query-action" html-type="submit" :disabled="!projectId || !month" :loading="action === 'load'">查询收费分段</a-button>
  </a-form>

  <template v-if="context">
    <a-alert v-if="!context.layout.window" type="warning" class="business-alert" show-icon :message="issueLabels.NO_PROJECT_WINDOW" />
    <template v-else>
      <p class="muted">项目有效经营期间 {{ dates(context.layout.window) }}</p>
      <a-form layout="vertical" :colon="false" :disabled="!!action" @submit="trial">
        <a-form-item v-if="predecessor" :label="`更正原因 · 预估 V${predecessor.revision_no}`" html-for="estimate-correction" required>
          <a-input id="estimate-correction" v-model:value="correctionReason" :maxlength="255" />
        </a-form-item>
        <fieldset v-for="(segment, index) in context.layout.segments" :key="segment.key" class="revenue-segment">
          <legend>第 {{ index + 1 }} 段 · {{ dates(segment) }}<template v-if="!segment.coverage_issue"> · 条款 V{{ segment.terms[0]?.revision_no }}</template></legend>
          <a-alert v-if="segment.coverage_issue" type="warning" show-icon :message="issueLabels[segment.coverage_issue]"
            :description="segment.terms.map(item => '条款 V' + item.revision_no).join('、') || undefined" />
          <template v-else-if="draft[segment.key] && segment.terms[0]">
            <p class="muted revenue-terms">
              条款基础服务费 {{ cash(segment.terms[0].base_service_fee) }}
              <template v-if="segment.terms[0].settlement_rate != null"> · 结款率 {{ formatDecimal(segment.terms[0].settlement_rate) }}</template>
              <template v-if="segment.terms[0].commission_rate != null"> · 佣金率 {{ formatDecimal(segment.terms[0].commission_rate) }}</template>
              <template v-if="segment.terms[0].commission_amount != null"> · 固定佣金 {{ cash(segment.terms[0].commission_amount) }}</template>
            </p>
            <p v-if="segment.terms[0].reference" class="muted revenue-terms">{{ segment.terms[0].reference }}</p>
            <div class="business-grid">
              <a-form-item label="服务费折算额（元）" :html-for="`estimate-fee-${index}`">
                <a-input :id="`estimate-fee-${index}`" v-model:value="draft[segment.key]!.service_fee_amount" inputmode="decimal" />
              </a-form-item>
              <a-form-item label="服务费依据" :html-for="`estimate-fee-basis-${index}`">
                <a-input :id="`estimate-fee-basis-${index}`" v-model:value="draft[segment.key]!.service_fee_basis" :maxlength="255" />
              </a-form-item>
              <a-form-item label="预估计费方式" :html-for="`estimate-method-${index}`">
                <a-select :id="`estimate-method-${index}`" :value="draft[segment.key]!.method" aria-label="预估计费方式"
                  :options="segment.terms[0].methods.map(item => ({ value: item, label: methods[item] }))"
                  :disabled="!segment.terms[0].methods.length" placeholder="选择条款中的方式"
                  @update:value="selectMethod(segment, $event)" />
              </a-form-item>
              <a-form-item :label="draft[segment.key]!.method === 'FIXED_COMMISSION' ? '折算佣金额（元）' : '计费基数（元）'"
                :html-for="`estimate-basis-${index}`">
                <a-input :id="`estimate-basis-${index}`" v-model:value="draft[segment.key]!.basis_amount" inputmode="decimal" />
              </a-form-item>
              <a-form-item label="计费依据" :html-for="`estimate-basis-reference-${index}`">
                <a-input :id="`estimate-basis-reference-${index}`" v-model:value="draft[segment.key]!.basis_reference" :maxlength="255" />
              </a-form-item>
              <a-form-item v-if="draft[segment.key]!.method !== 'FIXED_COMMISSION'" label="已确认 GSV 来源（可选）"
                :html-for="`estimate-gsv-${index}`">
                <a-select :id="`estimate-gsv-${index}`" :value="draft[segment.key]!.gsv_source_id" aria-label="已确认 GSV 来源（可选）"
                  :options="gsvOptions" allow-clear placeholder="选择品牌月度 GSV 依据" @update:value="selectGsvSource(segment, $event)" />
              </a-form-item>
            </div>
          </template>
        </fieldset>
        <div class="business-actions revenue-actions">
          <a-button html-type="submit" :loading="action === 'trial'">试算预估</a-button>
          <a-button type="primary" :loading="action === 'save'" :disabled="!canSave || !!action" @click="save">保存预估草稿</a-button>
        </div>
      </a-form>
      <section v-if="activeCalculation" aria-label="收入预估试算">
        <a-alert class="business-alert" :type="activeCalculation.estimated_amount === null ? 'warning' : 'success'" show-icon role="status"
          :message="activeCalculation.estimated_amount === null ? '本月收入预估待补齐' : '本月收入预估 ' + cash(activeCalculation.estimated_amount)" />
        <p v-for="issue in activeCalculation.issues" :key="issue">{{ issueLabels[issue] }}</p>
        <ul class="business-list" aria-label="逐段试算金额">
          <li v-for="(segment, index) in activeCalculation.segments" :key="segment.key">
            <strong>第 {{ index + 1 }} 段 · {{ cash(segment.estimated_amount) }}</strong>
            <div v-for="issue in segment.issues" :key="issue">{{ issueLabels[issue] }}</div>
          </li>
        </ul>
      </section>
    </template>
    <h2 class="revenue-history">预估版本</h2>
    <a-table row-key="id" :columns="historyColumns" :data-source="context.items" size="middle" :scroll="{ x: 855 }"
      :pagination="{ pageSize: 12 }" :locale="{ emptyText: '本月暂无预估版本。' }">
      <template #bodyCell="{ column, record }">
        <span v-if="column.key === 'revision'">V{{ record.revision_no }}</span>
        <span v-else-if="column.key === 'amount'">{{ cash(record.estimated_amount) }}</span>
        <a-tag v-else-if="column.key === 'status'" :color="record.status_code === 'CONFIRMED' ? 'success' : undefined">
          {{ statuses[record.status_code] }}
        </a-tag>
        <div v-else-if="column.key === 'actions'" class="business-actions">
          <a-button type="link" size="small" :disabled="!!action" @click="showRecord(record)">查看快照</a-button>
          <a-button type="link" size="small" :disabled="!!action" @click="showPenaltyReview(record)">核对项目扣罚</a-button>
          <a-button v-if="record.is_latest && record.status_code !== 'VOID'" type="link" size="small" :disabled="!!action"
            @click="showRecord(record, true)">更正预估</a-button>
          <a-popconfirm v-if="record.is_latest && record.status_code === 'DRAFT'" title="复核此版收入预估？"
            ok-text="确认" cancel-text="返回" @confirm="confirm(record)">
            <a-button type="link" size="small" :disabled="!!action">复核预估</a-button>
          </a-popconfirm>
        </div>
      </template>
    </a-table>
  </template>

  <a-modal wrap-class-name="business-dialog" :open="!!detail" title="收入预估快照" :width="700" :footer="null" @cancel="detail = undefined">
    <template v-if="detail">
      <p>预估 V{{ detail.revision_no }} · {{ statuses[detail.status_code] }} · {{ cash(detail.estimated_amount) }}</p>
      <p v-if="detail.confirmed_at" class="muted">复核时间 {{ formatBeijingDateTime(detail.confirmed_at) }}</p>
      <p v-if="detail.correction_reason">更正原因 {{ detail.correction_reason }}</p>
      <ul class="business-list">
        <li v-for="segment in detail.snapshot.segments" :key="segment.key">
          <strong>{{ dates(segment) }} · {{ cash(segment.estimated_amount) }}</strong>
          <p v-for="item in segment.terms" :key="item.id" class="muted">条款 V{{ item.revision_no }} · #{{ item.id }} {{ item.reference }}</p>
          <div v-if="segment.input.service_fee_amount !== undefined">服务费折算 {{ cash(segment.input.service_fee_amount) }} · {{ segment.input.service_fee_basis }}</div>
          <div v-if="segment.input.method">{{ methods[segment.input.method] }} · {{ cash(segment.input.basis_amount) }} · {{ segment.input.basis_reference }}</div>
          <div v-if="segment.applied_rate !== null">采用费率 {{ formatDecimal(segment.applied_rate) }}</div>
          <div v-if="segment.gsv_source">GSV {{ segment.gsv_source.period_month.slice(0, 7) }} · V{{ segment.gsv_source.revision_no }}
            · #{{ segment.gsv_source.id }} · {{ formatDecimal(segment.gsv_source.final_gsv) }} · {{ segment.gsv_source.confirmation_note }}</div>
          <div v-for="issue in segment.issues" :key="issue">{{ issueLabels[issue] }}</div>
        </li>
      </ul>
    </template>
  </a-modal>

  <a-modal wrap-class-name="business-dialog" :open="!!penaltyReview" title="项目扣罚核对" :width="660" :footer="null"
    @cancel="penaltyReview = undefined">
    <template v-if="penaltyReview">
      <p class="muted">业务月 {{ penaltyReview.period_month.slice(0, 7) }} · 预估 V{{ penaltyReview.estimate.revision_no }}
        · #{{ penaltyReview.estimate.id }} · {{ statuses[penaltyReview.estimate.status_code] }}</p>
      <a-alert v-if="penaltyReview.review_status !== 'READY'" type="warning" show-icon class="business-alert"
        :message="penaltyIssues[penaltyReview.review_status]" />
      <dl class="penalty-values">
        <div><dt>扣罚前预估</dt><dd>{{ cash(penaltyReview.estimate.estimated_amount) }}</dd></div>
        <div><dt>项目扣罚</dt><dd>{{ cash(penaltyReview.penalty_source?.project_penalty) }}</dd></div>
        <div><dt>扣罚后预估</dt><dd>{{ penaltyReview.adjusted_estimated_amount == null ? '待核对' : cash(penaltyReview.adjusted_estimated_amount) }}</dd></div>
      </dl>
      <template v-if="penaltyReview.penalty_source">
        <p class="penalty-source"><strong>本月已确认扣罚来源</strong> V{{ penaltyReview.penalty_source.revision_no }} · #{{ penaltyReview.penalty_source.id }}</p>
        <p class="muted penalty-source">{{ penaltyReview.penalty_source.source_system_code }} · {{ penaltyReview.penalty_source.source_record_key }}
          · 来源版本 {{ penaltyReview.penalty_source.source_version_key }} · {{ penaltyReview.penalty_source.source_line_key }}
          <template v-if="penaltyReview.penalty_source.source_reference"> · {{ penaltyReview.penalty_source.source_reference }}</template></p>
      </template>
      <p v-if="penaltyReview.pending_penalty_source">月度财务输入 V{{ penaltyReview.pending_penalty_source.revision_no }}
        · #{{ penaltyReview.pending_penalty_source.id }} · 待确认</p>
      <p v-if="penaltyReview.current_confirmed_estimate && penaltyReview.current_confirmed_estimate.id !== penaltyReview.estimate.id">
        当前已复核预估 V{{ penaltyReview.current_confirmed_estimate.revision_no }} · #{{ penaltyReview.current_confirmed_estimate.id }}</p>
      <p v-if="penaltyReview.pending_estimate && penaltyReview.pending_estimate.id !== penaltyReview.estimate.id">
        待复核预估 V{{ penaltyReview.pending_estimate.revision_no }} · #{{ penaltyReview.pending_estimate.id }}</p>
    </template>
  </a-modal>
</template>

<style scoped>
.revenue-filter, .revenue-segment, .revenue-actions { margin-bottom: 16px; }
.revenue-segment { min-width: 0; padding: 8px 12px; border: 1px solid var(--line); border-radius: 6px; }
.revenue-segment legend { width: auto; margin-bottom: 0; padding: 0 6px; font-size: inherit; font-weight: 600; }
.revenue-terms { overflow-wrap: anywhere; margin: 4px 0 8px; }
.revenue-history { margin: 16px 0 8px; font-size: 16px; }
.penalty-values { display: grid; grid-template-columns: repeat(auto-fit, minmax(130px, 1fr)); gap: 12px; }
.penalty-values > div { padding: 12px; border: 1px solid var(--line); border-radius: 6px; }
.penalty-values dd { margin: 4px 0 0; font-weight: 600; overflow-wrap: anywhere; }
.penalty-source { overflow-wrap: anywhere; }
</style>
