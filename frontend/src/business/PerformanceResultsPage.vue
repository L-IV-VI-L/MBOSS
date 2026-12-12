<script setup lang="ts">
/** 绩效结果复核与独立方案版本设置。 */
import { computed, onMounted, reactive, ref, watch } from 'vue'
import { ApiError, errorMessage, request } from '../platform/api'
import MonthlyResultExport from './MonthlyResultExport.vue'
import RoleMergePolicyEditor from './RoleMergePolicyEditor.vue'
import PerformanceCompletionPicker, { completionInputs, completionNames, type CompletionCode } from './PerformanceCompletionPicker.vue'
import { type RoleMergePolicy, roleMergeModes } from './role-merge'
import './records.css'

interface Source { id: number; kind: 'INPUT' | 'EVENT'; label: string; supersedes_id: number | null }
interface Result {
  id: number; employee_name: string; employee_no: string; category: string; status_code: string; revision_no: number
  performance_input_id: number | null; special_event_id: number | null; plan_name: string | null; plan_revision: number | null
  gross_amount: string | null; deduction_amount: string | null; net_amount: string | null; incomplete_reason: string | null; is_latest: boolean
  source_needs_review: boolean
}
interface Execution {
  input_values_snapshot: Record<string, { value: string | null; unit_code: string }>
  parameter_snapshot: Record<string, { value: string; unit_code: string }>
  rule_evaluation_snapshot: { rule_code: string; matched?: boolean | null; selected?: boolean; raw_value: string | null }[]
  unrounded_value: string | null; amount: string | null; result_value?: string | null; rounding_policy_code: string
  tier_evaluation_snapshot?: { mode: string; selector: string; base: string;
    bands: { position: number; rate: string; base: string; amount: string }[] }[]
  completion_evaluation_snapshot?: { code: string; actual: string; target: string; ratio: string }[]
}
interface ResultDetails extends Result {
  calculation: { input_revision_no?: number; event_revision_no?: number; input_source_ids?: number[] }
  components: { id: number; name: string; status_code: string; snapshot: Execution;
    code?: string; contribution_code?: string; unit_code?: string; failure_detail?: string | null }[]
}
interface Version { id: number; name: string; version_no: number; status_code: string; valid_from: string; valid_to: string | null; inputs: string[];
  method?: string; completion_codes?: CompletionCode[]; role_merge_policy: RoleMergePolicy | null }
interface Plan { id: number; name: string; plan_code: string }
interface MetricChoice { code: string; label: string }
type Unit = 'CNY' | 'RATIO'
interface ConfiguredMetric extends MetricChoice { unit_code: Unit }
interface PlanContext {
  plans: Plan[]; versions: Version[]; metric_choices: MetricChoice[]
  tier_base_choices: MetricChoice[]; tier_selector_choices: MetricChoice[]
  configured_input_choices?: ConfiguredMetric[]
  role_merge_rooms: { id: number; label: string }[]
  role_merge_roles: MetricChoice[]
}
interface TierBand { id: number; lower: string; upper: string; lowerBoundary?: string; upperBoundary?: string; rate: string }
interface TierDraft { tierMode?: string; baseCode?: string; selectorCode?: string; completionCode?: CompletionCode; bands: TierBand[] }
interface ConditionDraft { id: number; metric?: string; operator?: string; threshold: string }
interface RuleDraft extends TierDraft {
  id: number; conditionMode: string; conditions: ConditionDraft[]; formula: string
  metric?: string; reference?: string; fixed: string; rate: string
}
interface ComponentDraft {
  id: number; name: string; match: string; noMatch: string; contribution: string; unit: Unit; negative: string; rules: RuleDraft[]
}
interface TrialComponent {
  code: string; name: string; status_code: string; contribution_code: string; unit_code: string
  amount: string | null; result_value: string | null; incomplete_reason: string | null
  rules: { code: string; matched: boolean | null; selected: boolean; value: string | null }[]
}
interface TrialResult { amount: string | null; status_code?: string; incomplete_reason?: string | null; components?: TrialComponent[] }
type Node =
  | { kind: 'input' | 'parameter' | 'component'; code: string }
  | { kind: 'constant'; value_type: 'BOOLEAN'; unit_code: 'BOOLEAN'; value: boolean }
  | { kind: 'compare'; operator: string; left: Node; right: Node }
  | { kind: 'call' | 'logic'; operator: string; arguments: Node[] }
  | { kind: 'tier'; mode: string; selector: Node; base: Node;
      bands: { lower: string | null; upper: string | null; lower_inclusive: boolean; upper_inclusive: boolean; rate: string }[] }
  | { kind: 'completion'; code: string }

const RESULTS = '/api/preview/performance-results/'
const PLANS = '/api/preview/performance-plans/'
const statuses: Record<string, string> = { DRAFT: '待确认', CONFIRMED: '已确认', INCOMPLETE: '待处理', VOID: '已作废' }
const resultColumns = [
  { title: '员工及任用', key: 'employee', width: 166 }, { title: '绩效项', key: 'category', width: 230 },
  { title: '扣罚前金额', dataIndex: 'gross_amount', key: 'gross', width: 118 },
  { title: '扣罚', dataIndex: 'deduction_amount', key: 'deduction', width: 105 },
  { title: '净绩效', dataIndex: 'net_amount', key: 'net', width: 116 },
  { title: '版本状态', key: 'status', width: 172 }, { title: '操作', key: 'actions', width: 184 },
]
const planColumns = [
  { title: '方案版本', key: 'name', width: 220 }, { title: '生效期间', key: 'period', width: 235 },
  { title: '指标', key: 'inputs', width: 180 }, { title: '状态', key: 'status', width: 112 }, { title: '操作', key: 'actions', width: 120 },
]

const month = ref('')
const appliedMonth = ref('')
const items = ref<Result[]>([])
const sources = ref<Source[]>([])
const plans = ref<PlanContext>()
const loading = ref(false)
const plansLoading = ref(false)
const detailLoading = ref<number>()
const confirming = ref<number>()
const saving = ref(false)
const error = ref('')
const modalError = ref('')
const notice = ref('')
const modal = ref<'calculate' | 'plan' | 'trial'>()
const detail = ref<ResultDetails>()
const selectedSourceKey = ref<string>()
const correctionReason = ref('')
const planDraft = reactive({ planId: undefined as number | undefined, code: '', name: '', start: '', end: '', method: 'FIXED',
  metric: undefined as string | undefined, amount: '', rate: '', tierMode: undefined as string | undefined,
  baseCode: undefined as string | undefined, selectorCode: undefined as string | undefined,
  completionCode: undefined as CompletionCode | undefined, bands: [] as TierBand[], components: [] as ComponentDraft[] })
