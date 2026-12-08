<script setup lang="ts">
/** 保留漏斗原始顺序，按明确口径版本登记可确认的读数。 */
import { formatDateTime } from '../shared/dateTime'
import { Descriptions as ADescriptions, DescriptionsItem as ADescriptionsItem } from 'ant-design-vue'
import { computed, reactive, ref, watch } from 'vue'
import './records.css'
import type { Page } from '../shared/types'
import { allPages, ApiError, errorMessage, request } from '../platform/api'
import type { ScreenMetric } from '../platform/api'
import MetricScreenshot from '../platform/MetricScreenshot.vue'
import FunnelMonthReport, {type FunnelTemplate} from '../platform/FunnelMonthReport.vue'

type Scope = 'SESSION' | 'ROOM_DAY'
type ValueKind = 'DECIMAL' | 'INTEGER' | 'TEXT'

interface Definition {
  id: number
  metric_code: string
  name: string
  unit_code: string
  value_kind_code: ValueKind
  definition_version: string
  definition_text: string
}

interface SourceField {
  position: number
  raw_label: string
  raw_value: string | null
  raw_unit: string | null
  mapping_status: 'MAPPED' | 'UNMAPPED'
  metric_definition: Definition | null
  value: string | null
}

interface SourceSummary {
  id: number
  scope_code: Scope
  session_id: number | null
  room_name?: string
  business_date?: string | null
  source_record_key: string
  source_version_key: string
  revision_no: number
  status_code: string
  field_count?: number
  has_unmapped?: boolean
  is_current: boolean
  can_confirm: boolean
  can_correct: boolean
}

interface Source extends SourceSummary {
  funnel_template?:string|null
  project_room_id?: number
  captured_at: string
  source_reference: string
  supersedes_id: number | null
  fields: SourceField[]
  correction_reason: string | null
}

interface DraftField {
  key: number
  rawLabel: string
  rawValue: string | null
  rawUnit: string | null
  definitionId: number | undefined
  value: string
}

const props = defineProps<{
  projectId?: number
  fixedSession?: number
  sourcePath: string
  definitionPath: string
  today: string
  rooms: { id: number; name: string }[]
  sessions: { id: number; label: string }[]
}>()

const emit = defineEmits<{dialog:[open:boolean]}>()
const canRegister = ref(!props.fixedSession)
const canDefine = ref(!props.fixedSession)
const page = ref(1), total = ref(0)
const rawLabels = ['五维四率', 'GPM', 'UV价值', '涨粉率', '互动率', '粉丝成交占比', '退款率', '客单价', '平均观看时长', '最高在线', '平均在线']
const scopeOptions = [{ value: 'SESSION', label: '实播场次' }, { value: 'ROOM_DAY', label: '直播间业务日' }]
const scopeLabels = { SESSION: '实播场次', ROOM_DAY: '直播间业务日' }
const kindLabels = { DECIMAL: '十进制', INTEGER: '整数', TEXT: '原文' }
const kindOptions = Object.entries(kindLabels).map(([value, label]) => ({ value, label }))
const statusLabels: Record<string, string> = { DRAFT: '待确认', INCOMPLETE: '待映射', CONFIRMED: '已确认', VOID: '已作废' }
const maxFields = 50
const columns = [
  { title: '来源及版本', key: 'source', width: 208 },
  { title: '业务范围', key: 'scope', width: 168 },
  { title: '原始行', key: 'fields', width: 128 },
  { title: '状态', key: 'status', width: 118 },
  { title: '操作', key: 'actions', width: 240 },
]

const records = ref<SourceSummary[]>([])
const definitions = ref<Definition[]>([])
const templates=ref<FunnelTemplate[]>([]), businessMonth=ref(''), reportRevision=ref(0)
const loading = ref(false)
const busy = ref('')
const loadError = ref('')
const actionError = ref('')
const notice = ref('')
const editorOpen = ref(false)
const definitionOpen = ref(false)
const definitionError = ref('')
const formError = ref('')
const detail = ref<Source>()
const correction = ref<Source>()
const confirming = ref<Source>()
watch(() => !!(editorOpen.value || definitionOpen.value || detail.value || confirming.value),
  open => emit('dialog', open), {immediate:true})
let nextFieldKey = 0
let loadGeneration = 0

