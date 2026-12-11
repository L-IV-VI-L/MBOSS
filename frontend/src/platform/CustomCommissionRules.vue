<script setup lang="ts">
/** 按授权项目和业务月查角色方案；月份适用性及可核算成员由后端判定。 */
import { computed, onMounted, ref, watch } from 'vue'
import { useRoute, useRouter } from 'vue-router'
import { allPages, errorMessage, request } from './api'
import type { Page } from '../shared/types'
import { display } from './businessResources'
import { bases, type Scheme } from './commissionSchemes'
import type { CommissionRuleRow, CooperationTemplate, Source } from './customCommission'
import { ruleSummary } from './commissionRuleSummary'
import { session } from './session'
import CommissionRuleEditor from './CommissionRuleEditor.vue'

type Project = {id: number; name: string; project_code?: string}
type MonthStatus = 'CURRENT' | 'DRAFT' | 'FUTURE' | 'HISTORICAL'
type Version = CommissionRuleRow & {month_status?: MonthStatus; can_review_month?: boolean}
const props = defineProps<{simpleRules: Scheme[]; simpleLoading: boolean; simpleError: string}>()
const emit = defineEmits<{loadLibrary: []}>()
const route = useRoute()
const router = useRouter()
const endpoint = '/api/hr/custom-commission-rules/'
const now = new Date()
const defaultMonth = new Intl.DateTimeFormat('sv-SE',{year:'numeric', month:'2-digit', timeZone:'Asia/Shanghai'}).format(now)
const projectOptions = ref<Project[]>([])
const projectLoading = ref(true)
const projectError = ref('')
const projectId = ref('')
const month = ref(defaultMonth)
const selected = computed(() => projectOptions.value.find(p => String(p.id) === projectId.value))
watch(() => [route.query.project,route.query.month] as const, ([p,m]) => {
  projectId.value = typeof p === 'string' ? p : ''
  month.value = typeof m === 'string' && /^[1-9]\d{3}-(0[1-9]|1[0-2])$/.test(m) ? m : defaultMonth
}, {immediate:true,flush:'sync'})
const edit = computed(() => typeof route.query.edit === 'string' ? route.query.edit : '')
const sources = ref<Source[]>([])
const rows = ref<Version[]>([])
const canEdit = ref(false)
const loading = ref(false)
const issue = ref('')
const expanded = ref<string[]>([])
const copyOpen = ref(false)
const templates = ref<CooperationTemplate[]>([])
const templateOpen = ref(false), templateCode = ref('')
const netBasis = ref('')
const selectedTemplate = computed(()=>templates.value.find(t=>t.code===(templateCode.value==='net' ? netBasis.value : templateCode.value)))
const simpleId = ref<number>()
const copyOptions = computed(() => props.simpleRules.filter(s => s.id && s.plan_name && bases[s.basis] && s.rule && typeof s.rule === 'object'))
const labels: Record<MonthStatus, string> = {CURRENT:'当月适用', DRAFT:'草稿', FUTURE:'待生效', HISTORICAL:'历史版本'}
let requestId = 0

const groups = computed(() => {
  const roles = new Map<string, Version[]>()
  for (const row of rows.value) {
    const versions = roles.get(row.role_code) ?? []
    versions.push(row)
    roles.set(row.role_code, versions)
  }
  return Array.from(roles.entries(), ([role, versions]) => {
    const current = versions.find(v => v.month_status === 'CURRENT')
    const first = current ?? versions.filter(v => v.month_status === 'FUTURE')
      .sort((a,b) => a.effective_month.localeCompare(b.effective_month))[0] ?? versions[0]!
    return {role, current, first, rest: versions.filter(v => v !== first)}
  }).sort((a,b) => display('role_code',a.role).localeCompare(display('role_code',b.role),'zh-CN'))
})
const editRequest = computed(() => {
  if (!selected.value || !edit.value) return null
  if (edit.value === 'new') return canEdit.value ? {mode: 'new' as const, defaultMonth:month.value} : null
  if (edit.value.startsWith('template-')) {
    const preset = templates.value.find(t=>t.code===edit.value.slice(9))
    return canEdit.value && preset ? {mode:'template' as const, preset, defaultMonth:month.value} : null
  }
  const match = /^(simple-|copy-)?([1-9]\d*)$/.exec(edit.value)
  if (!match) return null
  if (match[1] === 'simple-') {
    const simple = copyOptions.value.find(s => String(s.id) === match[2])
    return canEdit.value && simple ? {mode:'simple' as const, simple} : null
  }
  const row = rows.value.find(r => String(r.id) === match[2])
  if (!row || (match[1] === 'copy-' && !canEdit.value)) return null
  return {mode: match[1] ? 'copy' as const : 'edit' as const, row}
})
const mayOpenProjects = computed(() => session.menus.some(menu => menu.code === 'pm.project.menu.manage'))

