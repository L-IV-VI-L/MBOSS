<script setup lang="ts">
/** 原流水、待认领余额和品牌到账分开展示，始终以服务端重新计算的金额为准。 */
import { onMounted, ref } from 'vue'
import { useRoute } from 'vue-router'
import { session } from '../session'
import { request, errorMessage, ApiError } from '../api'
import { formatDateTime } from '../../shared/dateTime'
import { formatDecimal } from '../../shared/decimal'

interface Option { id:number; label:string; balance?:string|null }
interface Page<T> { results:T[]; next:string|null; previous:string|null; count:number }
interface BankRow { id:number; bank_reference?:string; payer?:string; account_ref?:string; occurred_at?:string;
  amount?:string; remaining?:string; claimed?:string; can_claim:boolean; can_void?:boolean; voided?:boolean;
  parts?:{brand:string;receipt:string;amount:string;receipt_id:number}[] }
interface Department {id:number; name:string}
const url='/api/finance/bank-entries/'
const route=useRoute()
const now=()=>formatDateTime(new Date()).replace(' ','T')
const day=()=>now().slice(0,10)
const money=(value:unknown)=>formatDecimal(value,{grouping:true})
const rows=ref<BankRow[]>([]),departments=ref<Department[]>([]),total=ref(0),page=ref(1),status=ref('')
const busy=ref(false),loading=ref(false),error=ref(''),notice=ref(''),selected=ref<BankRow>(),mode=ref(''),dept=ref<number>()
const withdrawal=ref<BankRow>(), withdrawalReason=ref(''), withdrawalError=ref('')
let withdrawalKey=''
const blank=()=>({account_ref:'',bank_reference:'',payer:'',occurred_at:now().slice(0,16),amount:''})
const origin=ref(blank()),file=ref<File>(),projectSearch=ref(''),projectId=ref<number>(),arId=ref<number>()
const projects=ref<Option[]>([]),ars=ref<Option[]>([]),arSearch=ref(''),amount=ref(''),business=ref(''),period=ref(''),effective=ref('')
const projectPage=ref(1),arPage=ref(1),moreProjects=ref(false),moreAr=ref(false)
let formKey='',epoch=0,optionEpoch=0,loadEpoch=0
function message(e:unknown){return errorMessage(e)}
function fail(e:unknown){
  if(e instanceof ApiError && (e.status===401 || e.status===403)){rows.value=[];selected.value=undefined;mode.value='';projects.value=[];ars.value=[]}
  error.value=message(e)
}
async function load(n=1){
  const seq=++loadEpoch
  loading.value=true
  try{const data=await request<Page<BankRow>&{departments:Department[]}>(url+'?page='+n+'&page_size=20'+(status.value?'&status='+status.value:''))
    if(seq!==loadEpoch)return
    rows.value=data.results; departments.value=data.departments; total.value=data.count; page.value=n
  }catch(e){if(seq===loadEpoch)fail(e)}finally{if(seq===loadEpoch)loading.value=false}
}
function close(){epoch++;optionEpoch++;mode.value='';selected.value=undefined;error.value='';projects.value=[];ars.value=[]}
function start(importing=false){
  close();notice.value='';dept.value=departments.value[0]?.id;origin.value=blank();file.value=undefined;mode.value=importing?'import':'entry'
}
function pickFile(event:Event){file.value=(event.target as HTMLInputElement).files?.[0]}
function template(){
  const content='\ufeff收款账户,银行流水号,付款方,到账时间,到账金额\r\n'
  const link=document.createElement('a'),object=URL.createObjectURL(new Blob([content],{type:'text/csv;charset=utf-8'}))
  link.href=object;link.download='银行收款流水模板.csv';link.click();setTimeout(()=>URL.revokeObjectURL(object),1000)
}
async function save(){
  if(busy.value)return
  busy.value=true;error.value='';notice.value=''
  try{
    if(mode.value==='import' && (!file.value || file.value.size>750000))throw Error('请选择 750 KB 以内的 UTF-8 CSV 文件。')
    const body=mode.value==='import'?{department_id:dept.value,csv:await file.value!.text()}:
      {...origin.value,department_id:dept.value,occurred_at:origin.value.occurred_at+'+08:00'}
    const res=await request<{created:number;duplicates:number}>(url,'POST',body)
    close();notice.value='已登记 '+res.created+' 笔，重复流水 '+res.duplicates+' 笔。';await load()
  }catch(e){if(e instanceof ApiError && e.status===400)error.value='请核对流水号、金额和北京时间。同账户同流水号须与原记录完全一致。';else fail(e)}
  finally{busy.value=false}
}
async function inspect(row:BankRow){
  close();const seq=epoch;notice.value=''
  try{const detail=await request<BankRow>(url+row.id+'/');if(seq!==epoch)return
    selected.value=detail;mode.value='detail';resetClaim(detail)
    if(detail.can_claim)await options(false)
  }catch(e){if(seq===epoch)fail(e)}
}
function resetClaim(row:BankRow){
  projectId.value=undefined;arId.value=undefined;projectSearch.value='';arSearch.value=''
  amount.value=row.remaining??'';business.value=formatDateTime(row.occurred_at).slice(0,7);period.value=business.value;effective.value=day()
  formKey=crypto.randomUUID()
}
async function options(ar:boolean,n=1){
  const row=selected.value;if(!row)return
  const seq=++optionEpoch
  if(ar){arId.value=undefined;ars.value=[];moreAr.value=false}
  else{projectId.value=undefined;arId.value=undefined;projects.value=[];ars.value=[];moreProjects.value=false;moreAr.value=false}
  if(ar&&!projectId.value)return
  const query=new URLSearchParams({page:String(n),page_size:'25'})
  if(ar){query.set('project',String(projectId.value));query.set('ar_q',arSearch.value)}else query.set('q',projectSearch.value)
  try{const result=await request<Page<Option>>(url+row.id+'/claim/?'+query);if(seq!==optionEpoch)return
    if(ar){ars.value=result.results;moreAr.value=!!result.next;arPage.value=n}else{projects.value=result.results;moreProjects.value=!!result.next;projectPage.value=n}
  }catch(e){if(seq===optionEpoch)fail(e)}
}
async function claim(){
  if(!selected.value || !projectId.value || busy.value)return
  const id=selected.value.id;busy.value=true;error.value='';notice.value=''
  try{
    await request(url+id+'/claim/','POST',{request_key:formKey,project_id:projectId.value,amount:amount.value,
      business_period_month:business.value+'-01',settlement_period_month:period.value+'-01',
      ...(arId.value?{receivable_id:arId.value,effective_on:effective.value}:{})})
    const result=arId.value?'已认领并核销应收。':'已认领，可在正式应收中继续核销。'
    await inspect({id,can_claim:false});notice.value=result;await load(page.value)
  }catch(e){if(e instanceof ApiError && e.status===400)error.value='认领未提交。请核对流水剩余金额、应收余额、品牌及核销日期。';else fail(e)}
  finally{busy.value=false}
}
function openWithdrawal(row:BankRow){
  if(busy.value || !row.can_void)return
  withdrawalKey=crypto.randomUUID()
  withdrawalReason.value='';withdrawalError.value='';withdrawal.value=row
}
async function withdraw(){
  const row=withdrawal.value,reason=withdrawalReason.value.trim()
  if(!row || !reason || busy.value)return
  busy.value=true;withdrawalError.value='';notice.value=''
  try{
    // 保留请求标识供网络中断后重试，服务端在提交时复查认领及日终核对。
    await request(url+row.id+'/void_unclaimed/','POST',{request_key:withdrawalKey,correction_reason:reason})
    if(selected.value?.id===row.id)close()
    withdrawal.value=undefined;error.value=''
    notice.value='流水已撤销，可在“已撤销”中查看原记录。'
    await load(rows.value.length===1?Math.max(1,page.value-1):page.value)
  }catch(e){
    if(e instanceof ApiError && [401,403].includes(e.status)){
      withdrawal.value=undefined;fail(e)
    }else{
      withdrawalError.value=errorMessage(e,'撤销未完成。请刷新核对流水状态，已有认领或日终核对的流水不能撤销。')
    }
  }finally{busy.value=false}
}
function state(row:BankRow){
  if(row.voided)return '已撤销'
  if(!row.remaining || row.remaining==='***')return '—'
  if(Number(row.remaining)===0)return '已认领'
  if(row.claimed==='***'||row.claimed==null)return '待认领'
  return Number(row.claimed)>0?'部分认领':'待认领'
}
onMounted(async()=>{
  await load()
  const id=Number(route.query.entry)
  if(Number.isSafeInteger(id) && id>0)await inspect({id,can_claim:false})
})
</script>

