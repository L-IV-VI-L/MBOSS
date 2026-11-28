<script setup lang="ts">
/** 按报销单模板录入草稿，并从台账核对已保存的单据。 */
import { computed, nextTick, onMounted, onUnmounted, reactive, ref } from 'vue'
import { errorMessage, request } from '../platform/api'
import { groupSubjects } from './reimbursementSubjects'
import './records.css'

interface NamedOption { id: number; name: string; department_id?: number | null; department_ids?: number[] }
interface CategoryOption { code: string; label: string; category_code?: string }
interface Catalog {
  departments: NamedOption[]
  employees: NamedOption[]
  projects: NamedOption[]
  categories: CategoryOption[]
  subcategories: CategoryOption[]
}
interface ReceiptLine {
  project_id: number | null
  category_code: string
  subcategory_code: string
  description: string
  invoice_count: number
  amount: string
  month_reimbursement_total: string | null
  month_budget: string | null
  used_budget: string | null
  remark: string
}
interface DraftLine extends Omit<ReceiptLine, 'invoice_count' | 'category_code' | 'subcategory_code' | 'project_id'> {
  key: number
  project_id?: number
  category_code?: string
  subcategory_code?: string
  invoice_count: string
}
interface RegisterRow {
  id: number
  company_name: string
  department_name: string
  applicant_name: string
  reimbursement_date: string
  voucher_no: string
  attachment_count: number
  total_amount: string
  status_code: string
}
interface Register {
  count: number
  page: number
  page_size: number
  results: RegisterRow[]
}
interface ReceiptDetail extends RegisterRow {
  over_budget_reason: string
  lines: (ReceiptLine & { line_no: number; project_name: string | null; remaining_budget: string | null })[]
}

const base = '/api/preview/reimbursements/'
const maxCents = 999999999999999999n
const maxCount = 2147483647
const maxLines = 100
const maxNameLength = 128
const maxNotesLength = 4000
const statusLabels: Record<string, string> = { DRAFT: '草稿' }
const columns = [
  { title: '编号', key: 'voucher', dataIndex: 'voucher_no', width: 138 },
  { title: '报销日期', dataIndex: 'reimbursement_date', width: 116 },
  { title: '公司', dataIndex: 'company_name' },
  { title: '部门', dataIndex: 'department_name', width: 128 },
  { title: '报销人', dataIndex: 'applicant_name', width: 108 },
  { title: '报销合计（元）', key: 'total', dataIndex: 'total_amount', align: 'right' as const, width: 132 },
  { title: '状态', key: 'status', width: 90 },
  { title: '操作', key: 'actions', width: 84 },
]
const budgetFields = [
  { key: 'month_reimbursement_total', label: '本月报销总额（元）' },
  { key: 'month_budget', label: '本月成本预算（元）' },
  { key: 'used_budget', label: '已使用额度（元）' },
] as const

const catalog = ref<Catalog>()
const register = ref<Register>()
const detail = ref<ReceiptDetail>()
const selected = ref<RegisterRow>()
const catalogLoading = ref(false)
const listLoading = ref(false)
const detailLoading = ref(false)
const saving = ref(false)
const catalogFailure = ref('')
const listFailure = ref('')
const detailFailure = ref('')
const formFailure = ref('')
const notice = ref('')
const editing = ref(false)
const detailOpen = ref(false)
const fieldErrors = ref<Record<string, string>>({})
const formHeading = ref<HTMLElement>()
const newButton = ref<{ $el: HTMLElement }>()
let listToken = 0
let detailToken = 0
let nextLine = 0
let initialDraft = ''
let submission: { content: string; key: string } | undefined

function emptyLine(): DraftLine {
  return {
    key: ++nextLine, description: '', invoice_count: '0', amount: '',
    month_reimbursement_total: '', month_budget: '', used_budget: '', remark: '',
  }
}

const form = reactive({
  company_name: '', department_id: undefined as number | undefined, applicant_id: undefined as number | undefined,
  reimbursement_date: '', voucher_no: '', attachment_count: '0', over_budget_reason: '', lines: [emptyLine()],
})

