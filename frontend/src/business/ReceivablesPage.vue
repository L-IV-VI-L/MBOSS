<script setup lang="ts">
/** 财务录入正式应收，并按明确的到账凭证核销。 */
import { computed, onMounted, reactive, ref, watch } from 'vue'
import { errorMessage, request } from '../platform/api'
import ProjectReceiptsPanel from './ProjectReceiptsPanel.vue'
import './records.css'

type Action = 'create' | 'confirm' | 'allocate' | 'reverse' | 'complete'
interface Receivable {
  id: number
  receivable_no: string
  source_record_key: string | null
  amount: string | null
  balance: string | null
  recognized_on: string | null
  due_on: string | null
  status_code: string
  age_days: number | null
  overdue_days: number | null
  aging_bucket: string | null
}
interface Movement {
  id: number
  amount: string
  effective_on: string
  kind: 'ALLOCATE' | 'REVERSE'
  receipt_id?: number
  reversal_of_id?: number | null
}
interface Cash {
  id: number
  financial_record_key: string
  amount?: string
  collection_amount?: string
  available_amount?: string
}
interface Register {
  results: Receivable[]
  total_count: number
  page?: number
  page_size?: number
  totals: { outstanding: string | null; pending_count: number; buckets: Record<string, string> }
}
interface Detail extends Receivable {
  movements: Movement[]
  receipts: Cash[]
  refunds: Cash[]
}
interface Catalog { today: string; projects: { id: number; project_code: string; name: string }[] }

const base = '/api/preview/receivables/'
const labels: Record<string, string> = { create: '登记应收', confirm: '确认应收', allocate: '登记核销', reverse: '冲回核销', complete: '补齐期初资料' }
const statusLabels: Record<string, string> = { DRAFT: '待确认', CONFIRMED: '已确认', INCOMPLETE: '待核对', VOID: '已作废' }
const bucketLabels: Record<string, string> = {
  CURRENT: '未逾期', DAYS_01_30: '逾期 1～30 天', DAYS_31_60: '逾期 31～60 天',
  DAYS_61_90: '逾期 61～90 天', DAYS_91_PLUS: '逾期 91 天及以上',
}
const columns = [
  { title: '应收单号', key: 'number', dataIndex: 'receivable_no' },
  { title: '确认日', dataIndex: 'recognized_on', width: 116 },
  { title: '到期日', dataIndex: 'due_on', width: 116 },
  { title: '应收额（元）', dataIndex: 'amount', width: 126, align: 'right' as const },
  { title: '未核销（元）', key: 'balance', dataIndex: 'balance', width: 126, align: 'right' as const },
  { title: '账龄', key: 'age', width: 98 },
  { title: '逾期', key: 'overdue', width: 105 },
  { title: '状态', key: 'status', width: 104 },
  { title: '操作', key: 'actions', width: 135 },
]
const catalog = ref<Catalog>()
const projects = computed(() => catalog.value?.projects.map(p => ({ value: p.id, label: `${p.name} · ${p.project_code}` })) ?? [])
const project = ref<number>()
const asOf = ref('')
const page = ref(1)
const result = ref<Register>()
const detail = ref<Detail>()
const selected = ref<Receivable>()
const detailOpen = ref(false)
const action = ref<Action>()
const loading = ref(false)
const detailLoading = ref(false)
const saving = ref(false)
const failure = ref('')
const detailFailure = ref('')
const formFailure = ref('')
const notice = ref('')
const modalPopup = (trigger: HTMLElement) => trigger.closest<HTMLElement>('.ant-modal-content') ?? document.body
let listToken = 0
let detailToken = 0
let requestKey = ''
const form = reactive({
  receivableNo: '', source: '', dueOn: '', recognizedOn: '', openingAsOf: '', amount: '',
  receiptId: undefined as number | undefined, refundId: undefined as number | undefined, allocationId: undefined as number | undefined,
  effectiveOn: '',
})
function cashChoices(rows: Cash[] | undefined) {
  return rows?.map(row => ({
    value: row.id, label: `${row.financial_record_key} · ${row.available_amount ?? row.amount ?? row.collection_amount ?? '—'} 元`,
  })) ?? []
}
const allocations = computed(() => detail.value?.movements.filter(item => item.kind === 'ALLOCATE').map(item => ({
  value: item.id, label: `${item.effective_on} · ${item.amount} 元 · #${item.id}`,
})) ?? [])