<template>
<section class="bank-page">
<a-modal :open="!!withdrawal" title="撤销流水" ok-text="确认撤销" cancel-text="取消"
  :ok-button-props="{danger:true,disabled:!withdrawalReason.trim()}" :confirm-loading="busy"
  :mask-closable="false" :keyboard="!busy" :closable="!busy" :cancel-button-props="{disabled:busy}"
  @ok="withdraw" @cancel="withdrawal=undefined">
  <template v-if="withdrawal">
    <p class="bank-original">{{withdrawal.payer}} · <strong>{{money(withdrawal.amount)}} 元</strong><br>
      收款账户 {{withdrawal.account_ref}}<br>流水号 {{withdrawal.bank_reference}} · {{formatDateTime(withdrawal.occurred_at)}}</p>
    <p>撤销后保留原记录，不再计入待认领和日终收款。可用原流水号重新登记。</p>
    <label for="bank-void-reason">撤销原因</label>
    <a-textarea id="bank-void-reason" v-model:value="withdrawalReason" :maxlength="255" :rows="3" required
      :disabled="busy" placeholder="请说明误录情况，最多 255 个字符" />
    <p v-if="withdrawalError" role="alert" class="bank-error">{{withdrawalError}}</p>
  </template>
</a-modal>
<header class="bank-heading"><h1>银行流水认领</h1><div v-if="departments.length"><button @click="start(true)">导入 CSV</button><button class="primary" @click="start()">登记银行流水</button></div></header>
<p v-if="error" role="alert" class="bank-error">{{error}}</p><p v-if="notice" role="status" class="bank-success">{{notice}}</p>
<section v-if="mode==='entry'||mode==='import'" class="bank-panel">
<h2>{{mode==='import'?'导入银行流水':'登记银行流水'}}</h2>
<form @submit.prevent="save"><fieldset :disabled="busy" class="bank-form"><label>经办部门<select v-model="dept" required><option v-for="d in departments" :key="d.id" :value="d.id">{{d.name}}</option></select></label>
<template v-if="mode==='entry'"><label>收款账户<input v-model.trim="origin.account_ref" required maxlength="80" placeholder="银行账户或固定账户编码"></label><label>银行流水号<input v-model.trim="origin.bank_reference" required maxlength="100"></label>
<label>付款方<input v-model.trim="origin.payer" required maxlength="128"></label><label>到账时间（北京时间）<input v-model="origin.occurred_at" type="datetime-local" required></label>
<label>到账金额（元）<input v-model="origin.amount" inputmode="decimal" type="number" min="0.01" step="0.01" required></label></template>
<template v-else><label>流水文件<input type="file" accept=".csv,text/csv" required @change="pickFile"></label><button type="button" @click="template">下载空白模板</button><small>UTF-8 CSV，每次最多 500 行。到账时间示例 2026-12-01T09:30:00+08:00。</small></template>
<div class="bank-actions"><button class="primary" type="submit">{{mode==='import'?'导入流水':'保存流水'}}</button><button type="button" @click="close">取消</button></div>
</fieldset></form></section>
<section v-if="selected" class="bank-panel">
<header class="bank-heading"><div><h2>银行流水明细{{selected.voided?' · 已撤销':''}}</h2><small>{{selected.payer}} · {{selected.account_ref}} · {{selected.bank_reference}}</small></div><button :disabled="busy" @click="close">收起明细</button></header>
<div class="bank-totals"><div>到账金额（元）<b>{{money(selected.amount)}}</b></div><div>已认领（元）<b>{{money(selected.claimed)}}</b></div><div>待认领（元）<b>{{money(selected.remaining)}}</b></div></div>
<ul v-if="selected.parts?.length" class="bank-parts"><li v-for="part in selected.parts" :key="part.receipt_id"><strong>{{part.brand}}</strong>
<router-link v-if="session.menus.some(m=>m.code==='finance.receipt.menu.list')" :to="{path:'/finance/receipts',query:{view_original:part.receipt_id}}">到账凭证 {{part.receipt}}</router-link><span v-else>到账凭证 {{part.receipt}}</span><b>{{money(part.amount)}} 元</b></li></ul>
<form v-if="selected.can_claim" @submit.prevent="claim"><h3>按品牌认领</h3><fieldset class="bank-form" :disabled="busy">
<label>搜索品牌<input v-model="projectSearch" type="search" @input="options(false)"></label>
<label>品牌项目<select v-model="projectId" required @change="arSearch='';options(true)"><option :value="undefined" disabled>选择品牌</option><option v-for="p in projects" :key="p.id" :value="p.id">{{p.label}}</option></select></label>
<div v-if="moreProjects||projectPage>1" class="bank-actions"><button type="button" :disabled="projectPage<=1" @click="options(false,projectPage-1)">上一组品牌</button><button type="button" :disabled="!moreProjects" @click="options(false,projectPage+1)">下一组品牌</button></div>
<label>本次认领（元）<input v-model="amount" type="number" inputmode="decimal" min="0.01" step="0.01" :max="selected.remaining" required></label>
<label>业务月份<input v-model="business" type="month" required></label><label>结算月份<input v-model="period" type="month" required></label>
<label v-if="projectId">搜索应收单号<input type="search" v-model="arSearch" @input="options(true)"></label>
<label v-if="projectId">核销应收<select v-model="arId"><option :value="undefined">仅认领，稍后核销</option><option v-for="a in ars" :key="a.id" :value="a.id" :disabled="!Number(a.balance)">{{a.label}} · 余额 {{a.balance}} 元</option></select></label>
<div v-if="projectId&&(moreAr||arPage>1)" class="bank-actions"><button type="button" :disabled="arPage<=1" @click="options(true,arPage-1)">上一组应收</button><button type="button" :disabled="!moreAr" @click="options(true,arPage+1)">下一组应收</button></div>
<label v-if="arId">核销日期<input v-model="effective" type="date" :max="day()" required></label><div class="bank-actions"><button class="primary" type="submit">{{arId?'确认认领并核销':'确认认领'}}</button></div>
</fieldset></form></section>
<section class="bank-panel"><header class="bank-heading"><h2>收款流水 <small>{{total}} 笔</small></h2>
<div><label>认领状态 <select v-model="status" @change="load()"><option value="">全部有效</option><option value="pending">待认领</option><option value="partial">部分认领</option><option value="done">已认领</option><option value="void">已撤销</option></select></label><button :disabled="loading" @click="load(page)">刷新</button></div></header>
<p v-if="loading" role="status">正在读取流水…</p><p v-else-if="!rows.length">当前范围没有银行流水。</p>
<div v-if="rows.length" class="bank-table"><table><thead><tr><th>付款方 / 银行流水号</th><th>到账时间（北京时间）</th><th>收款账户</th><th class="num">到账（元）</th><th class="num">已认领（元）</th><th class="num">待认领（元）</th><th>状态</th><th>操作</th></tr></thead><tbody><tr v-for="r in rows" :key="r.id">
<td><strong>{{r.payer}}</strong><small>{{r.bank_reference}}</small></td><td>{{formatDateTime(r.occurred_at)}}</td><td>{{r.account_ref}}</td><td class="num">{{money(r.amount)}}</td><td class="num">{{money(r.claimed)}}</td><td class="num">{{money(r.remaining)}}</td><td>{{state(r)}}</td>
<td><button :disabled="busy" @click="inspect(r)">{{r.can_claim?'办理认领':'查看明细'}}</button>
<a-button v-if="r.can_void" type="link" danger class="destructive bank-withdraw" :disabled="busy || loading" @click="openWithdrawal(r)">撤销流水</a-button></td></tr></tbody></table></div>
<footer v-if="total>20" class="bank-actions"><button :disabled="page<=1" @click="load(page-1)">上一页</button><span>第 {{page}} 页</span><button :disabled="page*20>=total" @click="load(page+1)">下一页</button></footer>
</section></section>
</template>

