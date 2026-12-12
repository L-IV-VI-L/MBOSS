<script setup lang="ts">
/** 工资标准按任用和生效日维护，社保按员工和账单月登记。 */
import { computed, onMounted, reactive, ref } from 'vue'
import { errorMessage, request } from '../platform/api'
import SocialTotalsImport from './SocialTotalsImport.vue'
import WageStandardsImport from './WageStandardsImport.vue'
import './records.css'

type Kind = 'wage' | 'social'
interface EmployeeChoice { id: number; name: string }
interface WageItem { item_code: string; item_name_snapshot: string; amount: string; attendance_policy_code: string }
interface BillItem { insurance_code: string; payer_code: string; amount: string; base_amount?: string; rate?: string }
interface Origin {
  id: number; status_code: string; source_system_code: string; source_record_key: string;
  source_version_key: string; source_line_key: string; source_reference: string | null
}
interface Wage extends Origin {
  version_no: number; employment_id: number | null; employee_no: string | null;
  valid_from: string; valid_to: string | null; effective_from: string | null; effective_to: string | null;
  items: WageItem[]
}
interface Social extends Origin {
  revision_no: number; period_month: string; is_latest: boolean; detail_level_code: string;
  contribution_base: string | null; personal_amount: string | null; employer_amount: string | null; items: BillItem[]
}
interface Context {
  today: string; period_month: string; employees: EmployeeChoice[];
  employments: { id: number; employee_no: string; hired_on: string; left_on: string | null }[];
  standards: Wage[]; social: Social[]
}

const itemOptions = [
  ['BASE', '基本工资'], ['POST', '岗位工资'], ['ASSESS', '考核工资'], ['ALLOWANCE_TRANSPORT', '交通补贴'],
  ['ALLOWANCE_MEAL', '餐补'], ['ALLOWANCE_EDUCATION', '学历补贴'], ['ALLOWANCE_COMMUNICATION', '通讯补贴'],
  ['ALLOWANCE_CONFIDENTIAL', '保密补贴'], ['ALLOWANCE_OTHER', '其他补贴'], ['OTHER', '其他'],
].map(([value, label]) => ({ value, label }))
const attendanceOptions = [
  { value: 'PRORATE', label: '按出勤折算' }, { value: 'NOT_PRORATE', label: '不随出勤折算' }, { value: 'UNRESOLVED', label: '待确认' },
]
const payerOptions = [{ value: 'PERSONAL', label: '个人' }, { value: 'EMPLOYER', label: '单位' }]
const detailOptions = [{ value: 'TOTAL_ONLY', label: '仅账单合计' }, { value: 'ITEMIZED', label: '含账单分项' }]
const statuses: Record<string, string> = { DRAFT: '待确认', CONFIRMED: '已确认', INCOMPLETE: '待补齐', VOID: '已作废' }
const columns = [
  { key: 'source', title: '来源', width: 195 }, { key: 'period', title: '归属与期间', width: 205 },
  { key: 'amounts', title: '金额（元）', width: 220 }, { key: 'status', title: '状态', width: 105 },
  { key: 'actions', title: '操作', width: 165 },
]
const tabs = [{ key: 'wage', label: '工资标准' }, { key: 'social', label: '社保账单' }] as const
const collection = { wage: 'wage-standards', social: 'social-inputs' }
const headings = { wage: '登记工资标准', social: '登记社保账单' }
const billFields = [
  { key: 'personal', label: '个人缴费' }, { key: 'employer', label: '单位缴费' }, { key: 'base', label: '缴费基数' },
] as const
const billDetailFields = [
  { key: 'amount', label: '分项金额', required: true },
  { key: 'base_amount', label: '分项基数', required: false },
  { key: 'rate', label: '账单费率', required: false },
] as const

const context = ref<Context>()
const employeeId = ref<number>()
const employeesFromImport = ref<EmployeeChoice[]>([])
const month = ref('')
const tab = ref<Kind>('wage')
const loading = ref(false)
const saving = ref(false)
const error = ref('')
const formError = ref('')
const notice = ref('')
const editor = ref<{ kind: Kind; prior?: Wage | Social }>()
const confirming = ref<{ kind: Kind; row: Origin }>()
let generation = 0

