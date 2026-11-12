<script setup lang="ts">
/** 固定本次采用的财务事实、费用范围及人工分摊版本。 */
import { computed, onMounted, reactive, ref } from 'vue'
import { ApiError, errorMessage, request } from '../platform/api'
import { sourceReviewAffects, sourceReviewMessages, sourceReviewStatus, type MonthResultSourceReview, type ReviewField } from './month-result-source-review'
import './records.css'

interface Choice { id: number; label: string }
interface ProjectChoice { id: number; name: string; project_code: string }
interface Expense { expense_input_id: number; component_code: string }
interface SharedExpense { expense_allocation_id: number; component_code: string }
interface SharedExpenseChoice extends Choice { expense_key: string; revision_no: number; amount: string }
interface SharedExpenseEvidence extends SharedExpense { expense_key: string; revision_no: number; amount: string }
interface Selection {
  project_version_id: number; settlement_feedback_ids: number[]; expense_sources: Expense[];
  complete_cost_components: string[]; include_sales_expense: boolean | null;
  finance_input_id: number | null; allocation_batch_id: number | null;
  current_month_metric_id: number | null; previous_month_metric_id: number | null;
  shared_expense_sources?: SharedExpense[]
}
interface Result extends MonthResultSourceReview {
  id: number; revision_no: number; status_code: string; result_basis_code: string; source_count: number;
  incomplete_reason: string | null; inputs: Selection;
  recognized_income_amount: string | null; business_cost: string | null; labor_cost: string | null;
  management_cost: string | null; sales_expense: string | null; total_cost: string | null; profit_amount: string | null;
  is_current_confirmed?: boolean; shared_expense_evidence?: SharedExpenseEvidence[]
}
interface MonthContext {
  period_month: string; project_versions: Choice[]; settlements: Choice[]; expenses: Choice[];
  finance_inputs: Choice[]; allocations: Choice[]; current_metrics: Choice[]; previous_metrics: Choice[]; results: Result[];
  shared_expenses?: SharedExpenseChoice[]
}
const components = [
  { value: 'BUSINESS_COST', label: '主营成本' }, { value: 'MANAGEMENT_COST', label: '管理费用' }, { value: 'SALES_COST', label: '销售费用' },
]
const salesTreatments = [{ value: 'INCLUDE', label: '计入总成本' }, { value: 'EXCLUDE', label: '单列销售费用' }]
const statuses: Record<string, string> = { DRAFT: '待确认', CONFIRMED: '已确认', INCOMPLETE: '待补齐', VOID: '已作废' }
const columns = [
  { key: 'revision', title: '结果版本', width: 100 }, { key: 'income', title: '确认收入（元）', width: 130 },
  { key: 'cost', title: '成本构成（元）', width: 235 }, { key: 'profit', title: '利润（元）', width: 115 },
  { key: 'status', title: '状态', width: 190 }, { key: 'actions', title: '操作', width: 220 },
]
const projects = ref<ProjectChoice[]>([])
const projectId = ref<number>()
const month = ref('')
const data = ref<MonthContext>()
const loading = ref(false)
const saving = ref(false)
const error = ref('')
const formError = ref('')
const notice = ref('')
const editing = ref(false)
const previous = ref<Result>()
const confirming = ref<Result>()
const detail = ref<Result>()
let generation = 0
let sharedSequence = 0
const popup = (trigger: HTMLElement) => trigger.closest<HTMLElement>('.ant-modal-content') ?? document.body
const projectChoices = computed(() => projects.value.map(row => ({ label: `${row.name} · ${row.project_code}`, value: row.id })))
const matchingContext = computed(() => data.value?.period_month.slice(0, 7) === month.value)
const visibleResults = computed(() => matchingContext.value ? data.value?.results ?? [] : [])
function currentAmount(record: Result, field: Exclude<ReviewField, 'selected_income_amount'>) {
  const current = record.is_current_confirmed || record.id === visibleResults.value[0]?.id
  return current && sourceReviewAffects(record, field) ? '待复核' : record[field] ?? '—'
}
const detailShared = computed(() => {
  if (!detail.value) return []
  if (detail.value.shared_expense_evidence?.length) return detail.value.shared_expense_evidence
  return (detail.value.inputs.shared_expense_sources ?? []).map(item => ({
    ...item, expense_key: undefined, revision_no: undefined, amount: undefined,
  }))
})