const namedOptions = (rows: NamedOption[] = []) => rows.map(row => ({ value: row.id, label: row.name }))
const categoryOptions = (rows: CategoryOption[] = []) => rows.map(row => ({ value: row.code, label: row.label }))
const departments = computed(() => namedOptions(catalog.value?.departments))
const projects = computed(() => namedOptions(catalog.value?.projects))
const categories = computed(() => categoryOptions(catalog.value?.categories))
const employees = computed(() => namedOptions(catalog.value?.employees.filter(employee => {
  if (employee.department_ids !== undefined) return form.department_id != null && employee.department_ids.includes(form.department_id)
  return employee.department_id === undefined || employee.department_id === form.department_id
})))

function subcategories(categoryCode: string | undefined) {
  const available = categoryOptions(catalog.value?.subcategories.filter(row => row.category_code === undefined || row.category_code === categoryCode))
  return groupSubjects(categoryCode, available) ?? available
}

function changeDepartment() {
  if (!employees.value.some(employee => employee.value === form.applicant_id)) form.applicant_id = undefined
}

/** 报销额在前端用整分计算，数据库仍接收和返回十进制字符串。 */
function cents(value: string | null | undefined): bigint | null {
  const match = /^(-?)(\d+)(?:\.(\d{1,2}))?$/.exec(value?.trim() ?? '')
  if (!match) return null
  const magnitude = BigInt(match[2]) * 100n + BigInt((match[3] ?? '').padEnd(2, '0'))
  return match[1] ? -magnitude : magnitude
}

const moneyFormatter = new Intl.NumberFormat('zh-CN')
function formatCents(value: bigint | null, grouping = true) {
  if (value == null) return '—'
  const magnitude = value < 0n ? -value : value
  const integer = grouping ? moneyFormatter.format(magnitude / 100n) : String(magnitude / 100n)
  return `${value < 0n ? '-' : ''}${integer}.${String(magnitude % 100n).padStart(2, '0')}`
}

function formatMoney(value: string | null | undefined) {
  return formatCents(cents(value))
}

/** 只从整分合计派生中文金额，不记录额外的审核金额。 */
function uppercaseMoney(value: bigint | null) {
  if (value == null || value < 0n || value > maxCents) return '—'
  const digits = '零壹贰叁肆伍陆柒捌玖'
  const places = ['仟', '佰', '拾', '']
  const groups = ['', '万', '亿', '万亿']
  const integer = String(value / 100n)
  const chunks = integer.padStart(Math.ceil(integer.length / 4) * 4, '0').match(/\d{4}/g) ?? []
  let yuan = ''
  let zeroBetweenGroups = false
  for (const [index, chunk] of chunks.entries()) {
    if (chunk === '0000') {
      zeroBetweenGroups = yuan !== ''
      continue
    }
    if (yuan && (zeroBetweenGroups || chunk.startsWith('0'))) yuan += '零'
    let section = ''
    let zeroWithinGroup = false
    for (const [place, digit] of [...chunk].entries()) {
      if (digit === '0') {
        zeroWithinGroup = section !== ''
        continue
      }
      if (zeroWithinGroup) section += '零'
      section += digits[Number(digit)] + places[place]
      zeroWithinGroup = false
    }
    yuan += section + groups[chunks.length - index - 1]
    zeroBetweenGroups = false
  }
  const jiao = Number(value / 10n % 10n)
  const fen = Number(value % 10n)
  const fraction = (jiao ? `${digits[jiao]}角` : fen ? '零' : '') + (fen ? `${digits[fen]}分` : '')
  return `${yuan || '零'}元${fraction || '整'}`
}

const draftTotal = computed(() => {
  let total = 0n
  for (const line of form.lines) {
    if (!line.amount.trim()) continue
    const amount = cents(line.amount)
    if (amount == null || amount < 0n) return null
    total += amount
  }
  return total
})

function remaining(line: DraftLine) {
  const budget = cents(line.month_budget)
  const used = cents(line.used_budget)
  return budget == null || used == null ? null : budget - used
}