function wageItem(): WageItem {
  return { item_code: 'BASE', item_name_snapshot: '基本工资', amount: '', attendance_policy_code: 'UNRESOLVED' }
}

function socialItem(): BillItem {
  return { insurance_code: '', payer_code: 'PERSONAL', amount: '', base_amount: '', rate: '' }
}

function blank() {
  return {
    employment: undefined as number | undefined, from: context.value?.today ?? '', to: '', month: month.value,
    source: '', version: '1', line: 'ROOT', reference: '', reason: '',
    wage: [wageItem()], detail: 'TOTAL_ONLY', base: '', personal: '', employer: '', social: [socialItem()],
  }
}

const draft = reactive(blank())
const availableEmployees = computed(() => {
  const choices = new Map((context.value?.employees ?? []).map(item => [item.id, item]))
  for (const imported of employeesFromImport.value) {
    if (!choices.has(imported.id)) choices.set(imported.id, imported)
  }
  return choices
})
const employeeChoices = computed(() => [...availableEmployees.value.values()].map(item => ({ value: item.id, label: item.name })))
const employmentChoices = computed(() => context.value?.employments.map(item => ({ value: item.id, label: item.employee_no })) ?? [])
const selectedEmployee = computed(() => employeeId.value ? availableEmployees.value.get(employeeId.value) : undefined)
const popup = (trigger: HTMLElement) => trigger.closest<HTMLElement>('.ant-modal-content') ?? document.body

async function load(id = employeeId.value) {
  const requestId = ++generation
  loading.value = true
  error.value = ''
  try {
    const query = new URLSearchParams()
    if (id) query.set('employee_id', String(id))
    if (month.value) query.set('period_month', month.value + '-01')
    const next = await request<Context>('/api/preview/payroll-inputs/?' + query)
    if (requestId !== generation) return
    context.value = next
    month.value = next.period_month.slice(0, 7)
  } catch (failure) {
    if (requestId === generation) error.value = errorMessage(failure)
  } finally {
    if (requestId === generation) loading.value = false
  }
}

function changeEmployee(id: number) {
  employeeId.value = id
  if (context.value) context.value = { ...context.value, employments: [], standards: [], social: [] }
  notice.value = ''
  void load(id)
}

function rememberImportedEmployees(employees: { id: number; name?: string }[]) {
  // 让本批员工在关闭逐行报告后仍可从页面逐一核对。
  const choices = new Map(employeesFromImport.value.map(item => [item.id, item]))
  for (const item of employees) {
    const name = item.name ?? choices.get(item.id)?.name ?? `员工编号 ${item.id}`
    choices.set(item.id, { id: item.id, name })
  }
  employeesFromImport.value = [...choices.values()]
}

function socialImported(periodMonth: string, employees: { id: number; name?: string }[]) {
  rememberImportedEmployees(employees)
  month.value = periodMonth.slice(0, 7)
  notice.value = '社保合计已提交。请在社保账单按员工逐条确认。'
  void load()
}

function wagesImported(employees: { id: number; name?: string }[]) {
  rememberImportedEmployees(employees)
  notice.value = '工资标准已提交。请按逐行报告中的建议顺序确认。'
  void load()
}

function reviewImported(kind: Kind, selection: { periodMonth: string; employeeId: number }) {
  month.value = selection.periodMonth.slice(0, 7)
  tab.value = kind
  changeEmployee(selection.employeeId)
}

function pickWageCode(item: WageItem, code: string) {
  item.item_code = code
  item.item_name_snapshot = itemOptions.find(option => option.value === code)?.label ?? ''
}

function open(kind: Kind, prior?: Wage | Social) {
  if (!employeeId.value || loading.value) return
  Object.assign(draft, blank())
  if (employmentChoices.value.length === 1) draft.employment = employmentChoices.value[0]?.value
  if (prior) {
    Object.assign(draft, { source: prior.source_record_key, line: prior.source_line_key, version: '', reference: prior.source_reference ?? '' })
    if ('version_no' in prior) Object.assign(draft, {
      employment: prior.employment_id ?? undefined, from: prior.valid_from, to: prior.effective_to ?? prior.valid_to ?? '',
      wage: prior.items.map(item => ({ ...item })),
    })
    else Object.assign(draft, {
      month: prior.period_month.slice(0, 7), detail: prior.detail_level_code, personal: prior.personal_amount ?? '',
      employer: prior.employer_amount ?? '', base: prior.contribution_base ?? '',
      social: prior.items.length ? prior.items.map(item => ({ ...item })) : [socialItem()],
    })
  }
  editor.value = { kind, prior }
  notice.value = ''
  formError.value = ''
}

