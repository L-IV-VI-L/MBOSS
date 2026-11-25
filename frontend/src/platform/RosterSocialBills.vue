<script setup lang="ts">
/** 按员工和账单月查看社保来源。确认前核对真实账单分项、个人合计和单位合计。 */
import { ref, onUnmounted } from 'vue'
import { request, errorMessage } from './api'

const props=defineProps<{assignment:number;employee:string;lastDay?:string}>()
type Bill={id:number;version:number;status:string;reason:string|null;reference:string|null;contribution_base:string|null;
  personal:string|null;employer:string|null;can_confirm:boolean;items:{insurance:string;payer:string;amount:string}[]}
const visible=ref(false), busy=ref(false), error=ref(''), month=ref(''), result=ref<{count:number;results:Bill[]}>()
const selected=ref<Bill>(), page=ref(1)
let generation=0
const base=()=>'/api/hr/employees/'+props.assignment+'/social-bills/'
function close(){++generation;visible.value=false;result.value=undefined;selected.value=undefined;error.value='';busy.value=false}
onUnmounted(close)
async function load(n=1) {
  const token=++generation
  result.value=undefined;selected.value=undefined;error.value='';page.value=n
  if(!month.value){busy.value=false;return}
  busy.value=true
  try{
    const data=await request<{count:number;results:Bill[]}>(base()+'?month='+month.value+'&page_size=5&page='+n)
    if(token===generation) result.value=data
  }catch(err){if(token===generation)error.value=errorMessage(err)}
  finally{if(token===generation)busy.value=false}
}
function open(){
  const parts=new Intl.DateTimeFormat('sv-SE',{timeZone:'Asia/Shanghai',year:'numeric',month:'2-digit'}).format(new Date())
  const lastMonth=props.lastDay?.slice(0,7)
  month.value=lastMonth && /^\d{4}-\d{2}$/.test(lastMonth) && lastMonth<parts ? lastMonth : parts
  visible.value=true;void load()
}
async function confirm(){
  if(!selected.value||busy.value)return
  busy.value=true;error.value=''
  try{await request(base()+selected.value.id+'/confirm/','POST',{});await load(page.value)}
  catch(err){result.value=undefined;selected.value=undefined;error.value=errorMessage(err)}
  finally{busy.value=false}
}
const money=(amount:string|null)=>amount===null?'未登记':amount+' 元'
</script>
<template>
  <a-button @click="open">查看社保账单</a-button>
  <a-modal :open="visible" :title="employee+' · 社保账单'" :width="660" :mask-closable="false" :closable="!busy" @cancel="close">
    <label>账单所属月 <input type="month" v-model="month" :disabled="busy || !!selected" @change="load()" /></label>
    <p v-if="busy" role="status">正在处理…</p>
    <a-alert v-if="error" type="error" show-icon :message="error" role="alert"/>
    <p v-if="result && !result.count">该月没有已登记的账单。</p>
    <article v-for="bill in selected?[selected]:(result?.results??[])" :key="bill.id">
      <h3>版本 {{bill.version}} · {{bill.status==='CONFIRMED'?'已确认':bill.status==='DRAFT'?'草稿':'待补全'}}</h3>
      <dl><dt>账单依据</dt><dd>{{bill.reference??'未登记'}}</dd><dt>缴费基数</dt><dd>{{money(bill.contribution_base)}}</dd>
        <dt>个人合计</dt><dd>{{money(bill.personal)}}</dd><dt>单位合计</dt><dd>{{money(bill.employer)}}</dd>
        <template v-if="bill.reason"><dt>更正原因</dt><dd>{{bill.reason}}</dd></template></dl>
      <details :open="!!selected" v-if="bill.items.length"><summary>查看账单分项</summary>
        <dl><template v-for="item in bill.items" :key="item.payer+item.insurance">
          <dt>{{item.payer}} · {{item.insurance}}</dt><dd>{{money(item.amount)}}</dd></template></dl></details>
      <a-button v-if="bill.can_confirm && !selected" @click="selected=bill">核对并确认</a-button>
    </article>
    <a-pagination v-if="result && result.count>5 && !selected" :current="page" :total="result.count" :page-size="5" :show-size-changer="false" @change="load"/>
    <template #footer>
      <a-button :disabled="busy" @click="selected ? selected=undefined : close()">{{selected?'返回':'关闭'}}</a-button>
      <a-button v-if="selected" type="primary" :loading="busy" @click="confirm">确认账单</a-button>
    </template>
  </a-modal>
</template>
<style scoped>
article{margin:14px 0;padding:12px 0;border-top:1px solid var(--line)}h3{margin:0}
dl{display:grid;grid-template-columns:auto 1fr;gap:5px 16px}dd{margin:0;overflow-wrap:anywhere;font-variant-numeric:tabular-nums}
summary{cursor:pointer;margin-bottom:8px}
</style>