function today() {
  const parts = new Intl.DateTimeFormat('en', {
    timeZone: 'Asia/Shanghai', year: 'numeric', month: '2-digit', day: '2-digit',
  }).formatToParts()
  return ['year', 'month', 'day'].map(part => parts.find(item => item.type === part)?.value).join('-')
}

async function loadCatalog() {
  catalogLoading.value = true
  catalogFailure.value = ''
  try {
    catalog.value = await request<Catalog>(`${base}options/`)
  } catch (error) {
    catalogFailure.value = errorMessage(error)
  } finally {
    catalogLoading.value = false
  }
}

async function loadList(page = 1) {
  const token = ++listToken
  listLoading.value = true
  listFailure.value = ''
  try {
    const data = await request<Register>(`${base}?page=${page}`)
    if (token === listToken) register.value = data
  } catch (error) {
    if (token === listToken) listFailure.value = errorMessage(error)
  } finally {
    if (token === listToken) listLoading.value = false
  }
}

async function openDetail(row: RegisterRow) {
  const token = ++detailToken
  selected.value = row
  detail.value = undefined
  detailOpen.value = true
  detailLoading.value = true
  detailFailure.value = ''
  try {
    const data = await request<ReceiptDetail>(`${base}${row.id}/`)
    if (token === detailToken) detail.value = data
  } catch (error) {
    if (token === detailToken) detailFailure.value = errorMessage(error)
  } finally {
    if (token === detailToken) detailLoading.value = false
  }
}

function categoryLabel(code: string, rows?: CategoryOption[]) {
  return rows?.find(row => row.code === code)?.label ?? (code || '—')
}

async function openEditor() {
  Object.assign(form, {
    company_name: '', department_id: undefined, applicant_id: undefined, reimbursement_date: today(),
    voucher_no: '', attachment_count: '0', over_budget_reason: '', lines: [emptyLine()],
  })
  fieldErrors.value = {}
  formFailure.value = ''
  notice.value = ''
  initialDraft = JSON.stringify(form)
  submission = undefined
  editing.value = true
  await nextTick()
  formHeading.value?.focus()
}

function isDirty() {
  return editing.value && JSON.stringify(form) !== initialDraft
}

function confirmLeave() {
  return !saving.value && (!isDirty() || window.confirm('放弃尚未保存的报销单？'))
}
defineExpose({ confirmLeave })

async function showRegister() {
  editing.value = false
  await nextTick()
  newButton.value?.$el.focus()
}

function cancel() {
  if (confirmLeave()) void showRegister()
}

function guardUnload(event: BeforeUnloadEvent) {
  if (!saving.value && !isDirty()) return
  event.preventDefault()
  event.returnValue = ''
}

function inputId(line: DraftLine, key: keyof DraftLine) {
  return `rb-line-${line.key}-${key}`
}

async function addLine() {
  if (form.lines.length >= maxLines) return
  const line = emptyLine()
  form.lines.push(line)
  await nextTick()
  document.getElementById(inputId(line, 'project_id'))?.focus()
}

function removeLine(index: number) {
  if (form.lines.length === 1) return
  form.lines.splice(index, 1)
}

function count(value: string) {
  return /^\d+$/.test(value.trim()) && Number(value) <= maxCount ? Number(value) : null
}

/** 就近反馈可修正的错误，并且都通过后端重新校验。 */
function validate() {
  const errors: Record<string, string> = {}
  if (!form.company_name.trim()) errors['rb-company'] = '请填写公司。'
  if (form.department_id == null) errors['rb-department'] = '请选择部门。'
  if (form.applicant_id == null) errors['rb-applicant'] = '请选择报销人。'
  if (!form.reimbursement_date) errors['rb-date'] = '请选择报销日期。'
  if (!form.voucher_no.trim()) errors['rb-voucher'] = '请填写编号。'
  if (count(form.attachment_count) == null) errors['rb-attachments'] = '请填写 0 至 2,147,483,647 的整数。'
  for (const line of form.lines) {
    if (!line.category_code) errors[inputId(line, 'category_code')] = '请选择一级分类。'
    if (!line.subcategory_code) errors[inputId(line, 'subcategory_code')] = '请选择二级分类。'
    if (count(line.invoice_count) == null) errors[inputId(line, 'invoice_count')] = '请填写 0 至 2,147,483,647 的整数。'
    const amount = cents(line.amount)
    if (amount == null || amount <= 0n || amount > maxCents) {
      errors[inputId(line, 'amount')] = '请输入大于零的金额，最多 16 位整数及两位小数。'
    }
    for (const { key } of budgetFields) {
      const value = line[key]
      const amount = cents(value)
      if (value?.trim() && (amount == null || amount < -maxCents || amount > maxCents)) {
        errors[inputId(line, key)] = '请输入金额，最多 16 位整数及两位小数。'
      }
    }
  }
  fieldErrors.value = errors
  return Object.keys(errors)[0]
}