const roomOptions = computed(() => props.rooms.map(item => ({ value: item.id, label: item.name })))
const sessionOptions = computed(() => props.sessions.map(item => ({ value: item.id, label: item.label })))
const correctionScope = computed(() => correction.value ? scopeSummary(correction.value) : '')
// 历史定义停用时，已采用的口径仍随前版显示并可原样保留。
const availableDefinitions = computed(() => new Map([
  ...definitions.value.map(item => [item.id, item] as const),
  ...(correction.value?.fields.flatMap(field => field.metric_definition ? [[field.metric_definition.id, field.metric_definition] as const] : []) ?? []),
]))

function newField(field?: SourceField): DraftField {
  return {
    key: ++nextFieldKey, rawLabel: field?.raw_label ?? '', rawValue: field?.raw_value ?? null, rawUnit: field?.raw_unit ?? null,
    definitionId: field?.metric_definition?.id, value: field?.value ?? '',
  }
}

function sourceDraft() {
  return {
    scope: (props.sessions.length ? 'SESSION' : 'ROOM_DAY') as Scope,
    sessionId: props.fixedSession, roomId: undefined as number | undefined, day: props.today, capturedAt: '',
    recordKey: '', version: 'V1', reference: '', reason: '', template:'', fields: [newField()],
  }
}

function definitionDraft() {
  return { metric_code: '', name: '', unit_code: '', value_kind_code: 'DECIMAL' as ValueKind, definition_version: 'V1', definition_text: '' }
}

const draft = reactive(sourceDraft())
const newDefinition = reactive(definitionDraft())
const popupContainer = (trigger: HTMLElement) => trigger.closest<HTMLElement>('.ant-modal-content') ?? document.body

function sourceUrl(id?: number) {
  const path = props.sourcePath + (id === undefined ? '' : id + '/')
  return props.fixedSession ? path : path + '?' + new URLSearchParams({project_id:String(props.projectId)})
}

async function reload() {
  const generation = ++loadGeneration
  loading.value = true
  loadError.value = ''
  try {
    if (props.fixedSession) {
      const [sources, catalog] = await Promise.all([
        request<Page<SourceSummary> & {can_register:boolean}>(sourceUrl() + '?page_size=12&page=' + page.value),
        request<Page<Definition> & {can_define:boolean;funnel_templates?:FunnelTemplate[];business_month?:string}>(props.definitionPath + '?page_size=100'),
      ])
      const options = await allPages<Definition>(props.definitionPath, catalog)
      if (generation !== loadGeneration) return
      records.value = sources.results
      total.value = sources.count
      definitions.value = options
      templates.value=catalog.funnel_templates??[];businessMonth.value=catalog.business_month??''
      reportRevision.value++
      canRegister.value = sources.can_register
      canDefine.value = catalog.can_define
      return
    }
    const [sources, catalog] = await Promise.all([
      request<{ items: Source[] }>(sourceUrl()), request<{ items: Definition[] }>(props.definitionPath),
    ])
    if (generation !== loadGeneration) return
    records.value = sources.items
    definitions.value = catalog.items
  } catch (failure) {
    if (generation === loadGeneration) {
      loadError.value = errorMessage(failure)
      records.value = []; definitions.value = []; templates.value=[]; detail.value = undefined
      if (props.fixedSession) { canRegister.value = false; canDefine.value = false }
    }
  } finally {
    if (generation === loadGeneration) loading.value = false
  }
}

watch(() => [props.projectId, props.fixedSession], reload, { immediate: true })

function scopeSummary(source: SourceSummary) {
  if (props.fixedSession) return '场次 #' + source.session_id
  return source.scope_code === 'SESSION' ? `${source.room_name} · 场次 #${source.session_id}` : `${source.room_name} · ${source.business_date}`
}

function sourceTime(value: string) {
  return value.replace(/(?:[+-]\d{2}:\d{2}|Z)$/, '')
}

function timeInput(value: string) {
  const time = sourceTime(value)
  const [whole, fraction] = time.split('.')
  const milliseconds = fraction?.slice(0, 3).replace(/0+$/, '')
  if (milliseconds) return `${whole}.${milliseconds}`
  return whole?.replace(/T(\d{2}:\d{2}):00$/, 'T$1') ?? ''
}

function definitionLabel(definition: Definition) {
  return `${definition.name} · ${definition.definition_version} · ${definition.unit_code}`
}

function definitionOptions(field: DraftField) {
  const otherCodes = new Set(draft.fields.filter(item => item.key !== field.key)
    .map(item => item.definitionId === undefined ? undefined : availableDefinitions.value.get(item.definitionId)?.metric_code))
  return [...availableDefinitions.value.values()].map(definition => ({
    value: definition.id, label: definitionLabel(definition), disabled: otherCodes.has(definition.metric_code),
  }))
}

