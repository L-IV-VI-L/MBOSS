<script setup lang="ts">
/** 选定已确认的成本后先复算项目范围，月中变动按原单逐行确认。 */
import { computed, ref } from 'vue'
import { formatDateTime } from '../shared/dateTime'
import { cents, money } from '../shared/money'
import { allPages, errorMessage, request } from './api'
interface Cost {id:number;period_month?:string;employee_name?:string;status_code?:string;cost_amount?:string}
interface Review {basis:string;period_month:string;department_ids:number[];cost_amount:string;manual:boolean;prior_batch_id:number|null;
  noncommission_cost?:string;tail_count:number;adjusted_unit:string|null;remainder:string;
  projects:{id:number;name:string;periods:[string,string][];suggested:string|null;adjusted?:string|null;commission?:string}[]}
const props=defineProps<{chooseDepartments:boolean}>()
const emit=defineEmits<{saved:[]}>()
const open=ref(false), busy=ref(false), error=ref(''), success=ref('')
const costs=ref<Cost[]>([]), cost=ref<number>(), group=ref('CONTROLLER'), departments=ref<{id:number;name:string}[]>([])
const selected=ref<number[]>([]), reviewed=ref<Review>(), amounts=ref<Record<number,string>>({})
const checked=ref<number[]>([]), reason=ref(''), centProjects=ref<number[]>([])
const needsTail=computed(()=>reviewed.value && reviewed.value.remainder!=='0.00')
// 空白项目留待录入；有格式错误时停算，避免把无效金额当成零元。
function lineCents(id: number) {
  const value = amounts.value[id]?.trim() || ''
  return value.startsWith('-') ? undefined : cents(value)
}
function coversCommission(project: Review['projects'][number]) {
  const entered = lineCents(project.id)
  return entered !== undefined && entered >= (cents(project.commission ?? '0') ?? 0n)
}
const balance = computed(() => {
  const plan = reviewed.value
  if (!plan?.manual) return
  const costCents = cents(plan.cost_amount)
  if (costCents === undefined) return
  let allocated = 0n
  for (const project of plan.projects) {
    if (!amounts.value[project.id]?.trim()) continue
    const amount = lineCents(project.id)
    if (amount === undefined) return
    allocated += amount
  }
  return { allocated, difference: costCents - allocated }
})
function editAmount(id: number, event: Event) {
  amounts.value[id] = (event.target as HTMLInputElement).value
  checked.value = checked.value.filter(projectId => projectId !== id)
}
function displayBoundary(value: string) {
  return value.includes('T') ? formatDateTime(value) : value
}
const selectedCost = computed(() => costs.value.find(entry => entry.id === cost.value))
const selectedNames = computed(() => departments.value.filter(d => reviewed.value?.department_ids.includes(d.id)).map(d => d.name))
const ready=computed(()=>reviewed.value && checked.value.length===reviewed.value.projects.length && reason.value.trim()
  && (!reviewed.value.manual || (balance.value?.difference === 0n && reviewed.value.projects.every(coversCommission)))
  && (!needsTail.value || centProjects.value.length===reviewed.value.tail_count))
