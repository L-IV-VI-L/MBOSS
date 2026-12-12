<script setup lang="ts">
/** 项目角色方案独立编辑页，正式规则与临时试算共用同一版本的计算服务。 */
import { computed, nextTick, onBeforeUnmount, onMounted, ref, watch } from 'vue'
import { onBeforeRouteLeave, onBeforeRouteUpdate } from 'vue-router'
import { message, Modal } from 'ant-design-vue'
import UiIcon from '../shared/UiIcon.vue'
import { maintenanceError } from './commissionSchemes'
import { createWithId, request, errorMessage } from './api'
import { display } from './businessResources'
import { bases, ruleText, type Scheme } from './commissionSchemes'
import { calculationSummary, ruleSummary } from './commissionRuleSummary'
import CommissionFormula from './CommissionFormula.vue'
import CommissionTrialResult from './CommissionTrialResult.vue'
import {
  compile, emptyEditor, forgetInput, rankEditor, readEditor, type CommissionConfiguration,
  type CommissionMode, type CommissionRuleRow, type CommissionTrial, type Expression,
  type CooperationTemplate, type Input, type Source, type SourceHistory, type SourceScope, type TrialRecipient,
} from './customCommission'

const props = defineProps<{
  libraryMode?:boolean
  libraryUpdate?:boolean
  project?:{id:number; name:string}
  mode:'new'|'edit'|'copy'|'simple'|'template'
  preset?:CooperationTemplate
  defaultMonth?:string
  row?:CommissionRuleRow
  simple?:Scheme
  sources:Source[]
  canEdit:boolean
}>()
const emit = defineEmits<{close:[]; saved:[row:CommissionRuleRow]; librarySaved:[]}>()
const endpoint = '/api/hr/custom-commission-rules/'
const requestKey=crypto.randomUUID()
const libraryPath='/api/hr/performance-schemes/' as const
const gate=ref<CommissionConfiguration['gsv_gate']>()
const gateSourceKey=ref('')
const roles = ['HOST','CONTROL','CONTENT','OPERATOR','PM','MANAGER','GENERAL_MANAGER','DEPUTY_GENERAL_MANAGER']
const scopes = {PERSONAL:'本人', PROJECT:'项目整体', OTHER:'其他'}
function scopeOf(code:string):SourceScope {
  if (!code) return ''
  if (/^(PROJECT_|TARGET_)/.test(code)) return 'PROJECT'
  if (/^PERSONAL_/.test(code) || ['HOURS','SUBSTITUTE_HOURS','REGULAR_HOURS','RANK','ROI'].includes(code)) return 'PERSONAL'
  return 'OTHER'
}
const current = ref<CommissionRuleRow>()
const name = ref(''), role = ref(''), month = ref(''), rank = ref(''), legacy = ref('')
const editor = ref(emptyEditor()), inputs = ref<Input[]>([]), samples = ref<Record<string,string>>({})
const scopeByInput = ref<Record<string,SourceScope>>({})
const history = ref<SourceHistory>({}), recipients = ref<TrialRecipient[]>([])
const distribution = ref<CommissionMode>('INDEPENDENT')
const savedSignature = ref(''), writeBusy = ref(false), trialBusy = ref(false)
const ruleError = ref(''), trialError = ref(''), trial = ref<CommissionTrial>()
const resultBox = ref<HTMLElement>(), publishConfirm = ref(false)
const showAdvanced = ref(false), showPeople = ref(false), showRank = ref(false), changeSources = ref(false)
const published = computed(()=>current.value?.status==='PUBLISHED')
const locked = computed(()=>published.value || !props.canEdit)
const config = computed<CommissionConfiguration>(()=>({
  ...(gate.value ? {gsv_gate:gate.value} : {}),
  inputs:inputs.value, calculation:compile(editor.value),
  distribution:{mode:distribution.value, ...(rank.value ? {rank:Number(rank.value)} : {})},
  editor_state:{
    formula:editor.value, recipients:recipients.value, inputHistory:history.value, inputScopes:scopeByInput.value,
    ...(legacy.value ? {legacy:legacy.value} : {}),
  },
}))
const payload = computed(()=>({
  project_id:props.project?.id, name:name.value.trim(), role_code:role.value, effective_month:month.value,
  configuration:config.value, sample_inputs:samples.value,
}))
const signature = computed(()=>JSON.stringify(payload.value))
const dirty = computed(()=>!locked.value && signature.value!==savedSignature.value)
const libraryRule = computed(()=>({kind:'FORMULA',role:role.value,configuration:config.value,sample_inputs:samples.value}))
const summary = computed(()=>ruleSummary(config.value,props.sources))
const fullFormula = ref(false)
// 只简化最外层明确乘以比例的算式。内层运算仍由原规则保存、试算和发布。
const rateFactor = computed(()=>editor.value.type==='MUL' && editor.value.left && editor.value.right?.type==='RATIO' ? editor.value.right : null)
const rateBasis = computed(()=>editor.value.left ? calculationSummary(compile(editor.value.left),inputs.value,props.sources) : '')
// 名次和计提基数可以不同。只有同一基数的百分比档位才共用这张简表。
const rankBands = computed(()=>{
  const rule=editor.value
  if (rule.type!=='CONDITIONAL' || !rule.branches.length || inputs.value.find(v=>v.key===rule.input)?.source!=='RANK') return null
  const base=rule.branches[0]!.editor.input
  return base && rule.branches.every(b=>b.editor.type==='PERCENT_OF' && b.editor.input===base) ? rule.branches : null
})
const compactFormula = computed(()=>!!rateFactor.value || !!rankBands.value)
const completeSources = computed(()=>inputs.value.length>0 && inputs.value.every(v=>!!sourceFor(v)))
function rankBandLabel(index:number) {
  const bands=rankBands.value!
  const current=bands[index]!, previous=bands[index-1]
  // 名次是正整数；未填或异常的端点保留显式提示，由完整算式办理。
  const start=previous ? Number(previous.upper)+(previous.inclusive ? 1 : 0) : 1
  if ((previous && !previous.upper.trim()) || !Number.isSafeInteger(start) || start<1) return '档位边界待核'
  if (index===bands.length-1) return start===1?'全部名次':`第 ${start} 名及以后`
  const end=Number(current.upper)-(current.inclusive ? 0 : 1)
  if (!current.upper.trim() || !Number.isSafeInteger(end) || end<start) return '档位边界待核'
  return start===end ? `第 ${start} 名` : `第 ${start} 至 ${end} 名`
}
const variables = computed(()=>inputs.value.map((v,i)=>({key:v.key,label:sourceFor(v)?.label || ('指标 '+(i+1))})))
const useRank = computed(()=>Boolean(rank.value || inputs.value.some(v=>v.source==='RANK')))
const stateLabel = computed(()=>published.value?'已发布':current.value?'草稿':'新草稿')
// 草稿允许未填完；只有当前启用的计算分支完整，才提供发布入口。
function missingTerm(e:Expression):boolean {
  const blank=(value:unknown)=>String(value ?? '').trim()===''
  switch (e.type) {
    case 'FIXED': return blank(e.amount)
    case 'RATIO': return blank(e.percent)
    case 'INPUT': return !e.input
    case 'HOURLY': return !e.input || blank(e.hourly_rate)
    case 'PERCENT_OF': return !e.input || blank(e.percent)
    case 'PROGRESSIVE': return !e.input || !e.bands?.length || e.bands.some(b=>b.upper==='' || blank(b.percent))
    case 'CONDITIONAL': return !e.input || !e.branches || e.branches.length<2 || e.branches.some(b=>b.upper==='' || missingTerm(b.calculation))
    default: return !e.left || !e.right || missingTerm(e.left) || missingTerm(e.right)
  }
}
const publishIssue = computed(()=>{
  if (!role.value || !distribution.value || inputs.value.some(v=>!v.source)) return '请补全项目角色、业绩指标和分配方式。'
  const unavailable = inputs.value.find(v=>!sourceFor(v)?.available)
  if (unavailable) return (sourceFor(unavailable)?.label || '该指标')+'仅支持试算。'
  if (inputs.value.some(v=>scopeOf(v.source)==='PERSONAL')) {
    if (distribution.value!=='INDEPENDENT') return '共享池须使用项目整体的业绩指标。'
    if (['MANAGER','GENERAL_MANAGER','DEPUTY_GENERAL_MANAGER'].includes(role.value)) return '管理角色须选择项目整体的业绩指标。'
  }
  if (distribution.value==='EQUAL' && !inputs.value.length) return '共享池须选择可核对的项目业绩指标。'
  if (current.value && missingTerm(config.value.calculation)) return '发布前请补全提成规则中当前使用的算式。'
  if (current.value && inputs.value.some(v=>!samples.value[v.key]?.trim())) return '发布前请填写各项试算样例并保存草稿。'
  return ''
})
// 通用模板缺少项目角色维度，首次复制必须明确取数与分配；普通草稿仍可分次完善公式。
const validLibrary = computed(()=>!props.libraryMode || (!missingTerm(config.value.calculation)
  && !!distribution.value && inputs.value.every(v=>v.source && samples.value[v.key]?.trim())))