function close() {
  if (saving.value) return
  editor.value = undefined
  Object.assign(draft, blank())
}

function trimAmount(value: string | null | undefined, label: string, scale = 2) {
  const text = value?.trim()
  if (!text) return undefined
  const match = /^(\d+)(?:\.(\d+))?$/.exec(text)
  const fraction = match?.[2]?.length ?? 0
  if (!match || (match[1]?.replace(/^0+/, '').length ?? 0) > (scale === 8 ? 4 : 16) || fraction > scale) {
    throw new Error('请填写符合精度的非负' + label + '。')
  }
  return text
}

function required(value: string | undefined, message: string) {
  if (!value) throw new Error(message)
  return value
}

async function save() {
  if (!editor.value || !employeeId.value || saving.value) return
  const { kind, prior } = editor.value
  saving.value = true
  formError.value = ''
  try {
    const source = {
      employee_id: employeeId.value, source_system_code: prior?.source_system_code ?? (kind === 'wage' ? 'HR' : 'FINANCE'),
      source_record_key: required(draft.source.trim(), '请填写来源记录编号。'),
      source_version_key: required(draft.version.trim(), '请填写来源版本。'),
      source_line_key: required(draft.line.trim(), '请填写来源行。'), source_reference: draft.reference.trim() || undefined,
      supersedes_id: prior?.id, change_reason: prior ? required(draft.reason.trim(), '请填写变更原因。') : undefined,
    }
    let values
    if (kind === 'wage') {
      if (draft.to && draft.to <= draft.from) throw new Error('工资标准截止日期须晚于生效起始日。')
      values = {
        employment_id: draft.employment, valid_from: required(draft.from, '请选择生效起始日。'), valid_to: draft.to || undefined,
        items: draft.wage.map(item => ({
          item_code: required(item.item_code, '请选择工资项目。'),
          item_name_snapshot: required(item.item_name_snapshot.trim(), '请填写项目名称。'),
          amount: required(trimAmount(item.amount, '标准金额'), '请填写标准金额。'),
          attendance_policy_code: item.attendance_policy_code,
        })),
      }
    } else {
      values = {
        period_month: required(draft.month, '请选择归属月。') + '-01', detail_level_code: draft.detail,
        personal_amount: trimAmount(draft.personal, '个人缴费'), employer_amount: trimAmount(draft.employer, '单位缴费'),
        contribution_base: trimAmount(draft.base, '缴费基数'),
        items: draft.detail === 'ITEMIZED' ? draft.social.map(item => ({
          insurance_code: required(item.insurance_code.trim(), '请填写账单险种编码。'), payer_code: item.payer_code,
          amount: required(trimAmount(item.amount, '分项金额'), '请填写分项金额。'),
          base_amount: trimAmount(item.base_amount, '分项基数'), rate: trimAmount(item.rate, '账单费率', 8),
        })) : [],
      }
    }
    const result = await request<{ status_code: string }>('/api/preview/' + collection[kind] + '/', 'POST', { ...source, ...values })
    month.value = kind === 'wage' ? draft.from.slice(0, 7) : draft.month
    editor.value = undefined
    Object.assign(draft, blank())
    notice.value = '记录已保存 · ' + (statuses[result.status_code] ?? result.status_code)
    await load()
  } catch (failure) {
    formError.value = failure instanceof Error && failure.constructor === Error ? failure.message : errorMessage(failure)
  } finally {
    saving.value = false
  }
}

function showConfirmation(kind: Kind, row: Origin) {
  formError.value = ''
  notice.value = ''
  confirming.value = { kind, row }
}