<style scoped>
.bank-page{display:grid;gap:16px}.bank-heading,.bank-heading>div:last-child,.bank-actions{display:flex;align-items:center;gap:12px;flex-wrap:wrap}.bank-heading{justify-content:space-between}.bank-panel{background:var(--el-bg-color,#fff);padding:20px;border:1px solid var(--el-border-color-light,#dce2e9);border-radius:8px;min-width:0}.bank-page h1,.bank-page h2,.bank-page h3{margin:0}.bank-page h2{font-size:18px}.bank-page h3{font-size:16px;margin-top:16px}.bank-form{margin:16px 0 0;padding:0;border:0;display:grid;grid-template-columns:repeat(auto-fit,minmax(min(220px,100%),1fr));align-items:end;gap:12px}.bank-form label{display:grid;gap:4px}.bank-actions{align-self:end}.bank-page button,.bank-page input,.bank-page select{min-height:34px}.bank-totals{display:grid;grid-template-columns:repeat(3,minmax(0,1fr));background:var(--el-fill-color-light,#f5f7fa);margin-top:16px;padding:12px;gap:12px}.bank-totals b,.bank-table small{display:block}.bank-totals b{font-size:20px}.num,.bank-totals b,.bank-parts b{font-variant-numeric:tabular-nums}.bank-parts{padding:0;list-style:none}.bank-parts li{display:flex;gap:12px;flex-wrap:wrap;border-bottom:1px solid var(--el-border-color-light,#dce2e9);padding:8px 0}.bank-parts b{margin-left:auto}.bank-table{overflow:auto;margin-top:16px}.bank-table table{width:100%;border-collapse:collapse}.bank-table th,.bank-table td{text-align:left;padding:10px 8px;border-bottom:1px solid var(--el-border-color-light,#dce2e9);white-space:nowrap}.bank-table .num{text-align:right}.bank-table th{background:var(--el-fill-color-light,#f5f7fa)}.bank-table tbody tr:hover{background:var(--el-fill-color-lighter,#f8fafc)}.bank-page small{color:var(--el-text-color-secondary,#52647a)}.bank-success{color:#16704f}.bank-error{color:#a62928}.bank-heading h2+small{display:block}.bank-actions{margin-top:8px}@media(max-width:600px){.bank-panel{padding:12px}.bank-totals{grid-template-columns:1fr}.bank-totals>div{display:flex;align-items:baseline;justify-content:space-between}}
</style>
<style scoped>
.bank-page button,.bank-page input,.bank-page select{font:inherit;color:var(--ink);background:var(--surface);border:1px solid var(--line);border-radius:var(--radius-lg);padding:var(--space-1) var(--space-3)}
.bank-page button{cursor:pointer}.bank-page button:disabled{opacity:.55;cursor:default}
.bank-page button:hover:enabled,.bank-parts a{color:var(--primary)}.bank-page button:hover:enabled{border-color:var(--primary)}
.bank-page button.primary{color:var(--surface);background:var(--primary);border-color:var(--primary)}.bank-page button.primary:hover:enabled{color:var(--surface)}
.bank-original{overflow-wrap:anywhere;line-height:1.75;font-variant-numeric:tabular-nums}
.bank-page button.bank-withdraw,.bank-page button.bank-withdraw:hover:enabled{border-color:transparent;color:var(--el-color-danger-text,#b42318);background:transparent}
.bank-page button.bank-withdraw:hover:enabled{text-decoration:underline}
@media(min-width:960px){
  .bank-table tr>:last-child{position:sticky;right:0;box-shadow:-1px 0 var(--line)}
  .bank-table td:last-child{background:var(--surface)}
  .bank-table th:last-child{z-index:1}
}
.bank-page :is(input,button,select,a):focus-visible{outline:2px solid var(--primary);outline-offset:2px}
.bank-heading>div:first-child:has(h2){display:grid;gap:var(--space-1)}.bank-table thead th{position:sticky;top:0}
</style>
