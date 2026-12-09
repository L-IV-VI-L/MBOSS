<script setup lang="ts">
/** HR 独立创建规则，已保存的方案可以随后关联多个项目。 */
import { computed,nextTick,ref,watch } from 'vue'
import { useRoute,useRouter } from 'vue-router'
import { message } from 'ant-design-vue'
import { allPages,createWithId,errorMessage,request } from '../api'
import CustomCommissionRules from '../CustomCommissionRules.vue'
import SpecialRewardTemplates from '../SpecialRewardTemplates.vue'
import SchemeBinding from '../SchemeBinding.vue'
import SchemeLinkedProjects from '../SchemeLinkedProjects.vue'
import { bases, kinds, positionLabel, ruleText, type Scheme as Row, type SchemePosition } from '../commissionSchemes'
type Place={id:number;name:string;is_active?:boolean;project_code?:string}
const endpoint='/api/hr/performance-schemes/'
const route=useRoute(), router=useRouter()
const library=computed(()=>route.query.tab==='library')
const special=computed(()=>route.query.tab==='special')
const editing=computed(()=>!library.value && !special.value && typeof route.query.edit==='string' && !!route.query.edit)
const roleTab=ref<HTMLButtonElement>(), libraryTab=ref<HTMLButtonElement>(), specialTab=ref<HTMLButtonElement>()
const roleList=ref<InstanceType<typeof CustomCommissionRules>>()
const loaded=ref(false)
const rows=ref<Row[]>([]), projects=ref<Place[]>([])
const positions=ref<SchemePosition[]>([]), loadingPositions=ref(false), positionError=ref('')
let positionRequest=0
const loadingProjects=ref(false), canLink=ref(false)
const canReview=ref(false), reviewing=ref<Row>()
let bindingVersion=0
const duplicateNames=computed(()=>{
  const seen=new Set<string>(), duplicates=new Set<string>()
  for(const project of projects.value) {
    if(seen.has(project.name)) duplicates.add(project.name)
    seen.add(project.name)
  }
  return duplicates
})
const creating=ref(false),binding=ref<Row>(),projectId=ref<number>(),positionId=ref<number>()
const name=ref(''),basis=ref('GSV'),kind=ref('RANK'),rates=ref(['']),rate=ref(''),manual=ref(false)
const saveKey=ref('')
const loading=ref(false),saving=ref(false),canCreate=ref(false),error=ref(''),dialogError=ref('')
const numbersOk=computed(()=> (kind.value==='RANK'?rates.value:[rate.value]).every(v=>/^(?:0|[1-9]\d{0,2})(?:\.\d{1,4})?$/.test(v) && Number(v)<=100))
const validDraft = computed(()=>!!name.value.trim() && numbersOk.value && (kind.value!=='POSITION' || !!positionId.value))
async function load(){
  if(loading.value) return
  loaded.value=false;loading.value=true;error.value='';canCreate.value=false;canLink.value=false;canReview.value=false
  try{
    const page=await request<{count:number;results:Row[];next:string|null;previous:string|null;capabilities:{can_create:boolean;create_fields:string[];can_choose_project:boolean;can_view_linked_projects:boolean}}>(endpoint)
    rows.value=await allPages<Row>(endpoint,page)
    canCreate.value=page.capabilities.can_create && ['plan_name','basis','rule','manual_adjustment'].every(f=>page.capabilities.create_fields.includes(f))
    canLink.value=page.capabilities.can_choose_project
    canReview.value=page.capabilities.can_view_linked_projects
    loaded.value=true
  }catch(reason){rows.value=[];error.value=errorMessage(reason)}finally{loading.value=false}
}
async function loadPositions(){
  const version=++positionRequest
  positions.value=[]; positionId.value=undefined; positionError.value=''; loadingPositions.value=true
  try {
    const targets=await allPages<SchemePosition>(endpoint+'position-options/')
    if(version===positionRequest) positions.value=targets
  } catch(reason) {
    if(version===positionRequest) positionError.value=errorMessage(reason)
  } finally {
    if(version===positionRequest) loadingPositions.value=false
  }
}
watch([creating,kind], ([open,rule])=>{
  if(open && rule==='POSITION') { void loadPositions(); return }
  ++positionRequest
  positions.value=[]; positionId.value=undefined; positionError.value=''; loadingPositions.value=false
})
function openCreate(){
  saveKey.value=crypto.randomUUID();dialogError.value='';name.value='';basis.value='GSV';kind.value='RANK';rates.value=[''];rate.value='';positionId.value=undefined;manual.value=false;creating.value=true
}
async function save(chooseProject=false){
  if(saving.value || !validDraft.value)return
  saving.value=true;dialogError.value=''
  try{
    const rule=kind.value==='RANK'?{kind:kind.value,rates:rates.value}:{kind:kind.value,rate:rate.value,...(kind.value==='POSITION'?{position_id:positionId.value}:{})}
    const id=await createWithId(endpoint,{plan_name:name.value.trim(),basis:basis.value,rule,manual_adjustment:manual.value},saveKey.value)
    creating.value=false;message.success('已创建通用方案')
    // 后台刷新方案库，办理下一步无需等候整个库的分页回读。
    void load()
    if(chooseProject) {
      // 创建和关联各自提交。只用服务端返回的这份方案，避免同名或并行创建时串单。
      if(!id) { message.info('方案已保存，当前无法进入项目关联。'); return }
      try {
        const saved=await request<Row>(endpoint+id+'/')
        if(saved.id===id && saved.plan_name && saved.basis && saved.rule && typeof saved.rule==='object') await bind(saved)
        else message.info('方案已保存，当前无法读取完整方案。')
      } catch(reason) { message.warning('方案已保存。'+errorMessage(reason)) }
    }
  }catch(reason){
    dialogError.value=errorMessage(reason)
    if(kind.value==='POSITION') void loadPositions()
  }finally{saving.value=false}
}
async function bind(row:Row){
  const token=++bindingVersion
  loadingProjects.value=true;projectId.value=undefined;projects.value=[];dialogError.value='';binding.value=row
  try {
    const targets=await allPages<Place>(endpoint+'project-options/')
    if(token===bindingVersion) projects.value=targets
  } catch(reason) { if(token===bindingVersion) dialogError.value=errorMessage(reason) }
  finally { if(token===bindingVersion) loadingProjects.value=false }
}
function closeBinding() {
  ++bindingVersion; binding.value=undefined; projectId.value=undefined; projects.value=[]
}
function ensureLoad() {
  if(!loaded.value) void load()
}
watch(library, show=>{ if(show) ensureLoad() }, {immediate:true})
const tabs=['roles','library','special'] as const
type Tab=typeof tabs[number]
const tab=computed<Tab>(()=>special.value?'special':library.value?'library':'roles')
async function switchTab(next:Tab, focus=false) {
  if(tab.value!==next) await router.push({query:{...route.query,...roleList.value?.filters(),tab:next==='roles'?undefined:next,edit:undefined}})
  if(focus) {
    await nextTick()
    const target={roles:roleTab,library:libraryTab,special:specialTab}[next].value
    target?.focus()
  }
}
function moveTab(event:KeyboardEvent) {
  if(!['ArrowLeft','ArrowRight','Home','End'].includes(event.key)) return
  event.preventDefault()
  const index=tabs.indexOf(tab.value)
  void switchTab(event.key==='Home' ? 'roles' : event.key==='End' ? 'special' : tabs[(index+(event.key==='ArrowRight'?1:2))%3]!, true)
}
</script>
<template>
  <template v-if="!editing">
    <header class="page-heading"><h1>绩效方案</h1><a-button v-if="library && canCreate" type="primary" @click="openCreate">新建通用方案</a-button></header>
    <div class="scheme-tabs" role="tablist" aria-label="方案类型" @keydown="moveTab">
      <button id="role-scheme-tab" ref="roleTab" role="tab" :aria-selected="tab==='roles'" :tabindex="tab==='roles'?0:-1" aria-controls="role-scheme-panel" @click="switchTab('roles')">项目角色方案</button>
      <button id="general-scheme-tab" ref="libraryTab" role="tab" :aria-selected="library" :tabindex="library ? 0 : -1" aria-controls="general-scheme-panel" @click="switchTab('library')">通用方案库</button>
      <button id="special-scheme-tab" ref="specialTab" role="tab" :aria-selected="special" :tabindex="special ? 0 : -1" aria-controls="special-scheme-panel" @click="switchTab('special')">部门专项</button>
    </div>
  </template>
  <div v-if="special" id="special-scheme-panel" role="tabpanel" aria-labelledby="special-scheme-tab"><SpecialRewardTemplates /></div>
  <div v-else-if="!library" id="role-scheme-panel" :role="editing ? undefined : 'tabpanel'" :aria-labelledby="editing ? undefined : 'role-scheme-tab'">
    <CustomCommissionRules ref="roleList" :simple-rules="rows" :simple-loading="loading" :simple-error="error" @load-library="ensureLoad" />
  </div>
  <div v-else id="general-scheme-panel" role="tabpanel" aria-labelledby="general-scheme-tab">
    <a-alert v-if="error" type="error" :message="error" role="alert" show-icon><template #action><a-button @click="load">重试</a-button></template></a-alert>
    <section v-else class="panel library" aria-label="通用方案列表">
      <p v-if="loading" role="status">正在读取方案…</p>
      <p v-else-if="!rows.length">暂无通用方案。</p>
      <article v-for="s in rows" :key="s.id">
        <div><h2>{{ s.plan_name || '通用方案' }}</h2>
          <p><span v-if="Number.isSafeInteger(s.id)">方案 #{{ s.id }} · </span>{{ bases[s.basis] || '—' }} · {{ s.rule && typeof s.rule==='object' ? kinds[s.rule.kind] : '—' }}</p>
          <p :title="ruleText(s,true)">{{ ruleText(s) }}<span v-if="s.manual_adjustment===true"> · 允许手工加减</span></p>
        </div>
        <div class="scheme-actions">
          <a-button v-if="canReview && s.id && s.plan_name" type="link" @click="reviewing=s">查看已关联项目</a-button>
          <a-button v-if="canLink && s.id && s.plan_name && s.basis && s.rule && typeof s.rule==='object'" @click="bind(s)">关联项目</a-button>
        </div>
      </article>
    </section>
  </div>
  <SchemeLinkedProjects v-if="reviewing" :scheme-id="reviewing.id" :name="reviewing.plan_name" @close="reviewing=undefined" />
  <a-modal :open="creating" title="新建通用方案" :mask-closable="false" :closable="!saving" :keyboard="!saving" @cancel="creating=false">
    <template #footer><div class="scheme-actions">
      <a-button :disabled="saving" @click="creating=false">取消</a-button>
      <a-button :type="canLink ? 'default' : 'primary'" :disabled="saving || !validDraft" @click="save()">保存方案</a-button>
      <a-button v-if="canLink" type="primary" :disabled="saving || !validDraft" @click="save(true)">保存并选择项目</a-button>
    </div></template>
    <a-alert v-if="dialogError" type="error" :message="dialogError" role="alert"/>
    <fieldset class="scheme-form" :disabled="saving"><label>方案名称<input v-model="name" maxlength="128" /></label>
      <label>计算方式<select aria-label="计算方式" v-model="basis"><option v-for="(v,k) in bases" :key="k" :value="k">{{ v }}</option></select></label>
      <label>佣金分配规则<select aria-label="佣金分配规则" v-model="kind"><option v-for="(v,k) in kinds" :key="k" :value="k">{{ v }}</option></select></label>
      <template v-if="kind==='RANK'"><p>按同一项目内主播的 GSV 排名选取对应比例。</p>
        <label v-for="(_,i) in rates" :key="i">第 {{ i+1 }} 名佣金比例（%）<input v-model="rates[i]" inputmode="decimal" /></label>
        <div><a-button v-if="rates.length<100" @click="rates.push('')">增加名次</a-button> <a-button v-if="rates.length>1" @click="rates.pop()">移除末位</a-button></div>
      </template><template v-else>
        <template v-if="kind==='POSITION'">
          <label>适用岗位<select aria-label="适用岗位" v-model="positionId" :disabled="loadingPositions || !positions.length">
            <option :value="undefined" disabled>选择岗位</option>
            <option v-for="position in positions" :key="position.id" :value="position.id">{{ positionLabel(position) }}</option>
          </select></label>
          <p v-if="loadingPositions" role="status">正在读取可选岗位…</p>
          <a-alert v-else-if="positionError" type="error" :message="positionError" role="alert"><template #action><a-button @click="loadPositions">重新读取岗位</a-button></template></a-alert>
          <p v-else-if="!positions.length" role="status">当前没有可选的在用岗位。</p>
        </template>
        <label>佣金比例（%）<input v-model="rate" inputmode="decimal" /></label></template>
      <label class="toggle"><input v-model="manual" type="checkbox" />允许手工调整绩效（加减）</label>
    </fieldset>
  </a-modal>
  <a-modal :open="!!binding" :title="'关联项目 · '+(binding?.plan_name || '')" :footer="null" @cancel="closeBinding">
    <p v-if="binding" class="binding-rule" :title="ruleText(binding,true)">方案 #{{ binding.id }} · {{ bases[binding.basis] }} · {{ ruleText(binding) }}</p>
    <a-alert v-if="dialogError" type="error" :message="dialogError" role="alert"/>
    <label class="project-select">项目<select aria-label="项目" v-model="projectId" :disabled="loadingProjects || !projects.length"><option :value="undefined" disabled>选择项目</option><option v-for="p in projects" :key="p.id" :value="p.id">{{ p.name }}{{ duplicateNames.has(p.name) ? ' · '+(p.project_code || '#'+p.id) : '' }}</option></select></label>
    <p v-if="loadingProjects" role="status">正在读取项目…</p><p v-else-if="!projects.length && !dialogError">当前没有可关联的项目。已保存的方案可以稍后关联。</p>
    <SchemeBinding v-if="projectId && binding" :key="projectId" :project-id="projectId" :scheme="binding"/>
  </a-modal>
