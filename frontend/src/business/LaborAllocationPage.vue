<script setup lang="ts">
/** 按成本月登记人工分摊，核对确认事实、批次合计和未分配余额。 */
import { computed, onMounted, reactive, ref, watch } from 'vue'
import { ApiError, errorMessage, request } from '../platform/api'
import './records.css'

interface Named { id: number; name: string }
interface Batch { id: number; batch_code: string; revision_no: number; coverage_code: string; department_id: number | null;
  rule_version: string; status_code: string; source_count: number; source_cost_total: string; allocated_total: string;
  unallocated_total: string; rounding_difference: string }
interface Context { items: Batch[]; costs: { id: number; department_id: number | null; label: string }[];
  projects: (Named & { project_code: string })[]; departments: Named[]; groups: { value: string; label: string }[]
  suggestion_roles: { value: string; label: string }[] }
interface Destination { key: number; kind: 'PROJECT' | 'DEPARTMENT'; projectId?: number; departmentId?: number;
  amount: string; ratio: string; note: string }
type SuggestionMethod = 'LIVE_TIME' | 'PROJECT_COUNT'
interface SuggestionBasis {
  method_code: SuggestionMethod; date_from: string; date_to: string
  role_code?: string; project_ids: number[]; destination_project_ids: number[]
}
interface Suggestion {
  basis: SuggestionBasis; digest: string; version: string; status: 'READY' | 'MISSING' | 'OVERLAP'
  overlap: { project_ids: number[]; starts_at: string; ends_at: string } | null; fact_count: number
  missing_project_ids: number[]; destinations: { project_id: number; numerator: string; denominator: string }[]
  weights: { project_id: number; weight: string }[]; total_weight: string
}
interface SuggestionDraft {
  expanded: boolean; method?: SuggestionMethod; from: string; to: string; role?: string
  projectIds: number[]; destinationIds: number[]; result?: Suggestion; loading: boolean; error: string; revision: number
}
interface Source { key: number; costId?: number; group: string; note: string; remainder?: number; destinations: Destination[]
  basis: SuggestionDraft; adopted?: Suggestion }

const base = '/api/preview/labor-allocations/'
const month = ref('')
const appliedMonth = ref('')
const context = ref<Context>()
const busy = ref(true)
const editor = ref(false)
const saving = ref(false)
const confirming = ref<number>()
const previous = ref<Batch>()
const failure = ref('')
const formFailure = ref('')
const notice = ref('')
const draft = reactive({ rule: '', coverage: 'COMPANY', departmentId: undefined as number | undefined, reason: '' })
const sources = ref<Source[]>([])
let rowKey = 0
let requestId = 0
let batchCode = ''
const current = computed(() => month.value === appliedMonth.value ? context.value : undefined)
const departments = computed(() => current.value?.departments.map(row => ({ value: row.id, label: row.name })) ?? [])
const projects = computed(() => current.value?.projects.map(row => ({ value: row.id, label: `${row.name} · ${row.project_code}` })) ?? [])
const scopeOptions = [{ value: 'COMPANY', label: '公司' }, { value: 'DEPARTMENT', label: '部门' }]
const destinations = [{ value: 'PROJECT', label: '项目' }, { value: 'DEPARTMENT', label: '部门' }]
const suggestionMethods = [
  { value: 'LIVE_TIME', label: '已确认主播时长' }, { value: 'PROJECT_COUNT', label: '个人负责项目数' },
]
const statuses: Record<string, string> = { DRAFT: '待确认', CONFIRMED: '已确认', INCOMPLETE: '待补齐', VOID: '已作废' }
const columns = [
  { key: 'batch', title: '批次及版本' }, { key: 'source_cost_total', title: '来源合计（元）', dataIndex: 'source_cost_total', width: 135 },
  { key: 'allocated_total', title: '已分摊（元）', dataIndex: 'allocated_total', width: 118 },
  { key: 'unallocated_total', title: '未分配（元）', dataIndex: 'unallocated_total', width: 118 },
  { key: 'rounding_difference', title: '保留尾差（元）', dataIndex: 'rounding_difference', width: 128 },
  { key: 'status', title: '状态', width: 100 }, { key: 'actions', title: '操作', width: 145 },
]
const popupContainer = (trigger: HTMLElement) => trigger.closest<HTMLElement>('.ant-modal-content') ?? document.body
const clock = new Intl.DateTimeFormat('zh-CN', { dateStyle: 'short', timeStyle: 'medium', timeZone: 'Asia/Shanghai' })