function newExpense() {
  return { id: undefined as number | undefined, component: 'BUSINESS_COST' }
}
function newSharedExpense(item?: SharedExpense) {
  const available = item && data.value?.shared_expenses?.some(source => source.id === item.expense_allocation_id)
  return { key: ++sharedSequence, id: available ? item?.expense_allocation_id : undefined,
    previousId: item && !available ? item.expense_allocation_id : undefined, component: item?.component_code }
}
function blank() {
  return {
    version: data.value?.project_versions.length === 1 ? data.value.project_versions[0]?.id : undefined,
    settlement: [] as number[], expenses: [] as ReturnType<typeof newExpense>[], complete: [] as string[],
    shared: [] as ReturnType<typeof newSharedExpense>[],
    sales: undefined as string | undefined, finance: undefined as number | undefined, allocation: undefined as number | undefined,
    current: undefined as number | undefined, priorMetric: undefined as number | undefined, reason: '',
  }
}
const draft = reactive(blank())

function options(rows: Choice[] = []) {
  return rows.map(row => ({ label: row.label, value: row.id }))
}

function sharedOptions(line: ReturnType<typeof newSharedExpense>) {
  return (data.value?.shared_expenses ?? []).filter(source => !draft.shared.some(item => item.key !== line.key && item.id === source.id))
    .map(source => ({ value: source.id, label: source.label }))
}

function sharedAmount(id?: number) {
  const source = data.value?.shared_expenses?.find(item => item.id === id)
  return source ? `该品牌确认份额 ${source.amount} 元` : undefined
}

function componentLabel(code: string) {
  return components.find(item => item.value === code)?.label ?? code
}

async function load() {
  if (!projectId.value || !month.value) return
  const requestId = ++generation
  loading.value = true
  error.value = ''
  try {
    const query = new URLSearchParams({ project_id: String(projectId.value), period_month: month.value + '-01' })
    const next = await request<MonthContext>('/api/preview/month-results/?' + query)
    if (requestId === generation) data.value = next
  } catch (failure) {
    if (requestId === generation) {
      data.value = undefined
      error.value = errorMessage(failure)
    }
  } finally {
    if (requestId === generation) loading.value = false
  }
}

async function initialize() {
  loading.value = true
  error.value = ''
  try {
    const [list, current] = await Promise.all([
      request<{ items: ProjectChoice[] }>('/api/preview/projects/'),
      request<MonthContext>('/api/preview/month-results/'),
    ])
    projects.value = list.items
    projectId.value = list.items[0]?.id
    month.value = current.period_month.slice(0, 7)
    await load()
  } catch (failure) {
    error.value = errorMessage(failure)
  } finally {
    loading.value = false
  }
}

function changeProject(id: number) {
  projectId.value = id
  data.value = undefined
  notice.value = ''
  detail.value = undefined
  void load()
}

function open(record?: Result) {
  if (!matchingContext.value || loading.value) return
  previous.value = record
  const values = record?.inputs
  const available = (items: Choice[] | undefined, id: number | null) => items?.some(item => item.id === id) ? id ?? undefined : undefined
  Object.assign(draft, blank(), values ? {
    version: values.project_version_id,
    settlement: values.settlement_feedback_ids.filter(id => available(data.value?.settlements, id) !== undefined),
    expenses: values.expense_sources.map(item => ({ id: available(data.value?.expenses, item.expense_input_id), component: item.component_code })),
    shared: (values.shared_expense_sources ?? []).map(newSharedExpense),
    complete: [...values.complete_cost_components], sales: values.include_sales_expense === null
      ? undefined : values.include_sales_expense ? 'INCLUDE' : 'EXCLUDE',
    finance: available(data.value?.finance_inputs, values.finance_input_id), allocation: available(data.value?.allocations, values.allocation_batch_id),
    current: values.current_month_metric_id ?? undefined, priorMetric: values.previous_month_metric_id ?? undefined,
  } : {})
  formError.value = ''
  notice.value = ''
  editing.value = true
}