function optionalMoney(value: string | null) {
  const amount = cents(value)
  return amount == null ? null : formatCents(amount, false)
}

async function save() {
  if (saving.value || !catalog.value) return
  formFailure.value = ''
  const firstError = validate()
  if (firstError) {
    await nextTick()
    document.getElementById(firstError)?.focus()
    return
  }
  if (draftTotal.value != null && draftTotal.value > maxCents) {
    formFailure.value = '报销合计超出金额上限，请核对明细金额。'
    return
  }
  const lines: ReceiptLine[] = form.lines.map(line => ({
    project_id: line.project_id ?? null,
    category_code: line.category_code!, subcategory_code: line.subcategory_code ?? '',
    description: line.description.trim(), invoice_count: Number(line.invoice_count),
    amount: formatCents(cents(line.amount), false),
    month_reimbursement_total: optionalMoney(line.month_reimbursement_total),
    month_budget: optionalMoney(line.month_budget), used_budget: optionalMoney(line.used_budget), remark: line.remark.trim(),
  }))
  const values = {
    company_name: form.company_name.trim(), department_id: form.department_id, applicant_id: form.applicant_id,
    reimbursement_date: form.reimbursement_date, voucher_no: form.voucher_no.trim(), attachment_count: Number(form.attachment_count),
    over_budget_reason: form.over_budget_reason.trim(), lines,
  }
  // 网络错误时，完全相同的提交复用请求键，修改实际提交内容后换键。
  const content = JSON.stringify(values)
  if (submission?.content !== content) {
    const bytes = crypto.getRandomValues(new Uint8Array(16))
    submission = { content, key: Array.from(bytes, byte => byte.toString(16).padStart(2, '0')).join('') }
  }
  saving.value = true
  try {
    await request<ReceiptDetail>(base, 'POST', { ...values, request_key: submission.key })
    notice.value = '报销单已保存为草稿。'
    void showRegister()
    void loadList()
  } catch (error) {
    formFailure.value = errorMessage(error)
    await nextTick()
    document.getElementById('rb-save-error')?.focus()
  } finally {
    saving.value = false
  }
}

onMounted(() => {
  void loadCatalog()
  void loadList()
  window.addEventListener('beforeunload', guardUnload)
})
onUnmounted(() => window.removeEventListener('beforeunload', guardUnload))
</script>