function newDestination(): Destination { return { key: ++rowKey, kind: 'PROJECT', amount: '', ratio: '', note: '' } }
function addSource() {
  sources.value.push({ key: ++rowKey, group: 'UNRESOLVED', note: '', destinations: [newDestination()],
    basis: { expanded: false, from: '', to: '', projectIds: [], destinationIds: [], loading: false, error: '', revision: 0 } })
}
function costOptions(source: Source) {
  return (current.value?.costs ?? []).filter(cost => (draft.coverage === 'COMPANY' || cost.department_id === draft.departmentId)
    && !sources.value.some(row => row.key !== source.key && row.costId === cost.id)).map(cost => ({ value: cost.id, label: cost.label }))
}
function changeCoverage() {
  for (const source of sources.value) { source.costId = undefined; clearSuggestion(source) }
}
function clearSuggestion(source: Source) {
  source.basis.revision += 1
  source.basis.result = undefined
  source.basis.loading = false
  source.basis.error = ''
  if (source.adopted) {
    source.adopted = undefined
    source.remainder = undefined
  }
}
function changeBasisProjects(source: Source) {
  source.basis.destinationIds = source.basis.destinationIds.filter(id => source.basis.projectIds.includes(id))
  clearSuggestion(source)
}
function projectLabel(id: number) {
  return projects.value.find(row => row.value === id)?.label ?? `项目 #${id}`
}
function tailOptions(source: Source) {
  if (source.adopted) return source.adopted.destinations.map(line => ({ value: line.project_id, label: projectLabel(line.project_id) }))
  return source.destinations.map((line, index) => ({ value: line.key, label: `分摊去向 ${index + 1}` }))
}
function adoptSuggestion(source: Source) {
  if (!source.basis.result) return
  source.adopted = source.basis.result
  source.remainder = undefined
}

async function previewSuggestion(source: Source) {
  const form = source.basis
  clearSuggestion(source)
  if (!source.costId || !form.method || !form.from || !form.to || !form.projectIds.length
    || (form.method === 'PROJECT_COUNT' && !form.role) || (draft.coverage === 'DEPARTMENT' && !draft.departmentId)) {
    form.error = '请选择成本版本、依据日期、方法和完整分母项目范围。按项目数还须选择负责角色。'
    return
  }
  const token = form.revision
  form.loading = true
  const basis: SuggestionBasis = {
    method_code: form.method, date_from: form.from, date_to: form.to,
    role_code: form.method === 'PROJECT_COUNT' ? form.role : undefined,
    project_ids: form.projectIds, destination_project_ids: form.destinationIds,
  }
  try {
    const result = await request<Suggestion>(`${base}suggestion/`, 'POST', {
      employee_month_cost_id: source.costId, period_month: `${month.value}-01`, basis,
      department_id: draft.coverage === 'DEPARTMENT' ? draft.departmentId : undefined,
    })
    if (token === form.revision) form.result = result
  } catch (error) {
    if (token === form.revision) form.error = errorMessage(error)
  } finally { if (token === form.revision) form.loading = false }
}

function removeDestination(source: Source, line: Destination) {
  source.destinations = source.destinations.filter(row => row.key !== line.key)
  if (source.remainder === line.key) source.remainder = undefined
}
function isLatest(row: Batch) { return !current.value?.items.some(item => item.batch_code === row.batch_code && item.revision_no > row.revision_no) }

async function reload() {
  const token = ++requestId
  if (!month.value) { busy.value = false; return }
  const selected = month.value
  busy.value = true
  failure.value = ''
  try {
    const result = await request<Context>(`${base}?period_month=${selected}-01`)
    if (token === requestId) { context.value = result; appliedMonth.value = selected }
  } catch (error) { if (token === requestId) failure.value = errorMessage(error) }
  finally { if (token === requestId) busy.value = false }
}

