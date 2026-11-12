<script setup lang="ts">
/** 按明确的财务来源和品牌金额登记共享费用分摊。 */
import { computed, reactive, ref, watch } from 'vue'
import { ApiError, errorMessage, request } from '../platform/api'

interface Source {
  id: number; label: string; expense_key: string; revision_no: number; amount: string; latest_allocation_id: number | null
}
interface Share { project_id: number; project_name: string; amount: string }
interface Allocation {
  id: number; expense_input_id: number; expense_key: string; expense_revision_no?: number; period_month: string; revision_no: number
  supersedes_id: number | null; status_code: string; source_amount: string; allocated_amount: string; unallocated_amount: string
  basis: string; shares: Share[]; is_latest: boolean; is_current: boolean; requires_review: boolean; correction_reason: string | null
}
interface Context { expense_options: Source[]; project_options: { id: number; label: string }[]; items: Allocation[] }
interface ShareDraft { key: number; projectId?: number; amount: string }

const props = defineProps<{ defaultMonth: string }>()
const base = '/api/preview/shared-expenses/'
const month = ref(props.defaultMonth)
const appliedMonth = ref('')
const context = ref<Context>()
const loading = ref(false)
const saving = ref(false)
const refreshingSources = ref(false)
const editor = ref(false)
const previous = ref<Allocation>()
const review = ref<{ record: Allocation; confirm: boolean }>()
const error = ref('')
const editorError = ref('')
const reviewError = ref('')
const reviewNeedsRefresh = ref(false)
const sourceNeedsRefresh = ref(false)
const sourceChanged = ref(false)
const notice = ref('')
let generation = 0
let sequence = 0
let submission: { content: string; key: string } | undefined
const draft = reactive({ sourceId: undefined as number | undefined, basis: '', reason: '', shares: [] as ShareDraft[] })
const current = computed(() => month.value === appliedMonth.value ? context.value : undefined)
const newSources = computed(() => current.value?.expense_options.filter(source => source.latest_allocation_id == null) ?? [])
const choices = computed(() => previous.value
  ? current.value?.expense_options.filter(source => source.expense_key === previous.value?.expense_key) ?? [] : newSources.value)
const selected = computed(() => choices.value.find(source => source.id === draft.sourceId))
const sourceOptions = computed(() => choices.value.map(source => ({ value: source.id, label: source.label })))
const states: Record<string, string> = { DRAFT: '待确认', CONFIRMED: '已确认', INCOMPLETE: '待补齐', VOID: '已作废' }
const columns = [
  { key: 'source', title: '费用来源及分摊版本', width: 230 },
  { key: 'source_amount', title: '来源金额（元）', dataIndex: 'source_amount', width: 130, align: 'right' as const },
  { key: 'allocated_amount', title: '已分摊（元）', dataIndex: 'allocated_amount', width: 130, align: 'right' as const },
  { key: 'unallocated_amount', title: '未分配余额（元）', dataIndex: 'unallocated_amount', width: 155, align: 'right' as const },
  { key: 'state', title: '状态', width: 165 },
  { key: 'actions', title: '操作', width: 220 },
]
const popup = (trigger: HTMLElement) => trigger.closest<HTMLElement>('.ant-modal-content') ?? document.body

function cents(value: string) {
  const match = /^(-?)(\d{1,16})(?:\.(\d{1,2}))?$/.exec(value.trim())
  if (!match) return undefined
  const units = BigInt(match[2]!) * 100n + BigInt((match[3] ?? '').padEnd(2, '0'))
  return match[1] ? -units : units
}

function money(units: bigint) {
  const absolute = units < 0n ? -units : units
  return `${units < 0n ? '-' : ''}${absolute / 100n}.${String(absolute % 100n).padStart(2, '0')}`
}

const amounts = computed(() => {
  const total = selected.value ? cents(selected.value.amount) : undefined
  const shares = draft.shares.map(line => cents(line.amount))
  const available = new Set(current.value?.project_options.map(project => project.id))
  if (total === undefined || shares.some(value => value === undefined)
    || draft.shares.some(line => !line.projectId || !available.has(line.projectId))) return undefined
  const valid = shares.filter((value): value is bigint => value !== undefined)
  const allocated = valid.reduce((sum, value) => sum + value, 0n)
  const signMatches = valid.every(value => total < 0n ? value < 0n : value > 0n)
  const withinAmount = total < 0n ? allocated >= total : allocated <= total
  return { allocated: money(allocated), unallocated: money(total - allocated), isValid: signMatches && withinAmount }
})

function sourceLabel(record: Allocation) {
  return current.value?.expense_options.find(source => source.id === record.expense_input_id)?.label
    ?? `${record.expense_key}${record.expense_revision_no ? ' · 来源第 ' + record.expense_revision_no + ' 版' : ''} · #${record.expense_input_id}`
}