async function confirm() {
  if (!confirming.value || !employeeId.value || saving.value) return
  const { kind, row } = confirming.value
  saving.value = true
  formError.value = ''
  try {
    await request('/api/preview/' + collection[kind] + '/' + row.id + '/confirm/', 'POST', { employee_id: employeeId.value })
    confirming.value = undefined
    notice.value = '记录已确认。'
    await load()
  } catch (failure) {
    formError.value = errorMessage(failure)
  } finally {
    saving.value = false
  }
}

function canCorrect(record: Wage | Social) {
  return 'version_no' in record ? !!record.effective_from : record.is_latest && record.status_code !== 'VOID'
}

onMounted(() => load())
</script>

<template>
  <header class="page-heading"><h1>工资与社保输入</h1></header>
  <a-alert v-if="error" class="business-alert" type="error" show-icon role="alert" :message="error">
    <template #action><a-button size="small" @click="load()">重试</a-button></template>
  </a-alert>
  <a-alert v-if="notice" class="business-alert" type="success" show-icon role="status" :message="notice" />
  <a-form class="business-panel business-row" layout="vertical" :colon="false" @submit="load()">
    <a-form-item label="员工" html-for="pay-input-employee" :extra="selectedEmployee ? `员工编号 ${selectedEmployee.id}` : undefined" required>
      <a-select id="pay-input-employee" :value="employeeId" aria-label="员工" :options="employeeChoices" show-search
        option-filter-prop="label" placeholder="选择员工后查询" @update:value="changeEmployee" />
    </a-form-item>
    <a-form-item label="归属月" html-for="pay-input-month">
      <a-input id="pay-input-month" v-model:value="month" type="month" />
    </a-form-item>
    <a-button class="query-action" html-type="submit" :disabled="!employeeId || !month" :loading="loading">查询记录</a-button>
  </a-form>
  <section class="business-panel business-table" aria-label="工资与社保来源">
    <a-tabs v-model:active-key="tab">
      <a-tab-pane v-for="section in tabs" :key="section.key" :tab="section.label">
        <div class="business-actions pay-input-actions">
          <a-button type="primary" :disabled="!employeeId || !month || loading || !!error" @click="open(section.key)">
            {{ headings[section.key] }}
          </a-button>
          <SocialTotalsImport v-if="section.key === 'social'" :month="month" :employees="[...availableEmployees.values()]"
            :disabled="loading || !month" @imported="socialImported" @review="reviewImported('social', $event)" />
          <WageStandardsImport v-else :month="month" :employee-id="employeeId" :employees="[...availableEmployees.values()]"
            :disabled="loading || !month" @imported="wagesImported" @review="reviewImported('wage', $event)" />
        </div>
        <a-table row-key="id" size="middle" :columns="columns" :loading="loading"
          :data-source="(section.key === 'wage' ? context?.standards : context?.social) ?? []"
          :pagination="{ pageSize: 20, showSizeChanger: false }" :scroll="{ x: 890 }"
          :locale="{ emptyText: employeeId ? '所选范围暂无记录' : '请选择员工' }">
          <template #bodyCell="{ column, record }">
            <template v-if="column.key === 'source'">
              {{ record.source_record_key }} · {{ record.source_version_key }}
              <span class="pay-input-muted">V{{ record.version_no ?? record.revision_no }}</span>
              <span v-if="section.key === 'social'" class="pay-input-muted">社保记录 #{{ record.id }}</span>
              <span v-else class="pay-input-muted">工资标准 #{{ record.id }}</span>
            </template>
            <template v-else-if="column.key === 'period'">
              <template v-if="section.key === 'wage'">
                {{ record.employee_no ?? '员工通用' }}
                <span class="pay-input-muted">{{ record.effective_from ?? record.valid_from }} 至 {{ record.effective_to ?? record.valid_to ?? '持续' }}</span>
              </template>
              <template v-else>{{ record.period_month.slice(0, 7) }}</template>
            </template>
            <template v-else-if="column.key === 'amounts'">
              <template v-if="section.key === 'wage'">
                <span v-for="item in record.items" :key="item.item_code" class="pay-input-value">{{ item.item_name_snapshot }} {{ item.amount }}</span>
              </template>
              <template v-else>
                <span class="pay-input-value">个人 {{ record.personal_amount ?? '待提供' }}</span>
                <span class="pay-input-value">单位 {{ record.employer_amount ?? '待提供' }}</span>
                <span v-if="record.contribution_base !== null" class="pay-input-muted">基数 {{ record.contribution_base }}</span>
              </template>
            </template>
            <a-tag v-else-if="column.key === 'status'" :color="record.status_code === 'CONFIRMED' ? 'success' : record.status_code === 'INCOMPLETE' ? 'warning' : 'default'">
              {{ statuses[record.status_code] ?? record.status_code }}
            </a-tag>
            <div v-else-if="column.key === 'actions'" class="business-actions">
              <a-button v-if="record.status_code === 'DRAFT' && (section.key === 'wage' || record.is_latest)" type="link" size="small"
                @click="showConfirmation(section.key, record)">确认记录</a-button>
              <a-button v-if="canCorrect(record)" type="link" size="small" @click="open(section.key, record)">更正</a-button>
            </div>
          </template>
        </a-table>
      </a-tab-pane>
    </a-tabs>
  </section>

  <a-modal :open="!!editor" :title="editor && (editor.prior ? '更正' + (editor.kind === 'wage' ? '工资标准' : '社保账单') : headings[editor.kind])"
    ok-text="保存" :confirm-loading="saving" :keyboard="!saving" :mask-closable="false" :width="740"
    wrap-class-name="business-dialog" @ok="save" @cancel="close">
    <a-alert v-if="formError" class="business-alert" type="error" show-icon role="alert" :message="formError" />
    <p v-if="selectedEmployee" class="pay-input-muted">{{ selectedEmployee.name }}</p>
    <a-form v-if="editor" layout="vertical" :colon="false" :disabled="saving" @finish="save">
      <div class="business-grid">
        <template v-if="editor.kind === 'wage'">
          <a-form-item label="任用" html-for="pay-input-employment" extra="留空时适用于员工未另行指定任用的工资标准。">
            <a-select id="pay-input-employment" v-model:value="draft.employment" aria-label="任用" :options="employmentChoices"
              allow-clear placeholder="选择历史或当前任用" :get-popup-container="popup" />
          </a-form-item>
          <a-form-item label="生效起始日" html-for="pay-input-from" required>
            <a-input id="pay-input-from" v-model:value="draft.from" type="date" />
          </a-form-item>
          <a-form-item label="截止日期（不含）" html-for="pay-input-to">
            <a-input id="pay-input-to" v-model:value="draft.to" type="date" />
          </a-form-item>
        </template>
        <template v-else>
          <a-form-item label="归属月" html-for="pay-bill-month" required>
            <a-input id="pay-bill-month" v-model:value="draft.month" type="month" :disabled="!!editor.prior" />
          </a-form-item>
          <a-form-item label="账单级别" html-for="pay-bill-detail" required>
            <a-select id="pay-bill-detail" v-model:value="draft.detail" aria-label="账单级别" :options="detailOptions" :get-popup-container="popup" />
          </a-form-item>
        </template>
        <a-form-item label="来源记录编号" html-for="pay-input-source" required>
          <a-input id="pay-input-source" v-model:value="draft.source" :maxlength="128" />
        </a-form-item>
        <a-form-item label="来源版本" html-for="pay-input-version" required>
          <a-input id="pay-input-version" v-model:value="draft.version" :maxlength="64" />
        </a-form-item>
        <a-form-item label="来源行" html-for="pay-input-line" required>
          <a-input id="pay-input-line" v-model:value="draft.line" :maxlength="64" />
        </a-form-item>
        <a-form-item label="来源单据或参考" html-for="pay-input-reference">
          <a-input id="pay-input-reference" v-model:value="draft.reference" :maxlength="255" />
        </a-form-item>
        <a-form-item v-if="editor.prior" label="变更原因" html-for="pay-input-reason" required>
          <a-textarea id="pay-input-reason" v-model:value="draft.reason" :rows="2" :maxlength="4000" />
        </a-form-item>
      </div>

      <template v-if="editor.kind === 'wage'">
        <fieldset v-for="(item, index) in draft.wage" :key="index" class="pay-input-group">
          <legend>工资项目 {{ index + 1 }}</legend>
          <div class="business-grid">
            <a-form-item label="工资项目" :html-for="'pay-wage-code-' + index" required>
              <a-select :id="'pay-wage-code-' + index" :value="item.item_code" aria-label="工资项目"
                :options="itemOptions" :get-popup-container="popup" @update:value="pickWageCode(item, $event)" />
            </a-form-item>
            <a-form-item label="项目名称" :html-for="'pay-wage-name-' + index" required>
              <a-input :id="'pay-wage-name-' + index" v-model:value="item.item_name_snapshot" :maxlength="64" />
            </a-form-item>
            <a-form-item label="标准金额" :html-for="'pay-wage-amount-' + index" required>
              <a-input :id="'pay-wage-amount-' + index" v-model:value="item.amount" inputmode="decimal" suffix="元" :maxlength="24" />
            </a-form-item>
            <a-form-item label="出勤折算" :html-for="'pay-wage-attendance-' + index" required>
              <a-select :id="'pay-wage-attendance-' + index" v-model:value="item.attendance_policy_code" aria-label="出勤折算"
                :options="attendanceOptions" :get-popup-container="popup" />
            </a-form-item>
          </div>
          <a-button v-if="draft.wage.length > 1" size="small" @click="draft.wage.splice(index, 1)">移除工资项目</a-button>
        </fieldset>
        <a-button size="small" @click="draft.wage.push(wageItem())">增加工资项目</a-button>
      </template>

      <template v-else>
        <div class="business-grid">
          <a-form-item v-for="field in billFields" :key="field.key" :label="field.label" :html-for="'pay-bill-' + field.key">
            <a-input :id="'pay-bill-' + field.key" v-model:value="draft[field.key]" inputmode="decimal" suffix="元" :maxlength="24" />
          </a-form-item>
        </div>
        <template v-if="draft.detail === 'ITEMIZED'">
          <fieldset v-for="(item, index) in draft.social" :key="index" class="pay-input-group">
            <legend>账单分项 {{ index + 1 }}</legend>
            <div class="business-grid">
              <a-form-item label="险种编码" :html-for="'pay-insurance-' + index" required>
                <a-input :id="'pay-insurance-' + index" v-model:value="item.insurance_code" :maxlength="32" />
              </a-form-item>
              <a-form-item label="缴费方" :html-for="'pay-payer-' + index" required>
                <a-select :id="'pay-payer-' + index" v-model:value="item.payer_code" aria-label="缴费方"
                  :options="payerOptions" :get-popup-container="popup" />
              </a-form-item>
              <a-form-item v-for="field in billDetailFields" :key="field.key" :label="field.label" :required="field.required"
                :html-for="'pay-bill-detail-' + index + '-' + field.key">
                <a-input :id="'pay-bill-detail-' + index + '-' + field.key" v-model:value="item[field.key]"
                  inputmode="decimal" :suffix="field.key === 'rate' ? undefined : '元'" :maxlength="24" />
              </a-form-item>
            </div>
            <a-button v-if="draft.social.length > 1" size="small" @click="draft.social.splice(index, 1)">移除分项</a-button>
          </fieldset>
          <a-button size="small" @click="draft.social.push(socialItem())">增加账单分项</a-button>
        </template>
      </template>
    </a-form>
  </a-modal>

  <a-modal :open="!!confirming" title="确认来源记录" ok-text="确认记录" :confirm-loading="saving" :mask-closable="false"
    :keyboard="!saving" wrap-class-name="business-dialog" @ok="confirm" @cancel="!saving && (confirming = undefined)">
    <a-alert v-if="formError" class="business-alert" type="error" show-icon role="alert" :message="formError" />
    <p v-if="confirming">{{ selectedEmployee?.name }} · {{ confirming.row.source_record_key }} · {{ confirming.row.source_version_key }}</p>
  </a-modal>
</template>

<style scoped>
.pay-input-actions { margin-bottom: 12px; }
.pay-input-muted, .pay-input-value { display: block; }
.pay-input-muted { color: var(--muted); font-size: 13px; }
.pay-input-value { font-variant-numeric: tabular-nums; }
.pay-input-group { padding: 10px 14px 4px; margin: 0 0 14px; border: 1px solid var(--line); border-radius: 8px; min-width: 0; }
.pay-input-group legend { float: none; width: auto; padding: 0 5px; margin: 0; font-size: 14px; color: var(--ink); }
</style>