async function save() {
  if (!data.value || !projectId.value || !matchingContext.value || saving.value) return
  const scope = data.value
  saving.value = true
  formError.value = ''
  try {
    if (!draft.version) throw new Error('请选择适用的项目归属版本。')
    if (previous.value && !draft.reason.trim()) throw new Error('请填写更正原因。')
    const expenses = draft.expenses.map(item => {
      if (!item.id) throw new Error('请为每行选择费用来源及用途。')
      return { expense_input_id: item.id, component_code: item.component }
    })
    const shared = draft.shared.map(item => {
      if (!item.id || !item.component || !data.value?.shared_expenses?.some(source => source.id === item.id)) {
        throw new Error('请为每行重新核对当前共享费用分摊和费用用途。无需采用的分摊可移除。')
      }
      return { expense_allocation_id: item.id, component_code: item.component }
    })
    const result = await request<{ status_code: string; revision_no: number }>('/api/preview/month-results/', 'POST', {
      project_id: projectId.value, period_month: scope.period_month, project_version_id: draft.version,
      settlement_feedback_ids: draft.settlement, expense_sources: expenses, complete_cost_components: draft.complete,
      include_sales_expense: draft.sales ? draft.sales === 'INCLUDE' : undefined, finance_input_id: draft.finance,
      allocation_batch_id: draft.allocation, current_month_metric_id: draft.current, previous_month_metric_id: draft.priorMetric,
      shared_expense_sources: shared.length ? shared : undefined,
      supersedes_id: previous.value?.id, correction_reason: previous.value ? draft.reason.trim() : undefined,
    })
    notice.value = '已保存 V' + result.revision_no + ' · ' + (statuses[result.status_code] ?? result.status_code)
    editing.value = false
    await load()
  } catch (failure) {
    if (failure instanceof ApiError && [400, 409].includes(failure.status) && draft.shared.length) {
      await load()
      const fresh = data.value
      const available = new Set(fresh?.shared_expenses?.map(source => source.id))
      const changed = fresh ? draft.shared.filter(line => line.id && !available.has(line.id)) : []
      for (const line of changed) { line.previousId = line.id; line.id = undefined }
      formError.value = changed.length ? '所选共享费用分摊已改版，请重新选择。' : '请重新核对共享费用及其他月结来源。'
    } else formError.value = failure instanceof Error && failure.constructor === Error ? failure.message : errorMessage(failure)
  } finally {
    saving.value = false
  }
}

function openConfirm(record: Result) {
  if (sourceReviewStatus(record)) return
  confirming.value = record
  formError.value = ''
  notice.value = ''
}

async function confirm() {
  if (!confirming.value || !projectId.value || saving.value || sourceReviewStatus(confirming.value)) return
  saving.value = true
  formError.value = ''
  try {
    await request('/api/preview/month-results/' + confirming.value.id + '/confirm/', 'POST', { project_id: projectId.value })
    confirming.value = undefined
    notice.value = '月度经营结果已确认。'
    await load()
  } catch (failure) {
    if (failure instanceof ApiError && failure.status === 409) {
      formError.value = '费用已被其他品牌当前月结采用，请先复核并更新受影响的月结，再确认此版。'
    } else if (failure instanceof ApiError && failure.status === 400) {
      const id = confirming.value?.id
      await load()
      const refreshed = data.value?.results.find(item => item.id === id)
      if (refreshed && sourceReviewStatus(refreshed)) {
        confirming.value = refreshed
        formError.value = '采用来源已发生变动，请关闭并更正月度结果。'
      } else formError.value = errorMessage(failure)
    } else formError.value = errorMessage(failure)
  } finally {
    saving.value = false
  }
}

onMounted(initialize)
</script>