const roleMergePolicy = ref<RoleMergePolicy | null>()
const declaredPolicies = computed(() => plans.value?.versions.flatMap(version => version.role_merge_policy ? [version.role_merge_policy] : []) ?? [])
const trialVersion = ref<Version>()
const trialInputs = ref<Record<string, string>>({})
const trialResult = ref<TrialResult>()
let queryRevision = 0
let bandSequence = 0
let configurationSequence = 0
const boundaryOptions = [{ value: 'INCLUDE', label: '包含' }, { value: 'EXCLUDE', label: '不含' }]
const matchOptions = [
  { value: 'EXACTLY_ONE', label: '唯一命中' }, { value: 'FIRST_MATCH', label: '按顺序取首条' },
  { value: 'ALL_MATCH', label: '累加全部命中' },
]
const noMatchOptions = [
  { value: 'INCOMPLETE', label: '待补齐' }, { value: 'ZERO', label: '明确记零' }, { value: 'ERROR', label: '标记计算错误' },
]
const contributions = [
  { value: 'ADD', label: '计入绩效' }, { value: 'DEDUCT', label: '扣减绩效' }, { value: 'INFORMATION', label: '仅供参考' },
]
const negativeOptions = [
  { value: 'INCOMPLETE', label: '待补齐' }, { value: 'ERROR', label: '标记计算错误' }, { value: 'ALLOW', label: '保留负值' },
]
const conditionOptions = [
  { value: 'ALWAYS', label: '始终执行' }, { value: 'AND', label: '同时满足' },
  { value: 'OR', label: '任一满足' }, { value: 'NOT', label: '不满足' },
]
const comparisons = [
  { value: 'GTE', label: '大于等于' }, { value: 'GT', label: '大于' }, { value: 'LTE', label: '小于等于' },
  { value: 'LT', label: '小于' }, { value: 'EQ', label: '等于' }, { value: 'NE', label: '不等于' },
]
const formulas = [
  { value: 'FIXED', label: '固定值' }, { value: 'RATE', label: '指标乘比例' },
  { value: 'REFERENCE', label: '采用前项结果' }, { value: 'TIER', label: '佣金档位' },
]
const unitOptions = [{ value: 'CNY', label: '元' }, { value: 'RATIO', label: '比率' }]
const componentStatuses: Record<string, string> = {
  ...statuses, CALCULATED: '已计算', INCOMPLETE: '待补齐', ERROR: '计算错误', SKIPPED: '未执行',
}

const sourceKey = (source: Source) => `${source.kind}:${source.id}`
const selectedSource = computed(() => sources.value.find(source => sourceKey(source) === selectedSourceKey.value))
const ready = computed(() => !!appliedMonth.value && appliedMonth.value === month.value)
const exportVersions = computed(() => items.value.filter(item => item.status_code === 'CONFIRMED').map(item => ({
  id: item.id, label: `${item.employee_name} · ${item.employee_no} · ${item.category} · V${item.revision_no} · #${item.id}`,
})))
const label = (code: string) => plans.value?.tier_selector_choices.find(item => item.code === code)?.label
  ?? plans.value?.configured_input_choices?.find(item => item.code === code)?.label
  ?? plans.value?.metric_choices.find(item => item.code === code)?.label ?? code
const completionName = (code: string) => completionNames[code as CompletionCode] ?? code
const money = (value: string | null) => value === null ? '待处理' : `¥${value}`
const popup = (trigger: HTMLElement) => trigger.closest<HTMLElement>('.ant-modal-content') ?? document.body
const visibleDecimal = (value: string) => value.length > 32 ? `${value.slice(0, 29)}…` : value
const configuredMetrics = computed(() => plans.value?.configured_input_choices ?? [])
const totalRules = computed(() => planDraft.components.reduce((total, component) => total + component.rules.length, 0))
const personalTierMetric = (code?: string) => code === 'personal_gsv' || code === 'session_interval_roi'
const tierSelector = (tier: TierDraft) => tier.tierMode === 'PROGRESSIVE' ? tier.baseCode : tier.selectorCode
const settlementCompletionAllowed = (tier: TierDraft) => !personalTierMetric(tier.baseCode) && !personalTierMetric(tierSelector(tier))
const tierMetricChoices = (tier: TierDraft) => (plans.value?.tier_selector_choices ?? [])
  .filter(item => (item.code !== 'session_interval_roi' || tier.baseCode === 'personal_gsv')
    && !(item.code === 'project_settlement' && personalTierMetric(tier.baseCode))
    && !(personalTierMetric(item.code) && (tier.baseCode === 'project_settlement' || tier.completionCode === 'project_settlement_completion')))
const tierBaseChoices = (tier: TierDraft) => (plans.value?.tier_base_choices ?? []).filter(item =>
  !personalTierMetric(item.code) || (tier.completionCode !== 'project_settlement_completion' && tierSelector(tier) !== 'project_settlement'))
const optionsFor = (items: MetricChoice[]) => items.map(item => ({ value: item.code, label: item.label }))
const componentCode = (component: ComponentDraft) => `item_${component.id}`
const contributionLabel = (code: string | undefined) => contributions.find(option => option.value === code)?.label
const ruleStatus = (matched: boolean | null | undefined, selected: boolean | undefined) =>
  selected ? '命中并采用' : matched === true ? '命中但未采用' : matched === false ? '未命中' : '未判定'

function changeTierBase(tier: TierDraft) {
  if (tier.selectorCode && !tierMetricChoices(tier).some(item => item.code === tier.selectorCode)) tier.selectorCode = undefined
}

async function reload() {
  if (!month.value) return
  const revision = ++queryRevision
  const current = month.value
  error.value = ''
  loading.value = true
  try {
    const params = new URLSearchParams({ period_month: `${current}-01` })
    const data = await request<{ items: Result[]; sources: Source[] }>(`${RESULTS}?${params}`)
    if (revision === queryRevision) { items.value = data.items; sources.value = data.sources; appliedMonth.value = current }
  } catch (failure) { if (revision === queryRevision) error.value = errorMessage(failure) }
  finally { if (revision === queryRevision) loading.value = false }
}

async function loadPlans() {
  if (plansLoading.value) return
  plansLoading.value = true
  try { plans.value = await request<PlanContext>(PLANS) }
  catch (failure) { error.value = errorMessage(failure) }
  finally { plansLoading.value = false }
}

onMounted(async () => {
  try {
    const data = await request<{ target_month: string }>('/api/preview/options/')
    month.value = data.target_month.slice(0, 7)
    await Promise.all([reload(), loadPlans()])
  } catch (failure) { error.value = errorMessage(failure) }
})

function openCalculation() {
  selectedSourceKey.value = undefined
  correctionReason.value = ''
  modalError.value = ''
  notice.value = ''
  modal.value = 'calculate'
}

function openPlan() {
  configurationSequence = 0
  roleMergePolicy.value = null
  Object.assign(planDraft, { planId: undefined, code: '', name: '', start: month.value ? `${month.value}-01` : '',
    end: '', method: 'FIXED', metric: undefined, amount: '', rate: '', tierMode: undefined,
    baseCode: undefined, selectorCode: undefined, completionCode: undefined, bands: [newBand()], components: [newComponent()] })
  modalError.value = ''
  notice.value = ''
  modal.value = 'plan'
}

function newBand(): TierBand {
  return { id: ++bandSequence, lower: '', upper: '', rate: '' }
}

function newCondition(): ConditionDraft {
  return { id: ++configurationSequence, threshold: '' }
}

function newRule(): RuleDraft {
  return { id: ++configurationSequence, conditionMode: 'ALWAYS', conditions: [newCondition()],
    formula: 'FIXED', fixed: '', rate: '', bands: [newBand()] }
}

