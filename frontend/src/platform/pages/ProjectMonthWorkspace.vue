<script setup lang="ts">
import { Skeleton as ASkeleton } from 'ant-design-vue'
/** 同一业务月中的品牌选择直接关联原核对版本、正式月结及项目异常。 */
import { computed, onBeforeUnmount, ref, watch } from 'vue'
import { useRoute, useRouter, type LocationQueryRaw } from 'vue-router'
import { ApiError, errorMessage, request } from '../api'
import { onVisibleRefresh, temporaryFailure, updatedTime } from '../refresh'
import { session } from '../session'
import { exceptionApi, exceptionMenu, exceptionMonth, exceptionPath, exceptionStates, type List } from '../projectExceptions'
import ProjectMonthClose from '../ProjectMonthClose.vue'
import ProjectCostEntry from '../ProjectCostEntry.vue'
import { money } from '../financeAnalysis'
import ProjectMonthFinance from './ProjectMonthFinance.vue'
import MonthLaborSources, { type LaborOriginal } from './MonthLaborSources.vue'
import ClientDeliveryPanel from './ClientDeliveryPanel.vue'
import UiIcon from '../../shared/UiIcon.vue'

type Option = {review?:number;result?:number;project_id?:number;name?:string}
type Options = {projects:Option[];available:string[]}
type Review = {income_basis?:string;labor_basis?:string;expense_basis?:string;source_issue?:string;source_digest?:string;has_source_issues?:boolean;base_result_id?:number|null;actions:string[];pending_labor?:LaborOriginal[]}
type Result = Partial<Record<'selected_income_amount'|'total_cost'|'labor_cost'|'profit_amount',string|null>> & {
  revision_no?:number; requires_source_review?:boolean; result_basis_code?:string; income_basis_code?:string;workspace_labor?:LaborOriginal[]
}
const route=useRoute(),router=useRouter()
const can=(menu:string)=>session.menus.some(entry=>entry.code===menu)
const reviewMenu='pm.close_review.menu.manage', resultMenu='pm.month_result.menu.manage'
const monthPattern=/^\d{4}-(0[1-9]|1[0-2])$/
const month=computed(()=>typeof route.query.period_month==='string' && monthPattern.test(route.query.period_month) ? route.query.period_month : exceptionMonth())
const keyOf=(o:Option)=>o.project_id?'p'+o.project_id:o.review?'v'+o.review:'r'+o.result
const labelOf=(o:Option)=>o.name || (o.project_id?'项目编号 '+o.project_id:o.review?'核对单编号 '+o.review:'月结单编号 '+o.result)
const selectedKey=computed(()=>typeof route.query.project_id==='string'?'p'+route.query.project_id:String(route.query.workspace_ref||''))
const options=ref<Option[]>([]),optionsBusy=ref(false),optionsError=ref(''),available=ref<string[]>([])
const current=computed(()=>options.value.find(p=>keyOf(p)===selectedKey.value))
const review=ref<Review>(),result=ref<Result>(),issues=ref<List>(),detailBusy=ref(false)
const reviewError=ref(''),resultError=ref(''),issuesError=ref('')
const editing=ref<'close'|'cost'>(), optionSeq=ref(0),detailSeq=ref(0)
const checkedAt=ref(''), refreshWarning=ref(''), checking=ref(false), refreshCount=ref(0)
const metricLabels={selected_income_amount:'月结采用收入',total_cost:'本月总成本',profit_amount:'项目利润'} as const
const metrics=computed(()=>Object.entries(metricLabels).flatMap(([key,label])=>{
  const value=result.value?.[key as keyof typeof metricLabels]
  return value!==undefined && value!=='***' ? [{key,label,amount:value,formatted:value===null?'待复核':money(value)}] : []
}))
const showEquation=computed(()=>metrics.value.length===3 && metrics.value.every(item=>item.amount!==null))
const status=computed(()=>{
  if(detailBusy.value)return '读取中'
  if(reviewError.value || resultError.value)return '状态待读取'
  if(result.value?.requires_source_review===true)return '来源待复核'
  if(result.value)return '已有确认月结'
  if(review.value?.has_source_issues)return '来源待处理'
  if(review.value?.actions.includes('close_month'))return '待核对确认'
  return '待核对'
})
const hasVersion=computed(()=>Number.isSafeInteger(result.value?.revision_no))
const canClose=computed(()=>!!review.value?.actions.includes('close_month'))
const needsReview=computed(()=>result.value?.requires_source_review===true)
const nextStep=computed(()=>{
  if(result.value && !needsReview.value)return ''
  if(reviewError.value || resultError.value)return '重新读取月结状态'
  if(review.value?.has_source_issues)return '项目经办人核对下列来源，再交月结经办人复核'
  if(needsReview.value)return '月结经办人复核已变更的来源'
  return canClose.value?'月结经办人核对成本并确认本月结果':'等待月结经办人核对来源'
})
const contextQuery=computed(()=>({from_month_workspace:'1',period_month:month.value,...(current.value?.project_id?{project_id:String(current.value.project_id)}:{workspace_ref:selectedKey.value})}))
const exceptionQuery=computed(()=>({...contextQuery.value,month:month.value}))
function choose(key:string,newMonth=month.value,replace=false){
  if(!monthPattern.test(newMonth))return
  const query:LocationQueryRaw={...route.query,period_month:newMonth}
  delete query.project_id;delete query.workspace_ref
  if(key.startsWith('p'))query.project_id=key.slice(1)
  else if(key)query.workspace_ref=key
  void router[replace?'replace':'push']({path:'/pm',query})
}
function pickProject(event:Event){choose((event.target as HTMLSelectElement).value)}
function pickMonth(event:Event){const input=event.target as HTMLInputElement;if(monthPattern.test(input.value))choose(selectedKey.value,input.value);else input.value=month.value}
function describe(option:Option){
  const label=labelOf(option)
  return options.value.filter(row=>labelOf(row)===label).length>1 ? label+'（编号 '+(option.project_id||option.review||option.result)+'）':label
}
// 后台更新相同品牌时保留组件及核对草稿。只有品牌、月份或原单身份变化才重新挂载。
const recordKey=computed(()=>[month.value,selectedKey.value,current.value?.review,current.value?.result,current.value?.project_id].join('/'))
async function loadOptions(quiet=false){
  const seq=++optionSeq.value,when=month.value
  if(!quiet){optionsBusy.value=true;optionsError.value='';options.value=[];available.value=[];checkedAt.value=''}
  checking.value=true;refreshWarning.value=''
  try {
    const paths=[...(can(reviewMenu)?['close-reviews']:[]),...(can(resultMenu)?['month-results']:[])]
    let data:Options|undefined
    for(const path of paths){
      try {data=await request<Options>('/api/pm/'+path+'/workspace-projects/?period_month='+when);break}
      catch(e){if(!(e instanceof ApiError && e.status===403))throw e}
    }
    if(seq!==optionSeq.value)return
    if(!data?.available.length){options.value=[];available.value=[];optionsError.value='当前账号没有按结算月读取项目的权限。';return}
    optionsError.value=''
    const previousKey=recordKey.value
    available.value=data.available
    options.value=data.projects.sort((a,b)=>labelOf(a).localeCompare(labelOf(b),'zh-CN')||(a.project_id||a.review||a.result||0)-(b.project_id||b.review||b.result||0))
    if(!selectedKey.value && options.value.length)choose(keyOf(options.value[0]),when,true)
    else if(quiet && current.value && previousKey===recordKey.value){
      await loadRecord(true)
      if(seq===optionSeq.value)refreshCount.value++
    }
  }catch(e){if(seq===optionSeq.value){
    if(quiet && temporaryFailure(e) && options.value.length)refreshWarning.value='暂时无法更新，保留上次核对结果。'
    else {options.value=[];available.value=[];optionsError.value=errorMessage(e)}
  }}
  finally{if(seq===optionSeq.value){optionsBusy.value=false;checking.value=false}}
}
async function loadRecord(quiet=false){
  const seq=++detailSeq.value,active=current.value,when=month.value
  if(!quiet){editing.value=undefined;review.value=undefined;result.value=undefined;issues.value=undefined;checkedAt.value='';refreshWarning.value=''}
  reviewError.value='';resultError.value='';issuesError.value=''
  detailBusy.value=!!active && !quiet
  if(!active)return
  if(!active.result)result.value=undefined
  let complete=true
  // 某一类原单未授权时不影响另外已授权的月结数据；迟到响应不能覆盖后来选择的项目。
  async function read<T>(url:string,show:(data:T)=>void,fail:(message:string)=>void){
    try{const data=await request<T>(url);if(seq===detailSeq.value)show(data)}
    catch(e){if(seq===detailSeq.value){
      complete=false
      if(quiet && temporaryFailure(e))refreshWarning.value='暂时无法更新，保留上次核对结果。'
      else fail(errorMessage(e))
    }}
  }
  await Promise.all([
    active.review && read<Review>('/api/pm/close-reviews/'+active.review+'/?period_month='+when,v=>{
      review.value=v
      if(editing.value && !v.actions.includes(editing.value==='close'?'close_month':'register_cost'))editing.value=undefined
    },t=>{review.value=undefined;editing.value=undefined;reviewError.value=t}),
    active.result && read<Result>('/api/pm/month-results/'+active.result+'/',v=>result.value=v,t=>{result.value=undefined;resultError.value=t}),
    active.project_id && can(exceptionMenu) && read<List>(exceptionApi+'?'+new URLSearchParams({project_id:String(active.project_id),month:when,page_size:'3'}),v=>issues.value=v,t=>{issues.value=undefined;issuesError.value=t})
  ])
  if(seq===detailSeq.value){detailBusy.value=false;if(complete)checkedAt.value=updatedTime()}
}
const sources=computed(()=>[
  {label:'最终结款依据',value:review.value?.income_basis,empty:'本月尚无已确认结款'},
  {label:'项目费用来源',value:review.value?.expense_basis,empty:'本月没有已归集的费用来源'}
].filter(row=>row.value!==undefined && row.value!=='***'))
const stages=computed(()=>{
  const selected=review.value
  const steps=[
    {label:'结款原单',basis:selected?.income_basis,present:'已有结款依据',missing:'待补结款依据'},
    {label:'项目人工',basis:selected?.labor_basis,present:'已有分摊批次',missing:'待补人工分摊'},
    {label:'费用归集',basis:selected?.expense_basis,present:'已有费用来源',missing:'本月无费用来源'},
  ].filter(s=>s.basis!==undefined && s.basis!=='***').map(s=>({label:s.label,value:s.basis?s.present:s.missing,tone:s.basis?'ready':'neutral'}))
  steps.push({label:'项目月结',value:status.value,tone:reviewError.value||resultError.value?'neutral':result.value&&!result.value.requires_source_review?'ready':'current'})
  return steps
})
watch(month,()=>loadOptions(),{immediate:true})
watch(recordKey,(key,previous)=>{
  // 同一份核对单新增月结结果时，刷新原单与动作，保留经办人正在填写的核对表。
  const sameReview=!!previous && key.split('/').slice(0,3).join('/')===previous.split('/').slice(0,3).join('/')
  void loadRecord(sameReview)
},{immediate:true})
watch(()=>can(exceptionMenu),allowed=>{if(!allowed){issues.value=undefined;void loadRecord(true)}})
onVisibleRefresh(()=>{if(!checking.value && !detailBusy.value)void loadOptions(true)})
onBeforeUnmount(()=>{optionSeq.value++;detailSeq.value++})
</script>
<template>
  <section class="monthly-workspace" aria-labelledby="project-workspace-title">
    <header class="workspace-head">
      <div><h1 id="project-workspace-title">项目月结工作台</h1></div>
      <label>品牌项目<select :value="selectedKey" aria-label="月结品牌项目" :disabled="optionsBusy||!options.length" @change="pickProject">
        <option v-if="!current" :value="selectedKey">{{ optionsBusy?'正在读取项目':'请选择品牌项目' }}</option>
        <option v-for="project in options" :key="keyOf(project)" :value="keyOf(project)">{{describe(project)}}</option>
      </select></label>
      <label>结算月<input type="month" aria-label="项目结算月" min="1000-01" max="9998-12" :value="month" @change="pickMonth"></label>
      <template v-if="current && !detailBusy">
        <a-tag :color="result && !needsReview?'green':'blue'">{{status}}<template v-if="hasVersion"> · 第 {{result?.revision_no}} 版</template></a-tag>
        <router-link v-if="result && current.result && (!needsReview || !canClose)" class="primary-link" :to="{path:'/pm/month-results',query:{...contextQuery,workspace_record:String(current.result),view_month_result:String(current.result)}}">查看月结原单</router-link>
        <a-button v-else-if="canClose" type="primary" @click="editing='close'">{{needsReview?'复核已确认月结':'核对并办理月结'}}</a-button>
      </template>
    </header>
    <a-alert v-if="optionsError" type="warning" :message="optionsError" show-icon><template #action><a-button size="small" @click="loadOptions()">重试</a-button></template></a-alert>
    <a-skeleton v-else-if="optionsBusy" :paragraph="{rows:3}" aria-label="正在读取本月品牌"/>
    <a-empty v-else-if="!current" :description="options.length?'所选品牌在本月没有可查看的月结记录，请切换品牌或月份。':'本月没有可查看的品牌项目，可切换结算月。'"/>
    <template v-else>
      <section class="workspace-card settlement-summary" aria-label="项目月结进度">
        <div class="section-head"><h3>月结进度与金额</h3>
          <div class="summary-tools"><small v-if="checkedAt">上次更新 {{checkedAt}}</small>
            <a-button size="small" :loading="checking" @click="loadOptions(true)">刷新</a-button></div>
        </div>
        <p v-if="refreshWarning" role="status">{{refreshWarning}}</p>
        <a-skeleton v-if="detailBusy" :paragraph="{rows:2}"/>
        <template v-else>
          <p v-if="nextStep" class="source-state"><strong>下一步</strong>　{{nextStep}}</p>
          <p v-if="review?.source_issue && (review.has_source_issues || !result && review.actions.includes('close_month'))" class="source-state"><strong>本月待核</strong> {{ review.source_issue }}</p>
          <p v-if="reviewError||resultError" role="status">{{ reviewError||resultError }} <a-button size="small" @click="loadRecord(true)">重新读取</a-button></p>
          <p v-else-if="!result && available.includes('pm.month_result')" class="muted">当前可见范围内没有本月已确认的月结原单。</p>
          <dl v-if="metrics.length" class="metric-grid" aria-label="项目月结金额">
            <div v-for="item in metrics" :key="item.key" :data-amount="item.key"
              :class="{'is-loss':item.key==='profit_amount' && Number(item.amount)<0}">
              <dt><span v-if="showEquation && item.key!=='selected_income_amount'" class="equation-symbol" aria-hidden="true">{{item.key==='total_cost'?'−':'='}}</span>{{item.label}}</dt>
              <dd><span class="metric-value" :class="{'pending-value':item.amount===null}">{{item.formatted}}</span><span v-if="item.amount!==null" class="metric-unit">元</span>
                <small v-if="item.key==='total_cost' && result?.labor_cost!==undefined && result.labor_cost!=='***'" class="cost-note">其中人工 {{money(result.labor_cost)}}<template v-if="result.labor_cost!==null"> 元</template></small>
              </dd>
            </div>
          </dl>
          <p v-if="result?.total_cost===undefined && result?.labor_cost!==undefined && result.labor_cost!=='***'">项目人工成本 {{money(result.labor_cost)}} 元</p>
          <ol class="month-stages" aria-label="项目月结各项进度">
            <li v-for="step in stages" :key="step.label" :data-tone="step.tone">
              <span class="stage-mark" aria-hidden="true"><UiIcon v-if="step.tone==='ready'" name="check"/></span>
              <strong>{{step.label}}</strong><span class="stage-state">{{step.value}}</span>
            </li>
          </ol>
        </template>
      </section>
      <ProjectMonthFinance v-if="current.project_id && can('finance.reconciliation.menu.list')" :project="current.project_id" :month="month" :refresh-count="refreshCount"/>
      <ClientDeliveryPanel v-if="current.project_id && result && can(resultMenu)" :key="current.project_id+'-'+month"
        :project="current.project_id" :month="month" @disputed="loadRecord(true)"/>
      <section v-if="review || result?.workspace_labor?.length" class="workspace-card" aria-label="月结办理依据">
        <div class="section-head"><h3>月结办理依据</h3>
          <router-link v-if="review && current.review" :to="{path:'/pm/close-reviews',query:{...contextQuery,workspace_record:String(current.review)}}">查看月结核对单</router-link>
          <a-button v-if="canClose && result && !needsReview" @click="editing='close'">复核已确认月结</a-button>
          <router-link v-if="needsReview && canClose && current.result" :to="{path:'/pm/month-results',query:{...contextQuery,workspace_record:String(current.result),view_month_result:String(current.result)}}">查看月结原单</router-link>
          <a-button v-if="review?.actions.includes('register_cost')" @click="editing='cost'">登记主营成本</a-button></div>
        <dl class="basis-list"><div v-for="item in sources" :key="item.label"><dt>{{item.label}}</dt><dd>{{item.value||item.empty}}</dd></div></dl>
        <MonthLaborSources :key="month+'/'+selectedKey" :month="month" :result-id="result?current.result:undefined" :review-id="current.review"
          :rows="result?result.workspace_labor:review?.pending_labor" :basis="review?.labor_basis" :refresh-count="refreshCount"/>
      </section>
      <section v-if="issues||issuesError" class="workspace-card" aria-label="本月项目异常">
        <div class="section-head"><h3>本月项目异常<small v-if="issues"> {{issues.count}} 条</small></h3>
          <router-link v-if="issues" :to="{path:exceptionPath,query:exceptionQuery}">查看本月异常</router-link></div>
        <p v-if="issuesError" role="status">{{issuesError}} <a-button size="small" @click="loadRecord(true)">重新读取</a-button></p>
        <p v-else-if="!issues?.count" class="muted">本项目在该月没有可见的异常记录。</p>
        <div v-else v-for="(item,index) in issues.results" :key="item.id||index" class="issue-row"><span>{{item.title||'项目异常'}}</span><span>{{item.assignee_label}}</span><a-tag v-if="item.status">{{exceptionStates[item.status]}}</a-tag>
          <router-link v-if="item.id" :to="{path:exceptionPath,query:{...exceptionQuery,exception_id:String(item.id)}}">查看详情</router-link></div>
      </section>
    </template>
    <ProjectMonthClose v-if="editing==='close'&&current?.review" :version="current.review" :month="month" :latest-digest="review?.source_digest" :latest-result="review?.base_result_id" @close="editing=undefined" @saved="loadOptions()"/>
    <ProjectCostEntry v-if="editing==='cost'&&current?.review" :version="current.review" :month="month" @close="editing=undefined" @saved="loadOptions()"/>
  </section>