const copyReady = computed(()=>props.mode!=='simple' || !!distribution.value && inputs.value.every(v=>!!v.source))
const canSave = computed(()=>!locked.value && !writeBusy.value && (!current.value || dirty.value)
  && !!name.value.trim() && !!role.value && (props.libraryMode || !!month.value) && copyReady.value && validLibrary.value
  && (!gate.value || /^(0|[1-9]\d{0,13})(\.\d{1,2})?$/.test(gate.value.amount)))
// 首次保存会从新建页进入持久草稿页。确认弹窗由保存后的页面持有，避免路由切换时消失。
const canPublish = computed(()=>props.mode==='edit' && !!current.value && !locked.value && !writeBusy.value && !dirty.value && !publishIssue.value)
function sourceFor(input:Input) { return props.sources.find(s=>s.code===input.source) }
function sampleLabel(input:Input,i:number) {
  const s=sourceFor(input)
  return '样例：'+(s?.label || '指标 '+(i+1))+(s?.unit==='CNY'?'（元）':'')
}
function sampleHint(input:Input) {
  if (input.source==='RANK') return '可采用试算人员名次'
  const precision=sourceFor(input)?.precision
  return precision===undefined ? '填写样例值' : precision ? '最多 '+precision+' 位小数' : '填写整数'
}
function initialize(row?:CommissionRuleRow) {
  current.value = props.mode==='edit' ? row : undefined
  const simple = props.mode==='simple' ? props.simple : undefined
  const preset = props.mode==='template' ? props.preset : undefined
  const copy = props.mode==='copy' || (!!simple && !props.libraryUpdate)
  name.value = (preset?.name || simple?.plan_name || row?.name || '')+(copy?'（副本）':'')
  role.value = simple ? '' : preset?.role || row?.role_code || 'HOST'
  month.value = copy ? '' : props.defaultMonth || row?.effective_month?.slice(0,7) || ''
  // 脱离列表数据引用，切换来源和放弃修改都不会改变已读取的版本。
  const complete = typeof simple?.rule==='object' && simple.rule.kind==='FORMULA' ? simple.rule : undefined
  if(complete){
    role.value=complete.role ?? ''
    month.value=props.defaultMonth || ''
  }
  const sourceConfig = complete?.configuration ?? preset?.configuration ?? row?.configuration
  const cfg:CommissionConfiguration|undefined = sourceConfig ? JSON.parse(JSON.stringify(sourceConfig)) : undefined
  gate.value=cfg?.gsv_gate
  gateSourceKey.value=''
  inputs.value = cfg?.inputs ?? [{key:'base',source:simple?'':props.sources[0]?.code || ''}]
  samples.value = Object.fromEntries(Object.entries(complete?.sample_inputs ?? preset?.sample_inputs ?? row?.sample_inputs ?? {}).map(([key,v])=>[key,String(v??'')]))
  editor.value = readEditor(cfg?.calculation,cfg?.editor_state?.formula)
  history.value = cfg?.editor_state?.inputHistory ?? {}
  recipients.value = cfg?.editor_state?.recipients ?? [{id:1,rank:1,weight:'1'}]
  distribution.value = cfg?.distribution?.mode ?? (simple?'':'INDEPENDENT')
  rank.value = String(cfg?.distribution?.rank ?? '')
  legacy.value = cfg?.editor_state?.legacy ?? ''
  if (simple && !props.libraryUpdate && typeof simple.rule==='object') {
    legacy.value = '原通用方案：'+simple.plan_name+' · '+bases[simple.basis]+' · '+ruleText(simple)
    if (!complete && simple.calculation) {
      // 通用模板与建档试算共用后端算式。固定奖金无需经营指标，时薪只取本人实播时长。
      editor.value = readEditor(simple.calculation)
      if (simple.rule.kind==='FIXED') inputs.value=[]
      else if (simple.rule.kind==='HOURLY') inputs.value=[{key:'base',source:'HOURS'}]
      else if (simple.basis==='NET_SETTLEMENT') inputs.value=[{key:'base',source:'PROJECT_NET_SETTLEMENT'}]
      else if (simple.basis==='NET_PROFIT') inputs.value=[{key:'base',source:'PROJECT_NET_PROFIT'}]
    } else if (!complete && simple.rule.kind==='RANK') {
      inputs.value.push({key:'rank',source:'RANK'})
      editor.value = rankEditor(simple.rule.rates ?? [])
    } else if (!complete) editor.value.percent = simple.rule.rate ?? ''
  }
  scopeByInput.value = Object.fromEntries(inputs.value.map(v=>[v.key,scopeOf(v.source) || cfg?.editor_state?.inputScopes?.[v.key] || '']))
  // 从空白或自由编辑开始时不因输入中的算式恰好命中简表而收起当前控件。
  fullFormula.value = !compactFormula.value
  changeSources.value = !compactFormula.value || !completeSources.value
  showAdvanced.value = inputs.value.some(v=>!!v.minimum)
  showRank.value = !!rank.value
  showPeople.value = useRank.value || recipients.value.length>1 || ['EQUAL','WEIGHTED'].includes(distribution.value)
  savedSignature.value = signature.value
  trial.value=undefined
  trialError.value=''
  ruleError.value=''
}
watch(()=>[props.mode,props.row?.id,props.row?.revision,props.simple?.id,props.preset?.code,props.project?.id],()=>initialize(props.row),{immediate:true})
watch([distribution,useRank],()=>{
  if (distribution.value==='EQUAL' || distribution.value==='WEIGHTED' || useRank.value) showPeople.value=true
})
let generation=0
watch(signature,()=>{
  generation++
  trial.value=undefined
  trialBusy.value=false
  trialError.value=''
  ruleError.value=''
},{flush:'sync'})
function toggleGate(enabled:boolean) {
  if(enabled){
    if(!inputs.value.some(v=>v.source==='PERSONAL_GSV')){
      let key='gsv';while(inputs.value.some(v=>v.key===key)) key+='x'
      inputs.value.push({key,source:'PERSONAL_GSV'});scopeByInput.value[key]='PERSONAL'
      samples.value[key]='250000';gateSourceKey.value=key
    }
    gate.value={operator:'GT',amount:'200000'}
  }else{
    gate.value=undefined
    const added=inputs.value.find(v=>v.key===gateSourceKey.value)
    if(added && !references(config.value.calculation,added.key)) removeInput(added)
    gateSourceKey.value=''
  }
}
function switchSource(v:Input,code:string) {
  if (v.source===code) return
  if(gate.value && v.source==='PERSONAL_GSV'){ruleError.value='请先关闭个人 GSV 门槛，再更换指标。';return}
  // 相同变量可以切换到不同口径，各自的样例与下限随草稿保存。
  const cache = history.value[v.key] ??= {}
  if (v.source) cache[v.source]={sample:samples.value[v.key],minimum:v.minimum}
  v.source=code
  samples.value[v.key]=cache[code]?.sample ?? ''
  if (cache[code]?.minimum!==undefined) v.minimum=cache[code].minimum
  else delete v.minimum
  forgetInput(editor.value,v.key,true)
}
function switchScope(v:Input,scope:SourceScope) {
  if (scopeByInput.value[v.key]===scope) return
  if(gate.value && v.source==='PERSONAL_GSV'){ruleError.value='请先关闭个人 GSV 门槛，再更换取数对象。';return}
  scopeByInput.value[v.key]=scope
  switchSource(v,'')
}
function addInput() {
  let n=2
  while (inputs.value.some(v=>v.key==='v'+n)) n++
  const key='v'+n
  const code=props.sources.find(s=>!inputs.value.some(v=>v.source===s.code))?.code || ''
  inputs.value.push({key,source:code})
  scopeByInput.value[key]=scopeOf(code)
}
function references(e:Expression,key:string):boolean {
  return e.input===key || !!e.left && references(e.left,key) || !!e.right && references(e.right,key)
    || !!e.branches?.some(b=>references(b.calculation,key))
}
function removeInput(v:Input) {
  if (references(config.value.calculation,v.key) || (gate.value && v.source==='PERSONAL_GSV')) {
    ruleError.value='当前公式仍在使用该指标，请先调整公式。'
    return
  }
  inputs.value=inputs.value.filter(other=>other.key!==v.key)
  delete samples.value[v.key]
  delete history.value[v.key]
  delete scopeByInput.value[v.key]
  forgetInput(editor.value,v.key,false)
}
function addPerson() {
  recipients.value.push({id:Math.max(0,...recipients.value.map(p=>p.id))+1,rank:1,weight:'1'})
}
function validRank() {
  return !rank.value || /^[1-9][0-9]*$/.test(rank.value) && Number.isSafeInteger(Number(rank.value))
}
async function calculate() {
  if (trialBusy.value || writeBusy.value) return
  const missing=inputs.value.find(v=>!v.source || (!samples.value[v.key]?.trim() && v.source!=='RANK'))
  if (missing || !distribution.value || !validRank()) {
    trialError.value=missing ? '请选择业绩指标并填写'+(sourceFor(missing)?.label || '该指标')+'的样例值。'
      : !distribution.value ? '请选择分配方式。' : '可领取名次须为正整数。'
    return
  }
  // 迟到的服务响应不得补画在使用新样例、已切换项目或已关闭的编辑页。
  const ticket=++generation
  trialBusy.value=true
  trialError.value=''
  trial.value=undefined
  try {
    const result=await request<CommissionTrial>((props.libraryMode?libraryPath:endpoint)+'trial/','POST',{
      ...(props.libraryMode?{basis:'FORMULA',rule:libraryRule.value}:{project_id:props.project?.id,configuration:config.value}),sample_inputs:samples.value,
      recipients:recipients.value.map(p=>({...p,rank:p.rank || null})),
    })
    if (ticket!==generation) return
    trial.value=result
    await nextTick()
    if (ticket===generation && window.matchMedia('(max-width: 900px)').matches && resultBox.value) {
      resultBox.value.focus({preventScroll:true})
      resultBox.value.scrollIntoView({block:resultBox.value.offsetHeight>window.innerHeight?'start':'nearest'})
    }
  } catch(error) {
    if (ticket===generation) trialError.value=errorMessage(error)
  } finally {
    if (ticket===generation) trialBusy.value=false
  }
}
async function save(action:'save'|'publish') {
  if (action==='save'?!canSave.value:!canPublish.value) return
  if (!validRank()) {ruleError.value='可领取名次须为正整数。';return}
  writeBusy.value=true
  ruleError.value=''
  try {
    if(props.libraryMode){
      const body={plan_name:name.value.trim(),basis:'FORMULA',rule:libraryRule.value,manual_adjustment:false}
      if(props.libraryUpdate) {
        const original=props.simple
        if(!original?.can_modify || !original.revision) {ruleError.value='方案已变更，请重新读取。'; return}
        await request(libraryPath+original.id+'/update/','POST',{...body,revision:original.revision,manual_adjustment:original.manual_adjustment})
      } else await createWithId(libraryPath,body,requestKey)
      savedSignature.value=signature.value;writeBusy.value=false
      message.success(props.libraryUpdate?'已保存修改':'已保存到通用方案库');emit('librarySaved');return
    }
    const row = action==='save'
      ? await request<CommissionRuleRow>(endpoint,'POST',{...payload.value,...(current.value?{id:current.value.id,revision:current.value.revision}:{})})
      : await request<CommissionRuleRow>(endpoint+current.value!.id+'/publish/','POST',{project_id:props.project?.id,revision:current.value!.revision})
    current.value=row
    savedSignature.value=signature.value
    publishConfirm.value=false
    writeBusy.value=false
    message.success(action==='save'?'已保存草稿':'已发布方案')
    emit('saved',row)
  } catch(error) {
    publishConfirm.value=false
    ruleError.value=maintenanceError(error)
  } finally {writeBusy.value=false}
}
let confirmation:Promise<boolean>|undefined
function mayLeave():boolean|Promise<boolean> {
  if (writeBusy.value) return false
  if (!dirty.value) return true
  if (!confirmation) confirmation=new Promise<boolean>(resolve=>{
    const finish=(answer:boolean)=>{confirmation=undefined;resolve(answer)}
    Modal.confirm({title:'放弃未保存的修改？',okText:'放弃修改',cancelText:'继续编辑',
      onOk:()=>finish(true),onCancel:()=>finish(false)})
  })
  return confirmation
}
onBeforeRouteUpdate(mayLeave)
onBeforeRouteLeave(mayLeave)
function beforeUnload(event:BeforeUnloadEvent) {
  if (dirty.value || writeBusy.value) {event.preventDefault();event.returnValue=''}
}
onMounted(()=>window.addEventListener('beforeunload',beforeUnload))
onBeforeUnmount(()=>{generation++;window.removeEventListener('beforeunload',beforeUnload)})
</script>
<template>
<section class="commission-editor" :aria-label="libraryMode?'通用方案编辑':'项目角色方案编辑'">
  <header class="editor-header">
    <div>
      <button class="back" type="button" :disabled="writeBusy" @click="emit('close')"><UiIcon name="arrow" />方案列表</button>
      <div class="title-line">
        <h1>{{ libraryUpdate ? '编辑通用方案' : libraryMode ? '新建通用方案' : current ? current.name : (mode==='template' ? preset?.name : mode==='new'?'新建项目角色方案':'复制为项目角色方案') }}</h1>
        <span class="state" :class="{published}">{{ libraryMode?'通用模板':stateLabel }}</span>
      </div>
      <p>{{ libraryMode ? '保存后，可复制到不同品牌，分别选择生效月份。' : project?.name }}<template v-if="current"> · 修订 {{ current.revision }}</template></p>
    </div>
    <div v-if="!locked" class="actions">
      <a-button :type="canPublish?'default':'primary'" :loading="writeBusy && !publishConfirm" :disabled="!canSave" @click="save('save')">{{libraryUpdate?'保存修改':libraryMode?'保存通用方案':'保存草稿'}}</a-button>
      <a-button v-if="current" :type="canPublish?'primary':'default'" :disabled="!canPublish" @click="publishConfirm=true">发布方案</a-button>
    </div>
  </header>
  <p v-if="legacy" class="notice">{{ legacy }}</p>
  <p v-if="preset" class="notice">{{ preset.description }} 比例及样例可调整。</p>
  <p v-if="published" class="notice">已发布版本的规则已锁定。可临时替换样例试算，调整正式规则请从方案列表复制为草稿。</p>
  <a-alert v-if="ruleError" type="error" role="alert" show-icon :message="ruleError" />
  <div class="editor-layout">
    <div class="editor-fields">
      <section class="editor-card">
        <h2>{{libraryMode?'方案名称与适用角色':'适用项目与人员'}}</h2>
        <fieldset class="field-grid" :disabled="locked || writeBusy">
          <label v-if="project">适用项目<input :value="project.name" readonly></label>
          <label>项目角色<select v-model="role" aria-label="项目角色"><option value="" disabled>选择项目角色</option><option v-for="r in roles" :key="r" :value="r">{{ display('role_code',r) }}</option></select></label>
          <label>方案名称<input v-model="name" maxlength="128" placeholder="填写方案名称"></label>
          <label v-if="!libraryMode">生效月份<input v-model="month" type="month"></label>
        </fieldset>
      </section>
      <section class="editor-card">
        <h2>提成怎么算</h2>
        <fieldset v-if="gate || distribution==='INDEPENDENT' && !['MANAGER','GENERAL_MANAGER','DEPUTY_GENERAL_MANAGER'].includes(role)" class="gsv-condition" :disabled="locked || writeBusy">
          <label class="gate-toggle"><input type="checkbox" :checked="!!gate" @change="toggleGate(($event.target as HTMLInputElement).checked)">设置个人 GSV 领取门槛</label>
          <div v-if="gate" class="gate-values">
            <label>个人月 GSV<select v-model="gate.operator" aria-label="门槛比较方式"><option value="GT">大于（&gt;）</option><option value="GTE">大于等于（≥）</option></select></label>
            <label>门槛金额（元）<input v-model="gate.amount" inputmode="decimal" placeholder="200000"></label>
            <p>未达标计 0 元。达标后按下方规则计算。</p>
          </div>
        </fieldset>
        <fieldset class="rule-fields" :disabled="locked || writeBusy">
          <div v-if="compactFormula && !fullFormula" class="business-formula">
            <template v-if="rateFactor">
              <div class="basis-line"><span>计提依据</span><strong>{{ rateBasis }}</strong></div>
              <label>提成比例（%）<input v-model="rateFactor.ratio" inputmode="decimal"></label>
            </template>
            <template v-else-if="rankBands">
              <div class="basis-line"><span>按个人名次取比例</span><strong>计提基数 · {{ variables.find(v=>v.key===rankBands![0]!.editor.input)?.label || '待选指标' }}</strong></div>
              <label v-for="(band,i) in rankBands" :key="i" class="rank-band"><span>{{ rankBandLabel(i) }}比例（%）</span><input v-model="band.editor.percent" inputmode="decimal"></label>
            </template>
          </div>
        </fieldset>
        <a-button v-if="compactFormula" class="formula-switch" :aria-expanded="fullFormula" @click="fullFormula=!fullFormula">{{ fullFormula ? '返回简明设置' : '展开完整算式' }}</a-button>
        <fieldset class="rule-fields" :disabled="locked || writeBusy">
          <CommissionFormula v-if="!compactFormula || fullFormula" :editor="editor" :inputs="variables"/>
        </fieldset>
      </section>
      <section class="editor-card">
        <h2>业绩从哪里取</h2>
        <template v-if="compactFormula && completeSources">
          <ul class="source-list"><li v-for="v in inputs" :key="v.key">{{ sourceFor(v)?.label }}<span v-if="!sourceFor(v)?.available"> · 仅试算</span><span v-if="v.minimum"> · 下限 {{ v.minimum }}</span></li></ul>
          <a-button class="formula-switch" :aria-expanded="changeSources" @click="changeSources=!changeSources">{{ changeSources ? '收起指标设置' : '查看指标设置' }}</a-button>
        </template>
        <fieldset v-show="!compactFormula || !completeSources || changeSources" class="rule-fields" :disabled="locked || writeBusy">
          <p v-if="!inputs.length" class="field-note">当前方案未引用业绩指标。</p>
          <div v-for="(v,i) in inputs" :key="v.key" class="input-group">
            <div v-if="inputs.length>1" class="group-title">
              <strong>{{ i===0?'主要指标':'附加指标 '+i }}</strong>
              <button v-if="!locked" class="text-action" type="button" :data-testid="'remove-source-'+v.key" @click="removeInput(v)">移除指标</button>
            </div>
            <div class="field-grid">
              <label>取数对象<select :data-testid="'source-scope-'+v.key" aria-label="取数对象" :value="scopeByInput[v.key]" @change="switchScope(v,($event.target as HTMLSelectElement).value as SourceScope)">
                <option disabled value="">选择取数对象</option><option v-for="(s,k) in scopes" :key="k" :value="k" :disabled="!sources.some(option=>scopeOf(option.code)===k)">{{ s }}</option>
              </select></label>
              <label>业绩指标<select :data-testid="'source-metric-'+v.key" aria-label="业绩指标" :value="v.source" :disabled="!scopeByInput[v.key]" @change="switchSource(v,($event.target as HTMLSelectElement).value)">
                <option value="" disabled>选择业绩指标</option>
                <option v-for="s in sources.filter(s=>scopeOf(s.code)===scopeByInput[v.key])" :key="s.code" :value="s.code" :disabled="inputs.some(other=>other.key!==v.key && other.source===s.code)">{{ s.label }}{{ s.available?'':'（仅试算）' }}</option>
              </select></label>
            </div>
            <p v-if="sourceFor(v)?.available===false" class="inline-note">{{ sourceFor(v)?.label }}仅支持试算，待接入正式业绩来源后可发布。</p>
            <p v-else-if="v.source==='SUBSTITUTE_HOURS'" class="inline-note">只计本人本品牌已核准的临时顶班实际时段，普通排班不计入。</p>
            <p v-else-if="['PROJECT_SALARY_MULTIPLE','PROJECT_BASE_SALARY'].includes(v.source)" class="inline-note">核算时默认纳入本品牌运营、场控和主播，也可自选当月项目人员。</p>
            <p v-else-if="v.source==='HOURS'" class="inline-note">按场次业务月汇总本人在该角色已确认的实播参与段，重叠时间计一次。试算样例以小时填写。</p>
          </div>
          <details :open="showAdvanced" @toggle="showAdvanced=($event.target as HTMLDetailsElement).open">
            <summary>更多取数设置</summary>
            <div class="detail-body">
              <label v-for="(v,i) in inputs" :key="v.key">{{ sourceFor(v)?.label || '指标 '+(i+1) }}原始数据校验下限（未达须复核）
                <input v-model="v.minimum" :data-testid="'floor-'+v.key" inputmode="decimal" placeholder="不限">
              </label>
              <a-button v-if="!locked" :disabled="inputs.length>=Math.min(sources.length,16)" @click="addInput">添加指标</a-button>
            </div>
          </details>
        </fieldset>
      </section>
      <section class="editor-card">
        <h2>提成发给谁</h2>
        <fieldset class="rule-fields" :disabled="locked || writeBusy">
          <label>分配方式<select v-model="distribution" aria-label="分配方式">
            <option value="" disabled>选择分配方式</option><option value="INDEPENDENT">按人独立计提</option>
            <option value="EQUAL">共享池等额分配</option><option value="WEIGHTED">共享池按确认实播时长分配</option>
          </select></label>
          <p v-if="distribution==='EQUAL'" class="field-note">先按项目业绩计算整个提成池，再由符合资格的人员等分。</p>
          <p v-if="distribution==='WEIGHTED'" class="inline-note">正式计提采用项目经理确认的当月实播时长。试算可填写示例时长。</p>
          <details :open="showRank" @toggle="showRank=($event.target as HTMLDetailsElement).open">
            <summary>名次资格<span v-if="rank"> · 第 {{ rank }} 名</span></summary>
            <div class="detail-body"><label>可领取名次<input v-model="rank" inputmode="numeric" placeholder="留空表示全员"></label>
              <p v-if="rank" class="field-note">仅此名次的人员可以领取，并列人员均计入。</p>
            </div>
          </details>
        </fieldset>
        <p v-if="publishIssue && !locked" class="publish-note" role="status">{{ publishIssue }}</p>
      </section>
    </div>
    <aside class="editor-card trial-panel" aria-label="试算核对">
      <h2>试算核对</h2>
      <div class="rule-summary"><span>当前规则</span><p>{{ summary }}</p></div>
      <fieldset class="trial-fields" :disabled="writeBusy">
        <label v-for="(v,i) in inputs" :key="v.key">{{ sampleLabel(v,i) }}
          <input v-model="samples[v.key]" :data-testid="'sample-'+v.key" inputmode="decimal" autocomplete="off" :placeholder="sampleHint(v)">
        </label>
        <details :open="showPeople" @toggle="showPeople=($event.target as HTMLDetailsElement).open">
          <summary>试算人员<span> · {{ recipients.length }} 人</span></summary>
          <div class="detail-body">
            <div v-for="(p,i) in recipients" :key="p.id" class="person">
              <div class="group-title"><strong>试算人员 {{ p.id }}</strong><button v-if="recipients.length>1" type="button" class="text-action" @click="recipients.splice(i,1)">移除此人</button></div>
              <label v-if="useRank">样例名次<input v-model.number="p.rank" type="number" min="1" step="1"></label>
              <label v-if="distribution==='WEIGHTED'">分配权重<input v-model="p.weight" inputmode="decimal"></label>
            </div>
            <a-button :disabled="recipients.length>=200" @click="addPerson">增加试算人员</a-button>
          </div>
        </details>
        <a-button class="trial-button" :loading="trialBusy" @click="calculate">试算金额</a-button>
      </fieldset>
      <a-alert v-if="trialError" type="error" role="alert" show-icon :message="trialError"/>
      <div v-if="trial" ref="resultBox" class="result-anchor" tabindex="-1">
        <CommissionTrialResult :trial="trial" :config="config" :samples="samples" :recipients="recipients" :sources="sources"/>
      </div>
    </aside>
  </div>
  <a-modal v-model:open="publishConfirm" title="发布项目角色方案？" ok-text="确认发布" cancel-text="返回" :confirm-loading="writeBusy" @ok="save('publish')">
    <p>{{ name }}</p>
    <dl class="publish-review"><dt>适用项目</dt><dd>{{ project?.name }}</dd><dt>项目角色</dt><dd>{{ display('role_code',role) }}</dd><dt>生效月份</dt><dd>{{ month }}</dd><dt>提成规则</dt><dd>{{ summary }}</dd></dl>
  </a-modal>