function newComponent(): ComponentDraft {
  return { id: ++configurationSequence, name: '', match: 'EXACTLY_ONE', noMatch: 'INCOMPLETE',
    contribution: 'ADD', unit: 'CNY', negative: 'INCOMPLETE', rules: [newRule()] }
}

function move<T>(items: T[], index: number, offset: number) {
  const target = index + offset
  if (target < 0 || target >= items.length) return
  const item = items.splice(index, 1)[0]
  if (item) items.splice(target, 0, item)
}

function changeCondition(rule: RuleDraft) {
  if (rule.conditionMode === 'NOT') rule.conditions.splice(1)
}

function changeContribution(component: ComponentDraft) {
  if (component.contribution !== 'INFORMATION' && component.unit !== 'CNY') {
    component.unit = 'CNY'
    changeUnit(component)
  }
  if (component.contribution === 'DEDUCT' && component.negative === 'ALLOW') component.negative = 'INCOMPLETE'
}

function changeUnit(component: ComponentDraft) {
  for (const rule of component.rules) {
    rule.metric = undefined
    rule.reference = undefined
    if (rule.formula === 'TIER' && component.unit !== 'CNY') rule.formula = 'FIXED'
  }
}

function priorOptions(component: ComponentDraft, index: number) {
  return planDraft.components.slice(0, index).filter(item => item.unit === component.unit)
    .map(item => ({ value: componentCode(item), label: item.name.trim() || `计算项 ${planDraft.components.indexOf(item) + 1}` }))
}

function conditionUnit(code?: string) {
  return configuredMetrics.value.find(item => item.code === code)?.unit_code
}

function openTrial(version: Version) {
  trialVersion.value = version
  trialInputs.value = {}
  trialResult.value = undefined
  modalError.value = ''
  modal.value = 'trial'
}

async function calculate() {
  const source = selectedSource.value
  if (!ready.value || !source || (source.supersedes_id && !correctionReason.value.trim())) {
    modalError.value = '请选择已确认的来源，更正时填写原因。'
    return
  }
  const result = await request<Result>(RESULTS, 'POST', {
    [source.kind === 'INPUT' ? 'performance_input_id' : 'special_event_id']: source.id,
    supersedes_id: source.supersedes_id ?? undefined, correction_reason: correctionReason.value.trim() || undefined,
  })
  modal.value = undefined
  notice.value = result.status_code === 'INCOMPLETE' ? '已保存待处理结果。' : '绩效结果已计算，等待确认。'
  await reload()
}

function configuredPayload() {
  const inputs = new Set<string>()
  const parameters: { code: string; unit_code: Unit; value: string }[] = []
  const input = (code: string): Node => {
    inputs.add(code)
    return { kind: 'input', code }
  }
  const parameter = (code: string, unit_code: Unit, entered: string): Node => {
    const value = entered.trim()
    if (!/^-?\d{1,16}(?:\.\d{1,8})?$/.test(value)) throw new Error('请填写小数格式的比较值、固定值和比例，最多保留 8 位小数。')
    parameters.push({ code, unit_code, value })
    if (parameters.length > 16) throw new Error('一个方案最多可填写 16 个计算参数，请减少条件值或档位。')
    return { kind: 'parameter', code }
  }

  function condition(rule: RuleDraft, prefix: string): Node {
    if (rule.conditionMode === 'ALWAYS') return { kind: 'constant', value_type: 'BOOLEAN', unit_code: 'BOOLEAN', value: true }
    const minimum = rule.conditionMode === 'NOT' ? 1 : 2
    if (rule.conditions.length < minimum) throw new Error('同时满足或任一满足至少需要两项条件。')
    return { kind: 'logic', operator: rule.conditionMode, arguments: rule.conditions.map((row): Node => {
      const unit = conditionUnit(row.metric)
      if (!row.metric || !row.operator || !unit) throw new Error('请选择条件指标和比较关系。')
      return { kind: 'compare', operator: row.operator, left: input(row.metric), right: parameter(`${prefix}_threshold_${row.id}`, unit, row.threshold) }
    }) }
  }

  function tierFormula(rule: RuleDraft, prefix: string): Node {
    const selector = tierSelector(rule)
    if (!rule.tierMode || !rule.baseCode || !selector || !tierMetricChoices(rule).some(item => item.code === selector)) {
      throw new Error('请选择分档方式、计提依据和选档指标。')
    }
    const bands = rule.bands.map((band, index) => {
      if ((band.lower.trim() && !band.lowerBoundary) || (band.upper.trim() && !band.upperBoundary)) {
        throw new Error('请明确有界档位是否包含其边界。')
      }
      const rate = `${prefix}_tier_${index + 1}`
      parameter(rate, 'RATIO', band.rate)
      return { lower: band.lower.trim() || null, upper: band.upper.trim() || null,
        lower_inclusive: !!band.lower.trim() && band.lowerBoundary === 'INCLUDE',
        upper_inclusive: !!band.upper.trim() && band.upperBoundary === 'INCLUDE', rate }
    })
    const tier: Node = { kind: 'tier', mode: rule.tierMode, selector: input(selector), base: input(rule.baseCode), bands }
    if (!rule.completionCode) return tier
    if (rule.completionCode === 'project_settlement_completion' && !settlementCompletionAllowed(rule)) {
      throw new Error('个人 GSV 或实播区间 ROI 档位不可使用品牌结款完成率。')
    }
    for (const code of completionInputs[rule.completionCode]) inputs.add(code)
    return { kind: 'call', operator: 'MUL', arguments: [tier, { kind: 'completion', code: rule.completionCode }] }
  }

  function expression(rule: RuleDraft, component: ComponentDraft, index: number, prefix: string): Node {
    if (rule.formula === 'FIXED') return parameter(`${prefix}_fixed`, component.unit, rule.fixed)
    if (rule.formula === 'TIER') return tierFormula(rule, prefix)
    if (rule.formula === 'REFERENCE') {
      if (!rule.reference || !priorOptions(component, index).some(item => item.value === rule.reference)) {
        throw new Error('请选择同单位的前项结果。调整计算顺序后请核对引用。')
      }
      return { kind: 'component', code: rule.reference }
    }
    if (!rule.metric || conditionUnit(rule.metric) !== component.unit) throw new Error('请选择与计算项单位一致的计算基数。')
    return { kind: 'call', operator: 'MUL', arguments: [input(rule.metric), parameter(`${prefix}_rate`, 'RATIO', rule.rate)] }
  }

  const components = planDraft.components.map((component, index) => {
    if (!component.name.trim()) throw new Error(`请填写计算项 ${index + 1} 的名称。`)
    return { code: componentCode(component), name: component.name.trim(), match_policy: component.match,
      no_match_policy: component.noMatch, contribution: component.contribution, unit_code: component.unit, negative_policy: component.negative,
      rules: component.rules.map((rule, position) => {
        const code = `item_${component.id}_rule_${rule.id}`
        try {
          return { code, condition: condition(rule, code), expression: expression(rule, component, index, code) }
        } catch (failure) {
          if (failure instanceof Error) throw new Error(`计算项 ${index + 1} 的规则 ${position + 1}。 ${failure.message}`)
          throw failure
        }
      }) }
  })
  return { input_codes: [...inputs], parameters, components }
}