<template>
  <template v-if="!editing">
    <div class="page-heading rb-heading">
      <div><h1>报销管理</h1><p>录入报销单并核对已保存的草稿。</p></div>
      <a-button ref="newButton" type="primary" @click="openEditor">新建报销单</a-button>
    </div>
    <a-alert v-if="notice" class="business-alert" type="success" :message="notice" show-icon role="status" />
    <a-alert v-if="listFailure" class="business-alert" type="error" :message="listFailure" show-icon />
    <section class="business-panel business-table" aria-labelledby="rb-register">
      <div class="rb-panel-heading">
        <div class="business-actions"><h2 id="rb-register">报销台账</h2><span v-if="register" class="muted">共 {{ register.count }} 笔</span></div>
        <a-button :loading="listLoading" @click="loadList(register?.page)">刷新</a-button>
      </div>
      <a-table size="small" row-key="id" :columns="columns" :data-source="register?.results ?? []" :loading="listLoading"
        :scroll="{ x: 950 }" :locale="{ emptyText: listLoading ? '正在读取报销单…' : listFailure ? '未能读取报销台账' : '暂无报销单' }"
        :pagination="register ? { current: register.page, total: register.count, pageSize: register.page_size, showSizeChanger: false, onChange: loadList } : false">
        <template #bodyCell="{ column, record }">
          <span v-if="column.key === 'voucher'">{{ record.voucher_no || '—' }}</span>
          <span v-else-if="column.key === 'total'">{{ formatMoney(record.total_amount) }}</span>
          <a-tag v-else-if="column.key === 'status'">{{ statusLabels[record.status_code] ?? record.status_code }}</a-tag>
          <a-button v-else-if="column.key === 'actions'" type="link" size="small" @click="openDetail(record)">查看</a-button>
        </template>
      </a-table>
    </section>
  </template>

  <template v-else>
    <div class="page-heading rb-heading">
      <div><h1 ref="formHeading" tabindex="-1">新建报销单</h1><p>填写单头和费用明细，核对本次报销合计后保存。</p></div>
      <a-button :disabled="saving" @click="cancel">返回台账</a-button>
    </div>
    <a-alert v-if="catalogFailure" class="business-alert" type="error" :message="catalogFailure" show-icon>
      <template #action><a-button size="small" @click="loadCatalog">重试读取资料</a-button></template>
    </a-alert>
    <a-form layout="vertical" class="reimbursement-editor" :disabled="saving" @submit="save">
      <section class="business-panel" aria-labelledby="rb-header">
        <div class="rb-panel-heading"><h2 id="rb-header">单据信息</h2></div>
        <div class="rb-header-grid">
          <a-form-item label="公司" html-for="rb-company" required :help="fieldErrors['rb-company']" :validate-status="fieldErrors['rb-company'] ? 'error' : ''">
            <a-input id="rb-company" v-model:value="form.company_name" :maxlength="maxNameLength" autocomplete="organization" />
          </a-form-item>
          <a-form-item label="部门" html-for="rb-department" required :help="fieldErrors['rb-department']" :validate-status="fieldErrors['rb-department'] ? 'error' : ''">
            <a-select id="rb-department" v-model:value="form.department_id" :options="departments" :loading="catalogLoading" :disabled="saving || !catalog"
              show-search option-filter-prop="label" :not-found-content="catalogLoading ? '正在读取部门…' : '请先维护部门资料'" @change="changeDepartment" />
          </a-form-item>
          <a-form-item label="报销人" html-for="rb-applicant" required :help="fieldErrors['rb-applicant']" :validate-status="fieldErrors['rb-applicant'] ? 'error' : ''">
            <a-select id="rb-applicant" v-model:value="form.applicant_id" :options="employees" :loading="catalogLoading" :disabled="saving || !catalog"
              show-search option-filter-prop="label" :not-found-content="form.department_id == null ? '请先选择部门' : '暂无可用报销人'" />
          </a-form-item>
          <a-form-item label="报销日期" html-for="rb-date" required :help="fieldErrors['rb-date']" :validate-status="fieldErrors['rb-date'] ? 'error' : ''">
            <a-input id="rb-date" v-model:value="form.reimbursement_date" type="date" />
          </a-form-item>
          <a-form-item label="编号" html-for="rb-voucher" required :help="fieldErrors['rb-voucher']" :validate-status="fieldErrors['rb-voucher'] ? 'error' : ''">
            <a-input id="rb-voucher" v-model:value="form.voucher_no" :maxlength="maxNameLength" autocomplete="off" />
          </a-form-item>
          <a-form-item label="附单据张数（张）" html-for="rb-attachments" required :help="fieldErrors['rb-attachments']" :validate-status="fieldErrors['rb-attachments'] ? 'error' : ''">
            <a-input id="rb-attachments" v-model:value="form.attachment_count" inputmode="numeric" :maxlength="10" autocomplete="off" />
          </a-form-item>
        </div>
      </section>

      <section class="business-panel" aria-labelledby="rb-lines">
        <div class="rb-panel-heading">
          <div><h2 id="rb-lines">费用明细</h2><p class="muted">项目留空时，作为所选部门的通用费用。</p></div>
          <a-button :disabled="saving || form.lines.length >= maxLines" @click="addLine">添加明细</a-button>
        </div>
        <section v-for="(line, index) in form.lines" :key="line.key" class="rb-line" :aria-labelledby="`rb-line-heading-${line.key}`">
          <div class="rb-line-heading">
            <h3 :id="`rb-line-heading-${line.key}`">第 {{ index + 1 }} 项</h3>
            <a-button v-if="form.lines.length > 1" type="text" danger :disabled="saving" :aria-label="`删除第 ${index + 1} 项明细`" @click="removeLine(index)">删除</a-button>
          </div>
          <div class="rb-line-grid">
            <a-form-item label="项目" :html-for="inputId(line, 'project_id')">
              <a-select :id="inputId(line, 'project_id')" v-model:value="line.project_id" :options="projects"
                :loading="catalogLoading" :disabled="saving || !catalog" allow-clear show-search option-filter-prop="label"
                :not-found-content="catalogLoading ? '正在读取项目…' : '暂无可用项目'" />
            </a-form-item>
            <a-form-item label="费用归类（一级）" :html-for="inputId(line, 'category_code')" required
              :help="fieldErrors[inputId(line, 'category_code')]" :validate-status="fieldErrors[inputId(line, 'category_code')] ? 'error' : ''">
              <a-select :id="inputId(line, 'category_code')" v-model:value="line.category_code" :options="categories"
                :loading="catalogLoading" :disabled="saving || !catalog" show-search option-filter-prop="label" @change="line.subcategory_code = undefined" />
            </a-form-item>
            <a-form-item label="费用归类（二级）" :html-for="inputId(line, 'subcategory_code')" required
              :help="fieldErrors[inputId(line, 'subcategory_code')]" :validate-status="fieldErrors[inputId(line, 'subcategory_code')] ? 'error' : ''">
              <a-select :id="inputId(line, 'subcategory_code')" v-model:value="line.subcategory_code" :options="subcategories(line.category_code)"
                :disabled="saving || !line.category_code || !subcategories(line.category_code).length" show-search option-filter-prop="label"
                :placeholder="!line.category_code ? '请先选择一级分类' : subcategories(line.category_code).length ? undefined : '无二级分类'" />
            </a-form-item>
            <a-form-item label="发票数量（张）" :html-for="inputId(line, 'invoice_count')" required
              :help="fieldErrors[inputId(line, 'invoice_count')]" :validate-status="fieldErrors[inputId(line, 'invoice_count')] ? 'error' : ''">
              <a-input :id="inputId(line, 'invoice_count')" v-model:value="line.invoice_count" inputmode="numeric" :maxlength="10" autocomplete="off" />
            </a-form-item>
            <a-form-item label="本次金额（元）" :html-for="inputId(line, 'amount')" required
              :help="fieldErrors[inputId(line, 'amount')]" :validate-status="fieldErrors[inputId(line, 'amount')] ? 'error' : ''">
              <a-input :id="inputId(line, 'amount')" v-model:value="line.amount" inputmode="decimal" :maxlength="19" autocomplete="off" />
            </a-form-item>
          </div>
          <div class="rb-line-text">
            <a-form-item label="费用说明" :html-for="inputId(line, 'description')">
              <a-input :id="inputId(line, 'description')" v-model:value="line.description" :maxlength="maxNotesLength" />
            </a-form-item>
            <a-form-item label="备注" :html-for="inputId(line, 'remark')">
              <a-input :id="inputId(line, 'remark')" v-model:value="line.remark" :maxlength="maxNotesLength" />
            </a-form-item>
          </div>
          <p class="rb-budget-note muted">月度参考金额选填。填写成本预算和已使用额度后计算剩余额度。</p>
          <div class="rb-budget-grid" aria-label="月度预算参考">
            <a-form-item v-for="field in budgetFields" :key="field.key" :label="field.label" :html-for="inputId(line, field.key)"
              :help="fieldErrors[inputId(line, field.key)]" :validate-status="fieldErrors[inputId(line, field.key)] ? 'error' : ''">
              <a-input :id="inputId(line, field.key)" :value="line[field.key] ?? ''" inputmode="decimal" :maxlength="20" autocomplete="off"
                @update:value="line[field.key] = $event" />
            </a-form-item>
            <a-form-item label="剩余额度（元）" :html-for="`rb-line-${line.key}-remaining`">
              <a-input :id="`rb-line-${line.key}-remaining`" :value="formatCents(remaining(line))" class="rb-readonly" readonly />
            </a-form-item>
          </div>
        </section>
      </section>

      <section class="business-panel" aria-labelledby="rb-review">
        <div class="rb-panel-heading"><h2 id="rb-review">单据汇总</h2></div>
        <a-form-item label="超支说明" html-for="rb-over-budget">
          <a-textarea id="rb-over-budget" v-model:value="form.over_budget_reason" :rows="2" :maxlength="maxNotesLength" />
        </a-form-item>
        <div v-if="formFailure" id="rb-save-error" tabindex="-1">
          <a-alert class="business-alert" type="error" :message="formFailure" show-icon />
        </div>
        <div class="rb-footer">
          <div>
            <div class="rb-total"><span>本次报销合计</span><strong>{{ formatCents(draftTotal) }}</strong><span>元</span></div>
            <div class="rb-uppercase"><span class="muted">报销金额大写</span><span>{{ uppercaseMoney(draftTotal) }}</span></div>
          </div>
          <div class="business-actions">
            <a-button :disabled="saving" @click="cancel">取消</a-button>
            <a-button type="primary" html-type="submit" :loading="saving" :disabled="saving || !catalog">保存草稿</a-button>
          </div>
        </div>
      </section>
    </a-form>
  </template>

  <a-drawer v-model:open="detailOpen" title="报销单详情" :width="'min(760px, 100vw)'">
    <a-spin :spinning="detailLoading">
      <a-alert v-if="detailFailure" type="error" :message="detailFailure" show-icon>
        <template #action><a-button v-if="selected" size="small" @click="openDetail(selected)">重试</a-button></template>
      </a-alert>
      <template v-if="detail">
        <div class="rb-panel-heading">
          <h2>{{ detail.company_name }}</h2><a-tag>{{ statusLabels[detail.status_code] ?? detail.status_code }}</a-tag>
        </div>
        <dl class="rb-detail-data">
          <div><dt>编号</dt><dd>{{ detail.voucher_no || '—' }}</dd></div>
          <div><dt>报销日期</dt><dd>{{ detail.reimbursement_date }}</dd></div>
          <div><dt>部门</dt><dd>{{ detail.department_name }}</dd></div>
          <div><dt>报销人</dt><dd>{{ detail.applicant_name }}</dd></div>
          <div><dt>附单据张数（张）</dt><dd>{{ detail.attachment_count }}</dd></div>
          <div><dt>本次报销合计（元）</dt><dd>{{ formatMoney(detail.total_amount) }}</dd></div>
          <div><dt>报销金额大写</dt><dd>{{ uppercaseMoney(cents(detail.total_amount)) }}</dd></div>
        </dl>
        <h2 class="rb-detail-title">费用明细</h2>
        <section v-for="line in detail.lines" :key="line.line_no" class="rb-line" :aria-labelledby="`rb-detail-line-${line.line_no}`">
          <div class="rb-line-heading">
            <h3 :id="`rb-detail-line-${line.line_no}`">第 {{ line.line_no }} 项 · {{ line.project_name || '部门费用' }}</h3>
            <strong class="rb-money">{{ formatMoney(line.amount) }} 元</strong>
          </div>
          <dl class="rb-detail-data">
            <div><dt>费用归类（一级）</dt><dd>{{ categoryLabel(line.category_code, catalog?.categories) }}</dd></div>
            <div><dt>费用归类（二级）</dt><dd>{{ categoryLabel(line.subcategory_code, catalog?.subcategories) }}</dd></div>
            <div><dt>发票数量（张）</dt><dd>{{ line.invoice_count }}</dd></div>
            <div><dt>费用说明</dt><dd>{{ line.description || '—' }}</dd></div>
            <div><dt>备注</dt><dd>{{ line.remark || '—' }}</dd></div>
            <div v-for="field in budgetFields" :key="field.key"><dt>{{ field.label }}</dt><dd>{{ formatMoney(line[field.key]) }}</dd></div>
            <div><dt>剩余额度（元）</dt><dd>{{ formatMoney(line.remaining_budget) }}</dd></div>
          </dl>
        </section>
        <dl class="rb-detail-data rb-detail-reason"><div><dt>超支说明</dt><dd>{{ detail.over_budget_reason || '—' }}</dd></div></dl>
      </template>
    </a-spin>
  </a-drawer>