function hasCurrentSource(record: Allocation) {
  return !!current.value?.expense_options.some(source => source.expense_key === record.expense_key)
}

function shareOptions(row: ShareDraft) {
  return (current.value?.project_options ?? []).filter(project => !draft.shares.some(line =>
    line.key !== row.key && line.projectId === project.id,
  )).map(project => ({ value: project.id, label: project.label }))
}

function newShare(share?: Share, retainAmount = true): ShareDraft {
  const projectId = share && current.value?.project_options.some(project => project.id === share.project_id) ? share.project_id : undefined
  return { key: ++sequence, projectId, amount: retainAmount && projectId ? share?.amount ?? '' : '' }
}

async function load() {
  const token = ++generation
  const period = month.value
  if (!period) { loading.value = false; return false }
  error.value = ''
  loading.value = true
  try {
    const data = await request<Context>(`${base}?period_month=${period}-01`)
    if (token !== generation) return false
    context.value = data
    appliedMonth.value = period
    return true
  } catch (failure) {
    if (token === generation) error.value = errorMessage(failure)
    return false
  } finally { if (token === generation) loading.value = false }
}

watch(() => props.defaultMonth, value => { if (!month.value) month.value = value })
watch(month, () => { notice.value = ''; void load() }, { immediate: true })

function open(record?: Allocation) {
  if (!current.value || loading.value || error.value) return
  previous.value = record
  const stillAvailable = record && choices.value.some(source => source.id === record.expense_input_id)
  Object.assign(draft, { sourceId: stillAvailable ? record.expense_input_id : undefined,
    basis: stillAvailable ? record.basis : '', reason: '',
    shares: record ? record.shares.map(share => newShare(share, !!stillAvailable)) : [newShare()] })
  sourceChanged.value = !!record && !stillAvailable
  sourceNeedsRefresh.value = false
  submission = undefined
  editorError.value = ''
  notice.value = ''
  editor.value = true
}

function chooseSource(id?: number) {
  if (draft.sourceId === id) return
  const replacing = draft.sourceId !== undefined
  draft.sourceId = id
  if (replacing) {
    draft.basis = ''
    for (const share of draft.shares) share.amount = ''
  }
  editorError.value = ''
}

async function refreshSources() {
  if (saving.value || refreshingSources.value) return
  refreshingSources.value = true
  try {
    if (!await load()) { editorError.value = '费用来源读取失败，请重试。'; return }
    if (draft.sourceId && !selected.value) {
      chooseSource()
      sourceChanged.value = true
    }
    if (previous.value && !current.value?.items.find(item => item.id === previous.value?.id)?.is_latest) {
      editorError.value = '已有更新的分摊版本，请关闭本次编辑并从最新记录更正。'
      return
    }
    sourceNeedsRefresh.value = false
    editorError.value = ''
  } finally { refreshingSources.value = false }
}

async function save() {
  if (!editor.value || saving.value || refreshingSources.value || sourceNeedsRefresh.value) return
  editorError.value = ''
  const source = selected.value
  if (!source || !draft.basis.trim() || (previous.value && !draft.reason.trim())) {
    editorError.value = '请选择已确认共享费用来源，并填写分摊依据及所需的更正原因。'
    return
  }
  if (!amounts.value?.isValid || draft.shares.some(line => !line.projectId)) {
    editorError.value = '请选择每个分摊品牌项目并填写两位小数以内的非零金额。金额须与费用来源同号，合计不得超过来源金额。'
    return
  }
  const input = { expense_input_id: source.id, basis: draft.basis.trim(),
    shares: draft.shares.map(line => ({ project_id: line.projectId, amount: line.amount.trim() })),
    supersedes_id: previous.value?.id, correction_reason: previous.value ? draft.reason.trim() : undefined }
  const content = JSON.stringify(input)
  if (submission?.content !== content) submission = { content, key: crypto.randomUUID() }
  saving.value = true
  try {
    const row = await request<Allocation>(base, 'POST', { ...input, request_key: submission.key })
    editor.value = false
    notice.value = `已保存共享费用分摊 V${row.revision_no}。`
    await load()
  } catch (failure) {
    if (failure instanceof ApiError && [400, 409].includes(failure.status)) {
      sourceNeedsRefresh.value = true
      editorError.value = '费用来源、分摊基线或录入内容需核对。请重新读取费用来源。'
    } else editorError.value = errorMessage(failure)
  } finally { saving.value = false }
}

function openReview(record: Allocation, confirm = false) {
  review.value = { record, confirm }
  reviewError.value = ''
  reviewNeedsRefresh.value = false
  notice.value = ''
}

