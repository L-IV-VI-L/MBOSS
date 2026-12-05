<script setup lang="ts">
/** 汇总和明细来自同次查询。财务可从科目金额继续查看采用的实付或手录原单。 */
import { onBeforeUnmount, onMounted, ref } from 'vue'
import { useRoute, useRouter } from 'vue-router'
import type { Page } from '../../shared/types'
import { errorMessage, request } from '../api'
import { session } from '../session'

type Detail = {
  kind:'manual'|'reimbursement';source_id:number;original_id:number;entity:string;voucher:string;line:number
  item_code:string|null;item_label:string;bearer:string;original_amount:string;used_amount:string|null;status:string;issues:string[]
  mapping_id:number|null;linked_manual_ids:number[]
}
type Summary = {known_total:string|null;confirmed_count:number;pending_count:number
  items:{code:string;group:string;name:string;amount:string}[];bearers:{name:string;amount:string}[]}
type Report = Page<Detail> & {period_month:string;entity:string;summary:Summary}
const route=useRoute(), router=useRouter()
const text=(key:string)=>typeof route.query[key]==='string' ? route.query[key] as string : ''
const period=ref(text('period_month') || new Intl.DateTimeFormat('sv-SE',{timeZone:'Asia/Shanghai',year:'numeric',month:'2-digit'}).format(new Date()))
const entity=ref(text('entity')), selected=ref(text('item')), status=ref(text('status'))
const report=ref<Report>(), busy=ref(false), error=ref(''), page=ref(1)
const size=20
let queryId=0
let active={period_month:period.value,entity:entity.value.trim()}

function originalLink(kind:Detail['kind'],id:number) {
  const resource=kind==='manual'?'manual_expense':'reimbursement'
  if (!session.menus.some(menu=>menu.code==='finance.'+resource+'.menu.list')) return undefined
  const path=kind==='manual'?'/finance/manual-expenses':'/finance/reimbursements'
  return {path,query:{view_expense:String(id)}}
}
async function load(number=1) {
  const id=++queryId
  busy.value=true
  error.value=''
  const params=new URLSearchParams({period_month:active.period_month,page:String(number),page_size:String(size)})
  if (active.entity) params.set('entity',active.entity)
  if (selected.value) params.set('item',selected.value)
  if (status.value) params.set('status',status.value)
  const location=Object.fromEntries(params)
  delete location.page_size
  if (number===1) delete location.page
  try {
    await router.replace({path:route.path,query:location})
    const result=await request<Report>('/api/finance/operating-expenses/?'+params)
    if(id===queryId) {report.value=result;page.value=number}
  } catch(cause) {
    if(id===queryId) {error.value=errorMessage(cause);report.value=undefined}
  } finally {if(id===queryId)busy.value=false}
}
function choose(item:string,state='') {selected.value=item;status.value=state;void load()}
function search() {
  active={period_month:period.value,entity:entity.value.trim()}
  report.value=undefined
  choose('')
}
onMounted(()=>{const initial=Number(text('page'));void load(Number.isSafeInteger(initial)&&initial>0?initial:1)})
onBeforeUnmount(()=>{++queryId})
</script>

