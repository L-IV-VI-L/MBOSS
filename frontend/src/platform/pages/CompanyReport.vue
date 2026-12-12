<script setup lang="ts">
/** 财务按月回查冻结版本，并从当时的项目/费用行打开对应原单。 */
import { computed, onBeforeUnmount, onMounted, ref } from 'vue'
import { useRoute, useRouter } from 'vue-router'
import { errorMessage, request } from '../api'
import { money } from '../financeAnalysis'
import { formatDecimal } from '../../shared/decimal'
import { session } from '../session'

type Settlement = {id:number;revision:number;date:string;amount:string|null}
type Project = {project_id:number;name:string;close_id:number|null;revision:number|null;income:string|null;close_cost:string|null
  additional_cost:string;settlements:Settlement[];issues:string[]}
type Expense = {kind:'manual'|'reimbursement';id:number;original_id:number;voucher:string;line:number;entity:string;
  item:string|null;amount:string;issues:string[];shares:{bearer:string;project_id:number|null;amount:string;adopted_in_close:boolean}[]}
type Data = {status:'READY'|'PENDING';issues:string[];projects:Project[];expenses:Expense[];labor:{batch_id:number;amount:string}[]
  summary:Record<string,string|null>;items:{code:string;group:string;label:string;amount:string}[]}
type Result = {period_month:string;history:{revision_no:number;created_at:string;reason:string}[];revision:number|null;can_generate:boolean;report:Data|null}
const route=useRoute(), router=useRouter()
const localMonth=new Intl.DateTimeFormat('sv-SE',{timeZone:'Asia/Shanghai',year:'numeric',month:'2-digit'}).format(new Date())
const [year,month]=localMonth.split('-').map(Number)
const previous=new Date(Date.UTC(year,month-2,1)).toISOString().slice(0,7)
const period=ref(typeof route.query.period_month==='string'?route.query.period_month:previous)
const result=ref<Result>(), busy=ref(false), message=ref(''), error=ref(''), reason=ref(''), editing=ref(false)
const report=computed(()=>result.value?.report), latest=computed(()=>result.value?.history[0]?.revision_no||0)
const current=computed(()=>result.value?.history.find(row=>row.revision_no===result.value?.revision))
const fieldRows=[['income','最终结款收入'],['project_cost','项目成本及费用'],['company_expense','公司和部门承担费用'],
  ['company_labor','部门承担人工'],['known_cost','已核对成本及费用'],['non_operating','其中营业外支出']]
const menu=(key:string)=>session.menus.some(row=>row.code===key)
function amount(value:string|null|undefined) {
  if(value==null)return '待核'
  return money(value)+' 元'
}
const names=computed(()=>Object.fromEntries((report.value?.projects||[]).map(p=>[p.project_id,p.name])))
let sequence=0

async function fetchReport(selected:string,revision?:number) {
  const id=++sequence
  error.value='';busy.value=true;editing.value=false;reason.value=''
  const query:Record<string,string>={period_month:selected}
  if (revision) query.revision=String(revision)
  try {
    await router.replace({path:route.path,query})
    const response=await request<Result>('/api/finance/company-reports/?'+new URLSearchParams(query))
    if(id===sequence) result.value=response
  } catch(cause) {
    if(id===sequence) {error.value=errorMessage(cause);result.value=undefined}
  } finally {if(id===sequence)busy.value=false}
}
function search() {message.value='';void fetchReport(period.value)}
function version(event:Event) {
  if(result.value){message.value='';void fetchReport(result.value.period_month,Number((event.target as HTMLSelectElement).value))}
}
async function generate() {
  if(!result.value||!reason.value.trim()||busy.value)return
  const selected=result.value.period_month
  busy.value=true;error.value='';message.value=''
  try {
    const reply=await request<{revision:number;created:boolean}>('/api/finance/company-reports/','POST',
      {period_month:selected,expected_revision:latest.value,reason:reason.value.trim()})
    message.value=reply.created?'已保存第 '+reply.revision+' 版，可从版本记录回查。':'来源相同，沿用第 '+reply.revision+' 版。'
    await fetchReport(selected)
  } catch(cause){error.value=errorMessage(cause);busy.value=false}
}
function original(row:Expense) {
  const cash=row.kind==='reimbursement'
  if(menu(cash?'finance.reimbursement.menu.list':'finance.manual_expense.menu.list'))
    return {path:cash?'/finance/reimbursements':'/finance/manual-expenses',query:{view_expense:String(row.original_id)}}
}
onMounted(()=>{if(typeof route.query.period_month==='string')void fetchReport(period.value,Number(route.query.revision)||undefined)})
onBeforeUnmount(()=>{++sequence})
</script>