function selectedDefinition(field: DraftField) {
  return field.definitionId === undefined ? undefined : availableDefinitions.value.get(field.definitionId)
}

function startSource(previous?: Source) {
  Object.assign(draft, sourceDraft())
  correction.value = previous
  if (previous) {
    Object.assign(draft, {
      scope: previous.scope_code, sessionId: previous.session_id ?? undefined, roomId: previous.project_room_id,
      day: previous.business_date ?? '', capturedAt: timeInput(previous.captured_at), recordKey: previous.source_record_key,
      version: '', reference: previous.source_reference, template:previous.funnel_template??'', fields: previous.fields.map(newField),
    })
  }
  actionError.value = ''
  formError.value = ''
  notice.value = ''
  editorOpen.value = true
}

async function openSource(id: number, editing = false) {
  if (busy.value) return
  actionError.value = ''
  busy.value = 'detail'
  try {
    const row = await request<Source>(sourceUrl(id))
    if (editing && !row.can_correct) {
      actionError.value = '这个来源版本已不能更正，请刷新列表后选择可更正的版本。'
      await reload()
    } else if (editing) startSource(row)
    else detail.value = row
  } catch (failure) {
    actionError.value = errorMessage(failure)
  } finally {
    busy.value = ''
  }
}

function openDefinition() {
  Object.assign(newDefinition, definitionDraft())
  definitionError.value = ''
  definitionOpen.value = true
}

async function saveDefinition() {
  if (busy.value) return
  const payload = { ...newDefinition, metric_code: newDefinition.metric_code.trim().toLowerCase(), name: newDefinition.name.trim(),
    unit_code: newDefinition.unit_code.trim(), definition_version: newDefinition.definition_version.trim(),
    definition_text: newDefinition.definition_text.trim() }
  definitionError.value = ''
  if (!/^[a-z][a-z0-9_]{0,47}$/.test(payload.metric_code) || ['gmv', 'gsv', 'ad_spend'].includes(payload.metric_code)) {
    definitionError.value = '请以字母开头填写指标代码，可使用字母、数字或下划线。GMV、GSV 和投放消耗使用经营读数专用字段。'
    return
  }
  if (!payload.name || !payload.unit_code || !payload.definition_version || !payload.definition_text) {
    definitionError.value = '请填写指标名称、标准单位、定义版本和口径说明。'
    return
  }
  busy.value = 'definition'
  try {
    const created = await request<Definition>(props.definitionPath, 'POST', payload)
    definitions.value = [...definitions.value.filter(item => item.id !== created.id), created]
    notice.value = `已登记指标定义 · ${definitionLabel(created)}`
    definitionOpen.value = false
  } catch (failure) {
    definitionError.value = errorMessage(failure)
  } finally {
    busy.value = ''
  }
}

function sourceFields() {
  return draft.fields.map((field, index) => {
    if (!field.rawLabel.trim()) throw new Error(`请填写第 ${index + 1} 行的原始标签。`)
    const normalized = field.value.trim() || null
    const definition = selectedDefinition(field)
    if (definition?.value_kind_code === 'INTEGER' && normalized !== null && !/^-?\d+$/.test(normalized)) {
      throw new Error(`第 ${index + 1} 行的标准值须为整数。`)
    }
    if (definition?.value_kind_code === 'DECIMAL' && normalized !== null && !/^-?\d+(?:\.\d{1,6})?$/.test(normalized)) {
      throw new Error(`第 ${index + 1} 行的标准值须为十进制数，最多保留 6 位小数。`)
    }
    return {
      raw_label: field.rawLabel, raw_value: field.rawValue, raw_unit: field.rawUnit,
      metric_definition_id: definition?.id ?? null, value: definition ? normalized : null,
    }
  })
}

function changeTemplate(){
  const next=templates.value.find(item=>item.key===draft.template)
  // 可切换未填的模板。已填原值交由用户明确重新映射。
  if(draft.fields.some(f=>f.rawValue || f.value || (f.rawLabel && !f.definitionId)))return
  draft.fields=next?next.stages.map(stage=>({...newField(),rawLabel:stage.label,rawUnit:'人',
    definitionId:definitions.value.find(d=>d.metric_code===stage.code && d.definition_version==='UV1')?.id})):[newField()]
}

