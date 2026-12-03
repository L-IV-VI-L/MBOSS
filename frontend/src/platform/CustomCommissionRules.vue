<script setup lang="ts">
/** 项目角色规则、样例和各计提方式的参数随同一份草稿保存。正式结果由计薪服务计算。 */
import { computed, onMounted, ref, watch } from 'vue'
import { message } from 'ant-design-vue'
import { request, allPages, errorMessage, ApiError } from './api'
import type { Page } from '../shared/types'
import { display } from './businessResources'
import { bases, ruleText, type Scheme } from './commissionSchemes'
import CommissionFormula from './CommissionFormula.vue'
import { compile, emptyEditor, readEditor, rankEditor, forgetInput, type Expression, type Source, type Input, type Editor } from './customCommission'
const endpoint='/api/hr/custom-commission-rules/'
const props=defineProps<{simpleRules:Scheme[]}>()
type Mode=''|'INDEPENDENT'|'EQUAL'|'WEIGHTED'
type Recipient={id:number;rank:number|null;weight:string}
type InputHistory=Record<string,Record<string,{sample?:string;minimum?:string}>>
type Configuration={inputs:Input[];distribution:{mode:Mode;rank?:number};calculation:Expression;editor_state?:{formula:Editor;recipients?:Recipient[];legacy?:string;inputHistory?:InputHistory}}
type Row={id:number;name:string;project_id:number;role_code:string;effective_month:string;revision:number;status:string;configuration:Configuration;sample_inputs:Record<string,string>}
type Trial={amount:string;total:string;recipient_count:number;shares:{id:number;amount:string}[];details:{code:string;amount:string;rule?:string;bands?:{position:number;base:string;rate:string;amount:string}[]}[]}
const visible=ref(true)
const projectOptions=ref<{id:number;name:string;project_code?:string}[]>([]), project=ref<number>()
const roles=['HOST','CONTROL','CONTENT','OPERATOR','PM','MANAGER','GENERAL_MANAGER','DEPUTY_GENERAL_MANAGER']
const sources=ref<Source[]>([]), rows=ref<Row[]>([]), canEdit=ref(false), loading=ref(false), issue=ref(''), busy=ref(false)
const editing=ref(false), current=ref<Row>(), editError=ref(''), name=ref(''), role=ref('HOST'), month=ref('')
const inputs=ref<Input[]>([]), samples=ref<Record<string,string>>({}), editor=ref(emptyEditor()), mode=ref<Mode>('INDEPENDENT')
const inputHistory=ref<InputHistory>({})
const recipients=ref<Recipient[]>([]), rank=ref('')
const simpleId=ref<number>(), legacy=ref('')
const copyOptions=computed(()=>props.simpleRules.filter(s=>s.id && s.plan_name && bases[s.basis] && s.rule && typeof s.rule==='object'))
const trial=ref<Trial>(), saved=ref(''), discard=ref(false)
const isPublished=computed(()=>current.value?.status==='PUBLISHED')
const publishIssue=computed(()=>{
  if(!mode.value || !role.value || inputs.value.some(i=>!i.source))return '请补全取数对象、项目角色和分配方式。'
  if(rank.value || mode.value==='WEIGHTED')return '名次及权重使用试算名单，待接入已确认的正式依据。'
  if(inputs.value.some(v=>!sources.value.find(s=>s.code===v.source)?.available))return '包含仅支持试算的指标，请选择已接入的正式来源后发布。'
  const personal=inputs.value.some(v=>v.source.startsWith('PERSONAL_') || v.source==='ROI')
  if(personal && mode.value==='EQUAL')return '共享池应使用本项目的整体业绩来源。'
  if(personal && ['MANAGER','GENERAL_MANAGER','DEPUTY_GENERAL_MANAGER'].includes(role.value))return '管理角色没有本人直播间归因，请选择项目来源。'
  return ''
})
const canPublish=computed(()=>!publishIssue.value)
const variables=computed(()=>inputs.value.map(v=>({key:v.key,label:(sources.value.find(s=>s.code===v.source)?.label??v.source)+' · '+v.key})))
const config=computed<Configuration>(()=>({inputs:inputs.value,distribution:{mode:mode.value,...(rank.value?{rank:Number(rank.value)}:{})},calculation:compile(editor.value),editor_state:{formula:editor.value,recipients:recipients.value,inputHistory:inputHistory.value,...(legacy.value?{legacy:legacy.value}:{})}}))
const trialAmountLabel=computed(()=>{
  if(mode.value!=='INDEPENDENT')return '试算池额'
  return inputs.value.some(v=>v.source==='RANK')?'当前样例金额':'个人试算金额'
})
const document=computed(()=>({project_id:project.value,name:name.value.trim(),role_code:role.value,effective_month:month.value,configuration:config.value,sample_inputs:samples.value}))
const signature=computed(()=>JSON.stringify(document.value))
const dirty=computed(()=>saved.value!==signature.value)
let readVersion=0
watch(signature,()=>{trial.value=undefined;editError.value=''}, {flush:'sync'})
async function projects(){
  issue.value=''
  try {projectOptions.value=await allPages(endpoint+'project-options/')}
  catch(err){
    if(err instanceof ApiError && err.status===403)visible.value=false
    else issue.value=errorMessage(err)
  }
}
async function load(){
  const token=++readVersion
  rows.value=[];canEdit.value=false;sources.value=[];issue.value=''
  if(!project.value)return
  loading.value=true
  try{
    const data=await request<Page<Row> & {sources:Source[];can_edit:boolean}>(endpoint+'?project_id='+project.value)
    const complete=await allPages<Row>(endpoint,data)
    if(token===readVersion){rows.value=complete;sources.value=data.sources;canEdit.value=data.can_edit}
  }catch(err){if(token===readVersion)issue.value=errorMessage(err)}
  finally{if(token===readVersion)loading.value=false}
}
onMounted(projects)
watch(project,load)
function open(row?:Row,copy=false){
  current.value=copy?undefined:row
  name.value=(row?.name??'')+(copy?'（副本）':'')
  role.value=row?.role_code??'HOST';month.value=row?.effective_month.slice(0,7)??''
  // 通过 JSON 快照解除与列表的响应式共享，取消编辑不会影响已保存的版本。
  const cfg:Configuration|undefined=row?JSON.parse(JSON.stringify(row.configuration)):undefined
  inputs.value=cfg?.inputs??[{key:'base',source:sources.value[0]?.code??''}]
  samples.value=Object.fromEntries(Object.entries(row?.sample_inputs??{}).map(([k,v])=>[k,String(v??'')]))
  editor.value=readEditor(cfg?.calculation,cfg?.editor_state?.formula)
  legacy.value=cfg?.editor_state?.legacy??''
  mode.value=row?(cfg?.distribution?.mode??''):'INDEPENDENT'
  inputHistory.value=cfg?.editor_state?.inputHistory??{}
  rank.value=String(cfg?.distribution?.rank??'')
  recipients.value=cfg?.editor_state?.recipients??[{id:1,rank:1,weight:'1'}]
  trial.value=undefined;editError.value='';saved.value=signature.value;editing.value=true;discard.value=false
}
function copySimple(){
  const s=copyOptions.value.find(v=>v.id===simpleId.value)
  if(!s || !s.rule || typeof s.rule==='string')return
  open()
  name.value=s.plan_name+'（副本）';role.value='';mode.value=''
  legacy.value='原方案 #'+s.id+' · '+s.plan_name+' · '+bases[s.basis]+' · '+ruleText(s)
  // 原简单方案未记录来源范围，保留原指标说明，交由经办人选择对应的正式来源。
  inputs.value=[{key:'base',source:''}]
  if(s.rule.kind==='RANK'){
    inputs.value.push({key:'rank',source:'RANK'});editor.value=rankEditor(s.rule.rates??[])
  }else editor.value={...emptyEditor(),percent:s.rule.rate??''}
}
function close(){
  if(busy.value)return
  if(!isPublished.value && dirty.value){discard.value=true;return}
  editing.value=false
}
function precisionHint(source:string){
  const precision=sources.value.find(s=>s.code===source)?.precision
  if(precision===undefined)return ''
  return precision ? '最多 '+precision+' 位小数' : '整数'
}
function changeSource(input:Input,next:string){
  if(next===input.source)return
  // 同一变量可切换计提口径，各来源的样例和适用下限须独立保存。
  const previous=inputHistory.value[input.key]??={}
  if(input.source)previous[input.source]={sample:samples.value[input.key],minimum:input.minimum}
  input.source=next
  samples.value[input.key]=previous[next]?.sample??''
  if(previous[next]?.minimum!==undefined)input.minimum=previous[next].minimum
  else delete input.minimum
  forgetInput(editor.value,input.key,true)
}
function addInput(){
  let n=2
  while(inputs.value.some(v=>v.key==='v'+n)) n++
  inputs.value.push({key:'v'+n,source:sources.value.find(s=>!inputs.value.some(v=>v.source===s.code))?.code??''})
}
function addRecipient(){
  recipients.value.push({id:Math.max(0,...recipients.value.map(p=>p.id))+1,rank:1,weight:'1'})
}
function removeInput(i:number){
  const used=(expr:Expression):boolean=>expr.input===inputs.value[i].key || !!expr.branches?.some(b=>used(b.calculation)) || !!(expr.left && used(expr.left)) || !!(expr.right && used(expr.right))
  if(used(config.value.calculation)){editError.value='当前公式仍在使用该指标，请先调整公式。';return}
  const [v]=inputs.value.splice(i,1)
  if(v){
    delete samples.value[v.key]
    delete inputHistory.value[v.key]
    forgetInput(editor.value,v.key,false)
  }
}
async function act(action:'trial'|'save'|'publish'){
  if(busy.value)return
  if(action==='trial'){
    const missing=inputs.value.find(v=>!v.source || !samples.value[v.key]?.trim())
    if(missing){editError.value='请为指标 '+missing.key+' 选择来源并填写样例值。';return}
  }
  if(rank.value && (!/^[1-9][0-9]*$/.test(rank.value) || !Number.isSafeInteger(Number(rank.value)))){
    editError.value='可领取名次须为正整数。';return
  }
  busy.value=true;editError.value=''
  try {
    if(action==='trial'){
      trial.value=await request<Trial>(endpoint+'trial/','POST',{project_id:project.value,configuration:config.value,sample_inputs:samples.value,recipients:recipients.value.map(p=>({...p,rank:p.rank || null}))})
      return
    }
    const row=action==='save'
      ? await request<Row>(endpoint,'POST',{...document.value,...(current.value?{id:current.value.id,revision:current.value.revision}:{})})
      : await request<Row>(endpoint+current.value!.id+'/publish/','POST',{project_id:project.value,revision:current.value!.revision})
    open(row);rows.value=[row,...rows.value.filter(r=>r.id!==row.id)]
    message.success(action==='save'?'已保存草稿':'已发布方案')
  }catch(err){editError.value=errorMessage(err)}
  finally{busy.value=false}
}
</script>
<template>
<section v-if="visible" class="panel custom-rules" aria-label="自定义提成方案">
 <div class="heading"><h2>自定义提成方案</h2><a-button v-if="canEdit" @click="open()">新建自定义方案</a-button></div>
 <label>适用项目<select v-model="project" aria-label="适用项目"><option :value="undefined" disabled>选择项目</option><option v-for="p in projectOptions" :key="p.id" :value="p.id">{{ p.name }} · {{ p.project_code??('#'+p.id) }}</option></select></label>
 <div v-if="canEdit && copyOptions.length" class="source-row"><label>从简单方案复制<select v-model="simpleId" aria-label="从简单方案复制"><option :value="undefined" disabled>选择原方案</option><option v-for="s in copyOptions" :key="s.id" :value="s.id">{{ s.plan_name }} · #{{ s.id }}</option></select></label><a-button :disabled="!simpleId" @click="copySimple">复制简单方案</a-button></div>
 <a-alert v-if="issue" type="error" role="alert" :message="issue"><template #action><a-button @click="project?load():projects()">重试</a-button></template></a-alert>
 <p v-if="loading" role="status">正在读取项目方案…</p><p v-else-if="project && !rows.length && !issue">该项目暂无自定义方案。</p>
 <article v-for="row in rows" :key="row.id"><div><strong>{{ row.name }}</strong><p>{{ display('role_code',row.role_code) }} · {{ row.effective_month.slice(0,7) }} 起 · {{ row.status==='PUBLISHED'?'已发布':'草稿' }} · 修订 {{ row.revision }}</p></div>
 <a-space wrap><a-button @click="open(row)">{{ row.status==='DRAFT' && canEdit?'编辑草稿':'查看方案' }}</a-button><a-button v-if="canEdit" @click="open(row,true)">复制为草稿</a-button></a-space></article>
