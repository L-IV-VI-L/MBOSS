<script setup lang="ts">
import {onMounted,ref} from 'vue'
import {allPages} from '../api'
import {session} from '../session'
import {useQueue,today,amount,formatDateTime,stateName} from './dailyFinance'
interface Event{state:string;actor:string;at:string;note:string;recipient:string;channel:string}
interface Application{id:number;brand:string;buyer:string;amount:string;wanted_on:string;state:string;version:number;invoice_no:string;invoice_id:number|null;can_register:boolean;actions:string[];history:Event[]}
const api='/api/finance/invoice-applications/',selected=ref<Application>(),mode=ref(''),projects=ref<{id:number;name:string}[]>([])
const empty=()=>({project_id:undefined as number|undefined,buyer:'',amount:'',wanted_on:today(),note:'',invoice_no:'',recipient:'',channel:'邮件',
  register:false,issued_on:today(),business_month:today().slice(0,7),settlement_month:today().slice(0,7),subject_code:'',issuer_name:'',invoice_type:''})
const form=ref(empty());let token=''
const names:Record<string,string>={issue:'关联已确认发票',return_request:'退回申请',resubmit:'修改重提',deliver:'登记交付',create:'提交开票申请'}
function close(){mode.value='';selected.value=undefined}
const {rows,meta,page,count,busy,loading,error,notice,load,save,fail}=useQueue<Application>(api,()=>({}),close)
async function edit(action:string,row?:Application){
  mode.value=action;selected.value=row;form.value=empty();token=crypto.randomUUID();error.value='';notice.value=''
  if(row){Object.assign(form.value,{buyer:row.buyer,amount:row.amount,wanted_on:row.wanted_on,invoice_no:row.invoice_no})}
  if(action==='create'){try{projects.value=await allPages(api+'projects/')}catch(e){fail(e)}}
}
function submit(){
  const f=form.value,r=selected.value,base={buyer:f.buyer,amount:f.amount,wanted_on:f.wanted_on,note:f.note}
  if(mode.value==='create')return save(api,{...base,project_id:f.project_id,request_key:token},'开票申请已提交。')
  if(!r)return
  const original=f.register?{original:{issued_on:f.issued_on,business_period_month:f.business_month+'-01',settlement_period_month:f.settlement_month+'-01',
    subject_code:f.subject_code,issuer_name:f.issuer_name,invoice_type:f.invoice_type}}:{}
  const data=mode.value==='issue'?{invoice_no:f.invoice_no,...original}:mode.value==='deliver'?{recipient:f.recipient,channel:f.channel,note:f.note}:mode.value==='resubmit'?base:{note:f.note}
  return save(api+r.id+'/'+mode.value+'/',{...data,version:r.version},'办理记录已保存。')
}
onMounted(()=>load())
</script>
<template><section class="daily-finance"><header><h1>开票申请与交付</h1><button v-if="meta.can_create" class="primary" @click="edit('create')">新建申请</button></header>
<p v-if="error" role="alert" class="daily-error">{{error}}</p><p v-if="notice" role="status" class="daily-success">{{notice}}</p>
<section v-if="mode" class="daily-panel"><header><h2>{{names[mode]||'办理记录'}} <small v-if="selected">{{selected.brand}} · {{selected.buyer}} · {{amount(selected.amount)}} 元</small></h2><button :disabled="busy" @click="close">收起</button></header>
<form v-if="mode!=='history'" class="daily-form" @submit.prevent="submit">
<label v-if="mode==='create'">品牌项目<select aria-label="品牌项目" required v-model="form.project_id"><option disabled :value="undefined">选择品牌</option><option v-for="p in projects" :key="p.id" :value="p.id">{{p.name}}</option></select></label>
<template v-if="['create','resubmit'].includes(mode)"><label>购方抬头<input required maxlength="128" v-model.trim="form.buyer"></label><label>价税合计（元）<input required type="text" inputmode="decimal" pattern="[0-9]+(\.[0-9]{1,2})?" v-model="form.amount"></label><label>要求开票日<input type="date" required v-model="form.wanted_on"></label></template>
<template v-if="mode==='issue'"><label v-if="selected?.can_register">原票来源<select aria-label="原票来源" v-model="form.register"><option :value="false">关联台账已有发票</option><option :value="true">登记已开的新发票</option></select></label>
<label>实际发票号码<input required v-model.trim="form.invoice_no"></label>
<template v-if="form.register"><label>实际开票日<input type="date" required :max="today()" v-model="form.issued_on"></label><label>业务月份<input type="month" required v-model="form.business_month"></label>
<label>结算月份<input type="month" required v-model="form.settlement_month"></label><label>开票主体编码<input required v-model.trim="form.subject_code"></label>
<label>销方名称<input required v-model.trim="form.issuer_name"></label><label>发票类型<input required v-model.trim="form.invoice_type"></label></template></template>
<template v-if="mode==='deliver'"><label>收件人<input required maxlength="128" v-model.trim="form.recipient"></label><label>交付渠道<input required v-model.trim="form.channel"></label></template>
<label v-if="mode!=='issue'">{{mode==='deliver'?'发送凭据或回执':mode==='return_request'?'退回原因':'申请说明'}}<input :required="['deliver','return_request'].includes(mode)" maxlength="500" v-model.trim="form.note"></label>
<button class="primary" :disabled="busy">{{mode==='issue'&&form.register?'确认原票并关联':names[mode]}}</button></form>
<ul v-if="selected" class="daily-history"><li v-for="(e,i) in selected.history" :key="i"><strong>{{stateName[e.state]}} · {{e.actor}}</strong>　{{formatDateTime(e.at)}} <span v-if="e.recipient"> · {{e.channel}}／{{e.recipient}}</span><small>{{e.note}}</small></li></ul></section>
<section class="daily-panel daily-table"><table><thead><tr><th>品牌 / 购方</th><th class="num">申请金额（元）</th><th>要求开票日</th><th>状态 / 原票</th><th>办理</th></tr></thead><tbody><tr v-for="r in rows" :key="r.id"><td>{{r.brand}}<small>{{r.buyer}}</small></td><td class="num">{{amount(r.amount)}}</td><td>{{r.wanted_on}}</td><td>{{stateName[r.state]}}<small v-if="r.invoice_no"><router-link v-if="session.menus.some(m=>m.code==='finance.invoice.menu.list')" :to="{path:'/finance/invoices',query:{view_original:r.invoice_id}}">{{r.invoice_no}}</router-link><span v-else>{{r.invoice_no}}</span></small></td><td><div class="daily-actions"><button v-for="act in r.actions" :key="act" @click="edit(act,r)">{{names[act]}}</button><button @click="edit('history',r)">办理记录</button><router-link v-if="r.state==='REQUESTED'&&r.actions.includes('issue')&&session.menus.some(m=>m.code==='finance.invoice.menu.list')" to="/finance/invoices">开票台账</router-link></div></td></tr></tbody></table><p v-if="!rows.length">{{loading?'正在读取申请…':'当前没有开票申请。'}}</p>
<div v-if="count>25" class="daily-pager"><button :disabled="page===1" @click="load(page-1)">上一页</button>第 {{page}} 页<button :disabled="page*25>=count" @click="load(page+1)">下一页</button></div></section></section></template>
<style src="./daily-finance.css"></style>