</template>
<style scoped>
.monthly-workspace{display:grid;min-width:0;gap:var(--space-4);margin-bottom:var(--space-6)}
.workspace-head,.section-head,.issue-row{display:flex;align-items:center;flex-wrap:wrap;gap:var(--space-3)}
.workspace-head>div,.section-head>:first-child,.issue-row>:first-child{margin-right:auto}
.primary-link{display:inline-flex;align-items:center;padding:var(--space-2) var(--space-4);border-radius:var(--radius-lg);background:var(--primary);color:var(--surface);font-weight:var(--fw-medium)}
.primary-link:hover,.primary-link:focus-visible{color:var(--surface);text-decoration:underline}
.workspace-head label{display:grid;gap:var(--space-1);font-size:var(--el-font-size-small);color:var(--muted)}
.workspace-head select,.workspace-head input{min-height:2.25rem;max-width:100%;padding:0 var(--space-3);border:1px solid var(--el-border-color);border-radius:var(--radius-md);background:var(--surface);color:var(--ink)}
.workspace-head select{width:15rem}.workspace-card{padding:var(--space-5);background:var(--surface);border:1px solid var(--line);border-radius:var(--radius-card);min-width:0}
.monthly-workspace h1,.monthly-workspace h3,.monthly-workspace dl,.monthly-workspace dd,.section-head p{margin:0}
.monthly-workspace h1{font-size:var(--el-font-size-extra-large)}.monthly-workspace h3{font-size:var(--el-font-size-medium)}.monthly-workspace small,.section-head p,.muted,.metric-grid dt,.basis-list dt{color:var(--muted);font-weight:normal}
.source-state,.basis-list{margin-top:var(--space-4)!important}.source-state{padding:var(--space-3);background:var(--canvas);border-radius:var(--radius-md)}
.issue-row a,.section-head a{color:var(--primary)}
.settlement-summary { container-type: inline-size; }
.summary-tools { display: flex; align-items: center; gap: var(--space-3); }
.summary-tools small { font-size: var(--el-font-size-extra-small); font-variant-numeric: tabular-nums; }
.settlement-summary .metric-grid {
  display: grid;
  grid-auto-flow: column;
  grid-auto-columns: minmax(0, 1fr);
  margin-top: var(--space-4);
  overflow: hidden;
  background: var(--el-fill-color-light);
  border-radius: var(--radius-lg);
}
.metric-grid > div { position: relative; min-width: 0; padding: var(--space-4) var(--space-6); }
.metric-grid > div + div { border-inline-start: 1px solid var(--line); }
.metric-grid dt { font-size: var(--el-font-size-small); }
.metric-grid dd { margin-top: var(--space-1); overflow-wrap: anywhere; }
.metric-value {
  color: var(--ink);
  font: var(--fw-medium) var(--font-size-display)/var(--line-height-base) var(--el-font-family);
  font-variant-numeric: tabular-nums;
  letter-spacing: var(--letter-spacing-tight);
}
.metric-value.pending-value { font-size: var(--el-font-size-medium); letter-spacing: normal; }
.metric-unit { margin-inline-start: var(--space-1); color: var(--muted); font-size: var(--el-font-size-extra-small); }
.cost-note { display: block; font-size: var(--el-font-size-extra-small); font-variant-numeric: tabular-nums; }
.metric-grid [data-amount=profit_amount] { background: var(--el-color-primary-light-9); }
.metric-grid [data-amount=profit_amount] .metric-value { color: var(--el-color-primary-dark-2); }
.metric-grid .is-loss[data-amount] { background: var(--tone-red-bg); }
.metric-grid .is-loss[data-amount] .metric-value { color: var(--tone-red-fg); }
.equation-symbol {
  position: absolute;
  inset-inline-start: 0;
  top: 50%;
  transform: translate(-50%, -50%);
  display: grid;
  place-items: center;
  width: var(--space-5);
  height: var(--space-5);
  border: 1px solid var(--line);
  border-radius: var(--radius-pill);
  background: var(--surface);
  line-height: var(--line-height-none);
}
.month-stages {
  display: grid;
  grid-auto-flow: column;
  grid-auto-columns: minmax(0, 1fr);
  gap: var(--space-4);
  padding: 0;
  margin: var(--space-5) 0 0;
  list-style: none;
}
.month-stages li {
  display: grid;
  grid-template-columns: auto minmax(0, 1fr);
  align-items: center;
  column-gap: var(--space-2);
  row-gap: var(--space-1);
}
.month-stages strong { display: flex; align-items: center; gap: var(--space-3); font-weight: var(--fw-medium); }
.month-stages li:not(:last-child) strong::after { content: ''; flex: 1; border-top: 1px solid var(--line); }
.stage-state { grid-column: 2; color: var(--muted); font-size: var(--el-font-size-extra-small); }
.stage-mark {
  display: grid;
  place-items: center;
  width: var(--space-5);
  height: var(--space-5);
  box-sizing: border-box;
  border: 1px solid var(--el-border-color-dark);
  border-radius: var(--radius-pill);
}
.stage-mark .ui-icon { width: var(--space-3); height: var(--space-3); stroke-width: 2; }
[data-tone=ready] .stage-mark { border-color: transparent; background: var(--tone-teal-bg); color: var(--tone-teal-fg); }
[data-tone=current] .stage-mark { border-color: var(--primary); color: var(--primary); }
[data-tone=current] .stage-mark::after { content: ''; width: var(--space-2); height: var(--space-2); background: currentColor; border-radius: inherit; }
@container (max-width: 38rem) {
  .settlement-summary .metric-grid { grid-auto-flow: row; }
  .metric-grid > div {
    display: grid;
    grid-template-columns: minmax(6em, auto) minmax(0, 1fr);
    align-items: baseline;
    gap: var(--space-3);
    padding: var(--space-3) var(--space-4);
  }
  .metric-grid > div + div { border-inline-start: 0; border-top: 1px solid var(--line); }
  .metric-grid dd { margin-top: 0; text-align: right; }
  .metric-value { font-size: var(--el-font-size-extra-large); }
  .equation-symbol { display: none; }
  .month-stages { grid-template-columns: repeat(2, minmax(0, 1fr)); grid-auto-flow: row; }
  .month-stages li strong::after { display: none; }
  .summary-tools { gap: var(--space-2); }
}
.basis-list>div{display:grid;grid-template-columns:minmax(7rem,13%) 1fr;gap:var(--space-3);padding:var(--space-2) 0;border-top:1px solid var(--line)}.basis-list dd{overflow-wrap:anywhere}
.issue-row{border-top:1px solid var(--line);padding:var(--space-2) 0}.issue-row:first-of-type{margin-top:var(--space-3)}.issue-row>span{overflow-wrap:anywhere}
@media(max-width:700px){
  .workspace-head{display:grid;grid-template-columns:minmax(0,1fr) minmax(8.5rem,auto);align-items:end}
  .workspace-head>div{grid-column:1/-1}
  .workspace-head label{min-width:0}
  .workspace-head select,.workspace-head input{width:100%;min-width:0;box-sizing:border-box}
  .workspace-head .ant-tag{grid-column:1;justify-self:start;align-self:center;margin:0}
  .workspace-head .primary-link,.workspace-head .ant-btn{justify-self:end;white-space:nowrap}
  .workspace-card{padding:var(--space-3)}.basis-list>div{grid-template-columns:1fr;gap:var(--space-1)}
}
</style>
