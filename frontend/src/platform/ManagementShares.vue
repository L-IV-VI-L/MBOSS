<script setup lang="ts">
/** 管理人员分摊时先选成本原单，再选择参加的项目并核对金额与余额。 */
import { computed, ref } from 'vue'
import { formatDateTime } from '../shared/dateTime'
import { allPages, errorMessage, request } from './api'

interface Cost {id:number;employee_name?:string;period_month?:string;status_code?:string;cost_amount?:string}
interface Project {id:number;name:string}
interface InputLine {key:number;project?:number;method:'percent'|'amount';value:string}
interface Review {prior_batch_id:number|null;source_amount:string;allocated_amount:string;unallocated_amount:string;
  projects:{id:number;name:string;amount:string;rounding:string}[]}
interface Version {id:number;revision:number;cost_id:number;at:string;participates:boolean;reason:string;total:string;allocated:string;remaining:string;
  projects:{id:number;name:string;amount:string;percent:string|null}[]}
const emit=defineEmits<{saved:[]}>()
const endpoint='/api/pm/labor-shares/management-'
const opened=ref(false),busy=ref(false),error=ref(''),notice=ref('')
const costs=ref<Cost[]>([]),projects=ref<Project[]>([]),cost=ref<number>(),participation=ref('')
const lines=ref<InputLine[]>([]),history=ref<Version[]>([]),reason=ref(''),report=ref<Review>()
let key=0
const ready=computed(()=>cost.value && reason.value.trim() && (participation.value==='no' ||
  (participation.value==='yes' && lines.value.length>0 && lines.value.every(l=>l.project && l.value.trim()) &&
  new Set(lines.value.map(l=>l.project)).size===lines.value.length)))

function add() { lines.value.push({key:++key,method:'percent',value:''}); report.value=undefined }
function changeParticipation() { lines.value=[]; report.value=undefined; if(participation.value==='yes') add() }
async function refreshHistory() {
  const response=await request<{versions:Version[]}>(endpoint+'history/','POST',{cost_id:cost.value})
  history.value=response.versions
}
async function chooseCost() {
  history.value=[]; report.value=undefined; participation.value=''; lines.value=[]; reason.value=''; error.value=''
  if (!cost.value) return
  busy.value=true
  try { await refreshHistory() } catch(e) { error.value=errorMessage(e) } finally { busy.value=false }
}
async function start() {
  opened.value=true; error.value=''; notice.value=''; busy.value=true; cost.value=undefined; history.value=[]; report.value=undefined
  try {
    const [available, options]=await Promise.all([allPages<Cost>('/api/hr/employee-costs/'),allPages<Project>('/api/pm/projects/')])
    costs.value=available.filter(row=>row.status_code==='CONFIRMED' && row.cost_amount && row.cost_amount!=='***')
    projects.value=options.filter(p=>p.name && p.name!=='***')
  } catch(e) {error.value=errorMessage(e)} finally {busy.value=false}
}
async function submit() {
  if (!ready.value || busy.value) return
  busy.value=true; error.value=''; notice.value=''
  const body={cost_id:cost.value,participates:participation.value==='yes',reason:reason.value.trim(),
    projects:lines.value.map(l=>({project_id:l.project,[l.method]:l.value.trim()}))}
  try {
    if (!report.value) { report.value=await request<Review>(endpoint+'review/','POST',body); return }
    await request(endpoint+'confirm/','POST',{...body,prior_batch_id:report.value.prior_batch_id})
    notice.value='已确认管理层分摊'; report.value=undefined; participation.value=''; reason.value=''; lines.value=[]
    await refreshHistory(); emit('saved')
  } catch(e) { error.value=errorMessage(e); report.value=undefined } finally {busy.value=false}
}
</script>