function open(row?: Batch) {
  if (!current.value) return
  previous.value = row
  Object.assign(draft, { rule: row?.rule_version ?? '', coverage: row?.coverage_code ?? 'COMPANY',
    departmentId: row?.department_id ?? undefined, reason: '' })
  sources.value = []
  addSource()
  batchCode = row?.batch_code ?? `LA-${month.value}-${crypto.randomUUID().slice(0, 12)}`
  formFailure.value = ''
  editor.value = true
}

function payloadSources() {
  return sources.value.map(source => {
    if (!source.costId || !source.note.trim()) throw new Error('请选择确认成本版本，并填写来源确认依据。')
    if (source.basis.expanded && !source.adopted) throw new Error('请采用当前建议，或返回手工登记。')
    const remainderLine = tailOptions(source).findIndex(line => line.value === source.remainder) + 1
    if (source.adopted) {
      return { employee_month_cost_id: source.costId, personnel_group_code: source.group, basis_note: source.note.trim(),
        rounding_remainder_line: remainderLine || undefined, destinations: [],
        suggestion: { basis: source.adopted.basis, digest: source.adopted.digest } }
    }
    return { employee_month_cost_id: source.costId, personnel_group_code: source.group, basis_note: source.note.trim(),
      rounding_remainder_line: remainderLine || undefined,
      destinations: source.destinations.map(line => {
        const target = line.kind === 'PROJECT' ? line.projectId : line.departmentId
        if (!target || (!line.amount.trim() && !line.ratio.trim())) throw new Error('请选择分摊去向，并填写明确金额或比例。')
        return { project_id: line.kind === 'PROJECT' ? line.projectId : undefined,
          department_id: line.kind === 'DEPARTMENT' ? line.departmentId : undefined,
          allocated_amount: line.amount.trim() || undefined, allocation_ratio: line.ratio.trim() || undefined,
          basis_note: line.note.trim() || undefined }
      }) }
  })
}

async function save() {
  if (saving.value || !current.value) return
  if (!draft.rule.trim() || (draft.coverage === 'DEPARTMENT' && !draft.departmentId) || (previous.value && !draft.reason.trim())) {
    formFailure.value = '请填写分摊依据版本、适用部门或更正原因。'; return
  }
  saving.value = true
  formFailure.value = ''
  try {
    await request(base, 'POST', { batch_code: batchCode, period_month: `${month.value}-01`, rule_version: draft.rule.trim(),
      coverage_code: draft.coverage, department_id: draft.coverage === 'DEPARTMENT' ? draft.departmentId : undefined,
      sources: payloadSources(), supersedes_id: previous.value?.id, change_reason: draft.reason.trim() || undefined })
    editor.value = false
    notice.value = '分摊批次已登记。'
    await reload()
  } catch (error) { formFailure.value = error instanceof Error && !(error instanceof ApiError) ? error.message : errorMessage(error) }
  finally { saving.value = false }
}

async function confirm(row: Batch) {
  confirming.value = row.id
  try { await request(`${base}${row.id}/confirm/`, 'POST', {}); notice.value = '人工成本分摊已确认。'; await reload() }
  catch (error) { failure.value = `${errorMessage(error)}若成本或分摊依据已更新，请登记更正。` } finally { confirming.value = undefined }
}

watch(month, () => { notice.value = ''; void reload() })
onMounted(async () => {
  try { const options = await request<{ target_month: string }>('/api/preview/options/'); month.value = options.target_month.slice(0, 7) }
  catch (error) { failure.value = errorMessage(error); busy.value = false }
})
</script>