</section>
<a-modal v-if="editing" open :title="current ? name : '新建自定义方案'" :width="800" :mask-closable="false" :keyboard="!busy" :closable="!busy" @cancel="close">
 <section class="commission-editor">
 <p>{{ projectOptions.find(p=>p.id===project)?.name }} · {{ isPublished?'已发布':current?'草稿':'新草稿' }}</p>
 <p v-if="legacy">{{ legacy }}</p>
 <fieldset :disabled="busy || isPublished || !canEdit">
 <legend>适用范围</legend><div class="fields"><label>方案名称<input v-model="name" maxlength="128"></label><label>项目角色<select v-model="role" aria-label="项目角色"><option value="" disabled>选择角色</option><option v-for="r in roles" :key="r" :value="r">{{ display('role_code',r) }}</option></select></label><label>生效月份<input v-model="month" type="month"></label></div>
 </fieldset>
 <fieldset :disabled="busy || isPublished || !canEdit"><legend>取数与样例</legend>
 <div v-for="(v,i) in inputs" :key="v.key" class="source-row"><label>取数对象和指标 · {{ v.key }}<select :value="v.source" :aria-label="'取数对象和指标 · '+v.key" @change="changeSource(v,($event.target as HTMLSelectElement).value)">
 <option value="" disabled>选择取数对象和指标</option><option v-for="s in sources" :key="s.code" :value="s.code" :disabled="inputs.some(other=>other.key!==v.key && other.source===s.code)">{{ s.label }}{{ s.available?'':'（仅试算）' }}</option></select></label>
 <label>样例值 · {{ v.key }}<input v-model="samples[v.key]" inputmode="decimal" autocomplete="off" :placeholder="precisionHint(v.source)"></label>
 <label>适用下限 · {{ v.key }}（可选）<input v-model="v.minimum" inputmode="decimal" placeholder="不限"></label>
 <a-button v-if="inputs.length>1 && !isPublished && canEdit" :disabled="busy" @click="removeInput(i)">移除指标</a-button></div>
 <a-button v-if="!isPublished && canEdit" :disabled="busy || inputs.length>=sources.length" @click="addInput">添加指标</a-button></fieldset>
 <fieldset :disabled="busy || isPublished || !canEdit"><legend>计算与分配</legend>
 <CommissionFormula :editor="editor" :inputs="variables"/>
 <label>分配方式<select v-model="mode" aria-label="分配方式"><option value="" disabled>选择分配方式</option><option value="INDEPENDENT">按人独立计提</option><option value="EQUAL">共享池等额分配</option><option value="WEIGHTED">共享池按权重分配（仅试算）</option></select></label>
 </fieldset>
 <fieldset :disabled="busy || isPublished || !canEdit"><legend>试算名单与领取资格</legend>
 <label>可领取名次（留空表示全员）<input v-model="rank" inputmode="numeric" pattern="[1-9][0-9]*"></label>
 <p v-if="publishIssue" role="status">{{ publishIssue }}</p>
 <div v-for="(p,i) in recipients" :key="p.id" class="source-row"><span>样例人员 #{{ p.id }}</span>
 <label>样例名次<input v-model.number="p.rank" type="number" min="1" step="1"></label>
 <label v-if="mode==='WEIGHTED'">分配权重<input v-model="p.weight" inputmode="decimal"></label>
 <a-button v-if="!isPublished && canEdit && recipients.length>1" :disabled="busy" @click="recipients.splice(i,1)">移除此人</a-button></div>
 <a-button v-if="!isPublished && canEdit" :disabled="busy || recipients.length>=200" @click="addRecipient">增加试算人员</a-button></fieldset>
 <a-alert v-if="editError" type="error" role="alert" :message="editError"/>
 <section v-if="trial" aria-label="试算结果" class="preview"><strong>{{ trialAmountLabel }} {{ trial.amount }} 元</strong>
 <div v-for="(d,i) in trial.details" :key="i"><p v-if="d.rule">命中规则 {{ d.rule }}</p><p v-for="(b,n) in d.bands" :key="n">第 {{ n+1 }} 段 · 基数 {{ b.base }} · 费率 {{ b.rate }} · 金额 {{ b.amount }} 元</p></div>
 <p>领取人数 {{ trial.recipient_count }} 人 · 合计 {{ trial.total }} 元</p><ul><li v-for="p in trial.shares" :key="p.id">样例人员 #{{ p.id }} · {{ p.amount }} 元<span v-if="rank || inputs.some(v=>v.source==='RANK')"> · 名次 {{ recipients.find(r=>r.id===p.id)?.rank }}</span></li></ul></section>
 </section>
 <template #footer><a-space wrap><a-button :disabled="busy" @click="close">关闭</a-button><a-button :disabled="busy" @click="act('trial')">试算金额</a-button>
 <template v-if="!isPublished && canEdit"><a-button :disabled="busy || !name.trim() || !month || !role" @click="act('save')">保存草稿</a-button>
 <a-popconfirm v-if="current" title="发布此版本并按所选月份生效？" ok-text="确认发布" cancel-text="返回" :disabled="busy || dirty || !canPublish" @confirm="act('publish')"><a-button type="primary" :disabled="busy || dirty || !canPublish">发布版本</a-button></a-popconfirm></template></a-space></template>