<template>
  <a-button @click="start">管理层成本分摊</a-button>
  <a-modal :open="opened" title="管理层成本分摊" :footer="null" :mask-closable="false" :closable="!busy" :keyboard="!busy" @cancel="opened=false">
    <form class="management-share" @submit.prevent="submit">
      <label>人员成本原单<select v-model="cost" :disabled="busy" @change="chooseCost"><option :value="undefined">选择已确认的成本</option>
        <option v-for="c in costs" :key="c.id" :value="c.id">{{ c.period_month?.slice(0,7) }} · {{ c.employee_name || '成本原单' }} #{{ c.id }}</option></select></label>
      <template v-if="cost">
        <label>是否参与项目分摊<select v-model="participation" :disabled="busy || !!report" @change="changeParticipation"><option value="">请选择</option>
          <option value="yes">参与分摊</option><option value="no">本月不参与</option></select></label>
        <template v-if="participation==='yes'">
          <div v-for="(line,index) in lines" :key="line.key" class="share-line">
            <label>承担项目<select v-model="line.project" :disabled="busy || !!report"><option :value="undefined">选择项目</option>
              <option v-for="p in projects" :key="p.id" :value="p.id" :disabled="lines.some(l=>l.key!==line.key && l.project===p.id)">{{ p.name }}</option></select></label>
            <label>填写方式<select v-model="line.method" :disabled="busy || !!report" @change="line.value=''">
              <option value="percent">比例</option><option value="amount">指定金额</option></select></label>
            <label>{{ line.method==='percent' ? '分摊比例（%）' : '指定金额（元）' }}<input v-model="line.value" inputmode="decimal" required :disabled="busy || !!report" /></label>
            <a-button v-if="!report" type="link" :disabled="busy" @click="lines.splice(index,1)">移除项目</a-button>
          </div>
          <a-button v-if="!report" :disabled="busy || lines.length>=50" @click="add">添加项目</a-button>
        </template>
        <template v-if="participation"><label>分摊依据或更正原因<textarea v-model="reason" maxlength="1000" rows="2" :disabled="busy || !!report" required /></label>
          <div v-if="report" class="totals" role="status"><span>可分 {{report.source_amount}} 元</span><span>已分 {{report.allocated_amount}} 元</span><span>余额 {{report.unallocated_amount}} 元</span>
            <span v-for="p in report.projects" :key="p.id">{{p.name}} · {{p.amount}} 元<template v-if="p.rounding!=='0.00'">（含尾差 {{p.rounding}} 元）</template></span></div>
          <div class="actions"><a-button v-if="report" :disabled="busy" @click="report=undefined">修改明细</a-button>
            <a-button html-type="submit" type="primary" :disabled="!ready" :loading="busy">{{report ? '确认管理层分摊' : '核对分摊金额'}}</a-button></div>
        </template>
      </template>
      <p v-if="notice" role="status">{{notice}}</p><a-alert v-if="error" type="error" role="alert" :message="error" />
    </form>
    <section v-if="history.length"><h3>确认记录</h3><details v-for="v in history" :key="v.id">
      <summary>第 {{v.revision}} 版 · {{v.participates ? '参与分摊' : '本月不参与'}} · 已分 {{v.allocated}} 元</summary>
      <p>{{formatDateTime(v.at)}} · 人员成本 #{{v.cost_id}} · 可分 {{v.total}} 元 · 余额 {{v.remaining}} 元</p>
      <p v-for="p in v.projects" :key="p.id">{{p.name}} · {{p.amount}} 元<template v-if="p.percent!==null">（{{Number(p.percent)}}%）</template></p><p>{{v.reason}}</p>
    </details></section>
  </a-modal>
</template>

<style scoped>
.management-share,.management-share label {display:grid;gap:6px;min-width:0}.management-share {gap:14px}
.management-share input,.management-share select,.management-share textarea {width:100%;min-width:0;min-height:36px;border:1px solid var(--line);border-radius:6px;padding:4px 8px;background:var(--surface);color:inherit;font:inherit}
.share-line {display:grid;grid-template-columns:minmax(0,2fr) repeat(2,minmax(0,1fr));gap:8px;border-top:1px solid var(--line);padding-top:10px}.share-line button {justify-self:start}
.totals,.actions {display:flex;gap:8px 16px;flex-wrap:wrap}.totals {padding:10px;background:var(--canvas);font-variant-numeric:tabular-nums}.actions {justify-content:flex-end}
details {padding:8px 0;border-top:1px solid var(--line)} summary {cursor:pointer}
@media(max-width:600px){.share-line{grid-template-columns:1fr 1fr}.share-line label:first-child{grid-column:1/-1}.management-share select,.management-share input{min-height:44px}}
</style>
