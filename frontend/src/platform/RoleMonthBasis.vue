<script setup lang="ts">
/** 项目经理核对本人业绩、实播时长，或将一笔确认结款拆给当月项目成员。 */
import { computed, ref, watch } from 'vue'
import { ApiError,errorMessage,request } from './api'
import { display } from './businessResources'
const props=defineProps<{projectId:number; roles:string[]}>()
const now=new Date()
const month=ref(now.getFullYear()+'-'+String(now.getMonth()+1).padStart(2,'0'))
const role=ref(props.roles.includes('HOST')?'HOST':props.roles[0]||'HOST'),kind=ref('SETTLEMENT'),source=ref('')
type Person={employee:number;name?:string;seconds?:number;gsv?:string|null;amount?:string|null;issue:string;
  members:number[];participants?:number[];attributions?:number[];duty?:number[]}
type Sheet={rows?:Person[];settlements:{id:number;label:string}[];version?:string;revision?:number;note?:string;settlement_amount?:string;other_allocated?:string|null;writable:boolean}
const sheet=ref<Sheet>(),amounts=ref<Record<string,string>>({}),note=ref(''),loading=ref(false),saving=ref(false),error=ref(''),notice=ref('')
let sequence=0
const path=computed(()=>'/api/pm/projects/'+props.projectId+'/role-month-basis/')
function cents(value:string) {
  if(!/^\d+(\.\d{1,2})?$/.test(value))return undefined
  const [yuan, jiao='']=value.split('.')
  return BigInt(yuan)*100n+BigInt(jiao.padEnd(2,'0'))
}
const remaining=computed(()=>{
  const data=sheet.value
  if (!data?.settlement_amount || data.other_allocated==null)return undefined
  const applied=Object.values(amounts.value).filter(v=>v.trim()!=='').map(cents)
  if(applied.some(v=>v===undefined))return undefined
  const balance=cents(data.settlement_amount)!-cents(data.other_allocated)!-applied.reduce<bigint>((a,v)=>a+v!,0n)
  const magnitude=balance<0n?-balance:balance
  return (balance<0n?'-':'')+String(magnitude/100n)+'.'+String(magnitude%100n).padStart(2,'0')
})
async function load(){
  const token=++sequence
  sheet.value=undefined;error.value='';amounts.value={};note.value='';loading.value=true
  if(!month.value || !role.value){loading.value=false;return}
  const q=new URLSearchParams({period_month:month.value,role_code:role.value,kind:kind.value})
  if(kind.value==='SETTLEMENT' && source.value)q.set('settlement_id',source.value)
  try{
    const result=await request<Sheet>(path.value+'?'+q)
    if(token!==sequence)return
    sheet.value=result;note.value=result.note??''
    for(const row of result.rows??[])if(row.amount!=null)amounts.value[row.employee]=row.amount
  }catch(e){if(token===sequence)error.value=errorMessage(e)}
  finally{if(token===sequence)loading.value=false}
}
watch([month,role,kind,()=>props.projectId],()=>{source.value='';notice.value='';void load()},{immediate:true})
watch(source,()=>{notice.value='';void load()})
const ready=computed(()=>sheet.value?.writable && sheet.value.version && sheet.value.rows?.length &&
  !sheet.value.rows.some(r=>r.issue) && !!note.value.trim() && !loading.value && !saving.value)
