<script setup lang="ts">
import { computed, onMounted, ref, watch } from 'vue'
import SchemeArchive from './SchemeArchive.vue'
import type { Page } from '../shared/types'
import { allPages, errorMessage, request } from './api'

type Values=Record<string,string>
type Field={key:string;label:string;unit:string;default:string;options:Values}
type Spec={code:string;name:string;terms:Field[];samples:Field[]}
type Row={id:number;kind:string;name:string;terms:Values;series:string;revision:number;current:boolean;can_archive?:boolean}
type Result={amount:string;shares:{label:string;amount:string}[]}
type Listing=Page<Row> & {catalog:Spec[];can_edit:boolean}
const endpoint='/api/hr/special-reward-templates/'
const specs=ref<Spec[]>([]), rows=ref<Row[]>([]), history=ref<Row[]>([]), current=ref<Row>()
const selected=ref(''), version=ref(''), kind=ref(''), name=ref(''), terms=ref<Values>({}), samples=ref<Values>({})
const canEdit=ref(false), loading=ref(true), working=ref(false), error=ref(''), saved=ref(''), result=ref<Result>()
const spec=computed(()=>specs.value.find(s=>s.code===kind.value))
const editable=computed(()=>canEdit.value && (!current.value || current.value.current))
const signature=computed(()=>JSON.stringify([name.value.trim(),kind.value,terms.value]))
const original=ref(''), requestKey=ref(''), dirty=computed(()=>signature.value!==original.value)
let ticket=0
function defaults(fields:Field[]){return Object.fromEntries(fields.map(f=>[f.key,f.default]))}
function fill(s:Spec,row?:Row){
  kind.value=s.code;current.value=row;version.value=String(row?.id??'')
  name.value=row?.name??s.name;terms.value=row ? {...row.terms} : defaults(s.terms);samples.value=defaults(s.samples)
  original.value=signature.value;requestKey.value=crypto.randomUUID();result.value=undefined
}
async function load(){
  loading.value=true;error.value=''
  try{const p=await request<Listing>(endpoint+'?page_size=100');rows.value=await allPages(endpoint,p);specs.value=p.catalog;canEdit.value=p.can_edit}
  catch(e){error.value=errorMessage(e)}finally{loading.value=false}
}
onMounted(load)
async function select(value:string){
  const token=++ticket
  selected.value=value;error.value='';saved.value='';result.value=undefined;history.value=[];current.value=undefined;kind.value=''
  if(value.startsWith('new-')){
    const next=specs.value.find(s=>s.code===value.slice(4));if(next)fill(next)
    return
  }
  const row=rows.value.find(r=>String(r.id)===value)
  if(!row)return
  loading.value=true
  try{
    const p=await request<Listing>(endpoint+'?series='+encodeURIComponent(row.series)+'&page_size=100')
    const versions=await allPages(endpoint,p)
    if(token!==ticket)return
    history.value=versions;const latest=versions[0], next=specs.value.find(s=>s.code===latest?.kind)
    if(latest && next)fill(next,latest)
  }catch(e){if(token===ticket)error.value=errorMessage(e)}finally{if(token===ticket)loading.value=false}
}
async function removed(){
  await select('')
  await load()
}
function chooseVersion(id:string){
  const row=history.value.find(r=>String(r.id)===id)
  if(row && spec.value){saved.value='';error.value='';fill(spec.value,row)}
}
function visible(field:Field){
  if(field.key==='paid') return terms.value.payout==='cumulative'
  if(terms.value.method && ['base','fixed','rate'].includes(field.key)) return field.key==='fixed' ? terms.value.method==='fixed' : terms.value.method==='rate'
  return true
}
watch([signature,()=>JSON.stringify(samples.value)],()=>{result.value=undefined;saved.value='';error.value=''}, {flush:'sync'})
async function act(save:boolean){
  if(working.value || !spec.value)return
  working.value=true;error.value=''
  try{
    if(save){
      if(!editable.value || !name.value.trim())return
      const row=await request<Row>(endpoint,'POST',{name:name.value.trim(),kind:kind.value,terms:terms.value,
        request_key:requestKey.value,previous_id:current.value?.id??null})
      rows.value=[row,...rows.value.filter(r=>r.series!==row.series)]
      await select(String(row.id));saved.value='已保存第 '+row.revision+' 版'
    } else result.value=await request<Result>(endpoint+'trial/','POST',{kind:kind.value,terms:terms.value,samples:samples.value})
  }catch(e){error.value=errorMessage(e)}finally{working.value=false}
}
</script>
<template>
<section class="panel reward" aria-label="部门专项绩效">
  <header class="reward-heading"><h2>部门奖金与奖扣</h2><p>按招聘进度、财务奖励池或固定金额设置规则。这里保存版本并试算，发薪时另行确认个人奖扣。</p></header>
  <div v-if="specs.length" class="reward-types"><button v-for="s in specs" :key="s.code" type="button" :aria-pressed="selected==='new-'+s.code" :disabled="working || loading" @click="select('new-'+s.code)">{{s.name}}</button></div>
  <div class="picker">
    <label v-if="rows.length">已保存的专项方案<select aria-label="专项方案" :value="selected" :disabled="loading || working" @change="select(($event.target as HTMLSelectElement).value)">
      <option disabled value="">选择已保存的版本</option>
      <optgroup v-if="rows.length" label="已保存方案"><option v-for="r in rows" :key="r.id" :value="String(r.id)">{{r.name}} · #{{r.id}}</option></optgroup>

    </select></label>
    <label v-if="history.length">查看版本<select aria-label="查看版本" :value="version" :disabled="working" @change="chooseVersion(($event.target as HTMLSelectElement).value)">
      <option v-for="r in history" :key="r.id" :value="String(r.id)">第 {{r.revision}} 版{{r.current?' · 当前':''}}</option>
    </select></label>
  </div>
  <p v-if="loading" role="status">正在读取专项方案…</p>
  <a-alert v-if="error" type="error" role="alert" :message="error"><template v-if="!spec" #action><a-button @click="selected?select(selected):load()">重试</a-button></template></a-alert>
  <div v-if="spec && !loading" class="work">
    <section><h2>{{spec.name}}</h2>
      <p v-if="current && editable" class="hint">直接修改下方内容，保存为新版本。旧版本仍可查阅。</p>
      <p v-else-if="current && !current.current" class="hint">历史版本仅供查阅，切回当前版本后可继续编辑。</p>
      <fieldset :disabled="working || !editable"><label>方案名称<input v-model="name" maxlength="128"></label>
        <template v-for="f in spec.terms" :key="f.key"><label v-if="visible(f)">{{f.label}}{{Object.keys(f.options).length?'':'（'+f.unit+'）'}}
          <select v-if="Object.keys(f.options).length" v-model="terms[f.key]"><option v-for="(label,key) in f.options" :key="key" :value="key">{{label}}</option></select>
          <input v-else v-model="terms[f.key]" inputmode="decimal">
        </label></template>
      </fieldset>
      <a-button v-if="editable" type="primary" :disabled="working || !name.trim() || (!!current && !dirty)" @click="act(true)">{{current?'保存新版本':'保存专项方案'}}</a-button>
      <SchemeArchive v-if="editable && current?.can_archive" family="special-reward-templates"
        :id="current.id" :name="current.name" :revision="current.revision" :disabled="working" @removed="removed" />
      <p v-if="saved" role="status">{{saved}}</p>
    </section>
    <section><h2>样例试算</h2><p class="hint">样例用于核对方案。发薪采用另行确认的个人来源记录。</p>
      <fieldset :disabled="working"><template v-for="f in spec.samples" :key="f.key"><label v-if="visible(f)">{{f.label}}{{Object.keys(f.options).length?'':'（'+f.unit+'）'}}
        <select v-if="Object.keys(f.options).length" v-model="samples[f.key]"><option v-for="(label,key) in f.options" :key="key" :value="key">{{label}}</option></select>
        <input v-else v-model="samples[f.key]" inputmode="decimal">
      </label></template></fieldset>
      <a-button :disabled="working" @click="act(false)">试算专项金额</a-button>
      <div v-if="result" class="total" role="status"><div>本次试算 <strong>{{result.amount}} 元</strong></div>
        <p v-for="s in result.shares" :key="s.label">{{s.label}} {{s.amount}} 元</p></div>
    </section>
  </div>
