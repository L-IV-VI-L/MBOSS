<script setup lang="ts">
/** 先按原单主体、月份和科目看当前归类，再登记从该月生效的决定。 */
import { computed, onMounted, ref, watch } from 'vue'
import { errorMessage, request } from '../api'

interface Source {kind:string;group:string;label:string;default:string|null}
interface Version {id:number;effective_month:string;item_code:string|null;revision_no:number;reason?:string}
interface Selection {
  entity_name:string;source_key:string;period_month:string;item_code:string|null;expected_revision:number;adopted:Version|null
  history?:{count:number;results:Version[]}
}
const api='/api/finance/expense-mappings/'
const sources=ref<Record<string,Source>>({}), items=ref<Record<string,[string,string]>>({})
const canPublish=ref(false), catalogLoaded=ref(false), catalogError=ref('')
const entity=ref(''), kind=ref('manual'), major=ref(''), source=ref('')
const period=ref(new Intl.DateTimeFormat('sv-SE',{timeZone:'Asia/Shanghai',year:'numeric',month:'2-digit'}).format(new Date()))
const selected=ref<Selection>(), target=ref(''), reason=ref(''), error=ref(''), notice=ref(''), page=ref(1)
const loading=ref(false), saving=ref(false), editing=ref(false)
let sequence=0, key=''
const groups=computed(()=>[...new Set(Object.values(sources.value).filter(x=>x.kind===kind.value).map(x=>x.group))])
const options=computed(()=>Object.entries(sources.value).filter(([,x])=>x.kind===kind.value && x.group===major.value))
const itemGroups=computed(()=>[...new Set(Object.values(items.value).map(x=>x[0]))])
watch(groups,value=>{major.value=value[0]??''},{immediate:true})
watch(options,value=>{source.value=value[0]?.[0]??''},{immediate:true})
watch([entity,source,period],()=>{++sequence;selected.value=undefined;loading.value=false;editing.value=false;error.value='';notice.value=''})
function label(code:string|null) {
  if (!code) return '待归类'
  const pair=items.value[code]
  return pair ? [...new Set(pair)].join(' · ') : code
}
async function catalog() {
  catalogError.value=''
  try {
    const data=await request<{sources:Record<string,Source>;items:Record<string,[string,string]>;can_publish:boolean}>(api)
    sources.value=data.sources;items.value=data.items;canPublish.value=data.can_publish;catalogLoaded.value=true
  } catch(cause) {catalogError.value=errorMessage(cause)}
}
async function load(number=1) {
  const seq=++sequence
  loading.value=true;error.value='';editing.value=false;selected.value=undefined
  const params=new URLSearchParams({entity_name:entity.value.trim(),source_key:source.value,period_month:period.value,page:String(number),page_size:'10'})
  try {
    const data=await request<Selection>(api+'?'+params)
    if(seq===sequence){selected.value=data;page.value=number}
  } catch(cause){if(seq===sequence)error.value=errorMessage(cause)}
  finally {if(seq===sequence)loading.value=false}
}
function edit() {
  if (!selected.value) return
  // 同一表单重试沿用请求编号，局域网手机通过 HTTP 打开时也可生成。
  key=Array.from(crypto.getRandomValues(new Uint8Array(16)),byte=>byte.toString(16).padStart(2,'0')).join('')
  target.value=selected.value.item_code ?? '';reason.value='';error.value='';notice.value='';editing.value=true
}
async function save() {
  const current=selected.value
  if(!current || saving.value || !reason.value.trim()) return
  saving.value=true;error.value=''
  try {
    await request(api,'POST',{entity_name:current.entity_name,source_key:current.source_key,effective_month:current.period_month,
      item_code:target.value || null,reason:reason.value.trim(),expected_revision:current.expected_revision,request_key:key})
    await load();notice.value='已保存本次归类。'
  } catch(cause){error.value=errorMessage(cause)}
  finally {saving.value=false}
}
onMounted(catalog)
</script>
<template>
  <section class="mappings" aria-label="财务经营报表科目">
    <h1>经营报表科目</h1>
    <p v-if="catalogError" role="alert">{{catalogError}} <button type="button" @click="catalog">重试</button></p>
    <form v-if="catalogLoaded" class="panel lookup" aria-label="查询原科目归类" @submit.prevent="notice='';load()">
      <fieldset :disabled="saving">
        <label>凭据主体<input v-model="entity" maxlength="128" placeholder="填写费用原单上的主体名称" required></label>
        <label>所属月<input v-model="period" type="month" required></label>
        <label><span id="mapping-kind">原单类型</span><select v-model="kind" aria-labelledby="mapping-kind"><option value="manual">经营费用补录</option><option value="reimbursement">报销实付</option></select></label>
        <label v-if="kind==='reimbursement'"><span id="mapping-major">一级科目</span><select v-model="major" aria-labelledby="mapping-major"><option v-for="name in groups" :key="name">{{name}}</option></select></label>
        <label><span id="mapping-source">原科目</span><select v-model="source" aria-labelledby="mapping-source" required><option v-for="[id,item] in options" :key="id" :value="id">{{item.label}}</option></select></label>
        <button type="submit" class="query-action primary" :disabled="loading || !entity.trim()">查询归类</button>
      </fieldset>
    </form>
    <p v-if="loading" role="status">正在读取当月归类…</p><p v-if="error" role="alert">{{error}}</p><p v-if="notice" role="status">{{notice}}</p>
    <section v-if="selected" class="panel result" aria-label="当月采用的归类">
      <header><div><h2>{{selected.period_month}} 采用的报表项目</h2><strong>{{label(selected.item_code)}}</strong></div>
        <button v-if="canPublish && !editing" type="button" @click="edit">设置当月归类</button></header>
      <p v-if="selected.adopted">配置 #{{selected.adopted.id}} · 第 {{selected.adopted.revision_no}} 版，自 {{selected.adopted.effective_month}} 起生效。</p>
      <p v-else>{{selected.item_code ? '采用经营管理报表的默认科目。' : '该原科目尚无对应报表项目，需由财务选择。'}}</p>
      <form v-if="editing" class="edit" aria-label="设置报表归类" @submit.prevent="save">
        <label><span id="mapping-target">报表项目</span><select v-model="target" aria-labelledby="mapping-target" :disabled="saving">
          <option value="">待归类</option>
          <optgroup v-for="group in itemGroups" :key="group" :label="group">
            <option v-for="[id,pair] in Object.entries(items).filter(([,pair])=>pair[0]===group)" :key="id" :value="id">{{pair[1]}}</option>
          </optgroup>
        </select></label>
        <label>设置依据<textarea v-model="reason" :disabled="saving" maxlength="255" rows="2" required></textarea></label>
        <p>适用于 {{selected.entity_name}} 从 {{selected.period_month}} 起的同类原单，直至下一个生效版本。</p>
        <div><button class="primary" :disabled="saving || !reason.trim()">保存归类</button>
          <button type="button" :disabled="saving" @click="editing=false">取消</button></div>
      </form>
    </section>
    <section v-if="selected?.history?.count" class="panel result" aria-label="归类历史">
      <h2>归类历史</h2>
      <ol><li v-for="row in selected.history.results" :key="row.id">
        <strong>{{row.effective_month}} 起 · {{label(row.item_code)}}</strong>
        <span>配置 #{{row.id}} · 第 {{row.revision_no}} 版</span><p v-if="row.reason">{{row.reason}}</p>
      </li></ol>
      <div v-if="selected.history.count>10"><button :disabled="page<=1 || saving" @click="load(page-1)">上一页</button>
        <button :disabled="page*10>=selected.history.count || saving" @click="load(page+1)">下一页</button></div>
    </section>
  </section>
