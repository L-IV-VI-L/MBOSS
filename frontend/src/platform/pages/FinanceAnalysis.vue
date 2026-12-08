<script setup lang="ts">
/** 筛选条件与汇总、趋势、项目和原单共用。翻页保留已查询口径。 */
import { computed, onBeforeUnmount, onMounted, reactive, ref } from 'vue'
import { useRoute, useRouter } from 'vue-router'
import { ApiError, errorMessage, request } from '../api'
import { collectionMetrics, incomeMetrics, overviewMetrics, metricLabels, money, type AnalysisKind, type Metric, type Originals, type ProjectAmounts, type Report, type Source } from '../financeAnalysis'
import FinanceTrend from '../FinanceTrend.vue'
import { session } from '../session'

const props=defineProps<{kind:AnalysisKind}>()
const route=useRoute(), router=useRouter()
const collection=props.kind==='collections'
const overview=props.kind==='overview'
const title=overview?'款项概览':collection?'回款分析看板':'收入与开票看板'
const metrics=overview?overviewMetrics:collection?collectionMetrics:incomeMetrics
const explanations:Partial<Record<Metric,string>>={
  income:'按实际结款日汇总已确认结算单的最终金额。',
  invoiced:'客户服务款以开票为准。按票据发生日累计开票、补开和重开，扣除红冲及作废金额。',
  cash:'按到账日汇总已确认的收款凭据，含尚未核销的款项。',
}
const showProjects=ref(!overview)
const api='/api/finance/analytics/'+props.kind+'/'
const currentMonth=new Intl.DateTimeFormat('sv-SE',{timeZone:'Asia/Shanghai',year:'numeric',month:'2-digit'}).format(new Date())
const defaults={start_month:currentMonth,end_month:currentMonth,project_name:'',department_id:'',as_of:''}
type Filters=typeof defaults
const queryValue=(key:string)=>typeof route.query[key]==='string'?String(route.query[key]):''
const restored:Filters={...defaults,start_month:queryValue('start_month')||currentMonth,end_month:queryValue('end_month')||currentMonth,
  project_name:queryValue('project_name'),department_id:queryValue('department_id'),as_of:collection?queryValue('as_of'):''}
const draft=reactive({...restored}), applied=ref({...restored})
const page=ref(Math.max(1,Number.parseInt(queryValue('page'))||1))
const savedSize=Number(queryValue('page_size'))
const pageSize=ref([10,20,50,100].includes(savedSize)?savedSize:10)
const report=ref<Report>(), departments=ref<Report['departments']>([]), loading=ref(false), error=ref(''), forbidden=ref(false)
const filterError=ref('')
const project=ref<ProjectAmounts>(), docs=ref<Originals>(), docPage=ref(1), docSize=ref(10)
const docBusy=ref(false), docError=ref(''), docForbidden=ref(false)
let generation=0, docGeneration=0
const fields=computed(()=>metrics.filter(k=>report.value && Object.hasOwn(report.value.totals,k)))
const cards=computed(()=>fields.value.filter(k=> overview ? k!=='refunds'
  : !collection || ['net_cash','applied','unapplied','balance'].includes(k)))
const trendFields=(keys:Metric[])=>keys.filter(k=>report.value?.trend.some(t=>Object.hasOwn(t,k)))
const primaryTrend=computed(()=>trendFields(collection?['net_cash','applied']:['income','invoiced']))
const secondaryTrend=computed(()=>trendFields(collection?['balance','unapplied']:['difference']))
const ledgerRoutes:Record<string,string>={'finance.income':'/finance/income','finance.invoice':'/finance/invoices',
  'finance.receipt':'/finance/receipts','finance.receivable':'/finance/receivables'}
