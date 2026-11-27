<script setup lang="ts">
/** 选定已确认的成本后先复算项目范围，月中变动按原单逐行确认。 */
import { computed, ref } from 'vue'
import { allPages, errorMessage, request } from './api'
interface Cost {id:number;period_month?:string;employee_name?:string;status_code?:string;cost_amount?:string}
interface Review {basis:string;period_month:string;cost_amount:string;manual:boolean;prior_batch_id:number|null;
  tail_count:number;adjusted_unit:string|null;remainder:string; projects:{id:number;name:string;periods:[string,string][];suggested:string|null}[]}
const props=defineProps<{chooseDepartments:boolean}>()
const emit=defineEmits<{saved:[]}>()
const open=ref(false), busy=ref(false), error=ref(''), success=ref('')
const costs=ref<Cost[]>([]), cost=ref<number>(), group=ref('CONTROLLER'), departments=ref<{id:number;name:string}[]>([])
const selected=ref<number[]>([]), reviewed=ref<Review>(), amounts=ref<Record<number,string>>({})
const checked=ref<number[]>([]), reason=ref(''), centProjects=ref<number[]>([])
const needsTail=computed(()=>reviewed.value && reviewed.value.remainder!=='0.00')
const ready=computed(()=>reviewed.value && checked.value.length===reviewed.value.projects.length && reason.value.trim()
  && (!reviewed.value.manual || reviewed.value.projects.every(p=>/^\d+(\.\d{1,2})?$/.test(amounts.value[p.id]||'')))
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
        <label v-for="d in departments" :key="d.id" class="check"><input v-model="selected" type="checkbox" :value="d.id">{{d.name}}</label>
      </fieldset>
      <a-button html-type="submit" type="primary" :loading="busy" :disabled="!cost || (group==='DEPT_MANAGER' && !selected.length)">核对项目</a-button>
    </form>
    <form v-else class="basis-form" @submit.prevent="confirm">
      <p>{{reviewed.period_month}} · 人员成本 <strong>{{reviewed.cost_amount}} 元</strong> · 共 {{reviewed.projects.length}} 个项目</p>
      <p v-if="reviewed.prior_batch_id">本次将更正分摊批次 #{{reviewed.prior_batch_id}}。</p>
      <p v-if="reviewed.manual">月中负责范围有变动，请逐项填金额并确认，合计须等于人员成本。</p>
      <div v-for="p in reviewed.projects" :key="p.id" class="line">
        <label class="check"><input v-model="checked" type="checkbox" :value="p.id" :disabled="busy">确认{{p.name}}</label>
        <input v-if="reviewed.manual" v-model="amounts[p.id]" :aria-label="p.name+'承担金额（元）'" required inputmode="decimal" :disabled="busy">
        <span v-else>{{centProjects.includes(p.id) ? reviewed.adjusted_unit : p.suggested}} 元</span>
        <small v-if="reviewed.manual">有效区间（不含结束时点） {{p.periods.map(pair=>pair.join(' 至 ')).join('、')}}</small>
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
</style>