async function confirm() {
  const record = review.value?.record
  if (!review.value?.confirm || !record || saving.value || reviewNeedsRefresh.value) return
  reviewError.value = ''
  saving.value = true
  try {
    const row = await request<Allocation>(`${base}${record.id}/confirm/`, 'POST', {})
    review.value = undefined
    notice.value = `已确认共享费用分摊 V${row.revision_no}。`
    await load()
  } catch (failure) {
    reviewNeedsRefresh.value = failure instanceof ApiError && [400, 409].includes(failure.status)
    reviewError.value = reviewNeedsRefresh.value
      ? '费用来源或分摊版本已变化。请关闭后重新查询并登记更正。' : errorMessage(failure)
    await load()
  } finally { saving.value = false }
}
</script>

<template>
  <a-alert v-if="error" class="business-alert" type="error" show-icon role="alert" :message="error" />
  <a-alert v-if="notice" class="business-alert" type="success" show-icon role="status" :message="notice" />
  <a-form class="business-row shared-controls" layout="vertical" :colon="false" @submit="load">
    <a-form-item label="共享费用归属月" html-for="shared-expense-month" required>
      <a-input id="shared-expense-month" v-model:value="month" type="month" />
    </a-form-item>
    <a-button html-type="submit" :disabled="!month" :loading="loading">查询共享费用</a-button>
    <a-button type="primary" :disabled="loading || !!error || !newSources.length" @click="open()">登记共享费用分摊</a-button>
  </a-form>
  <p v-if="current && !current.expense_options.length" class="muted">请先在「费用来源」确认一笔共享费用。</p>
  <a-table row-key="id" :columns="columns" :data-source="current?.items ?? []" :loading="loading" :scroll="{ x: 1030 }"
    :pagination="{ pageSize: 12, showSizeChanger: false }" :locale="{ emptyText: '本月暂无共享费用分摊' }">
    <template #bodyCell="{ column, record }">
      <template v-if="column.key === 'source'">
        <strong>{{ sourceLabel(record) }}</strong><div class="muted">分摊 V{{ record.revision_no }}</div>
      </template>
      <template v-else-if="column.key === 'state'">
        <a-tag :color="record.status_code === 'CONFIRMED' ? 'success' : 'default'">{{ states[record.status_code] ?? record.status_code }}</a-tag>
        <div v-if="record.requires_review" class="muted">费用来源已改版，待复核</div>
        <div v-if="record.is_latest && !hasCurrentSource(record)" class="muted">本月无可用的新版共享来源，请核对费用归属。</div>
        <div v-else-if="record.is_current" class="muted">当前确认版本</div>
        <div v-else-if="!record.is_latest" class="muted">历史版本</div>
      </template>
      <div v-else-if="column.key === 'actions'" class="business-actions">
        <a-button type="link" size="small" @click="openReview(record)">查看分摊</a-button>
        <a-button v-if="record.is_latest && record.status_code === 'DRAFT' && !record.requires_review"
          type="link" size="small" :disabled="loading || !!error" @click="openReview(record, true)">确认分摊</a-button>
        <a-button v-if="record.is_latest && record.status_code !== 'VOID'" type="link" size="small"
          :disabled="loading || !!error || !hasCurrentSource(record)"
          @click="open(record)">更正分摊</a-button>
      </div>
    </template>
  </a-table>

  <a-modal :open="editor" :title="previous ? '更正共享费用分摊' : '登记共享费用分摊'" ok-text="保存分摊草稿" cancel-text="取消"
    :width="700" wrap-class-name="business-dialog" :mask-closable="false" :keyboard="!saving && !refreshingSources"
    :confirm-loading="saving" :ok-button-props="{ disabled: sourceNeedsRefresh || refreshingSources }"
    @ok="save" @cancel="!saving && !refreshingSources && (editor = false)">
    <a-alert v-if="editorError" class="business-alert" type="error" show-icon role="alert" :message="editorError" />
    <a-button v-if="sourceNeedsRefresh" :loading="refreshingSources" @click="refreshSources">重新读取费用来源</a-button>
    <a-alert v-if="sourceChanged" class="business-alert" type="warning" show-icon
      message="原费用来源已改版。请选择当前确认版本，并重新核对金额和依据。" />
    <a-form v-if="editor" layout="vertical" :colon="false" :disabled="saving || refreshingSources" @finish="save">
      <a-form-item label="已确认共享费用来源" html-for="shared-expense-source" required>
        <a-select id="shared-expense-source" :value="draft.sourceId" aria-label="已确认共享费用来源" :options="sourceOptions"
          show-search option-filter-prop="label" :get-popup-container="popup" placeholder="选择费用来源及版本" @update:value="chooseSource" />
      </a-form-item>
      <a-form-item label="分摊依据" html-for="shared-expense-basis" required>
        <a-textarea id="shared-expense-basis" v-model:value="draft.basis" :rows="2" :maxlength="4000" />
      </a-form-item>
      <dl v-if="selected" class="shared-totals" aria-live="polite">
        <div><dt>来源金额（元）</dt><dd>{{ selected.amount }}</dd></div>
        <div><dt>已分摊（元）</dt><dd>{{ amounts?.isValid ? amounts.allocated : '待核对' }}</dd></div>
        <div><dt>未分配余额（元）</dt><dd>{{ amounts?.isValid ? amounts.unallocated : '待核对' }}</dd></div>
      </dl>
      <fieldset v-for="(line, index) in draft.shares" :key="line.key" class="shared-line">
        <legend>分摊项目 {{ index + 1 }}</legend>
        <div class="business-grid">
          <a-form-item :label="`分摊品牌项目 ${index + 1}`" :html-for="`shared-project-${line.key}`" required>
            <a-select :id="`shared-project-${line.key}`" v-model:value="line.projectId" :aria-label="`分摊品牌项目 ${index + 1}`"
              :options="shareOptions(line)" :get-popup-container="popup" show-search option-filter-prop="label" />
          </a-form-item>
          <a-form-item :label="`分摊金额 ${index + 1}（元）`" :html-for="`shared-amount-${line.key}`" required>
            <a-input :id="`shared-amount-${line.key}`" v-model:value="line.amount" inputmode="decimal" />
          </a-form-item>
        </div>
        <a-button type="link" size="small" @click="draft.shares.splice(index, 1)">移除此项目</a-button>
      </fieldset>
      <div class="business-actions">
        <a-button size="small" :disabled="draft.shares.length >= 200 || draft.shares.length >= (current?.project_options.length ?? 0)"
          @click="draft.shares.push(newShare())">添加分摊项目</a-button>
        <span v-if="!draft.shares.length" class="muted">本笔费用全部保留为未分配。</span>
      </div>
      <a-form-item v-if="previous" class="shared-reason" label="更正原因" html-for="shared-expense-reason" required>
        <a-textarea id="shared-expense-reason" v-model:value="draft.reason" :rows="2" :maxlength="4000" />
      </a-form-item>
    </a-form>
  </a-modal>

  <a-modal :open="!!review" :title="review?.confirm ? '确认共享费用分摊' : '共享费用分摊明细'" :width="630"
    wrap-class-name="business-dialog" :mask-closable="false" :keyboard="!saving" :footer="review?.confirm ? undefined : null"
    ok-text="确认分摊" cancel-text="返回" :confirm-loading="saving" :ok-button-props="{ disabled: reviewNeedsRefresh }"
    @ok="confirm" @cancel="!saving && (review = undefined)">
    <a-alert v-if="reviewError" class="business-alert" type="error" show-icon role="alert" :message="reviewError" />
    <template v-if="review">
      <p><strong>{{ sourceLabel(review.record) }}</strong> · 分摊 V{{ review.record.revision_no }}</p>
      <p class="muted">{{ review.record.basis }}</p>
      <p v-if="review.record.correction_reason" class="muted">更正依据 {{ review.record.correction_reason }}</p>
      <dl class="shared-totals">
        <div><dt>来源金额（元）</dt><dd>{{ review.record.source_amount }}</dd></div>
        <div><dt>已分摊（元）</dt><dd>{{ review.record.allocated_amount }}</dd></div>
        <div><dt>未分配余额（元）</dt><dd>{{ review.record.unallocated_amount }}</dd></div>
      </dl>
      <ul v-if="review.record.shares.length" class="business-list" aria-label="分摊品牌及金额">
        <li v-for="share in review.record.shares" :key="share.project_id">{{ share.project_name }} · {{ share.amount }} 元</li>
      </ul>
      <p v-else class="muted">本笔费用全部保留为未分配。</p>
    </template>
  </a-modal>
</template>

<style scoped>
.shared-controls { margin-bottom: 12px; }
.shared-totals { display: flex; flex-wrap: wrap; gap: 8px 20px; margin: 12px 0; color: var(--muted); }
.shared-totals dd { margin: 4px 0 0; color: var(--ink); font-weight: 600; font-variant-numeric: tabular-nums; }
.shared-line { min-width: 0; margin: 12px 0; padding: 8px 12px; border: 1px solid var(--line); border-radius: var(--radius); }
.shared-line legend { width: auto; padding: 0 4px; font-size: 14px; }
.shared-reason { margin-top: 12px; }
</style>