</a-modal>
<a-modal :open="discard" title="放弃未保存的修改？" ok-text="放弃修改" cancel-text="继续编辑" @ok="editing=false;discard=false" @cancel="discard=false"/>
</template>
<style scoped>
.custom-rules{padding:16px 20px;margin-bottom:16px}.heading,.custom-rules article,.source-row,.fields{display:flex;align-items:end;flex-wrap:wrap;gap:12px}.heading,.custom-rules article{align-items:center;justify-content:space-between}.custom-rules article{border-top:1px solid var(--line);padding:12px 0}.custom-rules h2{font-size:17px;margin:0 0 8px}.custom-rules p,.commission-editor p{color:var(--muted);margin:6px 0}.custom-rules label,.commission-editor :deep(label){display:grid;gap:4px;min-width:0}.custom-rules label{max-width:360px}.custom-rules select,.commission-editor :deep(select),.commission-editor :deep(input:not([type=checkbox])){width:100%;min-height:36px;padding:4px 8px;border:1px solid var(--border-strong,#a6b2c3);border-radius:6px;background:var(--surface);font:inherit}.commission-editor,.commission-editor :deep(.formula){display:grid;gap:10px}.commission-editor :deep(fieldset){border:1px solid var(--line);border-radius:6px;margin:4px 0;padding:10px 12px;min-width:0}.commission-editor :deep(legend){width:auto;border:0;margin:0;font-size:14px;font-weight:600}.fields label,.source-row label{flex:1 1 150px}.source-row{margin:0 0 10px}.commission-editor :deep(.check){display:flex;align-items:center;gap:6px}.commission-editor :deep(.formula>button){justify-self:start}.preview{background:var(--primary-soft);padding:12px;border-radius:6px}
</style>