async function confirm(){
  if(!ready.value)return
  saving.value=true;error.value='';notice.value=''
  try{
    const result=await request<{id:number;revision:number}>(path.value,'POST',{period_month:month.value,role_code:role.value,
      kind:kind.value,version:sheet.value!.version,note:note.value,amounts:kind.value==='SETTLEMENT'?amounts.value:{},
      ...(kind.value==='SETTLEMENT'?{settlement_id:Number(source.value)}:{})})
    await load();notice.value='已确认归属单 #'+result.id+'，第 '+result.revision+' 版'
  }catch(e){error.value=e instanceof ApiError && e.status===400?'请核对人员和金额、确认说明及最新原单。合计分配不得超过同笔项目结款。':errorMessage(e)}
  finally{saving.value=false}
}
</script>
<template><section class="role-basis" aria-label="月度业绩归属">
  <div class="basis-fields"><label>业务月份<input v-model="month" type="month" :disabled="saving" /></label>
    <label>项目角色<select v-model="role" :disabled="saving"><option v-for="r in roles.length?roles:[role]" :value="r" :key="r">{{display('role_code',r)}}</option></select></label>
    <label>核对依据<select v-model="kind" :disabled="saving"><option value="SETTLEMENT">个人结款归属</option><option value="HOURS">共享池实播时长</option><option value="RANK">个人 GSV 排名</option></select></label>
    <label v-if="kind==='SETTLEMENT'">财务确认结算<select v-model="source" :disabled="loading||saving"><option value="">选择结算单</option>
      <option v-for="s in sheet?.settlements" :key="s.id" :value="String(s.id)">{{s.label}}</option></select></label>
  </div>
  <p v-if="loading" role="status">正在读取当月原单…</p><a-alert v-if="error" :message="error" type="error" show-icon />
  <p v-if="notice" role="status">{{notice}}</p>
  <template v-if="sheet?.rows">
    <p v-if="sheet.settlement_amount">该结算确认金额 {{sheet.settlement_amount}} 元。<span v-if="remaining!=null">按当前填写，本单待归属余额 {{remaining}} 元。</span>未分清的个人金额留空。</p>
    <p v-if="sheet.revision">最近确认版本 {{sheet.revision}}</p>
    <div class="basis-table"><table><thead><tr><th>员工</th><th>{{kind==='SETTLEMENT'?'个人结款（元）':kind==='RANK'?'确认 GSV（元）':'实播时长'}}</th><th>原单依据</th></tr></thead>
      <tbody><tr v-for="r in sheet.rows" :key="r.employee"><td>{{r.name||'员工 #'+r.employee}}</td>
        <td><input v-if="kind==='SETTLEMENT'" v-model="amounts[r.employee]" :aria-label="'个人结款 '+(r.name||r.employee)" inputmode="decimal" maxlength="22" placeholder="待归属" :disabled="!sheet.writable||saving"/>
          <span v-else-if="kind==='RANK'">{{r.gsv??'待核对'}}</span><span v-else-if="r.seconds==null">待核对</span><span v-else>{{Math.floor(r.seconds/3600)}} 小时 {{Math.floor((r.seconds%3600)/60)}} 分 {{r.seconds%60}} 秒</span></td>
        <td>{{r.issue||('成员 #'+r.members.join('、'))}}<span v-if="r.participants?.length"> · 参与段 #{{r.participants.join('、')}}</span>
          <span v-if="r.attributions?.length"> · 归因 #{{r.attributions.join('、')}}</span><span v-if="r.duty?.length"> · 交接核准 #{{r.duty.join('、')}}</span></td></tr></tbody></table></div>
    <p v-if="!sheet.rows.length">该月没有此角色的已确认成员。</p>
    <label>确认依据<textarea v-model="note" maxlength="500" :disabled="!sheet.writable||saving" /></label>
    <a-button v-if="sheet.writable" type="primary" :disabled="!ready" :loading="saving" @click="confirm">确认月度归属</a-button>
  </template>
</section></template>
<style scoped>
.role-basis{display:grid;gap:12px}.basis-fields{display:flex;gap:12px;flex-wrap:wrap}.role-basis label{display:grid;gap:4px}
.basis-table{overflow:auto}.basis-table table{width:100%;border-collapse:collapse}.basis-table th,.basis-table td{text-align:left;padding:8px;border-bottom:1px solid var(--line)}.basis-table input{width:9em}.role-basis p{margin:0}.role-basis button{justify-self:start}
</style>
