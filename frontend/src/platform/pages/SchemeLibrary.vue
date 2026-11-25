<script setup lang="ts">
/** HR 独立创建规则，已保存的方案可以随后关联多个项目。 */
import { computed,onMounted,ref } from 'vue'
import { message } from 'ant-design-vue'
import { allPages,errorMessage,request } from '../api'
import { session } from '../session'
import SchemeBinding from '../SchemeBinding.vue'
type Row={id:number;plan_name:string;basis:string;rule?:{kind:string;rates?:string[];rate?:string;position_id?:number}|string;manual_adjustment?:boolean}
type Place={id:number;name:string;is_active?:boolean}
const endpoint='/api/hr/performance-schemes/'
const bases:Record<string,string>={GSV:'GSV',NET_SETTLEMENT:'净结款',NET_PROFIT:'净利润'}
const kinds:Record<string,string>={RANK:'同项目主播 GSV 排名',EQUAL:'平分佣金',POSITION:'按岗位自定义佣金'}
const canSee=(code:string)=>session.menus.some(m=>m.code===code+'.menu.manage')
const rows=ref<Row[]>([]), projects=ref<Place[]>([]),positions=ref<Place[]>([])
const loadingProjects=ref(false)
const creating=ref(false),binding=ref<Row>(),projectId=ref<number>(),positionId=ref<number>()
const name=ref(''),basis=ref('GSV'),kind=ref('RANK'),rates=ref(['']),rate=ref(''),manual=ref(false)
const saveKey=ref('')
const loading=ref(false),saving=ref(false),canCreate=ref(false),error=ref(''),dialogError=ref('')
const numbersOk=computed(()=> (kind.value==='RANK'?rates.value:[rate.value]).every(v=>/^(?:0|[1-9]\d{0,2})(?:\.\d{1,4})?$/.test(v) && Number(v)<=100))
function ruleText(row:Row){
  const r=row.rule
  if(!r || typeof r==='string')return r || '—'
  if(r.kind==='RANK')return (r.rates??[]).map((p,i)=>'第 '+(i+1)+' 名 '+p+'%').join('，')
  return (r.kind==='POSITION' ? (positions.value.find(p=>p.id===r.position_id)?.name || '岗位 #'+r.position_id) : '全员平分')+' · '+r.rate+'%'
}
async function load(){
  loading.value=true;error.value='';canCreate.value=false
  try{
    const page=await request<{count:number;results:Row[];next:string|null;previous:string|null;capabilities:{can_create:boolean;create_fields:string[]}}>(endpoint)
    rows.value=await allPages<Row>(endpoint,page)
    canCreate.value=page.capabilities.can_create && ['plan_name','basis','rule','manual_adjustment'].every(f=>page.capabilities.create_fields.includes(f))
  }catch(reason){rows.value=[];error.value=errorMessage(reason)}finally{loading.value=false}
}
async function loadPositions(){
  if(!canSee('hr.position')) return
  positions.value=await allPages<Place>('/api/hr/positions/')
}
async function openCreate(){
  saveKey.value=crypto.randomUUID();dialogError.value='';name.value='';basis.value='GSV';kind.value='RANK';rates.value=[''];rate.value='';positionId.value=undefined;manual.value=false;creating.value=true
  try{await loadPositions()}catch(reason){dialogError.value=errorMessage(reason)}
}
async function save(){
  if(saving.value || !numbersOk.value)return
  saving.value=true;dialogError.value=''
  try{
    const rule=kind.value==='RANK'?{kind:kind.value,rates:rates.value}:{kind:kind.value,rate:rate.value,...(kind.value==='POSITION'?{position_id:positionId.value}:{})}
    await request(endpoint,'POST',{plan_name:name.value.trim(),basis:basis.value,rule,manual_adjustment:manual.value},saveKey.value)
    creating.value=false;message.success('已创建绩效方案');await load()
  }catch(reason){dialogError.value=errorMessage(reason)}finally{saving.value=false}
}
async function bind(row:Row){
  loadingProjects.value=true;projectId.value=undefined;projects.value=[];dialogError.value='';binding.value=row
  try{projects.value=(await allPages<Place>('/api/pm/projects/')).filter(p=>Number.isSafeInteger(p.id) && p.name)}
  catch(reason){dialogError.value=errorMessage(reason)} finally{loadingProjects.value=false}
}
onMounted(async()=>{
  await load()
  if(rows.value.some(s=>typeof s.rule==='object' && s.rule.kind==='POSITION')){
    try{await loadPositions()}catch(reason){error.value=errorMessage(reason)}
  }
})
</script>
<template>
  <header class="page-heading"><h1>绩效方案</h1><a-button v-if="canCreate" type="primary" @click="openCreate">创建绩效方案</a-button></header>
  <a-alert v-if="error" type="error" :message="error" role="alert" show-icon><template #action><a-button @click="load">重试</a-button></template></a-alert>
  <section class="panel library" aria-label="方案库"><p v-if="loading" role="status">正在读取方案…</p><p v-else-if="!rows.length && !error">暂无绩效方案</p>
    <article v-for="s in rows" :key="s.id"><div><h2>{{ s.plan_name || '绩效方案' }}</h2><p>{{ bases[s.basis] || '—' }} · {{ typeof s.rule==='object' ? kinds[s.rule.kind] : '—' }}</p>
      <p>{{ ruleText(s) }}<span v-if="s.manual_adjustment===true"> · 允许手工加减</span></p></div>
      <a-button v-if="canSee('pm.project') && s.id && typeof s.rule==='object'" @click="bind(s)">关联项目</a-button></article>
  </section>
  <a-modal :open="creating" title="创建绩效方案" :mask-closable="false" :closable="!saving" :keyboard="!saving" ok-text="保存方案" cancel-text="取消" :confirm-loading="saving"
    :ok-button-props="{disabled:!name.trim() || !numbersOk || (kind==='POSITION' && !positionId)}" :cancel-button-props="{disabled:saving}" @ok="save" @cancel="creating=false">
    <a-alert v-if="dialogError" type="error" :message="dialogError" role="alert"/>
    <fieldset class="scheme-form" :disabled="saving"><label>方案名称<input v-model="name" maxlength="128" /></label>
      <label>计算方式<select aria-label="计算方式" v-model="basis"><option v-for="(v,k) in bases" :key="k" :value="k">{{ v }}</option></select></label>
      <label>佣金分配规则<select aria-label="佣金分配规则" v-model="kind"><option v-for="(v,k) in kinds" :key="k" :value="k">{{ v }}</option></select></label>
      <template v-if="kind==='RANK'"><p>按同一项目内主播的 GSV 排名选取对应比例。</p>
        <label v-for="(_,i) in rates" :key="i">第 {{ i+1 }} 名佣金比例（%）<input v-model="rates[i]" inputmode="decimal" /></label>
        <div><a-button v-if="rates.length<100" @click="rates.push('')">增加名次</a-button> <a-button v-if="rates.length>1" @click="rates.pop()">移除末位</a-button></div>
      </template><template v-else><label v-if="kind==='POSITION'">适用岗位<select aria-label="适用岗位" v-model="positionId"><option :value="undefined" disabled>选择岗位</option><option v-for="p in positions.filter(p=>p.is_active!==false && p.name && Number.isSafeInteger(p.id))" :key="p.id" :value="p.id">{{ p.name }}</option></select></label>
        <label>佣金比例（%）<input v-model="rate" inputmode="decimal" /></label></template>
      <label class="toggle"><input v-model="manual" type="checkbox" />允许手工调整绩效（加减）</label>
    </fieldset>
  </a-modal>
  <a-modal :open="!!binding" :title="'关联项目 · '+(binding?.plan_name || '')" :footer="null" @cancel="binding=undefined">
    <a-alert v-if="dialogError" type="error" :message="dialogError" role="alert"/>
    <label class="project-select">项目<select aria-label="项目" v-model="projectId"><option :value="undefined" disabled>选择项目</option><option v-for="p in projects" :key="p.id" :value="p.id">{{ p.name }}</option></select></label>
    <p v-if="loadingProjects" role="status">正在读取项目…</p><p v-else-if="!projects.length && !dialogError">暂无可选择的项目。可以先保存方案，等项目建档后再关联。</p>
    <SchemeBinding v-if="projectId && binding" :key="projectId" :project-id="projectId" :scheme="binding"/>
  </a-modal>
</template>
<style scoped>
.library{padding:8px 20px}.library article{display:flex;align-items:center;justify-content:space-between;flex-wrap:wrap;gap:12px;padding:16px 0}.library article+article{border-top:1px solid var(--line)}
.library h2{font-size:17px;margin:0}.library p,.scheme-form p{margin:4px 0;color:var(--muted);overflow-wrap:anywhere}
.scheme-form{border:0;padding:0;margin:0;display:grid;gap:12px}.scheme-form label,.project-select{display:grid;gap:4px}.project-select{margin-bottom:16px}
.scheme-form input:not([type=checkbox]),.scheme-form select,.project-select select{font:inherit;width:100%;min-height:36px;padding:4px 8px;border:1px solid #a6b2c3;border-radius:8px;background:var(--surface)}
.scheme-form .toggle{display:flex;align-items:center;gap:8px}
</style>