async function createPlan() {
  if (roleMergePolicy.value === undefined) {
    modalError.value = '请填写角色合并规则，或选择按角色结果单独采用。'
    return
  }
  const isFixed = planDraft.method === 'FIXED'
  const isTier = planDraft.method === 'TIER'
  const isConfigured = planDraft.method === 'CONFIGURED'
  if ((!planDraft.planId && (!planDraft.code.trim() || !planDraft.name.trim())) || !planDraft.start ||
      (planDraft.end && planDraft.end <= planDraft.start) ||
      (!isTier && !isConfigured && (isFixed ? !planDraft.amount.trim() : !planDraft.metric || !planDraft.rate.trim()))) {
    modalError.value = '请核对方案名称、期间和计算参数。'
    return
  }
  const selector = tierSelector(planDraft)
  if (isTier && (!planDraft.tierMode || !planDraft.baseCode || !selector || !tierMetricChoices(planDraft).some(item => item.code === selector) || planDraft.bands.some(band =>
    !band.rate.trim() || (band.lower.trim() && !band.lowerBoundary) || (band.upper.trim() && !band.upperBoundary)))) {
    modalError.value = '请明确分档方式、计提依据、选档指标、各档费率和有界端点是否包含。'
    return
  }
  const version = await request<Version>(PLANS, 'POST', {
    plan_id: planDraft.planId, plan_code: planDraft.planId ? undefined : planDraft.code.trim(),
    plan_name: planDraft.planId ? undefined : planDraft.name.trim(), valid_from: planDraft.start, valid_to: planDraft.end || undefined,
    role_merge_policy: roleMergePolicy.value ?? undefined,
    method: planDraft.method, amount: isFixed ? planDraft.amount.trim() : undefined,
    metric_code: planDraft.method === 'RATE' ? planDraft.metric : undefined,
    rate: planDraft.method === 'RATE' ? planDraft.rate.trim() : undefined,
    ...(isTier ? { base_code: planDraft.baseCode, selector_code: selector, tier_mode: planDraft.tierMode,
      completion_codes: planDraft.completionCode ? [planDraft.completionCode] : [],
      bands: planDraft.bands.map(band => ({
        lower: band.lower.trim() || null, upper: band.upper.trim() || null,
        lower_inclusive: !!band.lower.trim() && band.lowerBoundary === 'INCLUDE',
        upper_inclusive: !!band.upper.trim() && band.upperBoundary === 'INCLUDE', rate: band.rate.trim(),
      })),
    } : {}),
    ...(isConfigured ? configuredPayload() : {}),
  })
  modal.value = undefined
  notice.value = `已保存 ${version.name} V${version.version_no}。可在项目管理选择版本并确认适用关系。`
  await loadPlans()
}

async function trial() {
  trialResult.value = undefined
  if (!trialVersion.value || trialVersion.value.inputs.some(code => !trialInputs.value[code]?.trim())) {
    modalError.value = trialVersion.value?.method === 'CONFIGURED'
      ? '请填写全部样例指标。缺少条件或算式输入时，结果保持待补齐。' : '请填写所有样例指标。'
    return
  }
  trialResult.value = await request<TrialResult>(`${PLANS}${trialVersion.value.id}/trial/`, 'POST', { inputs: trialInputs.value })
}

async function submit() {
  if (saving.value) return
  modalError.value = ''
  saving.value = true
  try {
    if (modal.value === 'calculate') await calculate()
    else if (modal.value === 'plan') await createPlan()
    else await trial()
  } catch (failure) {
    modalError.value = failure instanceof Error && !(failure instanceof ApiError) ? failure.message : errorMessage(failure)
  }
  finally { saving.value = false }
}

async function confirm(record: Result) {
  if (!ready.value || confirming.value) return
  confirming.value = record.id
  error.value = ''
  notice.value = ''
  try {
    await request(`${RESULTS}${record.id}/confirm/`, 'POST', {})
    notice.value = '绩效结果已确认。'
    await reload()
  } catch (failure) { error.value = errorMessage(failure) }
  finally { confirming.value = undefined }
}

async function showDetail(record: Result) {
  if (detailLoading.value) return
  detailLoading.value = record.id
  error.value = ''
  try { detail.value = await request<ResultDetails>(`${RESULTS}${record.id}/`) }
  catch (failure) { error.value = errorMessage(failure) }
  finally { detailLoading.value = undefined }
}
</script>