<template>
  <div class="page-heading"><h1>人工成本分摊</h1></div>
  <a-alert v-if="failure" type="error" :message="failure" class="business-alert" show-icon />
  <a-alert v-if="notice" type="success" :message="notice" class="business-alert" show-icon />
  <a-form class="business-panel business-row" layout="vertical" :colon="false" @submit="reload">
    <a-form-item label="成本月份" html-for="allocation-month"><a-input id="allocation-month" v-model:value="month" type="month" /></a-form-item>
    <a-button html-type="submit" :loading="busy" :disabled="!month">刷新</a-button>
    <a-button type="primary" :disabled="!current?.costs.length" @click="open()">登记分摊批次</a-button>
  </a-form>
  <section class="business-panel business-table" aria-label="人工成本分摊批次">
    <p v-if="current && !current.costs.length" class="muted">请先确认本月的人员成本版本。</p>
    <a-table row-key="id" :columns="columns" :data-source="current?.items ?? []" :loading="busy" :scroll="{ x: 900 }"
             :pagination="{ pageSize: 12 }" :locale="{ emptyText: '暂无人工成本分摊批次' }">
      <template #bodyCell="{ column, record }">
        <template v-if="column.key === 'batch'"><strong>{{ record.batch_code }} · 第 {{ record.revision_no }} 版</strong>
          <div class="muted">{{ record.rule_version }} · {{ record.source_count }} 份成本来源</div></template>
        <template v-else-if="column.key === 'status'"><a-tag :color="record.status_code === 'CONFIRMED' ? 'green' : undefined">{{ statuses[record.status_code] }}</a-tag></template>
        <template v-else-if="column.key === 'actions' && isLatest(record)">
          <a-popconfirm v-if="record.status_code === 'DRAFT'" title="确认本批人工成本分摊？" ok-text="确认" cancel-text="返回" @confirm="confirm(record)">
            <a-button type="link" size="small" :loading="confirming === record.id">确认分摊</a-button>
          </a-popconfirm>
          <a-button type="link" size="small" :disabled="!current?.costs.length || !!confirming" @click="open(record)">更正</a-button>
        </template>
      </template>
    </a-table>
  </section>

  <a-modal :open="editor" :title="previous ? '登记分摊更正' : '登记分摊批次'" ok-text="保存批次" cancel-text="取消"
           :width="720" wrap-class-name="business-dialog"
           :confirm-loading="saving" :mask-closable="false" @ok="save" @cancel="!saving && (editor = false)">
    <a-alert v-if="formFailure" type="error" :message="formFailure" class="business-alert" show-icon />
    <a-form layout="vertical" :colon="false" :disabled="saving" @finish="save">
      <div class="business-grid">
        <a-form-item label="分摊依据版本" html-for="allocation-rule" required><a-input id="allocation-rule" v-model:value="draft.rule" :maxlength="64" /></a-form-item>
        <a-form-item label="覆盖范围" html-for="allocation-coverage" required><a-select id="allocation-coverage" v-model:value="draft.coverage" :options="scopeOptions" :disabled="!!previous" :get-popup-container="popupContainer" @change="changeCoverage" /></a-form-item>
        <a-form-item v-if="draft.coverage === 'DEPARTMENT'" label="覆盖部门" html-for="allocation-department" required><a-select id="allocation-department" v-model:value="draft.departmentId" :options="departments" :disabled="!!previous" :get-popup-container="popupContainer" @change="changeCoverage" /></a-form-item>
        <a-form-item v-if="previous" label="更正原因" html-for="allocation-reason" required><a-input id="allocation-reason" v-model:value="draft.reason" /></a-form-item>
      </div>
      <section v-for="(source, index) in sources" :key="source.key" class="allocation-source" :aria-label="`成本来源 ${index + 1}`">
        <div class="business-actions"><strong>成本来源 {{ index + 1 }}</strong><a-button v-if="sources.length > 1" type="link" size="small" @click="sources.splice(index, 1)">移除此来源</a-button></div>
        <div class="business-grid">
          <a-form-item label="确认成本版本" :html-for="`allocation-cost-${source.key}`" required><a-select :id="`allocation-cost-${source.key}`" v-model:value="source.costId" :options="costOptions(source)" :get-popup-container="popupContainer" show-search option-filter-prop="label" @change="clearSuggestion(source)" /></a-form-item>
          <a-form-item label="人员类别" :html-for="`allocation-group-${source.key}`"><a-select :id="`allocation-group-${source.key}`" v-model:value="source.group" :options="current?.groups ?? []" :get-popup-container="popupContainer" /></a-form-item>
        </div>
        <a-form-item label="来源确认依据" :html-for="`allocation-basis-${source.key}`" required><a-input :id="`allocation-basis-${source.key}`" v-model:value="source.note" /></a-form-item>
        <a-button v-if="!source.basis.expanded" size="small" @click="source.basis.expanded = true">生成分摊建议</a-button>
        <section v-else class="allocation-line" aria-label="分摊建议">
          <div class="business-actions">
            <strong>分摊建议</strong>
            <a-button type="link" size="small" @click="source.basis.expanded = false; clearSuggestion(source)">返回手工登记</a-button>
          </div>
          <div class="business-grid">
            <a-form-item label="建议方法" :html-for="`allocation-method-${source.key}`" required>
              <a-select :id="`allocation-method-${source.key}`" v-model:value="source.basis.method" aria-label="建议方法"
                :options="suggestionMethods" :get-popup-container="popupContainer" @change="clearSuggestion(source)" />
            </a-form-item>
            <a-form-item v-if="source.basis.method === 'PROJECT_COUNT'" label="负责角色" :html-for="`allocation-role-${source.key}`" required>
              <a-select :id="`allocation-role-${source.key}`" v-model:value="source.basis.role" aria-label="负责角色"
                :options="current?.suggestion_roles ?? []" :get-popup-container="popupContainer" @change="clearSuggestion(source)" />
            </a-form-item>
            <a-form-item label="依据起始日" :html-for="`allocation-from-${source.key}`" required>
              <a-input :id="`allocation-from-${source.key}`" v-model:value="source.basis.from" type="date" @change="clearSuggestion(source)" />
            </a-form-item>
            <a-form-item label="依据结束日" :html-for="`allocation-to-${source.key}`" required>
              <a-input :id="`allocation-to-${source.key}`" v-model:value="source.basis.to" type="date" @change="clearSuggestion(source)" />
            </a-form-item>
            <a-form-item label="分母项目范围" :html-for="`allocation-denominator-${source.key}`" required>
              <a-select :id="`allocation-denominator-${source.key}`" v-model:value="source.basis.projectIds" aria-label="分母项目范围"
                mode="multiple" show-search option-filter-prop="label" :max-tag-count="2" :options="projects"
                :get-popup-container="popupContainer" @change="changeBasisProjects(source)" />
            </a-form-item>
            <a-form-item label="分摊去向项目" :html-for="`allocation-suggested-destination-${source.key}`">
              <a-select :id="`allocation-suggested-destination-${source.key}`" v-model:value="source.basis.destinationIds" aria-label="分摊去向项目"
                mode="multiple" show-search option-filter-prop="label" :max-tag-count="2"
                :options="projects.filter(item => source.basis.projectIds.includes(item.value))"
                :get-popup-container="popupContainer" @change="clearSuggestion(source)" />
            </a-form-item>
          </div>
          <p v-if="source.basis.method === 'LIVE_TIME'" class="muted">按实播登记的业务日纳入已确认主播参与的完整时段。</p>
          <p v-else-if="source.basis.method === 'PROJECT_COUNT'" class="muted">计入与所选日期相交且负责角色已确认的项目，每个项目计一次。</p>
          <p class="muted">分母项目范围参与计算，未选为去向的份额保留为未分配。</p>
          <a-alert v-if="source.basis.error" class="business-alert" type="error" show-icon :message="source.basis.error" />
          <div class="business-actions">
            <a-button size="small" :loading="source.basis.loading" @click="previewSuggestion(source)">预览建议</a-button>
            <a-button v-if="source.basis.result && !source.adopted" type="primary" size="small" @click="adoptSuggestion(source)">采用建议</a-button>
            <a-tag v-if="source.adopted" color="success">已采用建议</a-tag>
          </div>
          <div v-if="source.basis.result" class="allocation-suggestion-result" aria-live="polite">
            <a-alert v-if="source.basis.result.overlap" type="warning" show-icon message="确认时段跨项目重叠，采用后整笔留为未分配。"
              :description="`${source.basis.result.overlap.project_ids.map(projectLabel).join(' / ')} · ${clock.format(new Date(source.basis.result.overlap.starts_at))} 至 ${clock.format(new Date(source.basis.result.overlap.ends_at))}`" />
            <a-alert v-else-if="source.basis.result.status === 'MISSING'" type="warning" show-icon
              :message="`缺少确认依据，采用后整笔留为未分配。待核对项目：${source.basis.result.missing_project_ids.map(projectLabel).join('、')}`" />
            <template v-else>
              <p>分母合计 {{ source.basis.result.total_weight }} {{ source.basis.method === 'LIVE_TIME' ? '秒' : '个项目' }} · {{ source.basis.result.fact_count }} 条确认依据</p>
              <ul class="business-list">
                <li v-for="line in source.basis.result.weights" :key="line.project_id">
                  <strong>{{ projectLabel(line.project_id) }}</strong>
                  <span> · {{ line.weight }} / {{ source.basis.result.total_weight }}</span>
                  <span v-if="!source.basis.result.basis.destination_project_ids.includes(line.project_id)" class="muted"> · 保留未分配</span>
                </li>
              </ul>
            </template>
          </div>
        </section>
        <template v-if="!source.basis.expanded">
        <section v-for="(line, lineIndex) in source.destinations" :key="line.key" class="allocation-line">
          <div class="business-actions"><strong>分摊去向 {{ lineIndex + 1 }}</strong><a-button type="link" size="small" @click="removeDestination(source, line)">移除此去向</a-button></div>
          <div class="business-grid">
            <a-form-item label="去向类别" :html-for="`allocation-destination-${line.key}`"><a-select :id="`allocation-destination-${line.key}`" v-model:value="line.kind" :options="destinations" :get-popup-container="popupContainer" /></a-form-item>
            <a-form-item v-if="line.kind === 'PROJECT'" label="项目" :html-for="`allocation-project-${line.key}`" required><a-select :id="`allocation-project-${line.key}`" v-model:value="line.projectId" :options="projects" :get-popup-container="popupContainer" show-search option-filter-prop="label" /></a-form-item>
            <a-form-item v-else label="去向部门" :html-for="`allocation-destination-dept-${line.key}`" required><a-select :id="`allocation-destination-dept-${line.key}`" v-model:value="line.departmentId" :options="departments" :get-popup-container="popupContainer" /></a-form-item>
            <a-form-item label="分摊金额（元）" :html-for="`allocation-amount-${line.key}`"><a-input :id="`allocation-amount-${line.key}`" v-model:value="line.amount" inputmode="decimal" /></a-form-item>
            <a-form-item label="分摊比例" :html-for="`allocation-ratio-${line.key}`" extra="0.25 表示 25%"><a-input :id="`allocation-ratio-${line.key}`" v-model:value="line.ratio" inputmode="decimal" /></a-form-item>
          </div>
        </section>
        <a-form-item v-if="source.destinations.length > 1" label="尾差归属" :html-for="`allocation-tail-${source.key}`" extra="留空时保留尾差供复核。">
          <a-select :id="`allocation-tail-${source.key}`" v-model:value="source.remainder" allow-clear :get-popup-container="popupContainer"
                    :options="source.destinations.map((line, index) => ({ value: line.key, label: `分摊去向 ${index + 1}` }))" />
        </a-form-item>
        <a-button size="small" :disabled="source.destinations.length >= 50" @click="source.destinations.push(newDestination())">添加分摊去向</a-button>
        <span v-if="!source.destinations.length" class="muted">该来源全部留为未分配。</span>
        </template>
        <a-form-item v-else-if="source.adopted?.destinations.length" label="尾差归属" :html-for="`allocation-tail-${source.key}`" extra="留空时保留尾差供复核。">
          <a-select :id="`allocation-tail-${source.key}`" v-model:value="source.remainder" allow-clear
            :get-popup-container="popupContainer" :options="tailOptions(source)" />
        </a-form-item>
      </section>
      <a-button size="small" :disabled="sources.length >= (current?.costs.length ?? 0)" @click="addSource">添加成本来源</a-button>
    </a-form>
  </a-modal>
</template>

<style scoped>
.allocation-source, .allocation-line { padding-top: 12px; margin: 12px 0; border-top: 1px solid var(--line); }
.allocation-source > .business-actions, .allocation-line > .business-actions { margin-bottom: 8px; }
.allocation-suggestion-result { margin: 12px 0; overflow-wrap: anywhere; }
</style>