</section>
</template>
<style scoped>
.reward-heading p{margin:0;color:var(--muted)}.reward-types{display:flex;gap:var(--space-2);flex-wrap:wrap;margin:var(--space-4) 0}
.reward-types button{border:1px solid var(--line);background:var(--surface);color:var(--ink);border-radius:var(--radius-sm);padding:var(--space-2) var(--space-3);cursor:pointer;font:inherit}
.reward-types button[aria-pressed=true],.reward-types button:hover{color:var(--primary);border-color:var(--primary);background:var(--el-color-primary-light-9)}

.reward{padding:20px}.picker,.work,fieldset{display:grid;gap:16px;align-items:start}.picker{grid-template-columns:minmax(200px,360px) minmax(120px,190px)}.work{grid-template-columns:minmax(0,3fr) minmax(230px,2fr);gap:32px;margin-top:24px;border-top:1px solid var(--line);padding-top:20px}
.work section{min-width:0}.work section+section{border-left:1px solid var(--line);padding-left:24px}.reward label{display:grid;gap:4px;min-width:0}.reward h2{font-size:17px;margin:0 0 12px}.hint{color:var(--muted);margin:0 0 12px}
.work section:first-child fieldset>label:first-child{grid-column:1/-1}
.reward input,.reward select{font:inherit;width:100%;min-width:0;height:36px;padding:4px 9px;border:1px solid #a6b2c3;border-radius:7px;background:var(--surface);color:var(--ink)}fieldset{border:0;padding:0;margin:0 0 16px;grid-template-columns:repeat(auto-fit,minmax(150px,1fr))}.total{margin-top:16px;border-top:1px solid var(--line);padding-top:12px}.total strong{font-size:20px;font-variant-numeric:tabular-nums}.total p{margin:4px 0}
@media(max-width:700px){.reward{padding:16px}.picker,.work{grid-template-columns:1fr}.work section+section{border-left:0;border-top:1px solid var(--line);padding:16px 0 0}.reward input,.reward select,.reward button{min-height:44px}}
</style>