async function readProjects() {
  projectLoading.value = true
  projectError.value = ''
  try { projectOptions.value = await allPages<Project>(endpoint+'project-options/') }
  catch (e) { projectOptions.value = []; projectError.value = errorMessage(e) }
  finally { projectLoading.value = false }
}
async function load(clear = true) {
  const token = ++requestId
  if (clear) {
    rows.value = []
    expanded.value = []
    sources.value = []
    templates.value = []
    canEdit.value = false
  }
  issue.value = ''
  if (!selected.value) { loading.value = false; return }
  if (clear) loading.value = true
  try {
    const params = new URLSearchParams({project_id:String(selected.value.id),period_month:month.value,page_size:'100'})
    const first = await request<Page<Version> & {sources:Source[];templates?:CooperationTemplate[];can_edit:boolean}>(endpoint+'?'+params)
    const records = await allPages(endpoint, first)
    if (token !== requestId) return
    rows.value = records
    sources.value = first.sources
    templates.value = first.templates ?? []
    canEdit.value = first.can_edit
  } catch (e) {
    if (token === requestId) { issue.value = errorMessage(e); rows.value = []; canEdit.value = false }
  } finally {
    if (token === requestId) loading.value = false
  }
}
onMounted(readProjects)
watch([selected,month], () => { copyOpen.value = false; templateOpen.value=false; void load() })
watch(edit, (next, old) => {
  if (old && !next && selected.value) void load(false)
  if (next.startsWith('simple-')) emit('loadLibrary')
}, {immediate:true})
function filters() { return {project:projectId.value || undefined,month:month.value} }
defineExpose({filters})
function filterBy(query: {project?:string;month?:string}) {
  // 路由鉴权异步完成；连续选项目和月份时，以已选的两个控件值一起更新地址。
  if (query.project !== undefined) projectId.value = query.project
  if (query.month !== undefined) month.value = query.month
  void router.replace({query:{...route.query,...filters(),edit:undefined}})
}
function open(key:string) {
  void router.push({query:{...route.query,...filters(),edit:key}})
}
function close() {
  void router.replace({query:{...route.query,edit:undefined}})
}
function saved(row: CommissionRuleRow) {
  if (row.project_id !== selected.value?.id) return
  rows.value = [row,...rows.value.filter(r => r.id !== row.id)]
  if (edit.value !== String(row.id)) void router.replace({query:{...route.query,edit:String(row.id)}})
}
function toggleRole(role:string) {
  expanded.value = expanded.value.includes(role) ? expanded.value.filter(r => r !== role) : [...expanded.value,role]
}
function chooseTemplate() {
  simpleId.value = undefined
  copyOpen.value = true
  emit('loadLibrary')
}
function useTemplate() {
  if (!simpleId.value || !copyOptions.value.some(s => s.id === simpleId.value)) return
  copyOpen.value = false
  open('simple-'+simpleId.value)
}
function useCooperationTemplate() {
  if (!selectedTemplate.value) return
  templateOpen.value=false
  open('template-'+selectedTemplate.value.code)
}
function review(row: Version) {
  if (!row.can_review_month || row.month_status !== 'CURRENT' || !mayOpenProjects.value) return
  void router.push({path:'/pm/projects',query:{commission_project:String(row.project_id),commission_role:row.role_code,
    commission_month:month.value,commission_rule:String(row.id)}})
}
</script>
<template>
  <div v-if="edit" class="rule-workspace">
    <p v-if="loading || projectLoading || (edit.startsWith('simple-') && simpleLoading)" role="status">正在读取方案…</p>
    <CommissionRuleEditor v-else-if="editRequest && selected" :key="selected.id + ':' + edit" v-bind="editRequest" :project="selected"
      :sources="sources" :can-edit="canEdit" @close="close" @saved="saved" />
    <div v-else class="panel unavailable"><p role="alert">{{ issue || projectError || simpleError || '此方案当前不可查看或编辑。' }}</p>
      <a-button @click="close">返回方案列表</a-button></div>
  </div>
  <section v-else class="panel table-panel role-schemes" aria-label="项目角色方案">
    <div class="controls">
      <div class="filters">
        <label>适用项目<select aria-label="适用项目" :value="selected?.id ?? ''" :disabled="projectLoading"
          @change="filterBy({project:($event.target as HTMLSelectElement).value})">
          <option value="" disabled>选择项目</option><option v-for="p in projectOptions" :key="p.id" :value="p.id">{{ p.name }} · {{ p.project_code || '#'+p.id }}</option>
        </select></label>
        <label>核算月<input type="month" aria-label="核算月" :value="month" required
          @change="filterBy({month:($event.target as HTMLInputElement).value || defaultMonth})"></label>
      </div>
      <div v-if="canEdit" class="actions">
        <a-button v-if="templates.length" type="primary" @click="templateCode='';netBasis='';templateOpen=true">按合作模式新建</a-button>
        <a-button @click="chooseTemplate">从通用方案复制</a-button>
        <a-button :type="templates.length ? 'default' : 'primary'" @click="open('new')">新建项目角色方案</a-button>
      </div>
    </div>
    <a-alert v-if="projectError || issue" type="error" role="alert" :message="projectError || issue"><template #action>
      <a-button @click="projectError ? readProjects() : load()">重试</a-button></template></a-alert>
    <p v-else-if="projectLoading || loading" class="empty" role="status">正在读取{{ projectLoading ? '项目' : '方案' }}…</p>
    <p v-else-if="!selected" class="empty" role="status">{{ projectOptions.length ? '选择项目后，可查看该项目各角色的提成方案。' : '当前没有可查看的项目。' }}</p>
    <p v-else-if="!groups.length" class="empty" role="status">本项目还没有角色方案。</p>
    <div v-else class="table-scroll"><table aria-label="项目角色方案版本">
      <colgroup><col class="role-col"><col><col class="month-col"><col class="status-col"><col class="action-col"></colgroup>
      <thead><tr><th>项目角色</th><th>方案名称与规则</th><th>生效月份</th><th>适用状态</th><th>操作</th></tr></thead>
      <tbody v-for="group in groups" :key="group.role">
        <tr v-for="(row,i) in expanded.includes(group.role) ? [group.first,...group.rest] : [group.first]" :key="row.id" :class="{prior:i>0}">
          <td data-label="项目角色"><strong v-if="i===0">{{ display('role_code',group.role) }}</strong><span v-else>{{ display('role_code',group.role) }}</span>
            <button v-if="!i && group.rest.length" class="row-link disclosure" :aria-expanded="expanded.includes(group.role)" @click="toggleRole(group.role)">
              {{ expanded.includes(group.role) ? '收起其他版本' : '展开其他版本' }}（{{ group.rest.length }}）</button>
          </td>
          <td data-label="方案与规则"><strong>{{ row.name }}</strong><p class="summary">{{ ruleSummary(row.configuration,sources) }}</p></td>
          <td data-label="生效月份"><time>{{ row.effective_month.slice(0,7) }}</time></td>
          <td data-label="适用状态"><span class="status" :class="{current:row.month_status==='CURRENT'}">{{ row.month_status ? labels[row.month_status] : '待核对' }}</span>
            <p v-if="!group.current && !i" class="summary">当月无适用版本</p></td>
          <td data-label="操作"><div class="row-actions">
            <button class="row-link" @click="open(String(row.id))">{{ row.status==='DRAFT' && canEdit ? '编辑草稿' : '查看方案' }}</button>
            <button v-if="row.month_status==='CURRENT' && row.can_review_month && mayOpenProjects" class="row-link" @click="review(row)">去项目核算</button>
            <button v-if="canEdit" class="row-link secondary" @click="open('copy-'+row.id)">复制为草稿</button>
          </div></td>
        </tr>
      </tbody>
    </table></div>
  </section>
  <a-modal v-model:open="templateOpen" title="按合作模式新建" ok-text="使用模板" cancel-text="取消"
    :ok-button-props="{disabled:!selectedTemplate}" @ok="useCooperationTemplate">
    <label class="template-select">合作或岗位模板<select v-model="templateCode" aria-label="合作或岗位模板">
      <option disabled value="">选择项目或个人的计提方式</option>
      <optgroup label="按项目经营结果">
        <option v-if="templates.some(t=>['financial-net','net-after-spend'].includes(t.code))" value="net">项目净结款计提</option>
        <option v-for="t in templates.filter(v=>['service-gsv','settlement','settlement-spend'].includes(v.code))" :key="t.code" :value="t.code">{{ t.name }}</option>
      </optgroup>
      <optgroup label="按个人或岗位">
        <option v-for="t in templates.filter(v=>!['financial-net','net-after-spend','service-gsv','settlement','settlement-spend'].includes(v.code))" :key="t.code" :value="t.code">{{ t.name }}</option>
      </optgroup>
    </select></label>
    <label v-if="templateCode==='net'" class="template-select net-basis">本项目净结款口径<select v-model="netBasis">
      <option disabled value="">选择取数口径</option><option value="financial-net">财务确认的净额</option>
      <option value="net-after-spend">项目结款减已确认消耗</option>
    </select></label>
    <p v-if="selectedTemplate">{{ selectedTemplate.description }} 比例和金额均为可修改的试算样例。</p>
  </a-modal>
  <a-modal :open="copyOpen" title="从通用方案复制" ok-text="使用此方案" cancel-text="取消" :ok-button-props="{disabled:!simpleId}"
    @ok="useTemplate" @cancel="copyOpen=false">
    <p v-if="simpleLoading" role="status">正在读取通用方案…</p>
    <a-alert v-else-if="simpleError" type="error" :message="simpleError" role="alert"><template #action>
      <a-button @click="emit('loadLibrary')">重试</a-button></template></a-alert>
    <p v-else-if="!copyOptions.length" role="status">当前没有可复制的通用方案。</p>
    <label v-else class="template-select">通用方案<select v-model="simpleId" aria-label="通用方案"><option disabled :value="undefined">选择通用方案</option>
      <option v-for="s in copyOptions" :key="s.id" :value="s.id">{{ s.plan_name }} · #{{ s.id }}</option></select></label>
  </a-modal>
