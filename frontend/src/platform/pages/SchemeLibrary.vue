<script setup lang="ts">
/** HR 独立创建规则，已保存的方案可以随后关联多个项目。 */
import { computed,nextTick,ref,watch } from 'vue'
import { useRoute,useRouter } from 'vue-router'
import { Dropdown as ADropdown, Menu as AMenu, MenuItem as AMenuItem, message } from 'ant-design-vue'
import { useTextFilter } from '../search'
import UiIcon from '../../shared/UiIcon.vue'
import { allPages,createWithId,errorMessage,request } from '../api'
import CommissionRuleEditor from '../CommissionRuleEditor.vue'
import SchemeModePicker from '../SchemeModePicker.vue'
import type { CooperationTemplate, Source } from '../customCommission'
import CustomCommissionRules from '../CustomCommissionRules.vue'
import SpecialRewardTemplates from '../SpecialRewardTemplates.vue'
import SchemeArchive from '../SchemeArchive.vue'
import SchemeBinding from '../SchemeBinding.vue'
import SchemeLinkedProjects from '../SchemeLinkedProjects.vue'
import { maintenanceError, bases, moneyBases, kinds, positionLabel, ruleText, type Scheme as Row, type SchemePosition, type SchemeRule } from '../commissionSchemes'
import {ruleSummary} from '../commissionRuleSummary'
import {display} from '../businessResources'
import { formatDecimal } from '../../shared/decimal'
type Place={id:number;name:string;is_active?:boolean;project_code?:string}
const endpoint='/api/hr/performance-schemes/'
const route=useRoute(), router=useRouter()
const library=computed(()=>route.query.tab==='library')
const special=computed(()=>route.query.tab==='special')
const catalog=ref<CooperationTemplate[]>([]), sources=ref<Source[]>([])
const libraryEdit=computed(()=>library.value && typeof route.query.edit==='string' ? route.query.edit : '')
const libraryPreset=computed(()=>catalog.value.find(t=>'template-'+t.code===libraryEdit.value))
const copied=computed(()=>rows.value.find(s=>'copy-'+s.id===libraryEdit.value && typeof s.rule==='object' && s.rule.kind==='FORMULA'))
const modifying=computed(()=>rows.value.find(s=>'update-'+s.id===libraryEdit.value && canMaintain(s) && s.basis==='FORMULA'))
function editScheme(s:Row) {
  if (!canMaintain(s)) return
  if (s.basis==='FORMULA') libraryEditor('update-'+s.id)
  else openCreate(s,true)
}
function libraryEditor(key:string){void router.push({query:{...route.query,tab:'library',edit:key || undefined}})}
async function finishLibrary(){query.value='';loaded.value=false;await router.replace({query:{...route.query,edit:undefined}});await load()}
function duplicate(s:Row){if(typeof s.rule==='object' && s.rule.kind==='FORMULA')libraryEditor('copy-'+s.id);else openCreate(s)}
const editing=computed(()=>!library.value && !special.value && typeof route.query.edit==='string' && !!route.query.edit)
const roleTab=ref<HTMLButtonElement>(), libraryTab=ref<HTMLButtonElement>()
const roleList=ref<InstanceType<typeof CustomCommissionRules>>()
const loaded=ref(false)
const rows=ref<Row[]>([]), projects=ref<Place[]>([])
const positions=ref<SchemePosition[]>([]), loadingPositions=ref(false), positionError=ref('')
let positionRequest=0
const loadingProjects=ref(false), canLink=ref(false)
const canReview=ref(false), reviewing=ref<Row>()
const applying=ref<Row>(), target=ref(''), applicable=ref<Place[]>([]), applyError=ref(''), finding=ref(false)
let applicationRequest=0
async function applyToBrand(row:Row){
  const token=++applicationRequest
  applying.value=row;target.value='';applicable.value=[];applyError.value='';finding.value=true
  try{
    const places=await allPages<Place>('/api/hr/custom-commission-rules/project-options/')
    if(token===applicationRequest)applicable.value=places
  }catch(e){if(token===applicationRequest)applyError.value=errorMessage(e)}
  finally{if(token===applicationRequest)finding.value=false}
}
function openBrandCopy(){
  if(!applying.value || !applicable.value.some(p=>String(p.id)===target.value))return
  const id=applying.value.id; applying.value=undefined
  void router.push({query:{project:target.value,month:route.query.month,edit:'simple-'+id}})
}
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
const editingScheme=ref<Row>()
const linkAfterSave=ref(false)
// 空库导览和规则选择器使用同一份分组，新增可选规则时两处保持一致。
const ruleGroups=[
  {title:'按人或工时',keys:['FIXED','HOURLY','PERCENT_OF']},
  {title:'按业绩档位',keys:['WHOLE','PROGRESSIVE']},
  {title:'按名次、团队或岗位',keys:['RANK','EQUAL','POSITION']},
]
const repeatedNames=computed(()=>{
  const seen=new Set<string>(), duplicates=new Set<string>()
  for(const row of rows.value){if(seen.has(row.plan_name)) duplicates.add(row.plan_name);seen.add(row.plan_name)}
  return duplicates
})
function summaryOf(s:Row){
  if(typeof s.rule==='object' && s.rule.kind==='FORMULA' && s.rule.configuration)
    return ruleSummary(s.rule.configuration,sources.value)
  return ruleText(s)
}
function mayCopy(s:Row){
  return canCreate.value && s.plan_name && bases[s.basis] && typeof s.manual_adjustment==='boolean' && s.rule && typeof s.rule==='object' && kinds[s.rule.kind]
}
function canMaintain(s:Row) {
  return !!(mayCopy(s) && s.id && s.revision && s.can_modify)
}
const name=ref(''),basis=ref('GSV'),kind=ref('RANK'),rates=ref(['']),rate=ref(''),manual=ref(false)
const amount=ref(''), sample=ref(''), trialAmount=ref(''), trialError=ref(''), trying=ref(false)
const trialRank=ref(1), trialPeople=ref(2), trialShares=ref<{count:number;amount:string}[]>([])
const bands=ref<{upper:string;percent:string;inclusive:boolean}[]>([])
const query=ref(''), pendingPosition=ref<number>()
const filteredRows = useTextFilter(rows, query, row => [
  row.plan_name, bases[row.basis], typeof row.rule === 'object' && kinds[row.rule.kind],
])
const tiered=computed(()=>kind.value==='WHOLE' || kind.value==='PROGRESSIVE')
const unitPay=computed(()=>kind.value==='FIXED' || kind.value==='HOURLY')
const effectiveBasis=computed(()=>unitPay.value ? (kind.value==='FIXED'?'FIXED_AMOUNT':'LIVE_HOURS') : basis.value)
const rule=computed<SchemeRule>(()=>{
  if(tiered.value)return {kind:kind.value,bands:bands.value.map((b,i)=>({
    upper:i===bands.value.length-1?null:b.upper,percent:b.percent,
    ...(kind.value==='WHOLE' && i<bands.value.length-1?{inclusive:b.inclusive}:{}),
  }))}
  if(unitPay.value)return {kind:kind.value,amount:amount.value}
  if(kind.value==='RANK')return {kind:'RANK',rates:rates.value}
  return {kind:kind.value,rate:rate.value,...(kind.value==='POSITION'?{position_id:positionId.value}:{})}
})
const saveKey=ref('')
const loading=ref(false),saving=ref(false),canCreate=ref(false),error=ref(''),dialogError=ref('')
const moneyPattern=/^(?:0|[1-9]\d{0,13})(?:\.\d{1,2})?$/
const percentOk=(value:string)=>/^(?:0|[1-9]\d{0,2})(?:\.\d{1,4})?$/.test(value) && Number(value)<=100
const numbersOk=computed(()=>{
  if(unitPay.value)return moneyPattern.test(amount.value)
  if(!tiered.value)return (kind.value==='RANK'?rates.value:[rate.value]).every(percentOk)
  // 金额按分比较，避免大额档位在浮点数转换时被当成同一上限。
  let previous=0n
  return bands.value.every((band,i)=>{
    if(!percentOk(band.percent))return false
    if(i===bands.value.length-1)return true
    if(!moneyPattern.test(band.upper))return false
    const [integer,fraction='']=band.upper.split('.')
    const cents=BigInt(integer!+fraction.padEnd(2,'0'))
    if(cents<=previous)return false
    previous=cents
    return true
  })
})
const validDraft = computed(()=>!!name.value.trim() && numbersOk.value && (kind.value!=='POSITION' || !!positionId.value))
const trialReady=computed(()=>numbersOk.value && (kind.value==='FIXED' || !!sample.value.trim())
  && (kind.value!=='POSITION' || !!positionId.value)
  && (kind.value!=='RANK' || Number.isInteger(trialRank.value) && trialRank.value>=1 && trialRank.value<=rates.value.length)
  && (kind.value!=='EQUAL' || Number.isInteger(trialPeople.value) && trialPeople.value>=1 && trialPeople.value<=10000))
