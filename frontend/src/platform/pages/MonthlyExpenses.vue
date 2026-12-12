<script setup lang="ts">
/** 汇总和明细来自同次查询。财务可从科目金额继续查看采用的实付或手录原单。 */
import { onBeforeUnmount, onMounted, ref } from 'vue'
import { useRoute, useRouter } from 'vue-router'
import type { Page } from '../../shared/types'
import { errorMessage, request } from '../api'
import { session } from '../session'
import { formatDecimal } from '../../shared/decimal'

type ManualReference = {id:number;voucher:string;line:number;revision:number;amount:string}
type Detail = {
  kind:'manual'|'reimbursement';source_id:number;original_id:number;entity:string;voucher:string;line:number
  item_code:string|null;item_label:string;bearer:string;original_amount:string;used_amount:string|null;status:string;issues:string[]
  mapping_id:number|null;linked_manuals:ManualReference[]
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
      <button class="query-action primary" type="submit">查询费用</button>
    </form>
    <p v-if="busy && !report" class="report-state data-panel" role="status">正在核对费用原单…</p>
    <p v-if="error" role="alert">{{error}} <button type="button" @click="load()">重试</button></p>
    <template v-if="report">
      <section class="data-panel report-panel" aria-label="当月费用小计" :aria-busy="busy">
        <div class="overview"><div class="total"><h2>{{report.period_month}} 已归集费用</h2>
          <strong>{{formatDecimal(report.summary.known_total)}} <small>元</small></strong>
          <p>已归集 {{report.summary.confirmed_count}} 笔，待核 {{report.summary.pending_count}} 笔。</p></div>
        <dl v-if="report.summary.bearers.length"><div v-for="group in report.summary.bearers" :key="group.name"><dt>{{group.name}}</dt><dd>{{group.amount}} 元</dd></div></dl>
        </div>
        <ul v-if="report.summary.items.length" class="categories" aria-label="按费用科目筛选"><li v-for="item in report.summary.items" :key="item.code">
          <button type="button" :aria-pressed="selected===item.code" @click="choose(item.code)">
            <span>{{[...new Set([item.group,item.name])].join(' · ')}}</span><b>{{item.amount}} 元</b>
          </button>
        </li></ul>
      </section>
      <section class="data-panel report-panel" aria-label="费用来源明细" :aria-busy="busy">
        <header><h2>费用来源 <small>{{report.count}} 笔</small></h2><div class="actions">
          <button type="button" :aria-pressed="!status && !selected" @click="choose('')">全部原单</button>
          <button type="button" :aria-pressed="status==='pending'" @click="choose('','pending')">只看待核</button>
        </div></header>
        <div v-if="report.results.length" class="source-columns source-head" aria-hidden="true">
          <span>凭据 / 主体</span><span>费用科目 / 承担方</span><span class="amount-heading">归集金额</span><span>关联原单</span>
        </div>
        <ol v-if="report.results.length" class="sources">
          <li v-for="row in report.results" :key="row.kind+'-'+row.source_id">
            <div class="identity"><strong>{{row.voucher || '凭据号待核'}}</strong>
              <p>{{row.entity || '主体待核'}} · 第 {{row.line}} 行</p>
            </div>
            <div class="classification"><span>{{row.item_label}}</span>
              <p>{{row.bearer}}<template v-if="row.mapping_id"> · 按科目配置归类</template></p>
              <p v-if="row.issues.length" class="pending">待核 · {{row.issues.join('、')}}</p>
            </div>
            <div class="value"><b :class="{pending:row.used_amount==null}">{{row.used_amount==null?'待核':formatDecimal(row.used_amount)+' 元'}}</b>
              <small v-if="row.used_amount==null">原单 {{row.original_amount}} 元</small>
            </div>
            <div class="references">
              <router-link v-if="originalLink(row.kind,row.original_id)" :to="originalLink(row.kind,row.original_id)!">查看{{row.kind==='manual'?'手录':'报销'}}原单</router-link>
              <span v-else>{{row.kind==='manual'?'手录费用':'报销付款'}}</span>
              <details v-if="row.linked_manuals?.length && originalLink('manual',row.linked_manuals[0].id)">
                <summary>关联手录（{{row.linked_manuals.length}} 笔）</summary>
                <ul><li v-for="manual in row.linked_manuals" :key="manual.id">
                  <router-link :to="originalLink('manual',manual.id)!">{{manual.voucher || '凭据号待核'}} · 第 {{manual.line}} 行</router-link>
                  <small>{{formatDecimal(manual.amount)}} 元 · 第 {{manual.revision}} 版</small>
                </li></ul>
              </details>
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
/* 按内容区宽度切换，侧栏展开和浏览器放大时同样适用。 */
.expense-report { container-type:inline-size; display:grid; width:100%; min-width:0; gap:var(--space-4) }
.expense-report h1,.report-panel :is(h2,p,dl,dd,ul,ol) { margin:0 }
.data-panel { min-width:0; padding:var(--space-5); background:var(--surface); border:1px solid var(--line); border-radius:var(--radius-card) }
.filters,.actions,.report-panel header { display:flex; align-items:center; flex-wrap:wrap; gap:var(--space-3) }
.filters { align-items:end }
.filters label { display:grid; gap:var(--space-1); color:var(--muted); font-size:var(--el-font-size-small) }
.filters input,.expense-report button { font:inherit; color:var(--ink); background:var(--surface); border:1px solid var(--el-text-color-secondary); border-radius:var(--radius-lg); padding:var(--space-1) var(--space-3); min-height:var(--el-component-size-large) }
.filters input { width:100%; min-width:0; font-size:var(--el-font-size-base) }
.expense-report button { cursor:pointer }
.expense-report button:hover,.expense-report [aria-pressed=true] { color:var(--primary); border-color:var(--primary); background:var(--primary-soft) }
.expense-report .primary { background:var(--primary); color:var(--surface); border-color:var(--primary) }
.report-panel { display:grid; align-content:start; gap:var(--space-4) }
.report-panel header { justify-content:space-between }
.report-panel h2 { font-size:var(--el-font-size-medium) }
.report-panel :is(small,p,dt) { color:var(--muted); font-size:var(--el-font-size-small) }
.overview { display:flex; align-items:center; flex-wrap:wrap; gap:var(--space-5) var(--space-8) }
.total { flex:1 1 12rem }
.total strong { display:block; font-size:var(--font-size-display); line-height:var(--line-height-base) }
.overview dl { flex:3 1 28rem; display:grid; grid-template-columns:repeat(auto-fit,minmax(min(100%,8rem),1fr)); gap:var(--space-3) }
.overview dl div { padding-inline-start:var(--space-4); border-inline-start:1px solid var(--line) }
.overview dd { font-size:var(--el-font-size-medium) }
.categories,.sources,.references ul { list-style:none; padding:0 }
.categories { display:grid; grid-template-columns:repeat(auto-fit,minmax(min(100%,15rem),1fr)); gap:var(--space-2) }
.categories button { display:flex; align-items:center; justify-content:space-between; gap:var(--space-2); width:100%; height:100%; border-color:var(--line); text-align:left }
.report-panel :is(.value,.categories b,dd,.total strong) { font-variant-numeric:tabular-nums }
.sources,.source-head { grid-column:1/-1 }
.sources>li,.source-head { display:grid; grid-template-columns:minmax(0,1.4fr) minmax(0,1.15fr) minmax(7rem,.65fr) minmax(0,1.05fr); align-items:start; column-gap:var(--space-5); padding:var(--space-3) var(--space-4) }
.source-head { color:var(--muted); font-size:var(--el-font-size-small); border-radius:var(--radius-md); background:var(--canvas); margin-bottom:calc(-1 * var(--space-4)) }
.sources>li { overflow-wrap:anywhere; line-height:1.5; border-bottom:1px solid var(--line) }
.sources>li:last-child { border:0 }
.value,.references,.references li { display:grid; align-content:start; gap:var(--space-1) }
.references { justify-items:start }
.references a,.references summary { color:var(--el-color-info-text); cursor:pointer }
.references a:hover,.references summary:hover { text-decoration:underline }
.references summary:focus-visible { outline:2px solid var(--primary) }
.references ul { display:grid; gap:var(--space-2); margin-top:var(--space-2) }
.references small { display:block }
.amount-heading,.value { text-align:end }
.report-panel .pending { color:var(--tone-amber-fg) }
.report-panel :deep(.ant-pagination) { justify-self:end; max-width:100% }
@container (max-width: 52rem) {
  .source-head { display:none }
  .sources>li { grid-template-columns:minmax(0,1fr) auto; grid-template-areas:"identity value" "classification classification" "references references"; row-gap:var(--space-2); padding-inline:0 }
  .identity { grid-area:identity }
  .classification { grid-area:classification }
  .value { grid-area:value }
  .references { grid-area:references; display:flex; flex-wrap:wrap; align-items:start; column-gap:var(--space-4) }
  .references a,.references summary { display:inline-block; padding-block:var(--space-1) }
  .references summary { display:list-item }
}
@container (max-width: 34rem) {
  .data-panel { padding:var(--space-4) }
  .filters { display:grid; grid-template-columns:minmax(0,1fr) }
  .filters input,.expense-report button,.references a,.references summary { min-height:44px }
  .overview dl { grid-template-columns:repeat(2,minmax(0,1fr)) }
  .categories { grid-template-columns:minmax(0,1fr) }
  .references a,.references summary { align-content:center }
}
</style>