function applyScreenshot(rows:ScreenMetric[],reference:string){
  const next=templates.value.find(item=>item.key===draft.template)
  for(const row of rows){
    const stage=next?.stages.find(s=>s.aliases.includes(row.label) && ['', '人','万人','亿人'].includes(row.unit))
    const def=stage?definitions.value.find(d=>d.metric_code===stage.code && d.definition_version==='UV1'):undefined
    const slot=(def && draft.fields.find(f=>f.definitionId===def.id && !f.rawValue && !f.value))
      || draft.fields.find(f=>!f.rawLabel && !f.definitionId) || newField()
    if(!draft.fields.includes(slot)){
      if(draft.fields.length>=maxFields){formError.value='原始行已达 50 条，请核对剩余读数。';break}
      draft.fields.push(slot)
    }
    // 保留识别原数，人工修正后的值才成为标准值；已有原行单独保留以免覆盖。
    Object.assign(slot,{rawLabel:row.label,rawValue:row.raw,rawUnit:row.unit||(def?'人':''),definitionId:def?.id,value:row.value??''})
  }
  if(!draft.reference)draft.reference=reference
}

async function reportSource(session:number,id:number){
  try {detail.value=await request<Source>('/api/pm/live-sessions/'+session+'/funnel-sources/'+id+'/')}
  catch(failure){actionError.value=errorMessage(failure)}
}

async function saveSource() {
  if (busy.value) return
  formError.value = ''
  if (!draft.recordKey.trim() || !draft.version.trim() || !draft.reference.trim() || !draft.capturedAt) {
    formError.value = '请填写来源记录编号、来源版本、来源说明和读取时刻。'
    return
  }
  if (draft.scope === 'SESSION' ? !draft.sessionId : !draft.roomId || !draft.day) {
    formError.value = '请选择实播场次，或选择直播间并填写业务日。'
    return
  }
  if (correction.value && !draft.reason.trim()) {
    formError.value = '请填写更正原因。'
    return
  }
  busy.value = 'source'
  try {
    const originalTime = correction.value?.captured_at
    // 原时刻未编辑时保留原有微秒。浏览器日期时间控件最多保留毫秒。
    const capturedAt = originalTime && timeInput(draft.capturedAt) === timeInput(originalTime) ? sourceTime(originalTime) : draft.capturedAt
    const scope = props.fixedSession ? {} : {
      project_id: props.projectId, scope_code: draft.scope,
      ...(draft.scope === 'SESSION' ? {session_id: draft.sessionId} : {project_room_id: draft.roomId, business_date: draft.day}),
    }
    const saved = await request<Source>(props.sourcePath, 'POST', {
      ...scope, source_record_key: draft.recordKey.trim(),
      ...(props.fixedSession && draft.template?{funnel_template:draft.template}:{}),
      source_version_key: draft.version.trim(), source_reference: draft.reference.trim(), captured_at: props.fixedSession ? capturedAt + '+08:00' : capturedAt,
      ...(correction.value ? { supersedes_id: correction.value.id, correction_reason: draft.reason.trim() } : {}),
      fields: sourceFields(),
    })
    editorOpen.value = false
    page.value = 1
    notice.value = `已保存来源 ${saved.source_record_key} · V${saved.revision_no} · ${statusLabels[saved.status_code] ?? saved.status_code}`
    await reload()
  } catch (failure) {
    formError.value = failure instanceof Error && !(failure instanceof ApiError) ? failure.message : errorMessage(failure)
  } finally {
    busy.value = ''
  }
}

async function openConfirmation(row: SourceSummary) {
  formError.value = ''
  busy.value = 'detail'
  try {
    const source = await request<Source>(sourceUrl(row.id))
    if (source.can_confirm) confirming.value = source
    else await reload()
  } catch (failure) { actionError.value = errorMessage(failure) }
  finally { busy.value = '' }
}

async function confirmSource() {
  if (!confirming.value || busy.value) return
  busy.value = 'confirm'
  formError.value = ''
  try {
    const saved = await request<Source>(`${props.sourcePath}${confirming.value.id}/confirm/`, 'POST', props.fixedSession ? {} : { project_id: props.projectId })
    confirming.value = undefined
    notice.value = `已确认来源 ${saved.source_record_key} · V${saved.revision_no}`
    await reload()
  } catch (failure) {
    formError.value = errorMessage(failure)
  } finally {
    busy.value = ''
  }
}
</script>