<template>
  <section class="company-report" aria-label="公司经营月报">
    <header class="page-heading"><h1>公司经营月报</h1></header>
    <form class="data-panel filters" @submit.prevent="search">
      <label>经营月份<input v-model="period" type="month" :max="previous" required :disabled="busy"></label>
      <button class="query-action primary" type="submit" :disabled="busy">查看月报</button>
      <span>每月 1 日汇总上个月全部项目。</span>
    </form>
    <p v-if="busy" role="status">正在读取月报…</p><p v-if="error" role="alert">{{error}}</p>
    <p v-if="message && !busy" role="status">{{message}}</p>
    <template v-if="result && !busy">
      <section class="data-panel ledger">
        <header><div><h2>{{result.period_month}} 全项目汇总</h2>
          <p v-if="report">{{report.status==='READY'?'已对平':'待核对'}} · {{report.projects.length}} 个项目</p></div>
          <label v-if="current">出表版本<select :value="result.revision" @change="version">
            <option v-for="v in result.history" :key="v.revision_no" :value="v.revision_no">第 {{v.revision_no}} 版</option>
          </select></label></header>
        <p v-if="current">出表依据 · {{current.reason}}</p>
        <p v-if="!report">该月尚无出表记录。</p>
        <template v-if="report">
          <dl class="amounts"><div v-for="[key,label] in fieldRows" :key="key"><dt>{{label}}</dt><dd>{{amount(report.summary[key])}}</dd></div></dl>
          <dl class="profits"><div><dt>最终利润（已扣营业外支出）</dt><dd><strong>{{amount(report.summary.final_profit)}}</strong></dd></div>
            <div><dt>扣营业外支出前利润</dt><dd>{{amount(report.summary.profit_before_non_operating)}}</dd></div>
            <div><dt>人工成本占收入</dt><dd>{{report.summary.labor_percent==null?'—':formatDecimal(report.summary.labor_percent)+'%'}}</dd></div></dl>
          <p v-for="issue in report.issues" :key="issue" class="issue">{{issue}}</p>
          <p v-if="report.status==='PENDING'" class="issue">请核对下方项目或费用原单，补齐后可重新出表。</p>
        </template>
        <button v-if="result.can_generate && (!result.revision || result.revision===latest) && !editing" type="button" @click="editing=true">
          {{report?'根据当前原单重新出表':'生成本月月报'}}</button>
        <form v-if="editing" class="revision-form" @submit.prevent="generate">
          <label>出表依据<input v-model="reason" required maxlength="255" placeholder="填写此次出表或重新核对的原因"></label>
          <button class="primary" type="submit" :disabled="!reason.trim()">确认出表</button>
          <button type="button" @click="editing=false">取消</button>
        </form>
      </section>
      <template v-if="report">
        <section class="data-panel ledger"><h2>项目月结及结款原单</h2>
          <p v-if="!report.projects.length">本月没有项目记录。</p>
          <details v-for="p in report.projects" :key="p.project_id" class="source">
            <summary>{{p.name}} <span>{{p.issues.length?'待核对':'已核对'}} · 结款 {{amount(p.income)}}</span></summary>
            <ul><li>月结成本 {{amount(p.close_cost)}}，另计项目费用 {{amount(p.additional_cost)}}</li>
              <li v-if="p.close_id"><router-link v-if="menu('pm.month_result.menu.manage')" :to="{path:'/pm/month-results',query:{view_month_result:p.close_id}}">查看月结原单 · 第 {{p.revision}} 版</router-link>
                <span v-else>月结原单 · 第 {{p.revision}} 版</span></li>
              <li v-for="s in p.settlements" :key="s.id"><router-link v-if="menu('finance.income.menu.list')" :to="{path:'/finance/income',query:{view_settlement:s.id}}">{{s.date}} 结款原单</router-link><template v-else>{{s.date}} 结款原单</template> · {{amount(s.amount)}}<template v-if="s.revision"> · 第 {{s.revision}} 版</template></li>
              <li v-for="issue in p.issues" :key="issue" class="issue">{{issue}}</li></ul>
          </details>
        </section>
        <section class="data-panel ledger"><h2>费用科目与凭据</h2>
          <dl class="amounts"><div v-for="i in report.items" :key="i.code"><dt>{{[...new Set([i.group,i.label])].join(' · ')}}</dt><dd>{{amount(i.amount)}}</dd></div></dl>
          <details v-for="r in report.expenses" :key="r.kind+r.id" class="source">
            <summary>{{r.voucher || '凭据号待核'}} · 第 {{r.line}} 行 <span>{{r.issues.length?'待核 · ':''}}{{amount(r.amount)}}</span></summary>
            <p>{{r.entity}} · <router-link v-if="original(r)" :to="original(r)!">查看{{r.kind==='manual'?'手录':'报销'}}原单</router-link><template v-else>{{r.kind==='manual'?'手录费用':'报销付款'}}</template></p>
            <p v-for="(part,index) in r.shares" :key="index">{{part.project_id?names[part.project_id]:part.bearer==='company'?'公司或部门承担':'待确认份额'}} · {{amount(part.amount)}} {{part.adopted_in_close?'（已含在项目月结）':''}}</p>
            <p v-for="issue in r.issues" :key="issue" class="issue">{{issue}}</p>
          </details>
          <details v-for="row in report.labor" :key="row.batch_id" class="source"><summary>{{result.period_month}} 部门承担人工 <span>{{amount(row.amount)}}</span></summary>
            <p>分摊批次编号 {{row.batch_id}}</p></details>
        </section>
      </template>
    </template>
  </section>