<template>
  <div class="page-heading"><h1>绩效结果</h1></div>
  <a-alert v-if="error" type="error" class="business-alert" role="alert" show-icon :message="error" />
  <a-alert v-if="notice" type="success" class="business-alert" role="status" show-icon :message="notice" />
  <a-tabs>
    <a-tab-pane key="results" tab="结果复核">
      <a-form class="business-panel business-row" layout="vertical" @submit="reload">
        <a-form-item label="核算月份" html-for="performance-result-month"><a-input id="performance-result-month" v-model:value="month" type="month" /></a-form-item>
        <a-button class="query-action" type="primary" html-type="submit" :loading="loading">查询绩效结果</a-button>
      </a-form>
      <section class="business-panel business-table" aria-label="绩效结果列表">
        <div class="business-actions result-actions">
          <a-button type="primary" :disabled="!ready || !sources.length" @click="openCalculation">计算绩效</a-button>
          <MonthlyResultExport kind="performance" :month="appliedMonth" :versions="exportVersions" :disabled="!ready || loading" />
        </div>
        <p v-if="ready && !sources.length" class="muted">本月暂无可计算的新来源。可到绩效输入确认业绩事实。</p>
        <a-table row-key="id" :columns="resultColumns" :data-source="items" :loading="loading" :pagination="false" :scroll="{ x: 1080 }"
          :locale="{ emptyText: '本核算月暂无绩效结果' }">
          <template #bodyCell="{ column, record, text }">
            <template v-if="column.key === 'employee'">{{ record.employee_name }}<br><span class="muted">{{ record.employee_no }}</span></template>
            <template v-else-if="column.key === 'category'">{{ record.category }}<br><span v-if="record.plan_name" class="muted">{{ record.plan_name }} V{{ record.plan_revision }}</span></template>
            <template v-else-if="['gross', 'deduction', 'net'].includes(column.key)">{{ money(text ?? null) }}</template>
            <template v-else-if="column.key === 'status'">
              <a-tag :color="record.status_code === 'CONFIRMED' ? 'success' : record.status_code === 'INCOMPLETE' ? 'warning' : 'default'">{{ statuses[record.status_code] }} · V{{ record.revision_no }}</a-tag>
              <div v-if="record.incomplete_reason" class="muted">{{ record.incomplete_reason }}</div>
              <div v-if="record.source_needs_review" class="muted">
                {{ record.status_code === 'CONFIRMED' ? '原项目来源已有确认更正' : '项目来源已有确认更正，请先更正绩效输入' }}
              </div>
            </template>
            <div v-else-if="column.key === 'actions'" class="business-actions">
              <a-button type="link" size="small" :loading="detailLoading === record.id" @click="showDetail(record)">查看计算</a-button>
              <a-popconfirm v-if="record.is_latest && record.status_code === 'DRAFT' && !record.source_needs_review"
                title="确认此绩效结果版本？" ok-text="确认" cancel-text="返回" @confirm="confirm(record)">
                <a-button type="link" size="small" :disabled="!ready" :loading="confirming === record.id">确认绩效结果</a-button>
              </a-popconfirm>
            </div>
          </template>
        </a-table>
      </section>
    </a-tab-pane>
    <a-tab-pane key="plans" tab="方案设置">
      <section class="business-panel business-table" aria-label="绩效方案版本">
        <div class="business-actions result-actions"><a-button type="primary" @click="openPlan">新建方案版本</a-button></div>
        <a-table row-key="id" :columns="planColumns" :data-source="plans?.versions ?? []" :loading="plansLoading" :pagination="false" :scroll="{ x: 867 }"
          :locale="{ emptyText: '暂无绩效方案版本' }">
          <template #bodyCell="{ column, record }">
            <template v-if="column.key === 'name'">
              {{ record.name }} · V{{ record.version_no }}
              <div v-if="record.completion_codes?.length" class="muted">{{ record.completion_codes.map(completionName).join('、') }}</div>
              <div v-if="record.role_merge_policy" class="muted">{{ record.role_merge_policy.policy_code }} · 规则 V{{ record.role_merge_policy.policy_revision }} · {{ roleMergeModes[record.role_merge_policy.mode as RoleMergePolicy['mode']] }}</div>
            </template>
            <template v-else-if="column.key === 'period'">{{ record.valid_from }} 至 {{ record.valid_to ? `${record.valid_to}（不含）` : '持续有效' }}</template>
            <template v-else-if="column.key === 'inputs'">{{ record.inputs.length ? record.inputs.map(label).join('、') : record.method === 'CONFIGURED' ? '无外部指标' : '固定金额' }}</template>
            <template v-else-if="column.key === 'status'">{{ record.status_code === 'DRAFT' ? '待绑定确认' : statuses[record.status_code] }}</template>
            <a-button v-else-if="column.key === 'actions' && ['DRAFT', 'CONFIRMED'].includes(record.status_code)" type="link" size="small" @click="openTrial(record)">样例试算</a-button>
          </template>
        </a-table>
      </section>
    </a-tab-pane>
  </a-tabs>

  <a-modal :open="!!modal" :title="modal === 'calculate' ? '计算绩效' : modal === 'plan' ? '新建方案版本' : '样例试算'"
    :ok-text="modal === 'calculate' ? '生成绩效结果' : modal === 'plan' ? '保存方案版本' : '开始试算'" :confirm-loading="saving"
    :width="modal === 'plan' && planDraft.method === 'CONFIGURED' ? 840 : modal === 'plan' && planDraft.method === 'TIER' ? 760 : undefined"
    wrap-class-name="business-dialog"
    :mask-closable="false" :keyboard="!saving" @ok="submit" @cancel="!saving && (modal = undefined)">
    <a-alert v-if="modalError" type="error" class="business-alert" role="alert" show-icon :message="modalError" />
    <a-form layout="vertical" :disabled="saving" @submit="submit">
      <template v-if="modal === 'calculate'">
        <a-form-item label="已确认的绩效来源" html-for="result-source" required>
          <a-select id="result-source" v-model:value="selectedSourceKey" aria-label="已确认的绩效来源" show-search option-filter-prop="label"
            :options="sources.map(source => ({ value: sourceKey(source), label: source.label }))" :get-popup-container="popup" @change="correctionReason = ''" />
        </a-form-item>
        <a-form-item v-if="selectedSource?.supersedes_id" label="更正原因" html-for="result-reason" required>
          <a-textarea id="result-reason" v-model:value="correctionReason" :rows="2" :maxlength="2000" />
        </a-form-item>
      </template>
      <template v-else-if="modal === 'plan'">
        <a-form-item label="沿用已有方案" html-for="new-plan-existing" extra="留空时创建新的方案。">
          <a-select id="new-plan-existing" v-model:value="planDraft.planId" aria-label="沿用已有方案" allow-clear :get-popup-container="popup"
            :options="(plans?.plans ?? []).map(plan => ({ value: plan.id, label: `${plan.name} · ${plan.plan_code}` }))" />
        </a-form-item>
        <div v-if="!planDraft.planId" class="business-grid">
          <a-form-item label="方案编码" html-for="new-plan-code" required><a-input id="new-plan-code" v-model:value="planDraft.code" :maxlength="32" /></a-form-item>
          <a-form-item label="方案名称" html-for="new-plan-name" required><a-input id="new-plan-name" v-model:value="planDraft.name" :maxlength="128" /></a-form-item>
        </div>
        <div class="business-grid">
          <a-form-item label="生效开始日" html-for="new-plan-start" required><a-input id="new-plan-start" v-model:value="planDraft.start" type="date" /></a-form-item>
          <a-form-item label="生效截止日（不含）" html-for="new-plan-end"><a-input id="new-plan-end" v-model:value="planDraft.end" type="date" /></a-form-item>
        </div>
        <a-form-item label="计算方式" html-for="new-plan-method">
          <a-select id="new-plan-method" v-model:value="planDraft.method" aria-label="计算方式" :get-popup-container="popup"
            :options="[{value: 'FIXED', label: '固定金额'}, {value: 'RATE', label: '指标乘比例'}, {value: 'TIER', label: '佣金档位'},
              {value: 'CONFIGURED', label: '多计算项与条件组合'}]" />
        </a-form-item>
        <a-form-item v-if="planDraft.method === 'FIXED'" label="固定金额（元）" html-for="new-plan-amount" required>
          <a-input id="new-plan-amount" v-model:value="planDraft.amount" inputmode="decimal" />
        </a-form-item>
        <div v-else-if="planDraft.method === 'RATE'" class="business-grid">
          <a-form-item label="已确认指标" html-for="new-plan-metric" required>
            <a-select id="new-plan-metric" v-model:value="planDraft.metric" aria-label="已确认指标" :get-popup-container="popup"
              :options="(plans?.metric_choices ?? []).map(item => ({ value: item.code, label: item.label }))" />
          </a-form-item>
          <a-form-item label="比例" html-for="new-plan-rate" extra="输入 0.005 表示 0.5%。" required>
            <a-input id="new-plan-rate" v-model:value="planDraft.rate" inputmode="decimal" />
          </a-form-item>
        </div>
        <template v-else-if="planDraft.method === 'TIER'">
          <div class="business-grid">
            <a-form-item label="分档方式" html-for="tier-mode" required>
              <a-select id="tier-mode" v-model:value="planDraft.tierMode" aria-label="分档方式" :get-popup-container="popup" @change="changeTierBase(planDraft)"
                :options="[{value: 'WHOLE', label: '全额选档'}, {value: 'PROGRESSIVE', label: '超额累进'}]" />
            </a-form-item>
            <a-form-item label="计提 GSV 或结款" html-for="tier-base" required>
              <a-select id="tier-base" v-model:value="planDraft.baseCode" aria-label="计提 GSV 或结款" :get-popup-container="popup"
                :options="optionsFor(tierBaseChoices(planDraft))" @change="changeTierBase(planDraft)" />
            </a-form-item>
            <a-form-item v-if="planDraft.tierMode === 'WHOLE'" label="选档指标" html-for="tier-selector" required>
              <a-select id="tier-selector" v-model:value="planDraft.selectorCode" aria-label="选档指标" :get-popup-container="popup"
                :options="optionsFor(tierMetricChoices(planDraft))" />
            </a-form-item>
          </div>
          <PerformanceCompletionPicker :code="planDraft.completionCode" :settlement-allowed="settlementCompletionAllowed(planDraft)"
            @change="planDraft.completionCode = $event" />
          <p v-if="planDraft.selectorCode === 'session_interval_roi' && planDraft.tierMode === 'WHOLE'" class="muted">
            选档仅采用一次已确认的实播经营区间 ROI，区间不明确时结果待处理。
          </p>
          <p v-if="planDraft.tierMode === 'PROGRESSIVE'" class="muted">按选定计提金额累进，从含零的区间开始。免计部分填写零费率。</p>
          <p class="muted">按下界从小到大填写，共用边界最多归属一档。上下界留空代表无界。0.005 表示 0.5%。</p>
          <fieldset v-for="(band, index) in planDraft.bands" :key="band.id" class="tier-band">
            <legend>第 {{ index + 1 }} 档</legend>
            <div class="business-grid">
              <a-form-item label="下界" :html-for="`tier-lower-${index}`"><a-input :id="`tier-lower-${index}`" v-model:value="band.lower" inputmode="decimal" /></a-form-item>
              <a-form-item label="下界取等" :html-for="`tier-lower-boundary-${index}`">
                <a-select :id="`tier-lower-boundary-${index}`" v-model:value="band.lowerBoundary" :aria-label="`第 ${index + 1} 档下界取等`"
                  :disabled="!band.lower.trim()" :options="boundaryOptions" :get-popup-container="popup" />
              </a-form-item>
              <a-form-item label="上界" :html-for="`tier-upper-${index}`"><a-input :id="`tier-upper-${index}`" v-model:value="band.upper" inputmode="decimal" /></a-form-item>
              <a-form-item label="上界取等" :html-for="`tier-upper-boundary-${index}`">
                <a-select :id="`tier-upper-boundary-${index}`" v-model:value="band.upperBoundary" :aria-label="`第 ${index + 1} 档上界取等`"
                  :disabled="!band.upper.trim()" :options="boundaryOptions" :get-popup-container="popup" />
              </a-form-item>
              <a-form-item label="档位费率" :html-for="`tier-rate-${index}`" required><a-input :id="`tier-rate-${index}`" v-model:value="band.rate" inputmode="decimal" /></a-form-item>
            </div>
            <a-button v-if="planDraft.bands.length > 1" type="link" :aria-label="`删除第 ${index + 1} 档`" @click="planDraft.bands.splice(index, 1)">删除此档</a-button>
          </fieldset>
          <a-button :disabled="planDraft.bands.length >= 8" @click="planDraft.bands.push(newBand())">添加档位</a-button>
        </template>
        <template v-else-if="planDraft.method === 'CONFIGURED'">
          <p class="muted configured-note">计算项与规则按页面顺序执行。缺少条件或算式输入时结果待补齐，记零仅用于输入齐全但没有规则命中的情况。</p>
          <fieldset v-for="(component, componentIndex) in planDraft.components" :key="component.id" class="configured-item">
            <legend>计算项 {{ componentIndex + 1 }}</legend>
            <div class="business-actions configured-actions">
              <a-button size="small" :disabled="componentIndex === 0" :aria-label="`上移计算项 ${componentIndex + 1}`" @click="move(planDraft.components, componentIndex, -1)">上移</a-button>
              <a-button size="small" :disabled="componentIndex === planDraft.components.length - 1" :aria-label="`下移计算项 ${componentIndex + 1}`" @click="move(planDraft.components, componentIndex, 1)">下移</a-button>
              <a-button v-if="planDraft.components.length > 1" size="small" type="link" danger @click="planDraft.components.splice(componentIndex, 1)">删除计算项</a-button>
            </div>
            <div class="business-grid">
              <a-form-item label="计算项名称" :html-for="`configured-name-${component.id}`" required>
                <a-input :id="`configured-name-${component.id}`" v-model:value="component.name" :maxlength="128" />
              </a-form-item>
              <a-form-item label="匹配策略" :html-for="`configured-match-${component.id}`">
                <a-select :id="`configured-match-${component.id}`" v-model:value="component.match" aria-label="匹配策略" :options="matchOptions" :get-popup-container="popup" />
              </a-form-item>
              <a-form-item label="无命中处理" :html-for="`configured-no-match-${component.id}`">
                <a-select :id="`configured-no-match-${component.id}`" v-model:value="component.noMatch" aria-label="无命中处理" :options="noMatchOptions" :get-popup-container="popup" />
              </a-form-item>
              <a-form-item label="计算用途" :html-for="`configured-contribution-${component.id}`">
                <a-select :id="`configured-contribution-${component.id}`" v-model:value="component.contribution" aria-label="计算用途"
                  :options="contributions" :get-popup-container="popup" @change="changeContribution(component)" />
              </a-form-item>
              <a-form-item label="结果单位" :html-for="`configured-unit-${component.id}`">
                <a-select :id="`configured-unit-${component.id}`" v-model:value="component.unit" aria-label="结果单位"
                  :options="component.contribution === 'INFORMATION' ? unitOptions : unitOptions.slice(0, 1)" :get-popup-container="popup" @change="changeUnit(component)" />
              </a-form-item>
              <a-form-item label="负值处理" :html-for="`configured-negative-${component.id}`">
                <a-select :id="`configured-negative-${component.id}`" v-model:value="component.negative" aria-label="负值处理"
                  :options="negativeOptions.filter(item => component.contribution !== 'DEDUCT' || item.value !== 'ALLOW')" :get-popup-container="popup" />
              </a-form-item>
            </div>
            <fieldset v-for="(rule, ruleIndex) in component.rules" :key="rule.id" class="configured-rule">
              <legend>规则 {{ ruleIndex + 1 }}</legend>
              <div v-if="component.rules.length > 1" class="business-actions configured-actions">
                <a-button size="small" :disabled="ruleIndex === 0" :aria-label="`上移规则 ${ruleIndex + 1}`" @click="move(component.rules, ruleIndex, -1)">上移</a-button>
                <a-button size="small" :disabled="ruleIndex === component.rules.length - 1" :aria-label="`下移规则 ${ruleIndex + 1}`" @click="move(component.rules, ruleIndex, 1)">下移</a-button>
                <a-button size="small" type="link" danger @click="component.rules.splice(ruleIndex, 1)">删除规则</a-button>
              </div>
              <a-form-item label="执行条件" :html-for="`configured-condition-${rule.id}`">
                <a-select :id="`configured-condition-${rule.id}`" v-model:value="rule.conditionMode" aria-label="执行条件"
                  :options="conditionOptions" :get-popup-container="popup" @change="changeCondition(rule)" />
              </a-form-item>
              <template v-if="rule.conditionMode !== 'ALWAYS'">
                <div v-for="(conditionRow, conditionIndex) in rule.conditions" :key="conditionRow.id" class="condition-grid">
                  <a-form-item :label="`条件指标 ${conditionIndex + 1}`" :html-for="`configured-input-${conditionRow.id}`" required>
                    <a-select :id="`configured-input-${conditionRow.id}`" v-model:value="conditionRow.metric" :aria-label="`条件指标 ${conditionIndex + 1}`"
                      :options="optionsFor(configuredMetrics)" :get-popup-container="popup" show-search option-filter-prop="label" />
                  </a-form-item>
                  <a-form-item :label="`比较关系 ${conditionIndex + 1}`" :html-for="`configured-compare-${conditionRow.id}`" required>
                    <a-select :id="`configured-compare-${conditionRow.id}`" v-model:value="conditionRow.operator" :aria-label="`比较关系 ${conditionIndex + 1}`"
                      :options="comparisons" :get-popup-container="popup" />
                  </a-form-item>
                  <a-form-item :label="`比较值 ${conditionIndex + 1}`" :html-for="`configured-threshold-${conditionRow.id}`" required>
                    <a-input :id="`configured-threshold-${conditionRow.id}`" v-model:value="conditionRow.threshold" inputmode="decimal"
                      :suffix="conditionUnit(conditionRow.metric) === 'CNY' ? '元' : conditionUnit(conditionRow.metric) === 'RATIO' ? '比率' : ''" />
                  </a-form-item>
                  <a-button v-if="rule.conditions.length > 1" size="small" type="link" danger
                    :aria-label="`删除条件 ${conditionIndex + 1}`" @click="rule.conditions.splice(conditionIndex, 1)">删除</a-button>
                </div>
                <a-button v-if="rule.conditionMode !== 'NOT'" size="small" class="condition-add"
                  :disabled="rule.conditions.length >= 8" @click="rule.conditions.push(newCondition())">添加条件</a-button>
              </template>
              <div class="business-grid">
                <a-form-item label="规则算式" :html-for="`configured-formula-${rule.id}`">
                  <a-select :id="`configured-formula-${rule.id}`" v-model:value="rule.formula" aria-label="规则算式"
                    :options="formulas.filter(item => item.value !== 'TIER' || component.unit === 'CNY')" :get-popup-container="popup" />
                </a-form-item>
                <a-form-item v-if="rule.formula === 'FIXED'" label="固定值" :html-for="`configured-fixed-${rule.id}`" required>
                  <a-input :id="`configured-fixed-${rule.id}`" v-model:value="rule.fixed" inputmode="decimal" :suffix="component.unit === 'CNY' ? '元' : '比率'" />
                </a-form-item>
                <a-form-item v-if="rule.formula === 'REFERENCE'" label="前项结果" :html-for="`configured-reference-${rule.id}`" required>
                  <a-select :id="`configured-reference-${rule.id}`" v-model:value="rule.reference" aria-label="前项结果"
                    :options="priorOptions(component, componentIndex)" :get-popup-container="popup" placeholder="选择同单位的前项结果" />
                </a-form-item>
                <template v-if="rule.formula === 'RATE'">
                  <a-form-item label="计算基数" :html-for="`configured-base-${rule.id}`" required>
                    <a-select :id="`configured-base-${rule.id}`" v-model:value="rule.metric" aria-label="计算基数"
                      :options="optionsFor(configuredMetrics.filter(item => item.unit_code === component.unit))" :get-popup-container="popup" />
                  </a-form-item>
                  <a-form-item label="计算比例" :html-for="`configured-rate-${rule.id}`" extra="0.005 表示 0.5%。" required>
                    <a-input :id="`configured-rate-${rule.id}`" v-model:value="rule.rate" inputmode="decimal" />
                  </a-form-item>
                </template>
              </div>
              <template v-if="rule.formula === 'TIER'">
                <div class="business-grid">
                  <a-form-item label="分档方式" :html-for="`configured-tier-mode-${rule.id}`" required>
                    <a-select :id="`configured-tier-mode-${rule.id}`" v-model:value="rule.tierMode" aria-label="分档方式" @change="changeTierBase(rule)"
                      :options="[{value: 'WHOLE', label: '全额选档'}, {value: 'PROGRESSIVE', label: '超额累进'}]" :get-popup-container="popup" />
                  </a-form-item>
                  <a-form-item label="计提 GSV 或结款" :html-for="`configured-tier-base-${rule.id}`" required>
                    <a-select :id="`configured-tier-base-${rule.id}`" v-model:value="rule.baseCode" aria-label="计提 GSV 或结款"
                      :options="optionsFor(tierBaseChoices(rule))" :get-popup-container="popup" @change="changeTierBase(rule)" />
                  </a-form-item>
                  <a-form-item v-if="rule.tierMode === 'WHOLE'" label="选档指标" :html-for="`configured-tier-selector-${rule.id}`" required>
                    <a-select :id="`configured-tier-selector-${rule.id}`" v-model:value="rule.selectorCode" aria-label="选档指标"
                      :options="optionsFor(tierMetricChoices(rule))" :get-popup-container="popup" />
                  </a-form-item>
                </div>
                <PerformanceCompletionPicker :code="rule.completionCode" :settlement-allowed="settlementCompletionAllowed(rule)"
                  @change="rule.completionCode = $event" />
                <p class="muted">按下界从小到大填档位。共用边界只归一档，留空代表无界。</p>
                <fieldset v-for="(band, bandIndex) in rule.bands" :key="band.id" class="tier-band">
                  <legend>第 {{ bandIndex + 1 }} 档</legend>
                  <div class="business-grid">
                    <a-form-item label="下界" :html-for="`configured-lower-${band.id}`"><a-input :id="`configured-lower-${band.id}`" v-model:value="band.lower" inputmode="decimal" /></a-form-item>
                    <a-form-item label="下界取等" :html-for="`configured-lower-boundary-${band.id}`">
                      <a-select :id="`configured-lower-boundary-${band.id}`" v-model:value="band.lowerBoundary" :aria-label="`第 ${bandIndex + 1} 档下界取等`"
                        :disabled="!band.lower.trim()" :options="boundaryOptions" :get-popup-container="popup" />
                    </a-form-item>
                    <a-form-item label="上界" :html-for="`configured-upper-${band.id}`"><a-input :id="`configured-upper-${band.id}`" v-model:value="band.upper" inputmode="decimal" /></a-form-item>
                    <a-form-item label="上界取等" :html-for="`configured-upper-boundary-${band.id}`">
                      <a-select :id="`configured-upper-boundary-${band.id}`" v-model:value="band.upperBoundary" :aria-label="`第 ${bandIndex + 1} 档上界取等`"
                        :disabled="!band.upper.trim()" :options="boundaryOptions" :get-popup-container="popup" />
                    </a-form-item>
                    <a-form-item label="档位费率" :html-for="`configured-tier-rate-${band.id}`" required>
                      <a-input :id="`configured-tier-rate-${band.id}`" v-model:value="band.rate" inputmode="decimal" />
                    </a-form-item>
                  </div>
                  <a-button v-if="rule.bands.length > 1" size="small" type="link" danger @click="rule.bands.splice(bandIndex, 1)">删除此档</a-button>
                </fieldset>
                <a-button size="small" :disabled="rule.bands.length >= 8" @click="rule.bands.push(newBand())">添加档位</a-button>
              </template>
            </fieldset>
            <a-button size="small" :disabled="component.rules.length >= 8 || totalRules >= 32" @click="component.rules.push(newRule())">添加规则</a-button>
          </fieldset>
          <a-button :disabled="planDraft.components.length >= 8 || totalRules >= 32" @click="planDraft.components.push(newComponent())">添加计算项</a-button>
        </template>
        <RoleMergePolicyEditor :rooms="plans?.role_merge_rooms ?? []" :roles="plans?.role_merge_roles ?? []" :policies="declaredPolicies"
          @change="roleMergePolicy = $event" />
      </template>
      <template v-else-if="trialVersion">
        <p>{{ trialVersion.name }} · V{{ trialVersion.version_no }}</p>
        <a-form-item v-for="code in trialVersion.inputs" :key="code" :label="label(code)" :html-for="`trial-${code}`" required>
          <a-input :id="`trial-${code}`" v-model:value="trialInputs[code]" inputmode="decimal" @change="trialResult = undefined" />
        </a-form-item>
        <a-alert v-if="trialResult?.status_code === 'INCOMPLETE'" class="business-alert" type="warning" show-icon role="status"
          :message="trialResult.incomplete_reason || '样例结果待补齐。'" />
        <a-alert v-else-if="trialResult?.amount != null" class="business-alert" type="success" show-icon role="status" :message="`样例金额 ¥${trialResult.amount}`" />
        <ul v-if="trialResult?.components?.length" class="business-list configured-trace" aria-label="样例计算项">
          <li v-for="component in trialResult.components" :key="component.code">
            <strong>{{ component.name }}</strong>
            <span class="muted"> · {{ contributionLabel(component.contribution_code) }} · {{ componentStatuses[component.status_code] }}</span>
            <div v-if="component.amount !== null">计算项金额 {{ money(component.amount) }}</div>
            <div v-else-if="component.result_value !== null">计算项结果 {{ visibleDecimal(component.result_value) }}</div>
            <div v-if="component.incomplete_reason" class="muted">{{ component.incomplete_reason }}</div>
            <div v-for="(rule, index) in component.rules" :key="rule.code">规则 {{ index + 1 }} · {{ ruleStatus(rule.matched, rule.selected) }}
              <span v-if="rule.value !== null" :title="rule.value"> · {{ visibleDecimal(rule.value) }}</span>
            </div>
          </li>
        </ul>
      </template>
    </a-form>
  </a-modal>

  <a-modal :open="!!detail" title="绩效计算依据" :footer="null" :width="690" wrap-class-name="business-dialog" @cancel="detail = undefined">
    <template v-if="detail">
      <a-descriptions :column="1" size="small">
        <a-descriptions-item label="员工及任用">{{ detail.employee_name }} · {{ detail.employee_no }}</a-descriptions-item>
        <a-descriptions-item label="绩效结果">V{{ detail.revision_no }} · {{ statuses[detail.status_code] }}</a-descriptions-item>
        <a-descriptions-item v-if="detail.performance_input_id" label="绩效输入">#{{ detail.performance_input_id }} · V{{ detail.calculation.input_revision_no }}</a-descriptions-item>
        <a-descriptions-item v-if="detail.special_event_id" label="专项来源">#{{ detail.special_event_id }} · V{{ detail.calculation.event_revision_no }}</a-descriptions-item>
        <a-descriptions-item label="净绩效">{{ money(detail.net_amount) }}</a-descriptions-item>
      </a-descriptions>
      <a-alert v-if="detail.incomplete_reason" type="warning" show-icon :message="detail.incomplete_reason" />
      <ul v-if="detail.components.length" class="business-list configured-trace" aria-label="计算项明细">
        <li v-for="component in detail.components" :key="component.id">
          <strong>{{ component.name }}</strong>
          <span v-if="component.contribution_code" class="muted"> · {{ contributionLabel(component.contribution_code) }} · {{ componentStatuses[component.status_code] ?? component.status_code }}</span>
          <div v-if="component.failure_detail" class="muted">{{ component.failure_detail }}</div>
          <div v-for="(input, code) in component.snapshot.input_values_snapshot" :key="code">{{ label(code) }} · {{ input.value ?? '待补齐' }}</div>
          <div v-for="(input, code) in component.snapshot.parameter_snapshot" :key="code">参数 {{ code }} · {{ input.value }}</div>
          <div v-for="(rule, index) in component.snapshot.rule_evaluation_snapshot" :key="rule.rule_code">
            规则 {{ index + 1 }} · {{ ruleStatus(rule.matched, rule.selected) }}
            <span v-if="rule.raw_value !== null" :title="rule.raw_value"> · {{ visibleDecimal(rule.raw_value) }}</span>
          </div>
          <template v-for="(tier, index) in component.snapshot.tier_evaluation_snapshot" :key="index">
            <p class="tier-result">{{ tier.mode === 'PROGRESSIVE' ? '超额累进' : '全额选档' }} · 指标 {{ tier.selector }}</p>
            <div v-for="band in tier.bands" :key="band.position">第 {{ band.position }} 档 · 基数 {{ band.base }} × {{ band.rate }} = {{ band.amount }}</div>
          </template>
          <div v-for="(factor, index) in component.snapshot.completion_evaluation_snapshot" :key="`${factor.code}-${index}`" :title="factor.ratio">
            {{ completionName(factor.code) }} · {{ factor.actual }} ÷ {{ factor.target }} = {{ visibleDecimal(factor.ratio) }}
          </div>
          <div v-if="component.snapshot.unrounded_value !== null" :title="component.snapshot.unrounded_value">
            未落分金额 {{ visibleDecimal(component.snapshot.unrounded_value) }}
          </div>
          <div v-if="component.snapshot.amount !== null">落分后金额 {{ money(component.snapshot.amount) }}</div>
          <div v-else-if="component.snapshot.result_value != null">计算项结果 {{ visibleDecimal(component.snapshot.result_value) }}</div>
        </li>
      </ul>
    </template>
  </a-modal>