<template>
  <section aria-label="漏斗与高阶指标来源">
    <a-alert v-if="loadError || actionError" class="business-alert" type="error" role="alert" show-icon :message="loadError || actionError" />
    <a-alert v-if="notice" class="business-alert" type="success" role="status" show-icon :message="notice" />
    <div class="business-actions funnel-toolbar">
      <a-button v-if="canRegister" type="primary" :disabled="loading || !!busy || (!rooms.length && !sessions.length)" @click="startSource()">{{fixedSession ? '登记指标来源' : '登记漏斗来源'}}</a-button>
      <a-button v-if="canDefine" :disabled="loading || !!busy" @click="openDefinition">登记指标定义</a-button>
      <a-button :loading="loading" :disabled="!!busy" @click="reload">刷新来源</a-button>
    </div>
    <p v-if="!rooms.length && !sessions.length" class="muted">请先关联直播间或确认实际场次。</p>
    <div v-if="fixedSession" :aria-busy="loading">
      <p v-if="!loading && !records.length && !loadError" class="muted">本场暂无指标来源。</p>
      <ul v-if="records.length" class="session-sources" aria-label="场次来源版本">
        <li v-for="record in records" :key="record.id">
          <div><strong>{{record.source_record_key}}</strong> · {{record.source_version_key}}
            <div class="muted">第 {{record.revision_no}} 版 · {{record.field_count}} 行 · {{statusLabels[record.status_code]}}
              <span v-if="record.is_current"> · 当前确认</span><span v-if="record.has_unmapped && record.status_code !== 'INCOMPLETE'"> · 含待映射字段</span>
            </div>
          </div>
          <div class="business-actions">
            <a-button size="small" :disabled="!!busy" @click="openSource(record.id)">查看来源</a-button>
            <a-button v-if="record.can_correct" size="small" :disabled="!!busy" @click="openSource(record.id,true)">更正来源</a-button>
            <a-button v-if="record.can_confirm" size="small" :disabled="!!busy" @click="openConfirmation(record)">确认来源</a-button>
          </div>
        </li>
      </ul>
      <div v-if="total > 12" aria-label="指标来源翻页" class="business-actions">
        <a-button :disabled="page <= 1 || loading" @click="page--;reload()">上一页</a-button>
        <span>{{page}} / {{Math.ceil(total/12)}}</span>
        <a-button :disabled="page*12 >= total || loading" @click="page++;reload()">下一页</a-button>
      </div>
    </div>
    <a-table v-else row-key="id" :columns="columns" :data-source="records" :loading="loading" size="middle"
      :scroll="{ x: 862 }" :pagination="{ pageSize:12, showSizeChanger:false }" :locale="{ emptyText: '暂无漏斗来源' }">
      <template #bodyCell="{ column, record }">
        <template v-if="column.key === 'source'">
          <strong>{{ record.source_record_key }}</strong>
          <div class="muted">V{{ record.revision_no }} · 来源版本 {{ record.source_version_key }}</div>
        </template>
        <template v-else-if="column.key === 'scope'">{{ scopeSummary(record) }}<div class="muted">{{ scopeLabels[record.scope_code as Scope] }}</div></template>
        <template v-else-if="column.key === 'fields'">
          {{ record.fields.length }} 行
          <div v-if="record.fields.some((field: SourceField) => field.mapping_status === 'UNMAPPED')" class="muted">含待映射字段</div>
        </template>
        <template v-else-if="column.key === 'status'">
          <a-tag :color="record.is_current ? 'green' : undefined">{{ statusLabels[record.status_code] ?? record.status_code }}</a-tag>
        </template>
        <div v-else-if="column.key === 'actions'" class="business-actions">
          <a-button type="link" size="small" :disabled="!!busy" @click="openSource(record.id)">查看来源</a-button>
          <a-button v-if="record.can_correct" type="link" size="small" :disabled="!!busy" @click="openSource(record.id, true)">更正来源</a-button>
          <a-button v-if="record.can_confirm" type="link" size="small" :disabled="!!busy" @click="openConfirmation(record)">确认来源</a-button>
        </div>
      </template>
    </a-table>
  </section>

  <FunnelMonthReport v-if="fixedSession && templates.length && businessMonth" :session="fixedSession" :month="businessMonth" :templates="templates" :revision="reportRevision" @source="reportSource"/>
  <a-modal wrap-class-name="business-dialog" :z-index="1020" :open="editorOpen" :title="correction ? (fixedSession ? '更正指标来源' : '更正漏斗来源') : (fixedSession ? '登记指标来源' : '登记漏斗来源')"
    :width="800" :mask-closable="false" :closable="!busy" :keyboard="!busy && !definitionOpen" ok-text="保存来源"
    :confirm-loading="busy === 'source'" @ok="saveSource" @cancel="!busy && (editorOpen = false)">
    <a-alert v-if="formError" class="business-alert" type="error" role="alert" show-icon :message="formError" />
    <a-form layout="vertical" :colon="false" :disabled="!!busy" @finish="saveSource">
      <p v-if="correction" class="muted">{{ scopeLabels[correction.scope_code] }} · {{ correctionScope }} · 基于 V{{ correction.revision_no }}</p>
      <div class="business-grid">
        <a-form-item v-if="!fixedSession && !correction" label="来源范围" html-for="funnel-scope" required>
          <a-select id="funnel-scope" v-model:value="draft.scope" aria-label="来源范围" :options="scopeOptions" :get-popup-container="popupContainer" />
        </a-form-item>
        <a-form-item v-if="!fixedSession && !correction && draft.scope === 'SESSION'" label="实播场次" html-for="funnel-session" required>
          <a-select id="funnel-session" v-model:value="draft.sessionId" aria-label="实播场次" show-search option-filter-prop="label"
            :options="sessionOptions" :get-popup-container="popupContainer" placeholder="选择已确认的实播场次" />
        </a-form-item>
        <template v-if="!correction && draft.scope === 'ROOM_DAY'">
          <a-form-item label="直播间" html-for="funnel-room" required>
            <a-select id="funnel-room" v-model:value="draft.roomId" aria-label="直播间" show-search option-filter-prop="label"
              :options="roomOptions" :get-popup-container="popupContainer" placeholder="选择项目下的直播间" />
          </a-form-item>
          <a-form-item label="业务日" html-for="funnel-day" required><a-input id="funnel-day" v-model:value="draft.day" type="date" /></a-form-item>
        </template>
        <a-form-item label="读取时刻" html-for="funnel-captured" extra="北京时间" required>
          <a-input id="funnel-captured" v-model:value="draft.capturedAt" type="datetime-local" step="0.001" />
        </a-form-item>
        <a-form-item label="来源记录编号" html-for="funnel-record" required>
          <a-input id="funnel-record" v-model:value="draft.recordKey" :readonly="!!correction" :maxlength="128" placeholder="输入来源报表或截图编号" />
        </a-form-item>
        <a-form-item label="来源版本" html-for="funnel-version" required>
          <a-input id="funnel-version" v-model:value="draft.version" :maxlength="64" :placeholder="correction ? '输入新的来源版本' : '输入来源版本'" />
        </a-form-item>
        <a-form-item label="来源说明" html-for="funnel-reference" required>
          <a-input id="funnel-reference" v-model:value="draft.reference" :maxlength="255" placeholder="输入可核对的报表位置或记录依据" />
        </a-form-item>
      </div>
      <a-form-item v-if="correction" label="更正原因" html-for="funnel-reason" required>
        <a-textarea id="funnel-reason" v-model:value="draft.reason" :rows="2" :maxlength="4000" />
      </a-form-item>
      <div class="funnel-field-heading">
        <h3>原始行及明确映射</h3>
        <a-button v-if="canDefine" :disabled="!!busy" @click="openDefinition">补登指标定义</a-button>
      </div>
      <label v-if="fixedSession && templates.length">来源漏斗模板
        <select v-model="draft.template" aria-label="来源漏斗模板" @change="changeTemplate"><option value="">自定义原表</option>
          <option v-for="t in templates" :key="t.key" :value="t.key">{{t.name}}</option></select></label>
      <MetricScreenshot v-if="fixedSession && editorOpen" :path="'/api/pm/live-sessions/'+fixedSession+'/funnel-screenshot/'" @adopt="applyScreenshot"/>
      <p class="muted">按原表顺序录入。尚无明确口径的行可保留待映射。</p>
      <datalist v-if="fixedSession" id="funnel-raw-labels"><option v-for="label in rawLabels" :key="label" :value="label" /></datalist>
      <fieldset v-for="(field, index) in draft.fields" :key="field.key" class="funnel-field">
        <legend>第 {{ index + 1 }} 行</legend>
        <div class="business-grid">
          <a-form-item :label="`原始标签 ${index + 1}`" :html-for="`funnel-label-${field.key}`" required>
            <a-input :id="`funnel-label-${field.key}`" v-model:value="field.rawLabel" :maxlength="128" :list="fixedSession ? 'funnel-raw-labels' : undefined" />
          </a-form-item>
          <a-form-item :label="`原始值 ${index + 1}`" :html-for="`funnel-value-${field.key}`">
            <a-input :id="`funnel-value-${field.key}`" v-model:value="field.rawValue" :maxlength="255" />
          </a-form-item>
          <a-form-item :label="`原始单位 ${index + 1}`" :html-for="`funnel-unit-${field.key}`">
            <a-input :id="`funnel-unit-${field.key}`" v-model:value="field.rawUnit" :maxlength="64" />
          </a-form-item>
          <a-form-item :label="`指标定义 ${index + 1}`" :html-for="`funnel-definition-${field.key}`">
            <a-select :id="`funnel-definition-${field.key}`" v-model:value="field.definitionId" :aria-label="`指标定义 ${index + 1}`"
              allow-clear show-search option-filter-prop="label" :options="definitionOptions(field)" :get-popup-container="popupContainer"
              placeholder="选择已核对的定义版本" @change="field.value = ''" />
          </a-form-item>
          <template v-if="selectedDefinition(field)">
            <a-form-item :label="`标准值 ${index + 1}`" :html-for="`funnel-standard-${field.key}`">
              <a-input :id="`funnel-standard-${field.key}`" v-model:value="field.value" :maxlength="255"
                :inputmode="selectedDefinition(field)?.value_kind_code === 'TEXT' ? 'text' : 'decimal'" :suffix="selectedDefinition(field)?.unit_code" />
            </a-form-item>
            <div class="funnel-rule muted"><strong>采用口径</strong><div>{{ selectedDefinition(field)?.definition_text }}</div></div>
          </template>
        </div>
        <a-button v-if="draft.fields.length > 1" type="link" danger :aria-label="`移除第 ${index + 1} 行`"
          @click="draft.fields.splice(index, 1)">移除本行</a-button>
      </fieldset>
      <a-button :disabled="draft.fields.length >= maxFields" @click="draft.fields.push(newField())">添加原始行</a-button>
    </a-form>
  </a-modal>

  <a-modal wrap-class-name="business-dialog" :open="definitionOpen" title="登记指标定义" :width="620" :z-index="1100"
    :mask-closable="false" :closable="!busy" :keyboard="!busy" ok-text="保存定义" :confirm-loading="busy === 'definition'"
    @ok="saveDefinition" @cancel="!busy && (definitionOpen = false)">
    <a-alert v-if="definitionError" class="business-alert" type="error" role="alert" show-icon :message="definitionError" />
    <a-form layout="vertical" :colon="false" :disabled="!!busy" @finish="saveDefinition">
      <div class="business-grid">
        <a-form-item label="指标代码" html-for="funnel-definition-code" required>
          <a-input id="funnel-definition-code" v-model:value="newDefinition.metric_code" :maxlength="48" placeholder="例如 funnel_viewers" />
        </a-form-item>
        <a-form-item label="指标名称" html-for="funnel-definition-name" required>
          <a-input id="funnel-definition-name" v-model:value="newDefinition.name" :maxlength="64" />
        </a-form-item>
        <a-form-item label="标准单位" html-for="funnel-definition-unit" required>
          <a-input id="funnel-definition-unit" v-model:value="newDefinition.unit_code" :maxlength="32" placeholder="例如 PERSON 或 RATIO" />
        </a-form-item>
        <a-form-item label="值类型" html-for="funnel-definition-kind" required>
          <a-select id="funnel-definition-kind" v-model:value="newDefinition.value_kind_code" aria-label="值类型"
            :options="kindOptions" :get-popup-container="popupContainer" />
        </a-form-item>
        <a-form-item label="定义版本" html-for="funnel-definition-version" required>
          <a-input id="funnel-definition-version" v-model:value="newDefinition.definition_version" :maxlength="32" />
        </a-form-item>
      </div>
      <a-form-item label="口径说明" html-for="funnel-definition-text" required>
        <a-textarea id="funnel-definition-text" v-model:value="newDefinition.definition_text" :rows="3" :maxlength="4000" />
      </a-form-item>
    </a-form>
  </a-modal>

  <a-modal wrap-class-name="business-dialog" :z-index="1020" :open="!!detail" :title="fixedSession ? '指标来源详情' : '漏斗来源详情'" :width="760" @cancel="detail = undefined">
    <template v-if="detail">
      <a-descriptions :column="1" size="small">
        <a-descriptions-item label="来源记录">{{ detail.source_record_key }} · 系统第 {{ detail.revision_no }} 版 · 原表 {{ detail.source_version_key }}</a-descriptions-item>
        <a-descriptions-item label="状态">{{ statusLabels[detail.status_code] ?? detail.status_code }}<span v-if="detail.is_current"> · 当前确认</span></a-descriptions-item>
        <a-descriptions-item label="业务范围">{{ scopeSummary(detail) }}</a-descriptions-item>
        <a-descriptions-item label="读取时刻">{{ formatDateTime(detail.captured_at) }}（北京时间）</a-descriptions-item>
        <a-descriptions-item label="来源说明">{{ detail.source_reference }}</a-descriptions-item>
        <a-descriptions-item v-if="detail.funnel_template" label="漏斗模板">{{templates.find(t=>t.key===detail?.funnel_template)?.name??detail.funnel_template}}</a-descriptions-item>
        <a-descriptions-item v-if="detail.supersedes_id" label="前一版本">记录 #{{ detail.supersedes_id }} · {{ detail.correction_reason }}</a-descriptions-item>
      </a-descriptions>
      <ol class="funnel-history" aria-label="原始行顺序">
        <li v-for="field in detail.fields" :key="field.position">
          <div class="funnel-raw"><strong>{{ field.raw_label }}</strong></div>
          <div class="funnel-raw">原始值 <span>{{ field.raw_value === '' ? '（空字符串）' : field.raw_value ?? '（未提供）' }}</span>
            <span v-if="field.raw_unit"> · {{ field.raw_unit }}</span></div>
          <template v-if="field.metric_definition">
            <div>标准值 {{ field.value ?? '待补录' }} · {{ definitionLabel(field.metric_definition) }}</div>
            <div class="muted">{{ field.metric_definition.definition_text }}</div>
          </template>
          <div v-else class="muted">待映射</div>
        </li>
      </ol>
    </template>
    <template #footer><a-button @click="detail = undefined">关闭</a-button></template>
  </a-modal>

  <a-modal wrap-class-name="business-dialog" :z-index="1020" :open="!!confirming" :title="fixedSession ? '确认指标来源' : '确认漏斗来源'" ok-text="确认来源"
    :mask-closable="false" :closable="!busy" :keyboard="!busy" :confirm-loading="busy === 'confirm'"
    @ok="confirmSource" @cancel="!busy && (confirming = undefined)">
    <a-alert v-if="formError" class="business-alert" type="error" role="alert" show-icon :message="formError" />
    <p v-if="confirming">{{ confirming.source_record_key }} · V{{ confirming.revision_no }} · {{ scopeSummary(confirming) }}</p>
    <ol v-if="fixedSession && confirming" class="funnel-history" aria-label="待确认的指标">
      <li v-for="field in confirming.fields" :key="field.position">
        {{field.raw_label}} · 原表 {{field.raw_value ?? '未提供'}} {{field.raw_unit}}
        <div>{{field.metric_definition ? definitionLabel(field.metric_definition) + ' · ' + (field.value ?? '待补录') : '待映射'}}</div>
      </li>
    </ol>
    <p class="muted">确认后仍可查看原始行和所采用的定义。未映射的原始行继续保留。</p>
  </a-modal>
</template>

<style scoped>
.session-sources {list-style:none;padding:0;margin:12px 0}
.session-sources li {display:flex;justify-content:space-between;align-items:center;flex-wrap:wrap;gap:8px 16px;padding:12px 0;border-bottom:1px solid var(--line);overflow-wrap:anywhere}
.funnel-toolbar { margin-bottom: 12px; }
.funnel-field-heading { display: flex; flex-wrap: wrap; align-items: center; gap: 8px 16px; margin-bottom: 8px; }
.funnel-field-heading h3 { margin: 0; }
.funnel-field { min-width: 0; margin: 0 0 12px; padding: 12px; border: 1px solid var(--line); border-radius: 8px; }
.funnel-field legend { float: none; width: auto; padding-inline: 4px; margin: 0; font-weight: 600; }
.funnel-field :deep(.ant-form-item) { margin-bottom: 12px; }
.funnel-rule, .funnel-history li { overflow-wrap: anywhere; }
.funnel-rule { margin-bottom: 8px; }
.funnel-history { margin: 16px 0 0; padding-inline-start: 24px; }
.funnel-history li { padding-block: 8px; border-bottom: 1px solid var(--line); }
.funnel-raw { white-space: pre-wrap; }
</style>