function original(row:Source) {
  const path=ledgerRoutes[row.source_resource]
  if (!path || !Number.isSafeInteger(row.source_id) || row.source_id<=0 ||
      !session.menus.some(m=>m.code===row.source_resource+'.menu.list')) return undefined
  const query:Record<string,string>={}
  query[row.source_resource==='finance.income'?'view_settlement':'view_original']=String(row.source_id)
  if(row.source_resource==='finance.receivable' && report.value?.as_of)query.as_of=report.value.as_of
  return {path,query}
}
function params(filter:Filters,current:number,size:number) {
  const q=new URLSearchParams({page:String(current),page_size:String(size)})
  for (const [key,value] of Object.entries(filter)) if(value)q.set(key,value)
  return q
}
function closeDetails() {
  ++docGeneration
  project.value=undefined;docs.value=undefined;docError.value='';docBusy.value=false
}
async function load() {
  const seq=++generation
  closeDetails()
  loading.value=true;report.value=undefined;error.value='';forbidden.value=false
  const query=params(applied.value,page.value,pageSize.value)
  try {
    await router.replace({path:route.path,query:Object.fromEntries(query)})
    if(seq!==generation)return
    const value=await request<Report>(api+'?'+query)
    if(seq===generation){report.value=value;departments.value=value.departments}
  } catch(ex) {
    if(seq!==generation)return
    forbidden.value=ex instanceof ApiError && ex.status===403
    error.value=errorMessage(ex)
    departments.value=[]
  } finally {if(seq===generation)loading.value=false}
}
function search() {
  const index=(month:string)=>{const [y,m]=month.split('-').map(Number);return y*12+m}
  const distance=index(draft.end_month)-index(draft.start_month)
  filterError.value=!Number.isInteger(distance)||distance<0||distance>=24?'结束月份应与开始月份相同或更晚，最多可查连续 24 个月。':''
  if(filterError.value)return
  applied.value={...draft,project_name:draft.project_name.trim()};page.value=1
  void load()
}
function reset(){Object.assign(draft,defaults);search()}
function changePage(n:number,size:number){page.value=size===pageSize.value?n:1;pageSize.value=size;void load()}
async function openDetails(row:ProjectAmounts,n=1,size=10){
  const seq=++docGeneration
  project.value=row;docPage.value=n;docSize.value=size;docBusy.value=true;docs.value=undefined;docError.value='';docForbidden.value=false
  try {
    const data=await request<Originals>(api+row.project_id+'/?'+params(applied.value,n,size))
    if(seq===docGeneration)docs.value=data
  } catch(ex){
    if(seq===docGeneration){docError.value=errorMessage(ex);docForbidden.value=ex instanceof ApiError&&ex.status===403}
  } finally {if(seq===docGeneration)docBusy.value=false}
}
function changeDocPage(n:number,size:number) {if(project.value)void openDetails(project.value,size===docSize.value?n:1,size)}
onMounted(load)
onBeforeUnmount(()=>{++generation;++docGeneration})
</script>
<template>
  <section class="analysis" :aria-label="title">
    <header class="page-heading"><h2 v-if="overview">{{title}}</h2><h1 v-else>{{title}}</h1></header>
    <form class="data-panel filters" @submit.prevent="search">
      <label>开始月份<input v-model="draft.start_month" type="month" required :aria-invalid="!!filterError"></label>
      <label>结束月份<input v-model="draft.end_month" type="month" required :aria-invalid="!!filterError"></label>
      <label v-if="collection">余额截至日<input v-model="draft.as_of" type="date" aria-describedby="analysis-cutoff"></label>
      <label v-if="departments.length || draft.department_id">项目当前部门<select v-model="draft.department_id"><option value="">全部授权部门</option>
        <option v-for="d in departments" :key="d.id" :value="String(d.id)">{{d.name}}</option></select></label>
      <label>项目名称<input v-model.trim="draft.project_name" type="search" placeholder="输入项目名称" maxlength="128"></label>
      <div class="filter-actions"><a-button @click="reset" :disabled="loading">重置</a-button><a-button type="primary" html-type="submit" :loading="loading">查询</a-button></div>
      <p v-if="filterError" role="alert">{{filterError}}</p>
    </form>
    <p v-if="collection" id="analysis-cutoff" class="explain">到账、退款和净核销按所选期间统计。未核销款和应收余额取截至日，留空取所选期末。</p>
    <p v-else-if="!overview" class="explain">最终结款额按实际结款月归集。净开票额按票据发生月计入，含冲红、作废冲减及重开。</p>
    <div v-if="loading" class="data-panel loading" role="status"><span>正在读取{{title}}…</span><i v-for="n in 6" :key="n"></i></div>
    <div v-else-if="error" class="data-panel state" role="alert">
      <h2>{{forbidden?'无权访问该看板':'看板加载失败'}}</h2>
      <p>{{forbidden?(overview?'请联系管理员核对项目对账、结算、发票和到账凭据的查看范围及字段权限。':'请联系管理员核对项目对账和原单字段授权。'):error}}</p>
      <a-button @click="load">重新查询</a-button>
    </div>
    <template v-else-if="report">
      <div v-if="!report.count" class="data-panel state"><h2>当前条件下没有可查看的项目</h2><p>请调整月份、部门或项目名称后查询。</p><a-button @click="reset">清空筛选</a-button></div>
      <template v-else>
        <p class="query-status" role="status">{{report.start_month}} 至 {{report.end_month}} · 共 {{report.count}} 个项目<span v-if="collection && report.as_of"> · 余额截至 {{report.as_of}}</span></p>
        <div class="cards" v-if="cards.length"><div class="data-panel kpi" v-for="k in cards" :key="k" :data-metric="k" :class="{'service-payment':overview && k==='invoiced'}">
          <span>{{metricLabels[k]}}（元）</span><strong>{{money(report.totals[k])}}</strong>
          <template v-if="overview"><p class="metric-basis">{{explanations[k]}}</p><small v-if="k==='cash'">同期退款另计 {{money(report.totals.refunds)}} 元</small></template>
          <small v-if="k==='net_cash' && fields.includes('cash') && fields.includes('refunds')">到账 {{money(report.totals.cash)}} 元，退款 {{money(report.totals.refunds)}} 元</small>
        </div></div>
        <p v-else class="state">当前授权范围没有可显示的汇总金额，请核对财务原单字段权限。</p>
        <div class="charts" v-if="!overview && (primaryTrend.length || secondaryTrend.length)">
          <FinanceTrend v-if="primaryTrend.length" class="data-panel chart-panel" :title="collection?'到账与核销趋势':'收入与开票趋势'" :rows="report.trend" :metrics="primaryTrend"/>
          <FinanceTrend v-if="secondaryTrend.length" class="data-panel chart-panel" :title="collection?'月末余额走势':'逐月结款与开票差额'" :rows="report.trend" :metrics="secondaryTrend"/>
        </div>
        <a-button v-if="overview" class="project-toggle" :aria-expanded="showProjects" @click="showProjects=!showProjects">{{showProjects?'收起项目明细':'按项目核对原单'}}</a-button>
        <section v-if="showProjects" class="data-panel ledger" aria-label="项目明细"><header><h2>项目明细</h2><span>金额单位　元</span></header>
          <div class="table-scroll" tabindex="0" aria-label="项目明细表，可横向滚动"><table><thead><tr><th>项目名称</th><th v-for="k in fields" :key="k" class="number">{{metricLabels[k]}}</th><th class="actions">操作</th></tr></thead>
            <tbody><tr v-for="row in report.results" :key="row.project_id"><td :title="row.project_name">{{row.project_name||'项目 #'+row.project_id}}</td>
              <td v-for="k in fields" :key="k" class="number">{{Object.hasOwn(row,k)?money(row[k]):'—'}}</td><td class="actions"><a-button type="link" @click="openDetails(row)">查看原单</a-button></td></tr></tbody>
          </table></div>
          <a-pagination class="pager" :total="report.count" :current="page" :page-size="pageSize" :page-size-options="['10','20','50','100']" show-size-changer show-quick-jumper @change="changePage"/>
        </section>
      </template>
    </template>
    <a-drawer :open="!!project" :width="'min(560px,100vw)'" :title="project?.project_name+' · 原单明细'" @close="closeDetails">
      <div v-if="docBusy" class="loading" role="status">正在读取项目原单…</div>
      <div v-else-if="docError" role="alert"><p>{{docForbidden?'没有当前项目原单的查看权限。':docError}}</p><a-button @click="changeDocPage(docPage,docSize)">重试</a-button></div>
      <div v-else-if="docs" class="documents">
        <p v-if="!docs.count">当前条件下没有可查看的原单，请返回调整筛选条件。</p>
        <template v-else>
          <p>{{applied.start_month}} 至 {{applied.end_month}} · 共 {{docs.count}} 条原单记录</p>
          <ul><li v-for="(row,i) in docs.results" :key="[row.kind,row.source_resource,row.source_id,row.on,i].join(':')">
            <div><strong>{{row.kind}}</strong><span>{{row.on}}</span></div>
            <div><router-link v-if="original(row)" :to="original(row)!">{{row.label || '查看原单 #'+row.source_id}}</router-link><span v-else>{{row.label||'-'}}</span>
              <span class="number">{{money(row.amount)}} 元</span></div>
          </li></ul>
          <a-pagination class="pager" size="small" :total="docs.count" :current="docPage" :page-size="docSize" show-size-changer :page-size-options="['10','20','50','100']" @change="changeDocPage"/>
        </template>
      </div>
    </a-drawer>
  </section>
</template>
<style scoped src="./finance-analysis.css"></style>