</template>
<style scoped>
.role-schemes { overflow:hidden;min-width:0 }
.controls,.empty,.unavailable { padding:24px }
.controls,.filters,.actions,.row-actions { display:flex;align-items:flex-end;flex-wrap:wrap;gap:12px }
.controls { justify-content:space-between;gap:20px;border-bottom:1px solid var(--line) }
.filters { flex:1;gap:16px }
.filters label,.template-select { display:grid;gap:6px;min-width:0;font-weight:500 }
.net-basis { margin-top:16px }
.filters label:first-child { flex:1 1 220px;max-width:360px }
.filters select,.filters input,.template-select select { width:100%;height:36px;padding:4px 10px;color:var(--ink);background:var(--surface);border:1px solid #a6b2c3;border-radius:8px;font:inherit }
.actions,.row-actions { align-items:center;gap:8px }
.empty { margin:0;color:var(--muted) }
.role-schemes :deep(.ant-alert) { margin:16px }
.table-scroll { overflow-x:auto }
table { width:100%;table-layout:fixed;border-collapse:collapse;font-size:14px }
.role-col { width:17% }.month-col { width:12% }.status-col { width:13% }.action-col { width:22% }
td { overflow-wrap:anywhere }
th,td { padding:16px 12px;text-align:left;vertical-align:top;border-bottom:1px solid var(--line) }
th:first-child,td:first-child { padding-left:24px }
th:last-child,td:last-child { padding-right:24px }
th { padding-top:12px;padding-bottom:12px;color:var(--muted);font-weight:500;background:var(--canvas);white-space:nowrap }
td:first-child { min-width:100px }.summary { margin:4px 0 0;color:var(--muted);font-size:13px;line-height:1.6;overflow-wrap:anywhere }
tbody:last-child tr:last-child td { border-bottom:0 }
.prior td { background:var(--canvas) }
time,.status { white-space:nowrap;font-variant-numeric:tabular-nums }
.status { color:var(--muted) }.status.current { color:var(--success);font-weight:600 }
.row-link { background:transparent;border:0;padding:2px 0;cursor:pointer;color:var(--primary);font:inherit;text-align:left }
.row-link:hover { text-decoration:underline }.secondary,.disclosure { color:var(--muted) }
.disclosure { display:block;margin-top:4px;font-size:13px;white-space:nowrap }
.row-actions { align-items:baseline;column-gap:12px }
@media(max-width:760px) {
  .controls,.empty,.unavailable { padding:16px }.controls { align-items:stretch;gap:16px }
  .filters { flex:1 1 100%;align-items:stretch;gap:12px }.filters label:first-child { flex:2 1 145px }
  .actions { width:100%;justify-content:flex-end }
  .table-scroll { overflow:visible }table,tbody,tr,td { display:block }colgroup { display:none }
  thead { position:absolute;clip-path:inset(50%);width:1px;height:1px;overflow:hidden }
  tr { padding:16px;border-bottom:1px solid var(--line) }.prior { background:var(--canvas) }
  td,td:first-child,td:last-child { display:grid;grid-template-columns:78px 1fr;gap:0 8px;border:0;padding:3px 0 }
  td::before { content:attr(data-label);grid-column:1;grid-row:1;color:var(--muted);font-size:13px }
  td>* { grid-column:2 }.row-actions { flex-wrap:wrap }
  .row-actions .row-link,.disclosure { min-height:32px }
}
</style>