</template>

<style scoped>
.result-actions { margin-bottom: 12px; }
.tier-band { min-width: 0; margin: 12px 0; padding: 8px 12px; border: 1px solid var(--line); border-radius: var(--radius); }
.tier-band legend { width: auto; padding: 0 4px; font-size: 14px; }
.tier-result { margin: 8px 0 4px; }
.configured-note { margin: 0 0 12px; }
.configured-item, .configured-rule { min-width: 0; margin: 12px 0; padding: 12px; border: 1px solid var(--line); border-radius: var(--radius); }
.configured-item > legend, .configured-rule > legend { width: auto; padding: 0 4px; font-size: 14px; font-weight: 600; }
.configured-rule { background: var(--canvas); }
.configured-actions { margin-bottom: 8px; }
.condition-grid { display: grid; grid-template-columns: minmax(0, 2fr) minmax(0, 1.15fr) minmax(0, 1fr) auto; align-items: baseline; gap: 8px; }
.condition-grid .ant-select { width: 100%; }
.condition-add { margin-bottom: 12px; }
.configured-trace { overflow-wrap: anywhere; }
@media (max-width: 680px) {
  .condition-grid { grid-template-columns: minmax(0, 1fr); gap: 0; }
  .condition-grid .ant-btn { justify-self: start; margin-bottom: 8px; }
}
:deep(.ant-tabs-content-holder) { min-width: 0; }
</style>