<template>
  <section class="expense-report" aria-label="月度经营费用归集">
    <header class="page-heading"><h1>经营费用月报</h1></header>
    <form class="filters data-panel" aria-label="查询月度费用" @submit.prevent="search">
      <label>费用月份<input v-model="period" type="month" required></label>
      <label>凭据主体<input v-model="entity" maxlength="128" placeholder="留空查询全部可见主体"></label>
      <button class="primary" type="submit">查询费用</button>
    </form>
    <p v-if="busy" role="status">正在核对费用原单…</p>
    <p v-if="error" role="alert">{{error}} <button type="button" @click="load()">重试</button></p>
    <template v-if="report && !busy">
      <section class="data-panel report-panel" aria-label="当月费用小计">
        <header><h2>{{report.period_month}} 已归集费用</h2><strong>{{report.summary.known_total ?? '—'}} <small>元</small></strong></header>
        <p>已归集 {{report.summary.confirmed_count}} 笔，待核 {{report.summary.pending_count}} 笔。合计按有权查看的原单计算。</p>
        <dl v-if="report.summary.bearers.length"><div v-for="group in report.summary.bearers" :key="group.name"><dt>{{group.name}}</dt><dd>{{group.amount}} 元</dd></div></dl>
        <ul v-if="report.summary.items.length" class="categories"><li v-for="item in report.summary.items" :key="item.code">
          <button type="button" :aria-pressed="selected===item.code" @click="choose(item.code)">
            <span>{{[...new Set([item.group,item.name])].join(' · ')}}</span><b>{{item.amount}} 元</b>
          </button>
        </li></ul>
      </section>
      <section class="data-panel report-panel" aria-label="费用来源明细">
        <header><h2>费用来源 <small>{{report.count}} 笔</small></h2><div class="actions">
          <button type="button" :aria-pressed="!status && !selected" @click="choose('')">全部原单</button>
          <button type="button" :aria-pressed="status==='pending'" @click="choose('','pending')">只看待核</button>
        </div></header>
        <ol v-if="report.results.length" class="sources">
          <li v-for="row in report.results" :key="row.kind+'-'+row.source_id">
            <div><strong>{{row.voucher || '缺少凭据号'}} · 第 {{row.line}} 行</strong>
              <p>{{row.entity || '主体待核'}} · {{row.bearer}}</p>
              <p>{{row.item_label}}<template v-if="row.mapping_id">（配置 #{{row.mapping_id}}）</template></p>
              <p v-if="row.issues.length" class="pending">待核 · {{row.issues.join('、')}}</p>
            </div>
            <div class="value"><b>{{row.used_amount==null?'待核':row.used_amount+' 元'}}</b>
              <small v-if="row.used_amount==null">原单 {{row.original_amount}} 元</small>
              <router-link v-if="originalLink(row.kind,row.original_id)" :to="originalLink(row.kind,row.original_id)!">
                {{row.kind==='manual'?'手录':'报销'}}原单 #{{row.original_id}}
              </router-link>
              <template v-for="id in row.linked_manual_ids" :key="id">
                <router-link v-if="originalLink('manual',id)" :to="originalLink('manual',id)!">对应手录 #{{id}}</router-link>
              </template>
            </div>
          </li>
        </ol>
        <p v-else role="status">该条件下没有可查看的费用原单。</p>
        <a-pagination v-if="report.count>size" :current="page" :total="report.count" :page-size="size" :show-size-changer="false" @change="load"/>
      </section>
    </template>
  </section>
</template>
<style scoped>
.expense-report{display:grid;gap:16px;max-width:1080px;min-width:0}.filters,.report-panel{padding:18px}
.filters,.actions,.report-panel header,.report-panel dl{display:flex;align-items:end;flex-wrap:wrap;gap:12px}
.filters label,.value{display:grid;gap:5px}.filters input,.expense-report button{font:inherit;color:inherit;background:var(--surface);border:1px solid var(--line);border-radius:6px;min-height:36px;padding:5px 10px}
.expense-report button{cursor:pointer}.expense-report .primary{background:var(--primary);color:#fff}.report-panel{display:grid;gap:12px}
.report-panel h2,.report-panel p,.report-panel dl,.report-panel dd{margin:0}.report-panel h2{font-size:17px}.report-panel header{align-items:center;justify-content:space-between}
.report-panel header>strong{font-size:24px}.report-panel dl{gap:20px}.report-panel small,.report-panel p,.report-panel dt{color:var(--muted);font-size:14px}
.categories,.sources{list-style:none;padding:0;margin:0}.categories{display:grid;grid-template-columns:repeat(auto-fit,minmax(205px,1fr));gap:8px}
.categories button{width:100%;display:flex;align-items:center;justify-content:space-between;gap:8px;text-align:left}.expense-report [aria-pressed=true]{color:var(--primary);border-color:var(--primary)}
.sources li{padding:12px 0;border-top:1px solid var(--line);display:flex;justify-content:space-between;gap:14px;overflow-wrap:anywhere}
.value{align-content:start;text-align:right}.value b,.categories b,.report-panel dd{font-variant-numeric:tabular-nums}.report-panel .pending{color:var(--warning,#865214)}
@media(max-width:700px){.filters{display:grid;grid-template-columns:1fr}.filters input,.expense-report button{min-height:44px}.filters label{min-width:0}.sources li{display:grid;gap:6px}.value{justify-items:start;text-align:left}.value a{padding:6px 0}.categories{grid-template-columns:1fr}}
</style>