async function list(targetPage = 1) {
  if (!project.value || !asOf.value) return
  const token = ++listToken
  loading.value = true
  failure.value = ''
  try {
    const query = new URLSearchParams({ project_id: String(project.value), as_of: asOf.value, page: String(targetPage) })
    const payload = await request<Register>(`${base}?${query}`)
    if (token === listToken) {
      result.value = payload
      page.value = targetPage
    }
  } catch (error) {
    if (token === listToken) {
      result.value = undefined
      failure.value = errorMessage(error)
    }
  } finally {
    if (token === listToken) loading.value = false
  }
}

async function view(row: Receivable) {
  const token = ++detailToken
  selected.value = row
  detail.value = undefined
  detailOpen.value = true
  detailLoading.value = true
  detailFailure.value = ''
  try {
    const payload = await request<Detail>(`${base}${row.id}/?as_of=${encodeURIComponent(asOf.value)}`)
    if (token === detailToken) detail.value = payload
  } catch (error) {
    if (token === detailToken) detailFailure.value = errorMessage(error)
  } finally {
    if (token === detailToken) detailLoading.value = false
  }
}

function openAction(mode: Action, row?: Receivable) {
  selected.value = row ?? selected.value
  action.value = mode
  formFailure.value = ''
  requestKey = crypto.randomUUID()
  Object.assign(form, {
    receivableNo: '', source: mode === 'complete' ? row?.source_record_key ?? '' : '',
    recognizedOn: mode === 'complete' ? row?.recognized_on ?? '' : catalog.value?.today ?? '',
    dueOn: mode === 'complete' ? row?.due_on ?? '' : '', openingAsOf: '', amount: '',
    receiptId: undefined, refundId: undefined, allocationId: undefined, effectiveOn: catalog.value?.today ?? '',
  })
}

async function save() {
  const mode = action.value
  if (!mode || !project.value || saving.value) return
  if (mode !== 'confirm' && (!form.amount && mode !== 'complete')) {
    formFailure.value = '请填写金额。'
    return
  }
  const row = selected.value
  if (mode !== 'create' && !row) return
  let values: Record<string, unknown> = {}
  if (mode === 'create') values = {
    project_id: project.value, request_key: requestKey, receivable_no: form.receivableNo.trim(),
    source_record_key: form.source.trim(), recognized_on: form.recognizedOn, due_on: form.dueOn, amount: form.amount,
    ...(form.openingAsOf ? { opening_as_of: form.openingAsOf } : {}),
  }
  if (mode === 'allocate') values = { request_key: requestKey, receipt_id: form.receiptId, amount: form.amount, effective_on: form.effectiveOn }
  if (mode === 'reverse') values = { request_key: requestKey, allocation_id: form.allocationId,
    amount: form.amount, effective_on: form.effectiveOn, ...(form.refundId ? { refund_id: form.refundId } : {}) }
  if (mode === 'complete') values = { source_record_key: form.source.trim(), recognized_on: form.recognizedOn, due_on: form.dueOn }
  saving.value = true
  formFailure.value = ''
  notice.value = ''
  try {
    await request(mode === 'create' ? base : `${base}${row!.id}/${mode}/`, 'POST', values)
    notice.value = `${labels[mode]}已保存`
    action.value = undefined
    await list(page.value)
    if (detailOpen.value && row) await view(row)
  } catch (error) {
    formFailure.value = errorMessage(error)
  } finally {
    saving.value = false
  }
}

watch([project, asOf], () => {
  ++listToken
  ++detailToken
  result.value = undefined
  detailOpen.value = false
  loading.value = false
  failure.value = ''
})