async function start(){
  open.value=true; busy.value=true; error.value=''; success.value=''; reviewed.value=undefined;cost.value=undefined
  group.value='CONTROLLER';selected.value=[];costs.value=[];departments.value=[]
  try {
    const entries=await allPages<Cost>('/api/hr/employee-costs/')
    costs.value=entries.filter(c=>c.status_code==='CONFIRMED' && c.cost_amount!=null && c.cost_amount!=='***')
  } catch(e){error.value=errorMessage(e)} finally{busy.value=false}
}
async function chooseGroup(){
  selected.value=[];error.value=''
  if(group.value!=='DEPT_MANAGER' || departments.value.length) return
  busy.value=true
  try { departments.value=(await allPages<{id:number;name:string}>('/api/hr/departments/')).filter(d=>!!d.name && d.name!=='***') }
  catch(e){error.value=errorMessage(e)} finally{busy.value=false}
}
function selection(){return {cost_id:cost.value,personnel_group_code:group.value,department_ids:selected.value}}
async function preview(){
  busy.value=true;error.value='';checked.value=[];reason.value='';amounts.value={};centProjects.value=[]
  try { reviewed.value=await request<Review>('/api/pm/labor-shares/count-review/','POST',selection()) }
  catch(e){error.value=errorMessage(e)} finally{busy.value=false}
}
async function confirm(){
  const plan=reviewed.value
  if(!plan || !ready.value || busy.value) return
  busy.value=true;error.value=''
  try {
    await request('/api/pm/labor-shares/count-confirm/','POST',{...selection(),basis:plan.basis,prior_batch_id:plan.prior_batch_id,
      change_reason:reason.value.trim(),cent_projects:centProjects.value,
      lines:plan.projects.map(p=>plan.manual?{project_id:p.id,amount:amounts.value[p.id]}:{project_id:p.id})})
    open.value=false;success.value='分摊已确认';emit('saved')
  } catch(e){error.value=errorMessage(e)} finally{busy.value=false}
}
</script>
<template>
  <a-button @click="start">按项目数分摊</a-button><span v-if="success" role="status">{{success}}</span>
  <a-modal v-model:open="open" title="核对项目人工分摊" :footer="null" :closable="!busy" :keyboard="!busy" :mask-closable="false">
    <form v-if="!reviewed" class="basis-form" @submit.prevent="preview">
      <label>已确认人员成本<select v-model="cost" required :disabled="busy">
        <option disabled :value="undefined">请选择人员和月份</option>
        <option v-for="c in costs" :key="c.id" :value="c.id">{{c.employee_name || '成本单'}} · {{c.period_month?.slice(0,7)}} · {{c.cost_amount}} 元 · #{{c.id}}</option>
      </select></label>
      <label>人员分类<select v-model="group" :disabled="busy" @change="chooseGroup">
        <option value="PM">项目负责人（PM）</option><option value="CONTROLLER">场控</option><option value="CONTENT">内容</option>
        <option v-if="props.chooseDepartments" value="DEPT_MANAGER">部门经理</option></select></label>
      <fieldset v-if="group==='DEPT_MANAGER'"><legend>纳入分摊的部门</legend>
        <label v-for="d in departments" :key="d.id" class="check"><input v-model="selected" type="checkbox" :value="d.id" :disabled="busy">{{d.name}}</label>
      </fieldset>
      <a-button html-type="submit" type="primary" :loading="busy" :disabled="!cost || (group==='DEPT_MANAGER' && !selected.length)">核对项目</a-button>
    </form>
    <form v-else class="basis-form" @submit.prevent="confirm">
      <p><strong v-if="selectedCost?.employee_name && selectedCost.employee_name !== '***'">{{selectedCost.employee_name}} · </strong>{{reviewed.period_month}} · 成本单 #{{cost}}</p>
      <p>人员成本 <strong>{{reviewed.cost_amount}} 元</strong> · 共 {{reviewed.projects.length}} 个项目</p>
      <p v-if="reviewed.noncommission_cost">其中 {{reviewed.noncommission_cost}} 元为非提成人工，各项目单独承担本项目的提成。</p>
      <p v-if="selectedNames.length">纳入分摊的部门：{{ selectedNames.join('、') }}</p>
      <p v-if="reviewed.prior_batch_id">本次将更正分摊批次 #{{reviewed.prior_batch_id}}。</p>
      <p v-if="reviewed.manual">本月项目范围有变动。请核对有效期间，逐项填写并勾选确认。</p>
      <div v-for="p in reviewed.projects" :key="p.id" class="line">
        <label class="check"><input v-model="checked" type="checkbox" :value="p.id"
          :disabled="busy || (reviewed.manual && !coversCommission(p))">确认{{p.name}}</label>
        <label v-if="reviewed.manual" class="amount">承担金额（元）
          <input :value="amounts[p.id]" :aria-label="p.name+'承担金额（元）'" required inputmode="decimal"
            :disabled="busy" :aria-invalid="!!amounts[p.id]?.trim() && lineCents(p.id) === undefined"
            :aria-describedby="amounts[p.id]?.trim() && lineCents(p.id) === undefined ? 'amount-error-'+p.id : undefined"
            @input="editAmount(p.id, $event)">
        </label>
        <span v-else class="amount">{{centProjects.includes(p.id) ? (p.adjusted ?? reviewed.adjusted_unit) : p.suggested}} 元</span>
        <small v-if="p.commission">本项目提成 {{p.commission}} 元</small>
        <small v-if="reviewed.manual && lineCents(p.id) !== undefined && !coversCommission(p)">承担金额须包含本项目的提成。</small>
        <small v-if="amounts[p.id]?.trim() && lineCents(p.id) === undefined" :id="'amount-error-'+p.id">
          请输入非负金额，整数最多 16 位，小数最多 2 位。
        </small>
        <small v-if="reviewed.manual">有效期间（不含结束{{group==='DEPT_MANAGER' ? '时刻，北京时间' : '日'}}）
          <span v-for="[from, until] in p.periods" :key="from+'-'+until">{{displayBoundary(from)}} 至 {{displayBoundary(until)}}</span>
        </small>
      </div>
      <div v-if="reviewed.manual" class="totals" role="status" aria-label="人工分摊核对">
        <span>已确认 {{checked.length}} / {{reviewed.projects.length}} 个项目</span>
        <template v-if="balance">
          <span>已填合计 <strong>{{money(balance.allocated)}} 元</strong></span>
          <span v-if="balance.difference > 0n">待分摊 <strong>{{money(balance.difference)}} 元</strong></span>
          <span v-else-if="balance.difference < 0n">超出 <strong>{{money(-balance.difference)}} 元</strong></span>
          <span v-else>金额已平</span>
        </template>
        <span v-else>请修正金额后核对合计</span>
      </div>
      <fieldset v-if="needsTail"><legend>尾差 {{reviewed.remainder}} 元，请选 {{reviewed.tail_count}} 个项目各调整一分钱</legend>
        <label v-for="p in reviewed.projects" :key="p.id" class="check"><input v-model="centProjects" type="checkbox" :value="p.id" :disabled="busy" @change="checked=[]">{{p.name}}</label>
      </fieldset>
      <label>分摊依据<input v-model="reason" required maxlength="1000" :disabled="busy"></label>
      <div class="controls"><a-button :disabled="busy" @click="reviewed=undefined">重新选择</a-button>
        <a-button html-type="submit" type="primary" :disabled="!ready" :loading="busy">确认分摊</a-button></div>
    </form>
    <a-alert v-if="error" role="alert" type="error" :message="error" show-icon />
  </a-modal>
</template>
<style scoped>
.basis-form,.basis-form label{display:grid;gap:6px;min-width:0}.basis-form{gap:14px}.basis-form p{margin:0}
.basis-form select,.basis-form input:not([type=checkbox]){min-width:0;width:100%;min-height:36px;border:1px solid var(--line);border-radius:6px;padding:4px 8px;color:inherit;background:var(--surface)}
.basis-form .check,.controls{display:flex;align-items:center;gap:8px}.line{display:grid;grid-template-columns:minmax(0,1fr) minmax(5rem,8rem);gap:12px;align-items:center}.controls{justify-content:flex-end}
.line{border-top:1px solid var(--line);padding-top:10px;row-gap:4px}
.line small{grid-column:1/-1;color:var(--muted)}.line small span{display:block}
.line .amount,.amount input{text-align:right;font-variant-numeric:tabular-nums}
.totals{display:flex;flex-wrap:wrap;gap:4px 16px;padding:10px 12px;background:var(--canvas);border-radius:6px;font-variant-numeric:tabular-nums}
@media(max-width:480px){.basis-form .check,.basis-form input:not([type=checkbox]){min-height:44px}}
</style>