</template>
<style scoped>
.company-report,.ledger{display:grid;gap:16px;min-width:0}
.ledger,.filters{padding:24px;background:var(--surface);border:1px solid var(--line);border-radius:12px}.filters,.ledger header,.revision-form{display:flex;gap:12px;align-items:end;flex-wrap:wrap}
.ledger header{justify-content:space-between;align-items:center}.ledger h2,.ledger dl,.ledger p,.ledger dd{margin:0}
.ledger h2{font-size:17px}.company-report label{display:grid;gap:4px}.company-report input,.company-report select,.company-report button{min-height:36px;padding:6px 12px;font:inherit;color:inherit;background:var(--surface);border:1px solid var(--line);border-radius:8px}
.company-report button{width:fit-content;cursor:pointer}.company-report button:disabled{opacity:.6;cursor:default}.company-report .primary{background:var(--primary);color:white}
.filters span,.ledger p,.ledger dt,.source summary span{color:var(--muted);font-size:14px}.amounts,.profits{display:grid;gap:0 24px;grid-template-columns:repeat(auto-fit,minmax(260px,1fr))}
.amounts div,.profits div{display:flex;align-items:baseline;justify-content:space-between;gap:12px;padding:8px 0}
.amounts dd,.profits dd,.source summary span{font-variant-numeric:tabular-nums}.profits{border-top:1px solid var(--line);padding-top:8px}.profits div{display:grid;gap:4px}.profits dd{font-size:20px;font-weight:600}
.source{border-top:1px solid var(--line);overflow-wrap:anywhere}.source summary{cursor:pointer;padding:12px 0;font-weight:600}.source summary span{display:inline-block;margin-left:8px;font-weight:400}.source ul{margin:0;padding-left:20px}
.source li,.source p{margin-bottom:8px}.ledger .issue{color:var(--warning,#865214)}.revision-form label{flex:1;min-width:150px}
@media(max-width:700px){.ledger,.filters{padding:16px}.filters,.revision-form{display:grid;grid-template-columns:1fr}.company-report button,.company-report input,.company-report select{min-height:44px}.company-report button{width:100%}.amounts,.profits{grid-template-columns:1fr}.profits div{display:flex}.source summary span{display:block;margin:4px 0 0}.source a{display:inline-block;padding:6px 0}}
</style>