<template>
  <header class="page-heading"><h1>月度经营结果</h1></header>
  <a-alert v-if="error" class="business-alert" type="error" show-icon role="alert" :message="error">
    <template #action><a-button size="small" @click="projectId ? load() : initialize()">重试</a-button></template>
  </a-alert>
  <a-alert v-if="notice" class="business-alert" type="success" show-icon role="status" :message="notice" />
  <a-form class="business-panel business-row" layout="vertical" :colon="false" @submit="load">
    <a-form-item label="项目" html-for="month-result-project" required>
      <a-select id="month-result-project" :value="projectId" aria-label="项目" :options="projectChoices" show-search
        option-filter-prop="label" placeholder="选择项目" @update:value="changeProject" />
    </a-form-item>
    <a-form-item label="归属月" html-for="month-result-month" required>
      <a-input id="month-result-month" v-model:value="month" type="month" />
    </a-form-item>
    <a-button html-type="submit" :disabled="!projectId || !month" :loading="loading">查询月度结果</a-button>
  </a-form>
  <section class="business-panel business-table" aria-label="项目月度结果">
    <div class="business-actions month-result-actions">
      <a-button type="primary" :disabled="loading || !matchingContext || !data?.project_versions.length || !!visibleResults.length"
        @click="open()">生成月度结果</a-button>
    </div>
    <a-table row-key="id" :columns="columns" :data-source="visibleResults" :loading="loading" :pagination="false"
      :scroll="{ x: 1000 }" size="middle" :locale="{ emptyText: '所选项目和月份暂无经营结果' }">
      <template #bodyCell="{ column, record }">
        <template v-if="column.key === 'revision'">V{{ record.revision_no }}<span class="month-result-detail">{{ record.source_count }} 条来源</span></template>
        <template v-else-if="column.key === 'income'">{{ currentAmount(record, 'recognized_income_amount') }}</template>
        <template v-else-if="column.key === 'cost'">
          <strong>{{ currentAmount(record, 'total_cost') }}</strong>
          <span class="month-result-detail">主营 {{ currentAmount(record, 'business_cost') }} · 人工 {{ currentAmount(record, 'labor_cost') }}</span>
          <span class="month-result-detail">管理 {{ currentAmount(record, 'management_cost') }} · 销售 {{ currentAmount(record, 'sales_expense') }}</span>
        </template>
        <template v-else-if="column.key === 'profit'">
          <strong>{{ currentAmount(record, 'profit_amount') }}</strong>
        </template>
        <template v-else-if="column.key === 'status'">
          <a-tag :color="record.status_code === 'CONFIRMED' ? 'success' : record.status_code === 'INCOMPLETE' ? 'warning' : 'default'">
            {{ statuses[record.status_code] ?? record.status_code }}
          </a-tag>
          <a-tag v-if="sourceReviewStatus(record)" color="warning">{{ sourceReviewStatus(record) }}</a-tag>
          <span v-if="record.incomplete_reason" class="month-result-detail">{{ record.incomplete_reason }}</span>
        </template>
        <div v-else-if="column.key === 'actions'" class="business-actions">
          <a-button type="link" size="small" @click="detail = record">查看结果</a-button>
          <template v-if="record.id === visibleResults[0]?.id">
            <a-button v-if="record.status_code === 'DRAFT' && !sourceReviewStatus(record)"
              type="link" size="small" @click="openConfirm(record)">确认结果</a-button>
            <a-button type="link" size="small" @click="open(record)">更正</a-button>
          </template>
        </div>
      </template>
    </a-table>
  </section>

  <a-modal :open="editing" :title="previous ? '更正月度结果' : '生成月度结果'" ok-text="保存结果" :width="720"
    :confirm-loading="saving" :keyboard="!saving" :mask-closable="false" wrap-class-name="business-dialog"
    @ok="save" @cancel="!saving && (editing = false)">
    <a-alert v-if="formError" class="business-alert" type="error" show-icon role="alert" :message="formError" />
    <a-alert v-if="previous && sourceReviewStatus(previous)" class="business-alert" type="warning" show-icon
      :message="sourceReviewStatus(previous)">
      <template #description>
        <p>请按下列原因重新核对并选择仍有效的确认来源。</p>
        <ul class="business-list">
          <li v-for="reason in sourceReviewMessages(previous)" :key="reason">{{ reason }}</li>
        </ul>
      </template>
    </a-alert>
    <a-form v-if="editing" layout="vertical" :colon="false" :disabled="saving" @finish="save">
      <div class="business-grid">
        <a-form-item label="项目归属版本" html-for="month-result-version" required>
          <a-select id="month-result-version" v-model:value="draft.version" aria-label="项目归属版本"
            :options="options(data?.project_versions)" :get-popup-container="popup" />
        </a-form-item>
        <a-form-item label="确认收入来源" html-for="month-result-income">
          <a-select id="month-result-income" v-model:value="draft.settlement" aria-label="确认收入来源" mode="multiple"
            :options="options(data?.settlements)" :get-popup-container="popup" show-search option-filter-prop="label" placeholder="选择确认收入的结算单" />
        </a-form-item>
        <a-form-item label="月度费用输入" html-for="month-result-finance">
          <a-select id="month-result-finance" v-model:value="draft.finance" aria-label="月度费用输入" allow-clear
            :options="options(data?.finance_inputs)" :get-popup-container="popup" placeholder="选择确认的月度费用输入" />
        </a-form-item>
        <a-form-item label="人工分摊批次" html-for="month-result-allocation">
          <a-select id="month-result-allocation" v-model:value="draft.allocation" aria-label="人工分摊批次" allow-clear
            :options="options(data?.allocations)" :get-popup-container="popup" placeholder="选择本项目的已确认分摊" />
        </a-form-item>
        <a-form-item label="已核对费用类别" html-for="month-result-complete" extra="所选类别按实际来源汇总，已核对且无费用的类别记为零。">
          <a-select id="month-result-complete" v-model:value="draft.complete" aria-label="已核对费用类别" mode="multiple"
            :options="components" :get-popup-container="popup" show-search option-filter-prop="label" />
        </a-form-item>
        <a-form-item label="销售费用处理" html-for="month-result-sales">
          <a-select id="month-result-sales" v-model:value="draft.sales" aria-label="销售费用处理" allow-clear
            :options="salesTreatments" :get-popup-container="popup" placeholder="请选择采用的费用口径" />
        </a-form-item>
        <a-form-item label="本月经营指标" html-for="month-result-current">
          <a-select id="month-result-current" v-model:value="draft.current" aria-label="本月经营指标" allow-clear
            :options="options(data?.current_metrics)" :get-popup-container="popup" />
        </a-form-item>
        <a-form-item label="上月经营指标" html-for="month-result-prior">
          <a-select id="month-result-prior" v-model:value="draft.priorMetric" aria-label="上月经营指标" allow-clear
            :options="options(data?.previous_metrics)" :get-popup-container="popup" />
        </a-form-item>
      </div>
      <fieldset v-if="draft.expenses.length" class="month-result-expenses">
        <legend>明确归属费用</legend>
        <div v-for="(expense, index) in draft.expenses" :key="index" class="business-person">
          <a-form-item label="费用来源" :html-for="'month-expense-' + index" required>
            <a-select :id="'month-expense-' + index" v-model:value="expense.id" aria-label="费用来源" show-search option-filter-prop="label"
              :options="options(data?.expenses)" :get-popup-container="popup" />
          </a-form-item>
          <a-form-item label="费用用途" :html-for="'month-component-' + index" required>
            <a-select :id="'month-component-' + index" v-model:value="expense.component" aria-label="费用用途"
              :options="components" :get-popup-container="popup" />
          </a-form-item>
          <a-button size="small" type="link" @click="draft.expenses.splice(index, 1)">移除</a-button>
        </div>
      </fieldset>
      <a-button size="small" :disabled="!data?.expenses.length" @click="draft.expenses.push(newExpense())">添加费用来源</a-button>
      <fieldset v-if="draft.shared.length" class="month-result-expenses month-result-shared">
        <legend>共享费用分摊</legend>
        <p v-if="!data?.shared_expenses?.length" class="muted">当前没有可采用的确认分摊，可在「财务来源与违规 → 共享费用分摊」复核。</p>
        <div v-for="line in draft.shared" :key="line.key">
          <p v-if="line.previousId" class="muted">原分摊 #{{ line.previousId }} 已退出可采用范围，请重新选择。</p>
          <div class="business-person">
            <a-form-item label="已确认共享费用分摊" :html-for="'month-shared-' + line.key" :extra="sharedAmount(line.id)" required>
              <a-select :id="'month-shared-' + line.key" v-model:value="line.id" aria-label="已确认共享费用分摊"
                :options="sharedOptions(line)" :get-popup-container="popup" show-search option-filter-prop="label"
                placeholder="选择本项目的确认共享费用分摊" @change="line.previousId = undefined" />
            </a-form-item>
            <a-form-item label="共享费用用途" :html-for="'month-shared-purpose-' + line.key" required>
              <a-select :id="'month-shared-purpose-' + line.key" v-model:value="line.component" aria-label="共享费用用途"
                :options="components" :get-popup-container="popup" />
            </a-form-item>
            <a-button size="small" type="link" @click="draft.shared = draft.shared.filter(item => item.key !== line.key)">移除此分摊</a-button>
          </div>
        </div>
      </fieldset>
      <a-button size="small" class="month-result-add-shared" :disabled="draft.shared.length >= (data?.shared_expenses?.length ?? 0)"
        @click="draft.shared.push(newSharedExpense())">添加共享费用分摊</a-button>
      <a-form-item v-if="previous" class="month-result-reason" label="更正原因" html-for="month-result-reason" required>
        <a-textarea id="month-result-reason" v-model:value="draft.reason" :rows="2" :maxlength="4000" />
      </a-form-item>
    </a-form>
  </a-modal>

  <a-modal :open="!!confirming" title="确认月度经营结果" ok-text="确认结果" :confirm-loading="saving"
    :keyboard="!saving" :mask-closable="false" wrap-class-name="business-dialog"
    :ok-button-props="{ disabled: !!confirming && !!sourceReviewStatus(confirming) }"
    @ok="confirm" @cancel="!saving && (confirming = undefined)">
    <a-alert v-if="formError" class="business-alert" type="error" show-icon role="alert" :message="formError" />
    <template v-if="confirming">
      <p>{{ data?.period_month.slice(0, 7) }} · V{{ confirming.revision_no }} · {{ confirming.source_count }} 条确认来源</p>
      <p>确认收入 ¥{{ confirming.recognized_income_amount }} · 总成本 ¥{{ confirming.total_cost }} · 利润 ¥{{ confirming.profit_amount }}</p>
    </template>
  </a-modal>

  <a-modal :open="!!detail" title="月度经营结果快照" :footer="null" :width="650" wrap-class-name="business-dialog"
    @cancel="detail = undefined">
    <template v-if="detail">
      <a-alert v-if="sourceReviewStatus(detail)" class="business-alert" type="warning" show-icon :message="sourceReviewStatus(detail)">
        <template #description>
          <p>金额与所用依据按保存时的版本显示。</p>
          <ul class="business-list">
            <li v-for="reason in sourceReviewMessages(detail)" :key="reason">{{ reason }}</li>
          </ul>
        </template>
      </a-alert>
      <a-descriptions :column="1" size="small">
        <a-descriptions-item label="保存版本">V{{ detail.revision_no }} · {{ statuses[detail.status_code] ?? detail.status_code }}</a-descriptions-item>
        <a-descriptions-item label="确认收入">{{ detail.recognized_income_amount ?? '—' }} 元</a-descriptions-item>
        <a-descriptions-item label="主营成本">{{ detail.business_cost ?? '—' }} 元</a-descriptions-item>
        <a-descriptions-item label="管理费用">{{ detail.management_cost ?? '—' }} 元</a-descriptions-item>
        <a-descriptions-item label="总成本">{{ detail.total_cost ?? '—' }} 元</a-descriptions-item>
        <a-descriptions-item label="利润">{{ detail.profit_amount ?? '—' }} 元</a-descriptions-item>
      </a-descriptions>
      <section v-if="detailShared.length" class="month-result-shared" aria-label="月度结果采用的共享费用">
        <h2 class="month-result-snapshot-title">采用的共享费用</h2>
        <ul class="business-list">
          <li v-for="source in detailShared" :key="source.expense_allocation_id">
            <strong>{{ source.expense_key ?? '共享费用分摊' }}<template v-if="source.revision_no"> · V{{ source.revision_no }}</template></strong>
            <div class="muted">分摊 #{{ source.expense_allocation_id }} · {{ componentLabel(source.component_code) }}<template v-if="source.amount != null"> · {{ source.amount }} 元</template></div>
          </li>
        </ul>
      </section>
    </template>
  </a-modal>
</template>

<style scoped>
.month-result-actions { margin-bottom: 12px; }
.month-result-detail { display: block; margin-top: 4px; color: var(--muted); font-size: 13px; }
.month-result-expenses { min-width: 0; margin: 0 0 10px; padding: 8px 12px; border: 1px solid var(--line); border-radius: 8px; }
.month-result-expenses legend { float: none; width: auto; padding: 0 5px; font-size: 14px; }
.month-result-reason { margin-top: 14px; }
.month-result-shared { margin-top: 12px; overflow-wrap: anywhere; }
.month-result-add-shared { margin-inline-start: 8px; }
.month-result-snapshot-title { margin: 0; font-size: 15px; font-weight: 600; }
</style>