</section>
</template>
<style scoped>
.editor-card .gsv-condition{background:var(--el-fill-color-light);border:1px solid var(--line);border-radius:var(--radius-sm);padding:var(--space-3);margin:var(--space-3) 0}
.gsv-condition .gate-toggle{display:flex;align-items:center;gap:var(--space-2);font-weight:500}
.gate-toggle input{width:auto;min-height:0}.gate-values{display:flex;gap:var(--space-3);align-items:end;flex-wrap:wrap;margin-top:var(--space-3)}
.gate-values label{flex:1 1 132px}.gate-values p{width:100%;margin:0;color:var(--muted)}

.commission-editor{display:grid;gap:16px;min-width:0;max-width:1600px;margin:0 auto;color:var(--ink);font-size:14px}
.editor-header,.title-line,.actions,.group-title,.back{display:flex;align-items:center;gap:10px}
.editor-header{justify-content:space-between;flex-wrap:wrap;gap:12px 20px}
.editor-header>div{min-width:0}.editor-header h1{font-size:clamp(23px,2.2vw,28px);font-weight:650;line-height:1.35;margin:0;overflow-wrap:anywhere}
.editor-header p{color:var(--muted);margin:4px 0 0}.back,.text-action{background:transparent;border:0;cursor:pointer;color:var(--primary);padding:0;font:inherit}
.back{color:var(--muted);font-size:13px;gap:6px;min-height:30px;margin-bottom:3px}.back:hover,.text-action:hover{color:var(--primary);text-decoration:underline}
.back .ui-icon{width:16px;height:16px;transform:rotate(180deg)}
.title-line{flex-wrap:wrap}.state{font-size:12px;color:var(--muted);border:1px solid var(--line);padding:1px 8px;border-radius:4px;white-space:nowrap}
.state.published{color:var(--success);background:#e9f6ef;border-color:#bbdfcb}
.editor-layout{display:grid;grid-template-columns:minmax(0,1.65fr) minmax(295px,1fr);align-items:start;gap:16px}
.editor-fields{display:grid;min-width:0;gap:16px}.editor-card{margin:0;padding:24px;border:1px solid var(--line);background:var(--surface);border-radius:var(--radius);min-width:0}
.editor-card h2{font-size:17px;font-weight:600;margin:0 0 20px;line-height:1.45}.editor-card fieldset{border:0;margin:0;padding:0;min-width:0}
.field-grid,.commission-editor :deep(.formula){display:grid;grid-template-columns:repeat(2,minmax(0,1fr));gap:16px;align-items:start}
.commission-editor :deep(label){display:grid;gap:5px;min-width:0;color:var(--ink);font-size:13px;font-weight:500}
.commission-editor :deep(input:not([type=checkbox])),.commission-editor :deep(select){width:100%;max-width:100%;min-width:0;min-height:36px;background:var(--surface);border:1px solid var(--border-strong,#a6b2c3);border-radius:8px;font:inherit;font-size:14px;color:var(--ink);padding:6px 9px;line-height:1.45}
.commission-editor :deep(input:disabled),.commission-editor :deep(select:disabled),.commission-editor input[readonly]{color:var(--muted);background:var(--canvas);border-color:var(--line);opacity:1}
.commission-editor :deep(input:focus-visible),.commission-editor :deep(select:focus-visible),.commission-editor :deep(summary:focus-visible),.commission-editor button:focus-visible{outline:2px solid var(--primary);outline-offset:2px}
.commission-editor :deep(input::placeholder){color:var(--muted);font-weight:400}
.rule-fields,.trial-fields,.detail-body,.person,.input-group{display:grid;gap:14px}
.business-formula{display:grid;gap:12px}
.business-formula>label:not(.rank-band){max-width:220px}
.basis-line{display:grid;gap:4px;padding:10px 14px;background:var(--canvas);border-radius:6px;overflow-wrap:anywhere}
.basis-line span{font-size:13px;color:var(--muted)}.basis-line strong{font-weight:500}
.business-formula .rank-band{display:grid;grid-template-columns:minmax(0,1fr) minmax(80px,120px);align-items:center;max-width:460px}
.formula-switch{justify-self:start;margin:8px 0}
.source-list{display:flex;flex-wrap:wrap;gap:6px 14px;margin:0;padding:0;list-style:none;font-size:14px}
.source-list span{color:var(--muted)}
.group-title{justify-content:space-between;gap:8px;color:var(--muted);font-size:13px}.group-title strong{font-weight:550}
.field-note,.inline-note,.publish-note,.notice{margin:0;color:var(--muted);font-size:13px;line-height:1.5}
.inline-note,.publish-note{color:#855109}.publish-note{border-top:1px solid var(--line);margin-top:16px;padding-top:12px}.notice{padding:10px 14px;background:var(--primary-soft);border-radius:6px}
.commission-editor :deep(details>summary){cursor:pointer;min-height:28px;align-content:center;color:var(--muted);font-size:13px;line-height:1.6}
.commission-editor summary span{font-weight:400}.detail-body{padding:12px 0 3px 13px;border-left:2px solid var(--line);margin-left:4px;gap:10px}
.detail-body>.ant-btn,.commission-editor :deep(.formula>.ant-btn){justify-self:start}.person+.person{padding-top:8px;border-top:1px solid var(--line)}
.commission-editor :deep(.formula>fieldset){grid-column:1/-1;padding:10px 0 5px 14px;border:0;border-left:2px solid var(--line);display:grid;gap:9px}
.commission-editor :deep(.formula legend){float:none;width:auto;border:0;color:var(--muted);font-size:13px;font-weight:600;line-height:1.5;margin:0 0 5px}
.commission-editor :deep(.formula>fieldset>.ant-btn){justify-self:start}
.commission-editor :deep(.formula .check){display:flex;align-items:center;gap:6px}
.commission-editor :deep(.formula>fieldset>span){color:var(--muted);font-size:13px}
.trial-panel{position:sticky;top:16px}.rule-summary{padding:0 0 14px;margin:0 0 16px;border-bottom:1px solid var(--line)}
.rule-summary span{color:var(--muted);font-size:12px}.rule-summary p{margin:3px 0 0;color:var(--ink);line-height:1.6;overflow-wrap:anywhere}
.trial-button{justify-self:stretch;border-color:#a9c1f4;color:var(--primary);background:var(--primary-soft)}
.trial-panel .ant-alert,.result-anchor{margin-top:14px}.result-anchor:focus{outline:none}
.publish-review{display:grid;grid-template-columns:auto 1fr;gap:8px 16px}.publish-review dt{color:var(--muted)}.publish-review dd{margin:0}
@media(max-width:1100px){.editor-card{padding:18px}.editor-layout{gap:14px}}
@media(max-width:900px){.editor-layout{grid-template-columns:1fr}.trial-panel{position:static}}
@media(max-width:580px){.commission-editor{gap:12px}.editor-card{padding:16px}.field-grid,.commission-editor :deep(.formula){grid-template-columns:1fr;gap:12px}.editor-card h2{margin-bottom:15px}.editor-header{align-items:flex-start}.actions{flex-wrap:wrap}}
</style>
