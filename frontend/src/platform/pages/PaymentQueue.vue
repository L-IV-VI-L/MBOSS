<script setup lang="ts">
import {onMounted,ref} from 'vue'
import {useQueue,today,amount} from './dailyFinance'
interface Row{id:number;line:number;voucher:string;payee:string;description:string;remaining:string;planned_on:string|null;version:number;action_version:string;actions:string[];reference?:string;paid_on?:string;amount?:string;payment_id?:number}
const api='/api/finance/payment-queue/',scope=ref('due'),day=ref(today()),selected=ref<Row>(),mode=ref(''),when=ref(''),value=ref(''),account=ref(''),proof=ref(''),category=ref('')
let token=''
function close(){selected.value=undefined}
const {rows,meta,page,count,loading,busy,error,notice,load,save}=useQueue<Row>(api,()=>({scope:scope.value,day:day.value}),close)
function edit(r:Row,act:string){selected.value=r;mode.value=act;when.value=act==='schedule'?(r.planned_on||day.value):today();token=crypto.randomUUID()
  value.value=r.remaining;proof.value='';account.value='';category.value='';notice.value=''}
function submit(){
  const r=selected.value;if(!r)return
  if(mode.value==='schedule')return save(api+r.id+'/schedule/',{line:r.line,version:r.version,planned_on:when.value},'付款计划已保存。')
  if(mode.value==='attach')return save(api+r.id+'/attach/',{payment_id:r.payment_id,account_ref:account.value},'实际付款已归入该账户。')
  return save('/api/finance/reimbursements/'+r.id+'/pay_line/',{request_key:token,action_version:r.action_version,approved_line_no:r.line,
    paid_on:when.value,paid_amount:value.value,payment_reference:proof.value,expense_category_code:category.value,account_ref:account.value},'实际付款与账户支出已登记。')
}
onMounted(()=>load())
</script>
<template><section class="daily-finance"><header><h1>今日待付</h1><div class="daily-actions"><label>截至日 <input type="date" v-model="day" @change="close();load()"></label><label>付款范围 <select aria-label="付款范围" v-model="scope" @change="close();load()"><option value="due">到期及逾期未付</option><option value="unplanned">已批待排期</option><option value="all">全部未付</option><option value="unbooked">已付待补账户</option></select></label></div></header>
<p v-if="error" role="alert" class="daily-error">{{error}}</p><p v-if="notice" role="status" class="daily-success">{{notice}}</p>
<section v-if="selected" class="daily-panel"><header><h2>{{selected.payee}} · {{selected.voucher}}<small>第 {{selected.line}} 行 · {{selected.description}} · {{mode==='attach'?'已付 '+amount(selected.amount):'待付 '+amount(selected.remaining)}} 元</small></h2><button :disabled="busy" @click="close">收起</button></header>
<form class="daily-form" @submit.prevent="submit"><label v-if="mode!=='attach'">{{mode==='schedule'?'计划付款日':'实际付款日'}}<input required type="date" v-model="when" :max="mode==='pay'?today():undefined"></label>
<label v-if="mode!=='schedule'">付款账户<input required maxlength="80" v-model.trim="account" placeholder="与银行流水一致的账户编码"></label>
<template v-if="mode==='pay'"><label>本次实付（元）<input required type="text" inputmode="decimal" pattern="[0-9]+(\.[0-9]{1,2})?" v-model="value"></label><label>付款凭据号<input required maxlength="128" v-model.trim="proof"></label><label>费用科目<select aria-label="费用科目" required v-model="category"><option disabled value="">选择费用科目</option><option v-for="c in meta.categories" :key="c.value" :value="c.value">{{c.name}}</option></select></label></template>
<button :disabled="busy" class="primary">{{mode==='schedule'?'保存付款计划':mode==='attach'?'确认归户':'确认已实际付款'}}</button></form></section>
<section class="daily-panel daily-table"><table><thead><tr><th>收款人 / 报销单</th><th>终审明细</th><th>{{scope==='unbooked'?'实际付款日':'计划付款日'}}</th><th class="num">{{scope==='unbooked'?'已付金额':'剩余待付'}}（元）</th><th>办理</th></tr></thead><tbody><tr v-for="r in rows" :key="r.id+'-'+r.line+'-'+(r.payment_id||0)"><td>{{r.payee}}<small>{{r.voucher}}</small></td><td>第 {{r.line}} 行 · {{r.description}}</td><td>{{r.paid_on||r.planned_on||'待排期'}}<small v-if="r.reference">{{r.reference}}</small></td><td class="num">{{amount(r.amount||r.remaining)}}</td><td><div class="daily-actions"><button v-for="a in r.actions" :key="a" @click="edit(r,a)">{{a==='pay'?'登记实付':a==='schedule'?'安排付款':'补记账户'}}</button></div></td></tr></tbody></table><p v-if="!rows.length">{{loading?'正在读取付款明细…':'该范围没有付款事项。'}}</p>
<div v-if="count>25" class="daily-pager"><button :disabled="page===1" @click="load(page-1)">上一页</button>第 {{page}} 页<button :disabled="page*25>=count" @click="load(page+1)">下一页</button></div></section></section></template>
<style src="./daily-finance.css"></style>
