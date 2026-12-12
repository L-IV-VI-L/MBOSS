<script setup lang="ts">
import {onMounted,ref,watch} from 'vue'
import {request,errorMessage} from '../api'
import {today,amount,formatDateTime} from './dailyFinance'
interface Report{source_hash:string;opening:string;incoming:string;outgoing:string;closing:string;bank_balance:string;difference:string;version:number;note:string;opening_fixed:boolean;stale:boolean;can_save:boolean;can_debit:boolean;sources:{kind:string;reference:string;amount:string}[];history:{version:number;at:string;actor:string;note:string;difference:string}[]}
const api='/api/finance/cash-days/',depts=ref<{id:number;name:string}[]>([]),dept=ref<number>(),account=ref(''),day=ref(today()),opening=ref('0.00'),bank=ref('0.00'),note=ref('')
const report=ref<Report>(),error=ref(''),notice=ref(''),busy=ref(false),adding=ref(false),other=ref({reference:'',amount:'',note:''})
let seq=0
watch([dept,account,day],()=>{seq++;report.value=undefined;opening.value='0.00';bank.value='0.00';note.value='';adding.value=false;notice.value=''})
const identity=()=>({department_id:dept.value,account_ref:account.value,day:day.value})
async function read(reset=false){
  if(!dept.value||!account.value||!day.value)return
  const id=++seq;busy.value=true;error.value=''
  try{
    const p=new URLSearchParams({department_id:String(dept.value),account_ref:account.value,day:day.value})
    if(!reset){p.set('opening',opening.value);p.set('bank_balance',bank.value)}
    const result=await request<Report>(api+'?'+p)
    if(id===seq){report.value=result;opening.value=result.opening;bank.value=result.bank_balance;if(reset)note.value=result.note}
  }catch(e){if(id===seq){report.value=undefined;error.value=errorMessage(e)}}finally{busy.value=false}
}
async function post(action:string){
  const r=report.value;if(!r||busy.value)return
  busy.value=true;error.value='';notice.value=''
  try{
    await request(api+action+'/','POST',action==='debit'?{...identity(),...other.value}:{...identity(),opening:opening.value,
      bank_balance:bank.value,note:note.value,version:r.version,expected_sources:[r.incoming,r.outgoing,r.opening,r.source_hash]})
    adding.value=false;notice.value=action==='debit'?'账户支出已登记。':'本次日终核对已保存。';await read(action!=='debit')
  }catch(e){error.value=errorMessage(e);report.value=undefined}finally{busy.value=false}
}
onMounted(async()=>{try{depts.value=(await request<{departments:{id:number;name:string}[]}>(api)).departments;dept.value=depts.value[0]?.id}catch(e){error.value=errorMessage(e)}})
</script>
<template><section class="daily-finance"><h1>日终资金核对</h1>
<form class="daily-panel daily-form" @submit.prevent="notice='';read(true)"><label>经办部门<select aria-label="经办部门" required v-model="dept"><option v-for="d in depts" :key="d.id" :value="d.id">{{d.name}}</option></select></label><label>银行账户<input required maxlength="80" v-model.trim="account" placeholder="收款或付款使用的账户编码"></label><label>核对日期<input required type="date" v-model="day" :max="today()"></label><button class="query-action primary" :disabled="busy||!dept||!account||!day">查看账户收支</button></form>
<p v-if="error" role="alert" class="daily-error">{{error}}</p><p v-if="notice" role="status" class="daily-success">{{notice}}</p>
<section v-if="report" class="daily-panel"><header><h2>{{account}} · {{day}}</h2><strong>{{report.stale?'来源已变，需复核':Number(report.difference)?'存在差额':report.version?'余额相符':'待保存核对'}}</strong></header>
<div class="daily-figures"><div v-for="[label,value] in [['账面期初',report.opening],['当日收款',report.incoming],['当日支出',report.outgoing],['账面期末',report.closing],['银行期末',report.bank_balance],['差额（银行减账面）',report.difference]]" :key="label">{{label}}（元）<strong>{{amount(value)}}</strong></div></div>
<form class="daily-form" @submit.prevent="read(false)"><label>账面期初（元）<input required type="text" inputmode="decimal" pattern="-?[0-9]+(\.[0-9]{1,2})?" :disabled="report.opening_fixed" v-model="opening"></label><label>银行期末余额（元）<input required type="text" inputmode="decimal" pattern="-?[0-9]+(\.[0-9]{1,2})?" v-model="bank"></label><button :disabled="busy">试算差额</button></form>
<form v-if="report.can_save" class="daily-form" @submit.prevent="post('reconcile')"><label>未达项 / 核对说明<input maxlength="500" v-model.trim="note" :required="!!Number(report.difference)"></label><button class="primary" :disabled="busy||bank!==report.bank_balance||opening!==report.opening">保存核对记录</button></form>
<h3>当日收支来源</h3><ul class="daily-history"><li v-for="(s,i) in report.sources" :key="i">{{s.kind}} · {{s.reference}} · {{amount(s.amount)}} 元</li></ul><p v-if="!report.sources.length">当日没有已归入该账户的收支。</p><button v-if="report.can_debit" @click="adding=!adding;other={reference:'',amount:'',note:''}">{{adding?'收起支出表单':'登记其他支出'}}</button>
<form v-if="adding" class="daily-form" @submit.prevent="post('debit')"><label>付款凭据号<input required v-model.trim="other.reference"></label><label>支出金额（元）<input required v-model="other.amount" type="text" inputmode="decimal" pattern="[0-9]+(\.[0-9]{1,2})?"></label><label>支出用途<input required v-model.trim="other.note"></label><button :disabled="busy">保存支出</button></form>
<h3 v-if="report.history.length">历次核对</h3><ul class="daily-history"><li v-for="s in report.history" :key="s.version">第 {{s.version}} 版 · {{s.actor}} · {{formatDateTime(s.at)}} · 差额 {{amount(s.difference)}} 元<small>{{s.note}}</small></li></ul></section></section></template>
<style src="./daily-finance.css"></style>
