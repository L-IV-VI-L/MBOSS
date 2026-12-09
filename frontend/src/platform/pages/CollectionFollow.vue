<script setup lang="ts">
import {onMounted,ref} from 'vue'
import {useQueue,today,amount,formatDateTime} from './dailyFinance'
interface Touch{kind:string;actor:string;owner:string;at:string;note:string;balance:string;promised_on:string|null;next_on:string}
interface Row{id:number;no:string;brand:string;balance:string;due_on:string;overdue:number;owner:string;next_on:string|null;promised_on:string|null;previous:number;actions:string[];history:Touch[]}
const api='/api/finance/collection-follow/',scope=ref('open'),selected=ref<Row>(),mode=ref(''),owner=ref(''),note=ref(''),next=ref(''),promise=ref('')
let token=''
function close(){selected.value=undefined;mode.value=''}
const {rows,page,count,loading,busy,error,notice,load,save}=useQueue<Row>(api,()=>({scope:scope.value}),close)
function edit(r:Row,act:string){selected.value=r;mode.value=act;token=crypto.randomUUID();owner.value='';note.value='';next.value=today();promise.value=r.promised_on||'';notice.value=''}
function submit(){if(!selected.value)return
  return save(api+selected.value.id+'/'+mode.value+'/',{previous:selected.value.previous,request_key:token,note:note.value,next_on:next.value,
    ...(mode.value==='assign'?{owner:owner.value}:{promised_on:promise.value||null})},'跟进记录已保存。')}
onMounted(()=>load())
</script>
<template><section class="daily-finance"><header><h1>应收催收跟进</h1><label>跟进范围 <select aria-label="跟进范围" v-model="scope" @change="close();load()"><option value="open">全部未结清</option><option value="mine">我负责的应收</option><option value="closed">已结清跟进记录</option></select></label></header>
<p v-if="error" role="alert" class="daily-error">{{error}}</p><p v-if="notice" role="status" class="daily-success">{{notice}}</p>
<section v-if="selected" class="daily-panel"><header><h2>{{selected.brand}} · {{selected.no}} <small>当前剩余 {{amount(selected.balance)}} 元</small></h2><button :disabled="busy" @click="close">收起</button></header>
<form v-if="mode!=='history'" class="daily-form" @submit.prevent="submit"><label v-if="mode==='assign'">负责人登录名<input v-model.trim="owner" required></label><label>{{mode==='assign'?'分派说明':'沟通结果'}}<input v-model.trim="note" maxlength="500" required></label>
<label v-if="mode==='follow'">客户承诺付款日<input v-model="promise" type="date" :min="today()"></label><label>下次跟进日<input v-model="next" type="date" :min="today()" required></label><button :disabled="busy" class="primary">{{mode==='assign'?'确认分派':'保存沟通记录'}}</button></form>
<ul class="daily-history"><li v-for="(t,i) in selected.history" :key="i"><strong>{{t.kind==='assign'?'分派给 '+t.owner:'客户沟通'}} · {{t.actor}}</strong>　{{formatDateTime(t.at)}}<small>{{t.note}} · 当时欠款 {{amount(t.balance)}} 元 · 下次跟进 {{t.next_on}} <span v-if="t.promised_on">· 承诺付款 {{t.promised_on}}</span></small></li></ul></section>
<section class="daily-panel daily-table"><table><thead><tr><th>品牌 / 应收单</th><th class="num">未收余额（元）</th><th>到期日 / 逾期</th><th>负责人</th><th>下次跟进 / 承诺付款</th><th>办理</th></tr></thead><tbody><tr v-for="r in rows" :key="r.id"><td>{{r.brand}}<small>{{r.no}}</small></td><td class="num">{{amount(r.balance)}}</td><td>{{r.due_on}}<small>{{scope==='closed'?'已结清':r.overdue?'逾期 '+r.overdue+' 天':'未逾期'}}</small></td><td>{{r.owner||'待分派'}}</td><td>{{r.next_on||'—'}}<small v-if="r.promised_on">承诺 {{r.promised_on}}</small></td>
<td><div class="daily-actions"><button v-if="r.actions.includes('assign')" @click="edit(r,'assign')">分派跟进</button><button v-if="r.actions.includes('follow')" @click="edit(r,'follow')">记录沟通</button><button @click="edit(r,'history')">查看记录</button></div></td></tr></tbody></table><p v-if="!rows.length">{{loading?'正在读取应收…':'该范围没有待跟进记录。'}}</p>
<div v-if="count>25" class="daily-pager"><button :disabled="page===1" @click="load(page-1)">上一页</button>第 {{page}} 页<button :disabled="page*25>=count" @click="load(page+1)">下一页</button></div></section></section></template>
<style src="./daily-finance.css"></style>