</template>
<style scoped>
.mappings{display:grid;gap:16px;max-width:1040px}.mappings h1,.mappings h2,.mappings p{margin:0}
.mappings h2{font-size:16px}.mappings fieldset{border:0;padding:0;margin:0;display:flex;flex-wrap:wrap;gap:12px;align-items:end}
.mappings label{display:grid;gap:5px;min-width:0}.mappings input,.mappings select,.mappings textarea,.mappings button{font:inherit;min-height:36px;border:1px solid var(--line);border-radius:6px;padding:5px 10px;background:var(--surface);color:inherit;max-width:100%}
.mappings button{cursor:pointer}.mappings button:disabled{opacity:.55;cursor:default}.mappings button.primary{background:var(--primary,#2563eb);color:white}
.lookup,.result{padding:18px}.result,.edit{display:grid;gap:12px}.result header{display:flex;align-items:start;justify-content:space-between;gap:12px}
.result header strong{font-size:20px;display:block;margin-top:6px}.result ol{margin:0;padding-left:20px}.result li{margin-bottom:8px;overflow-wrap:anywhere}
.result li span{display:block;color:var(--muted)}.edit{border-top:1px solid var(--line);padding-top:12px}.edit button+button{margin-left:8px}
@media(max-width:700px){.mappings fieldset{display:grid;grid-template-columns:repeat(2,minmax(0,1fr))}.mappings label:first-child{grid-column:1/-1}.mappings input,.mappings select,.mappings button{width:100%;min-width:0;min-height:44px}.result header{display:grid}.edit button+button{margin:6px 0 0}}
</style>