</template>

<style scoped>
.rb-heading, .rb-panel-heading, .rb-line-heading, .rb-footer {
  display: flex;
  flex-wrap: wrap;
  align-items: center;
  justify-content: space-between;
  gap: 12px;
}
.rb-panel-heading { margin-bottom: 16px; }
.rb-panel-heading h2, .rb-detail-title { margin: 0; font-size: 17px; font-weight: 600; }
.rb-panel-heading p { margin: 4px 0 0; font-size: 13px; }
.rb-line-heading { margin-bottom: 12px; min-height: 32px; }
.rb-line-heading h3 { margin: 0; font-size: 15px; font-weight: 600; overflow-wrap: anywhere; }
.rb-line { padding: 16px; border: 1px solid var(--line); border-radius: 8px; }
.rb-line + .rb-line { margin-top: 12px; }
.rb-header-grid, .rb-line-grid, .rb-line-text, .rb-budget-grid, .rb-detail-data { display: grid; gap: 0 16px; }
.rb-header-grid { grid-template-columns: repeat(3, minmax(0, 1fr)); }
.rb-line-grid { grid-template-columns: repeat(auto-fit, minmax(min(100%, 150px), 1fr)); }
.rb-line-text { grid-template-columns: repeat(2, minmax(0, 1fr)); }
.rb-budget-note { margin: 0 0 12px; padding-top: 12px; border-top: 1px solid var(--line); font-size: 13px; }
.rb-budget-grid { grid-template-columns: repeat(auto-fit, minmax(min(100%, 150px), 1fr)); }
.reimbursement-editor :deep(.ant-form-item) { min-width: 0; margin-bottom: 16px; }
.reimbursement-editor :deep(.ant-form-item-label) { padding-bottom: 4px; }
.reimbursement-editor :deep(.ant-form-item-label > label) { color: var(--ink); font-weight: 550; }
.reimbursement-editor :deep(.ant-select) { width: 100%; }
.rb-budget-grid :deep(.ant-form-item) { margin-bottom: 0; }
.rb-readonly { background: var(--canvas); }
.rb-total { display: flex; align-items: baseline; gap: 8px; flex-wrap: wrap; color: var(--muted); }
.rb-total strong { color: var(--ink); font-size: 22px; font-variant-numeric: tabular-nums; overflow-wrap: anywhere; }
.rb-uppercase { display: flex; flex-wrap: wrap; gap: 4px 8px; margin-top: 4px; overflow-wrap: anywhere; }
.rb-footer { border-top: 1px solid var(--line); padding-top: 16px; }
.rb-detail-data { grid-template-columns: repeat(auto-fit, minmax(min(100%, 148px), 1fr)); gap: 12px 16px; margin: 0; }
.rb-detail-data dt { color: var(--muted); font-size: 13px; }
.rb-detail-data dd { margin: 4px 0 0; color: var(--ink); white-space: pre-wrap; overflow-wrap: anywhere; font-variant-numeric: tabular-nums; }
.rb-detail-title { margin: 24px 0 12px; }
.rb-detail-reason { margin-top: 16px; }
.rb-money { font-variant-numeric: tabular-nums; overflow-wrap: anywhere; }
@media (max-width: 800px) {
  .rb-header-grid { grid-template-columns: repeat(2, minmax(0, 1fr)); }
  .rb-budget-grid { row-gap: 12px; }
}
@media (max-width: 520px) {
  .rb-header-grid, .rb-line-text { grid-template-columns: minmax(0, 1fr); }
  .rb-panel-heading > .ant-btn, .rb-heading > .ant-btn, .rb-line-heading > .ant-btn { min-height: 44px; }
}
</style>