async function load(){
  if(loading.value) return
  loaded.value=false;loading.value=true;error.value='';canCreate.value=false;canLink.value=false;canReview.value=false
  try{
    const page=await request<{count:number;results:Row[];next:string|null;previous:string|null;templates?:CooperationTemplate[];sources?:Source[];capabilities:{can_create:boolean;create_fields:string[];can_choose_project:boolean;can_view_linked_projects:boolean}}>(endpoint)
    rows.value=await allPages<Row>(endpoint,page)
    catalog.value=page.templates??[]; sources.value=page.sources??[]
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
    if(version===positionRequest) {
      positions.value=targets
      positionId.value=targets.find(p=>p.id===pendingPosition.value)?.id
      pendingPosition.value=undefined
    }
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
function blankBand(){return {upper:'',percent:'',inclusive:true}}
function openCreate(row?:Row,edit=false){
  editingScheme.value=edit?row:undefined
  const source=typeof row?.rule==='object'?row.rule:undefined
  saveKey.value=crypto.randomUUID();dialogError.value='';sample.value='';trialAmount.value='';trialError.value=''
  linkAfterSave.value=false;trialRank.value=1;trialPeople.value=2
  name.value=row?(edit?row.plan_name:row.plan_name.slice(0,124)+'（副本）'):'';basis.value=row && moneyBases[row.basis]?row.basis:'GSV'
  kind.value=source?.kind ?? 'RANK';rates.value=[...(source?.rates??[''])];rate.value=source?.rate??''
  amount.value=source?.amount??'';pendingPosition.value=source?.position_id;positionId.value=undefined
  bands.value=source?.bands?.map(b=>({upper:b.upper??'',percent:b.percent,inclusive:b.inclusive??true}))??[blankBand(),blankBand()]
  manual.value=row?.manual_adjustment===true;creating.value=true
}
let trialVersion=0
watch([creating,rule,effectiveBasis,sample,trialRank,trialPeople],()=>{trialVersion++;trying.value=false;trialAmount.value='';trialShares.value=[];trialError.value=''}, {deep:true,flush:'sync'})
async function runTrial(){
  if(trying.value || !trialReady.value)return
  const version=++trialVersion
  trying.value=true;trialAmount.value='';trialError.value='';trialShares.value=[]
  try {
    const result=await request<{amount:string;shares?:{count:number;amount:string}[]}>(endpoint+'trial/','POST',{
      basis:effectiveBasis.value,rule:rule.value,sample_inputs:kind.value==='FIXED'?{}:{base:sample.value},
      ...(kind.value==='RANK'?{rank:trialRank.value}:{}),...(kind.value==='EQUAL'?{count:trialPeople.value}:{}),
    })
    if(version===trialVersion){trialAmount.value=result.amount;trialShares.value=result.shares??[]}
  } catch(reason){if(version===trialVersion)trialError.value=errorMessage(reason)}
  finally{if(version===trialVersion)trying.value=false}
}
async function save(chooseProject=false){
  if(saving.value || !validDraft.value)return
  saving.value=true;dialogError.value=''
  try{
    const body={plan_name:name.value.trim(),basis:effectiveBasis.value,rule:rule.value,manual_adjustment:manual.value}
    if (editingScheme.value) {
      const original=editingScheme.value
      await request(endpoint+original.id+'/update/','POST',{...body,revision:original.revision})
      creating.value=false
      message.success('已保存修改')
      query.value=''
      await load()
      return
    }
    const id=await createWithId(endpoint,body,saveKey.value)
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
    dialogError.value=maintenanceError(reason)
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
function markBound(id:number) {
  // 关联后立即收起原地修改和删除入口，保留复制与查阅。
  const row=rows.value.find(s=>s.id===id)
  if(row?.revision) row.can_modify=false
}
function closeBinding() {
  ++bindingVersion; binding.value=undefined; projectId.value=undefined; projects.value=[]
}
function ensureLoad() {
  if(!loaded.value) void load()
}
watch(special, show=>{ if(!show) ensureLoad() }, {immediate:true})
const tabs=['roles','library'] as const
type Tab=typeof tabs[number]
const tab=computed<Tab>(()=>special.value || library.value?'library':'roles')
async function switchTab(next:Tab, focus=false) {
  if(tab.value!==next || special.value) await router.push({query:{...route.query,...roleList.value?.filters(),tab:next==='roles'?undefined:next,edit:undefined}})
  if(focus) {
    await nextTick()
    const target={roles:roleTab,library:libraryTab}[next].value
    target?.focus()
  }
}
function moveTab(event:KeyboardEvent) {
  if(!['ArrowLeft','ArrowRight','Home','End'].includes(event.key)) return
  event.preventDefault()
  const index=tabs.indexOf(tab.value)
  void switchTab(event.key==='Home' ? 'roles' : event.key==='End' ? 'library' : tabs[(index+1)%2]!, true)
}
</script>
<template>
  <header v-if="!editing && !libraryEdit" class="schemes-heading">
    <h1>绩效方案</h1>
    <div class="scheme-tabs" role="tablist" aria-label="方案类型" @keydown="moveTab">
      <button id="role-scheme-tab" ref="roleTab" role="tab" :aria-selected="tab==='roles'" :tabindex="tab==='roles'?0:-1" aria-controls="role-scheme-panel" @click="switchTab('roles')">项目角色方案</button>
      <button id="general-scheme-tab" ref="libraryTab" role="tab" :aria-selected="tab==='library'" :tabindex="tab==='library' ? 0 : -1" aria-controls="general-scheme-panel" @click="switchTab('library')">通用方案库</button>
    </div>
  </header>
  <nav v-if="(library || special) && !libraryEdit" class="library-kinds" aria-label="通用方案类别">
    <button :aria-pressed="library" @click="switchTab('library')">项目提成模板</button>
    <button :aria-pressed="special" @click="router.push({query:{...route.query,tab:'special',edit:undefined}})">部门奖金与奖扣</button>
  </nav>
  <div v-if="special" id="general-scheme-panel" role="tabpanel" aria-labelledby="general-scheme-tab"><SpecialRewardTemplates /></div>
  <div v-else-if="!library" id="role-scheme-panel" :role="editing ? undefined : 'tabpanel'" :aria-labelledby="editing ? undefined : 'role-scheme-tab'">
    <CustomCommissionRules ref="roleList"  :catalog="catalog" :may-create="canCreate" :simple-rules="rows" :simple-loading="loading" :simple-error="error" @load-library="ensureLoad" />
  </div>
  <div v-else id="general-scheme-panel" role="tabpanel" aria-labelledby="general-scheme-tab">
    <a-alert v-if="error" type="error" :message="error" role="alert" show-icon><template #action><a-button @click="load">重试</a-button></template></a-alert>
    <div v-else-if="libraryEdit">
      <p v-if="loading" role="status">正在读取方案…</p>
      <CommissionRuleEditor v-else-if="canCreate && (libraryPreset || copied || modifying || libraryEdit==='custom')" :key="libraryEdit" library-mode :library-update="!!modifying" :mode="modifying || copied?'simple':libraryPreset?'template':'new'" :simple="modifying || copied" :preset="libraryPreset" :sources="sources" :can-edit="canCreate" @close="libraryEditor('')" @library-saved="finishLibrary"/>
      <div v-else role="status">当前无法编辑这份方案。 <a-button @click="libraryEditor('')">返回通用方案库</a-button></div>
    </div>
    <template v-else>
    <SchemeModePicker v-if="canCreate" :templates="catalog" @choose="code=>libraryEditor('template-'+code)"/>
    <section class="library" aria-label="通用方案列表" :aria-busy="loading">
      <div v-if="loading" class="library-loading" role="status"><span>正在读取通用方案…</span><i v-for="i in 3" :key="i" aria-hidden="true"></i></div>
      <template v-else>
      <div class="library-toolbar">
        <h2>已建方案 <span>{{ rows.length }}</span></h2>
        <a-button v-if="canCreate" type="primary" @click="libraryEditor('custom')">自定义公式</a-button>
        <label v-if="rows.length" class="library-search"><UiIcon name="search"/><input v-model="query" aria-label="查找方案" type="search" placeholder="搜索方案名称、依据或规则"></label>
        <a-button v-if="canCreate" class="create-scheme" @click="openCreate()"><UiIcon name="plus"/>员工备选方案</a-button>
      </div>
      <div v-if="!rows.length" class="no-match"><p>暂无已保存的通用方案。{{canCreate?'选择上方模式即可创建第一份模板。':''}}</p></div>
      <div v-else-if="!filteredRows.length" class="no-match" role="status"><p>没有符合条件的方案。</p><a-button @click="query=''">清除搜索</a-button></div>
      <article v-for="s in filteredRows" :key="s.id">
        <div class="scheme-info"><h3>{{ s.plan_name || '通用方案' }}</h3>
          <p class="scheme-meta"><span v-if="repeatedNames.has(s.plan_name) && Number.isSafeInteger(s.id)">方案编号 {{ s.id }} · </span>{{ typeof s.rule==='object' && s.rule.role ? display('role_code',s.rule.role) : bases[s.basis] || '—' }} · {{ s.rule && typeof s.rule==='object' ? kinds[s.rule.kind] : '—' }}</p>
          <p :title="ruleText(s,true)">{{ summaryOf(s) }}<span v-if="s.manual_adjustment===true"> · 允许手工加减</span></p>
          <p v-if="mayCopy(s) && s.can_modify===false" class="scheme-meta">已关联或用于核算，可复制为新方案后修改。</p>
          <p v-else-if="mayCopy(s) && s.can_modify===undefined" class="scheme-meta">仅创建人可编辑或删除，其他人可复制为新方案。</p>
        </div>
        <div class="scheme-actions">
          <a-button v-if="canMaintain(s)" type="link" @click="editScheme(s)">编辑方案</a-button>
          <a-button v-if="canLink && canCreate && typeof s.rule==='object' && s.rule.kind==='FORMULA'" @click="applyToBrand(s)">用于品牌项目</a-button>
          <a-button v-else-if="s.basis!=='FORMULA' && canLink && s.id && s.plan_name && s.basis && s.rule && typeof s.rule==='object'" @click="bind(s)">关联项目</a-button>
          <a-dropdown v-if="mayCopy(s) && canReview && s.id && s.basis!=='FORMULA'" :trigger="['click']" placement="bottomRight">
            <a-button class="more-action" aria-haspopup="menu">更多 <UiIcon name="chevron"/></a-button>
            <template #overlay><a-menu><a-menu-item key="review" @click="reviewing=s">查看已关联项目</a-menu-item><a-menu-item key="copy" @click="duplicate(s)">复制为新方案</a-menu-item></a-menu></template>
          </a-dropdown>
          <a-button v-else-if="mayCopy(s)" type="link" @click="duplicate(s)">复制为新方案</a-button>
          <a-button v-else-if="canReview && s.id && s.plan_name && s.basis!=='FORMULA'" type="link" @click="reviewing=s">查看已关联项目</a-button>
          <SchemeArchive v-if="canMaintain(s) && s.revision" family="performance-schemes" :id="s.id" :name="s.plan_name" :revision="s.revision" @removed="load" />
        </div>
      </article>
      </template>
    </section>
    </template>
  </div>
  <a-modal :open="!!applying" title="用于品牌项目" ok-text="打开项目草稿" cancel-text="取消" :ok-button-props="{disabled:!target || finding}" @ok="openBrandCopy" @cancel="applying=undefined">
    <p>{{applying?.plan_name}}</p>
    <label class="project-select">适用品牌<select v-model="target" aria-label="适用品牌" :disabled="finding"><option disabled value="">选择品牌项目</option><option v-for="p in applicable" :key="p.id" :value="String(p.id)">{{p.name}} · {{p.project_code}}</option></select></label>
    <p v-if="finding" role="status">正在读取品牌项目…</p><p v-else-if="applyError" role="alert">{{applyError}}</p><p v-else-if="!applicable.length" role="status">当前没有可使用的品牌项目。</p>
  </a-modal>
  <SchemeLinkedProjects v-if="reviewing" :scheme-id="reviewing.id" :name="reviewing.plan_name" @close="reviewing=undefined" />
  <a-modal :open="creating" :title="editingScheme?'编辑员工备选方案':'新建员工备选方案'" :width="720" :mask-closable="false" :closable="!saving" :keyboard="!saving" @cancel="creating=false">
    <template #footer><div class="save-bar">
      <label v-if="canLink && !editingScheme"><input type="checkbox" v-model="linkAfterSave" :disabled="saving">保存后选择项目</label>
      <a-button :disabled="saving" @click="creating=false">取消</a-button>
      <a-button type="primary" :loading="saving" :disabled="saving || !validDraft" @click="save(canLink && linkAfterSave)">{{editingScheme?'保存修改':'保存方案'}}</a-button>
    </div></template>
    <a-alert v-if="dialogError" type="error" :message="dialogError" role="alert"/>
    <p class="legacy-help">供项目将方案列为员工备选。按已确认业绩自动核算时，从「选择绩效模式」创建项目提成模板。</p>
    <fieldset class="scheme-form" :disabled="saving"><div class="scheme-fields"><label>方案名称<input v-model="name" maxlength="128" required placeholder="例如：主播月度提成" /></label>
      <label>计提规则<select aria-label="佣金分配规则" v-model="kind" @change="sample='';amount=''">
        <optgroup v-for="group in ruleGroups" :key="group.title" :label="group.title"><option v-for="k in group.keys" :key="k" :value="k">{{ kinds[k] }}</option></optgroup>
      </select></label>
      <label v-if="!unitPay">计算依据<select aria-label="计算方式" v-model="basis"><option v-for="(v,k) in moneyBases" :key="k" :value="k">{{ v }}</option></select></label>
      <label v-if="unitPay">{{ kind==='FIXED'?'每人奖金（元）':'实播时薪（元/小时）' }}<input v-model="amount" inputmode="decimal" placeholder="填写约定金额"></label>
      <template v-else-if="tiered">
        <p>{{ kind==='WHOLE'?'先确定命中哪一档，全部业绩按该档比例计算。':'每段业绩只按本段比例计算，各段佣金相加。' }}</p>
        <fieldset v-for="(b,i) in bands" :key="i" class="band"><legend>第 {{ i+1 }} 档</legend>
          <label v-if="i<bands.length-1">累计上限（元）<input v-model="b.upper" inputmode="decimal"></label><span v-else>其余全部金额</span>
          <label>本档比例（%）<input v-model="b.percent" inputmode="decimal"></label>
          <label v-if="kind==='WHOLE' && i<bands.length-1" class="toggle"><input v-model="b.inclusive" type="checkbox">等于上限计入本档</label>
          <a-button v-if="bands.length>2 && i<bands.length-1" type="link" @click="bands.splice(i,1)">移除此档</a-button>
        </fieldset>
        <div><a-button v-if="bands.length<8" @click="bands.splice(-1,0,blankBand())">增加档位</a-button></div>
      </template>
      <template v-else-if="kind==='RANK'"><p>按同一项目内主播的 GSV 排名选取对应比例。</p>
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
      </div>
      <section class="scheme-trial" aria-label="通用方案试算">
        <h3>{{ kind==='EQUAL'?'试算佣金池与个人分额':'试算个人绩效' }}</h3>
        <label v-if="kind!=='FIXED'">{{ kind==='HOURLY'?'样例实播时长（小时）':'样例'+bases[effectiveBasis]+'（元）' }}<input v-model="sample" inputmode="decimal"></label>
        <label v-if="kind==='RANK'">样例名次<select v-model.number="trialRank"><option v-for="(_,i) in rates" :key="i" :value="i+1">第 {{ i+1 }} 名</option></select></label>
        <label v-if="kind==='EQUAL'">参与平分人数<input v-model.number="trialPeople" type="number" min="1" max="10000" step="1"></label>
        <div class="trial-action"><a-button :loading="trying" :disabled="!trialReady" @click="runTrial">试算金额</a-button>
          <output v-if="trialAmount">{{ kind==='EQUAL'?'佣金池 ':'' }}{{ formatDecimal(trialAmount,{grouping:true}) }} 元</output></div>
        <p v-if="trialShares.length">{{ trialShares.map(s=>s.count+' 人各 '+formatDecimal(s.amount,{grouping:true})+' 元').join('，') }}</p>
        <p v-if="trialError" role="alert">{{ trialError }}</p>
      </section>
    </fieldset>
  </a-modal>
  <a-modal :open="!!binding" :title="'关联项目 · '+(binding?.plan_name || '')" :footer="null" @cancel="closeBinding">
    <p v-if="binding" class="binding-rule" :title="ruleText(binding,true)">方案 #{{ binding.id }} · {{ bases[binding.basis] }} · {{ ruleText(binding) }}</p>
    <a-alert v-if="dialogError" type="error" :message="dialogError" role="alert"/>
    <label class="project-select">项目<select aria-label="项目" v-model="projectId" :disabled="loadingProjects || !projects.length"><option :value="undefined" disabled>选择项目</option><option v-for="p in projects" :key="p.id" :value="p.id">{{ p.name }}{{ duplicateNames.has(p.name) ? ' · '+(p.project_code || '#'+p.id) : '' }}</option></select></label>
    <p v-if="loadingProjects" role="status">正在读取项目…</p><p v-else-if="!projects.length && !dialogError">当前没有可关联的项目。已保存的方案可以稍后关联。</p>
    <SchemeBinding v-if="projectId && binding" :key="projectId" :project-id="projectId" :scheme="binding" @bound="markBound"/>
  </a-modal>
</template>
<style scoped>
.library-kinds{display:flex;gap:var(--space-4);margin:0 0 var(--space-4);border-bottom:1px solid var(--line)}
.library-kinds button{background:transparent;border:0;border-bottom:2px solid transparent;color:var(--muted);padding:var(--space-2) 0;font:inherit;cursor:pointer}
.library-kinds button[aria-pressed=true]{color:var(--primary);border-color:var(--primary)}

.schemes-heading,.scheme-tabs,.library-toolbar,.scheme-actions,.save-bar,.trial-action{display:flex;align-items:center}
.schemes-heading{gap:var(--space-6);flex-wrap:wrap;margin:0 0 var(--space-5)}
.schemes-heading h1{margin:0;font-size:var(--el-font-size-extra-large);line-height:1.5}
.scheme-tabs{max-width:100%;gap:var(--space-1);padding:var(--space-1);background:var(--surface);border:1px solid var(--line);border-radius:var(--radius-md)}
.scheme-tabs button{border:0;border-radius:var(--radius-sm);min-height:34px;padding:0 var(--space-3);color:var(--muted);background:transparent;font:inherit;cursor:pointer}
.scheme-tabs button:hover{color:var(--ink);background:var(--el-fill-color-light)}
.scheme-tabs button[aria-selected=true]{background:var(--el-color-primary-light-9);color:var(--el-color-primary-dark-2);font-weight:var(--fw-medium)}
.scheme-tabs button:focus-visible,.library input:focus-visible,.scheme-form :is(input,select):focus-visible,.save-bar input:focus-visible{outline:2px solid var(--primary);outline-offset:2px}
.library{container-type:inline-size;min-width:0;border:1px solid var(--line);border-radius:var(--radius-lg);background:var(--surface)}
.library-start{display:grid;grid-template-columns:minmax(0,1fr) minmax(0,1fr);align-items:center;gap:var(--space-8);padding:var(--space-8)}
.library-start.read-only{grid-template-columns:1fr}
.library-symbol{display:inline-grid;place-items:center;width:44px;height:44px;border-radius:var(--radius-md);background:var(--el-color-primary-light-9);color:var(--el-color-primary-dark-2)}
.library-symbol svg{width:25px;height:25px}
.start-intro h2{margin:var(--space-3) 0 var(--space-1);font-size:var(--el-font-size-large);font-weight:var(--fw-medium)}
.start-intro p,.no-match p{margin:0;color:var(--muted);line-height:1.6}
.create-scheme{display:inline-flex;align-items:center;justify-content:center;gap:var(--space-2);min-height:36px;border-radius:var(--radius-sm);box-shadow:none}
.create-scheme .ui-icon{width:16px;height:16px}
.start-intro .create-scheme{margin-top:var(--space-5)}
.rule-guide{border-left:1px solid var(--line);padding:var(--space-2) 0 var(--space-2) var(--space-8)}
.rule-guide h3,.scheme-info h3,.scheme-trial h3{margin:0;font-size:var(--el-font-size-medium);font-weight:var(--fw-medium)}
.rule-guide dl{display:grid;grid-template-columns:auto 1fr;gap:var(--space-3) var(--space-4);margin:var(--space-4) 0 0;font-size:var(--el-font-size-small);line-height:1.6}
.rule-guide dt{color:var(--ink)}.rule-guide dd{margin:0;color:var(--muted);overflow-wrap:anywhere}
.library-toolbar{flex-wrap:wrap;gap:var(--space-3);padding:var(--space-4) var(--space-6);border-bottom:1px solid var(--line)}
.library-toolbar h2{font-size:var(--el-font-size-medium);font-weight:var(--fw-medium);margin:0 auto 0 0}
.library-toolbar h2 span{font-size:var(--el-font-size-small);color:var(--muted);font-variant-numeric:tabular-nums}
.library-search{position:relative;max-width:100%}
.library-search svg{position:absolute;left:var(--space-3);top:50%;transform:translateY(-50%);height:16px;width:16px;color:var(--muted);pointer-events:none}
.library-search input{width:clamp(190px,22vw,300px);max-width:100%;min-height:36px;padding:0 var(--space-3) 0 var(--space-8);border:1px solid var(--el-border-color);border-radius:var(--radius-sm);font:inherit;background:var(--surface)}
.library article{display:flex;align-items:center;justify-content:space-between;gap:var(--space-4);padding:var(--space-4) var(--space-6)}
.library article+article{border-top:1px solid var(--line)}
.scheme-info{min-width:0;overflow-wrap:anywhere}.scheme-info p,.scheme-form p{margin:var(--space-1) 0 0;color:var(--muted);line-height:1.6}
.scheme-info .scheme-meta{font-size:var(--el-font-size-small)}
.scheme-actions,.trial-action{flex-wrap:wrap;gap:var(--space-2)}
.scheme-actions{max-width:100%;justify-content:flex-end}
.scheme-actions :deep(.ant-btn-link){padding-inline:4px}.more-action svg{width:12px;height:12px;transform:rotate(90deg)}
.no-match,.library-loading{display:grid;justify-items:start;gap:var(--space-3);padding:var(--space-6);color:var(--muted)}
.library-loading i{height:12px;width:min(55%,320px);background:var(--el-fill-color);border-radius:var(--radius-xs)}
.library-loading i:last-child{width:min(35%,210px)}
.scheme-form,.scheme-fields,.scheme-trial,.scheme-form label,.project-select{display:grid;min-width:0}
.scheme-form{grid-template-columns:minmax(0,1.35fr) minmax(0,1fr);align-items:start;gap:var(--space-6);padding:var(--space-2) var(--space-1);margin:0;border:0}
.scheme-fields,.scheme-trial{gap:var(--space-3)}.scheme-form label,.project-select{gap:var(--space-1)}
.scheme-form input:not([type=checkbox]),.scheme-form select,.project-select select{width:100%;min-width:0;min-height:36px;padding:var(--space-1) var(--space-2);font:inherit;border:1px solid var(--el-border-color);border-radius:var(--radius-sm);color:var(--ink);background:var(--surface)}
.scheme-form .toggle,.save-bar label{display:flex;align-items:center;gap:var(--space-2);font-size:var(--el-font-size-small);cursor:pointer}
.scheme-form [type=checkbox],.save-bar [type=checkbox]{accent-color:var(--primary)}
.scheme-form .band{display:grid;grid-template-columns:repeat(2,minmax(0,1fr));align-items:end;gap:var(--space-2) var(--space-3);margin:0;min-width:0;border:1px solid var(--line);border-radius:var(--radius-sm);padding:var(--space-2) var(--space-3) var(--space-3)}
.band legend{float:none;width:auto;padding:0 var(--space-1);font-size:inherit;margin:0}.band .toggle{grid-column:1/-1}.band>span{align-self:center;color:var(--muted)}
.scheme-trial{padding:var(--space-4);background:var(--el-fill-color-light);border-radius:var(--radius-md)}
.trial-action{margin-top:var(--space-1)}.trial-action output{font-variant-numeric:tabular-nums;color:var(--el-color-primary-dark-2);font-weight:var(--fw-medium)}
.save-bar{justify-content:flex-end;gap:var(--space-2);flex-wrap:wrap;border-top:1px solid var(--line);padding-top:var(--space-3)}
.save-bar label{margin-right:auto;color:var(--muted)}.save-bar .ant-btn{margin:0}
.project-select{margin-bottom:var(--space-4)}.binding-rule{color:var(--muted);overflow-wrap:anywhere}
@container (max-width:720px){
  .library-start{grid-template-columns:1fr;gap:var(--space-5);padding:var(--space-5)}
  .rule-guide{border-left:0;border-top:1px solid var(--line);padding:var(--space-4) 0 0}
  .rule-guide dl{gap:var(--space-2) var(--space-3)}
  .library-toolbar,.library article{padding:var(--space-4)}
  .library article{align-items:flex-start;flex-direction:column;gap:var(--space-2)}
  .library-search{order:3;flex-basis:100%}.library-search input{width:100%}
}
@media(max-width:700px){
  .schemes-heading{gap:var(--space-3);margin-bottom:var(--space-4)}
  .scheme-form{grid-template-columns:minmax(0,1fr);gap:var(--space-4)}
}
@media(max-width:480px){
  .scheme-tabs{width:100%}.scheme-tabs button{flex:1;padding:0 var(--space-1)}
  .rule-guide dl{grid-template-columns:1fr;gap:0}.rule-guide dd+dt{margin-top:var(--space-2)}
}
</style>