onMounted(async () => {
  try {
    catalog.value = await request<Catalog>('/api/preview/finance-sources/options/')
    asOf.value = catalog.value.today
    if (catalog.value.projects.length === 1) project.value = catalog.value.projects[0]?.id
  } catch (error) {
    failure.value = errorMessage(error)
  }
})
</script>

<template>
  <div class="page-heading"><h1>正式应收</h1></div>
  <a-form class="business-panel business-row" layout="vertical" @submit="list()">
    <a-form-item label="品牌项目" html-for="ar-project" required>
      <a-select id="ar-project" v-model:value="project" :options="projects" option-filter-prop="label" show-search />
    </a-form-item>
    <a-form-item label="余额截至日" html-for="ar-as-of" required>
      <a-input id="ar-as-of" v-model:value="asOf" type="date" />
    </a-form-item>
    <a-button class="query-action" html-type="submit" :loading="loading" :disabled="!project || !asOf">查询</a-button>
    <a-button type="primary" :disabled="!project || !asOf" @click="openAction('create')">登记应收</a-button>
    <ProjectReceiptsPanel :project-id="project" :project-name="catalog?.projects.find(p => p.id === project)?.name" :today="catalog?.today" />
  </a-form>
  <a-alert v-if="failure" class="business-alert" type="error" :message="failure" show-icon />
  <a-alert v-if="notice" class="business-alert" type="success" :message="notice" show-icon role="status" />
  <section class="business-panel business-table" aria-label="应收清单">
    <div v-if="result" class="business-actions ar-summary" role="status">
      <strong>未核销 {{ result.totals.outstanding ?? '—' }} 元</strong>
      <span class="muted">共 {{ result.total_count }} 笔 · 待核对 {{ result.totals.pending_count }} 笔</span>
    </div>
    <div v-if="result" class="business-actions ar-summary" aria-label="按逾期区间统计">
      <span v-for="(amount, bucket) in result.totals.buckets" :key="bucket" class="muted">{{ bucketLabels[bucket] ?? bucket }} {{ amount }} 元</span>
    </div>
    <a-table size="small" row-key="id" :columns="columns" :data-source="result?.results ?? []" :loading="loading" :scroll="{ x: 1100 }"
      :locale="{ emptyText: result ? '所选范围暂无应收' : '请选择品牌项目和截至日' }"
      :pagination="result ? { current: page, total: result.total_count, pageSize: result.page_size ?? 20, showSizeChanger: false, onChange: list } : false">
      <template #bodyCell="{ column, record }">
        <span v-if="column.key === 'balance'">{{ record.balance ?? '—' }}</span>
        <span v-else-if="column.key === 'age'">{{ record.age_days == null ? '—' : record.age_days + ' 天' }}</span>
        <span v-else-if="column.key === 'overdue'">{{ record.aging_bucket === 'SETTLED' ? '已结清' : record.overdue_days == null ? '—' : record.overdue_days > 0 ? record.overdue_days + ' 天' : '未逾期' }}</span>
        <a-tag v-else-if="column.key === 'status'" :color="record.status_code === 'CONFIRMED' ? 'success' : undefined">
          {{ statusLabels[record.status_code] ?? record.status_code }}
        </a-tag>
        <div v-else-if="column.key === 'actions'" class="business-actions">
          <a-button type="link" size="small" @click="view(record)">明细</a-button>
          <a-button v-if="record.status_code === 'DRAFT'" type="link" size="small" @click="openAction('confirm', record)">确认</a-button>
          <a-button v-if="record.status_code === 'INCOMPLETE'" type="link" size="small" @click="openAction('complete', record)">补齐</a-button>
        </div>
      </template>
    </a-table>
  </section>
  <a-drawer v-model:open="detailOpen" :title="selected?.receivable_no ?? '应收明细'" :width="'min(620px, 100vw)'">
    <a-spin :spinning="detailLoading">
      <a-alert v-if="detailFailure" type="error" :message="detailFailure" show-icon />
      <template v-if="detail">
        <div class="business-actions">
          <strong>未核销 {{ detail.balance ?? '—' }} 元</strong>
          <a-button v-if="detail.status_code === 'CONFIRMED'" type="primary" @click="openAction('allocate', detail)">核销</a-button>
          <a-button v-if="allocations.length" @click="openAction('reverse', detail)">冲回</a-button>
        </div>
        <ul v-if="detail.movements.length" class="business-list" aria-label="核销流水">
          <li v-for="movement in detail.movements" :key="movement.id">
            {{ movement.effective_on }} · {{ movement.kind === 'ALLOCATE' ? '核销' : '冲回' }} · {{ movement.amount }} 元
          </li>
        </ul>
        <p v-else class="muted">暂无核销流水。</p>
      </template>
    </a-spin>
  </a-drawer>
  <a-modal :open="!!action" :title="action ? labels[action] : ''" :z-index="1200" ok-text="提交" cancel-text="取消"
    wrap-class-name="business-dialog" :confirm-loading="saving" @ok="save" @cancel="!saving && (action = undefined)">
    <a-alert v-if="formFailure" class="business-alert" type="error" :message="formFailure" show-icon />
    <p v-if="action === 'confirm'">确认应收单 {{ selected?.receivable_no }}，金额 {{ selected?.amount }} 元？</p>
    <a-form v-else layout="vertical" class="business-grid" @submit.prevent="save">
      <a-form-item v-if="action === 'create'" label="应收单号" html-for="ar-no" required>
        <a-input id="ar-no" v-model:value="form.receivableNo" />
      </a-form-item>
      <a-form-item v-if="action === 'create' || action === 'complete'" label="原始单号" html-for="ar-origin" :required="!form.openingAsOf">
        <a-input id="ar-origin" v-model:value="form.source" />
      </a-form-item>
      <template v-if="action === 'create' || action === 'complete'">
        <a-form-item label="应收确认日" html-for="ar-recognized" :required="!form.openingAsOf"><a-input id="ar-recognized" v-model:value="form.recognizedOn" type="date" /></a-form-item>
        <a-form-item label="到期日" html-for="ar-due" :required="!form.openingAsOf"><a-input id="ar-due" v-model:value="form.dueOn" type="date" /></a-form-item>
        <a-form-item v-if="action === 'create'" label="期初截止日（期初应收填写）" html-for="ar-opening"><a-input id="ar-opening" v-model:value="form.openingAsOf" type="date" /></a-form-item>
      </template>
      <a-form-item v-if="action && action !== 'complete'" label="金额（元）" html-for="ar-amount" required>
        <a-input id="ar-amount" v-model:value="form.amount" inputmode="decimal" />
      </a-form-item>
      <a-form-item v-if="action === 'allocate'" label="已确认到账凭证" html-for="ar-receipt" required>
        <a-select id="ar-receipt" v-model:value="form.receiptId" :options="cashChoices(detail?.receipts)"
          :get-popup-container="modalPopup" placeholder="选择到账凭证" />
      </a-form-item>
      <template v-if="action === 'reverse'">
        <a-form-item label="原核销" html-for="ar-allocation" required>
          <a-select id="ar-allocation" v-model:value="form.allocationId" :options="allocations" :get-popup-container="modalPopup" />
        </a-form-item>
        <a-form-item label="退款凭证（如适用）" html-for="ar-refund">
          <a-select id="ar-refund" v-model:value="form.refundId" :options="cashChoices(detail?.refunds)" :get-popup-container="modalPopup" allow-clear />
        </a-form-item>
      </template>
      <a-form-item v-if="action === 'allocate' || action === 'reverse'" label="生效日期" html-for="ar-effective" required>
        <a-input id="ar-effective" v-model:value="form.effectiveOn" type="date" />
      </a-form-item>
    </a-form>
  </a-modal>
</template>

<style scoped>
.ar-summary { margin-bottom: 12px; }
</style>