</template>
<style scoped>
.scheme-tabs{display:flex;gap:22px;border-bottom:1px solid var(--line);margin-bottom:18px}
.scheme-tabs button{position:relative;min-height:44px;padding:0 2px;border:0;background:transparent;color:var(--muted);font:inherit;cursor:pointer}
.scheme-tabs button[aria-selected=true]{color:var(--primary,#23549b);font-weight:650}
.scheme-tabs button[aria-selected=true]::after{position:absolute;content:'';bottom:-1px;left:0;right:0;height:3px;background:currentColor;border-radius:2px 2px 0 0}
.scheme-tabs button:focus-visible{outline:2px solid var(--primary,#23549b);outline-offset:-3px}
.library{padding:8px 20px}.library article{display:flex;align-items:center;justify-content:space-between;flex-wrap:wrap;gap:12px;padding:16px 0}.library article+article{border-top:1px solid var(--line)}
.library h2{font-size:17px;margin:0}.library p,.scheme-form p{margin:4px 0;color:var(--muted);overflow-wrap:anywhere}
.scheme-form{border:0;padding:0;margin:0;display:grid;gap:12px}.scheme-form label,.project-select{display:grid;gap:4px}.project-select{margin-bottom:16px}
.scheme-form input:not([type=checkbox]),.scheme-form select,.project-select select{font:inherit;width:100%;min-height:36px;padding:4px 8px;border:1px solid #a6b2c3;border-radius:8px;background:var(--surface)}
.scheme-form label,.scheme-form select{min-width:0}
.scheme-form .toggle{display:flex;align-items:center;gap:8px}
.scheme-actions{display:flex;justify-content:flex-end;flex-wrap:wrap;gap:8px}
.scheme-actions .ant-btn{margin-inline-start:0}
.binding-rule{color:var(--muted);overflow-wrap:anywhere}
</style>
