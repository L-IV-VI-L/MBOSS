<script setup lang="ts">
import { Skeleton as ASkeleton } from 'ant-design-vue'
/** 项目经办人逐岗核定普通人工，再按后端原单预览确认。 */
import { computed, ref, watch } from 'vue'
import { cents, money } from '../shared/money'
import { allPages, errorMessage, request } from './api'

interface Cost {id:number; period_month?:string; employee_name?:string; cost_amount?:string; status_code?:string}
interface Destination {id:number; periods:[string,string][]; weight:string; amount?:string}
interface Group {group:string; label:string; mode:'COUNT'|'LIVE'|'ZERO_ONLY'|'MANUAL'; projects:Destination[]; amount?:string}
interface Result {roles:Group[]; projects:{id:number; commission:string; amount:string}[]}
interface Review {basis:string; common:string; cost_amount:string; commission:string; roles:Group[]; names:Record<number,string>;
  direct:Record<string,string>; prior_batch_id:number|null; calculation?:Result}
interface Version extends Result {revision:number; cost_id:number; id:number; reason:string; names:Record<number,string>}
const props=defineProps<{chooseDepartments:boolean}>()
const emit=defineEmits<{saved:[]}>()
const open=ref(false), busy=ref(false), error=ref(''), success=ref('')
const changed=ref(false)
watch(open,value=>{if(!value && changed.value){changed.value=false;emit('saved')}})
const cost=ref<number>(), costs=ref<Cost[]>([]), departments=ref<{id:number;name:string}[]>([]), chosen=ref<number[]>([])
const basis=ref<Review>(), calc=ref<Result>(), versions=ref<Version[]>(), reason=ref('')
const budgets=ref<Record<string,string>>({}), manual=ref<Record<string,Record<number,string>>>({})
const method={COUNT:'按项目数均摊',LIVE:'按确认实播秒数',MANUAL:'逐项目核定',ZERO_ONLY:'无实播分母，仅可核定零元'}
const currency=(value:string)=>{const n=cents(value); return n!==undefined&&n>=0n?n:undefined}
const left=computed(()=>{
  if(!basis.value) return
  let remaining=cents(basis.value.common)!
  for(const group of basis.value.roles){
    const value=budgets.value[group.group]
    if(!value) continue
    const amount=currency(value)
    if(amount===undefined) return
    remaining-=amount
  }
  return remaining
})
function matches(group:Group){
  const amount=currency(budgets.value[group.group]??'')
  if(amount===undefined || (group.mode==='ZERO_ONLY'&&amount!==0n)) return false
  if(group.mode!=='MANUAL') return true
  const amounts=group.projects.map(p=>currency(manual.value[group.group]?.[p.id]??''))
  return amounts.every(n=>n!==undefined)&&amounts.reduce<bigint>((sum,n)=>sum+n!,0n)===amount
}
const ready=computed(()=>basis.value && left.value===0n && basis.value.roles.every(matches))
function reset(){
  basis.value=undefined;calc.value=undefined;versions.value=undefined;budgets.value={};manual.value={};reason.value='';error.value='';success.value=''
}
async function perform(task:()=>Promise<void>){
  if(busy.value) return
  busy.value=true;error.value=''
  try{await task()}catch(e){error.value=errorMessage(e)}finally{busy.value=false}
}
async function start(){
  reset();open.value=true;cost.value=undefined;chosen.value=[];costs.value=[]
  await perform(async()=>{
    costs.value=(await allPages<Cost>('/api/hr/employee-costs/')).filter(v=>v.status_code==='CONFIRMED' && v.cost_amount!=null && v.cost_amount!=='***')
    if(props.chooseDepartments) departments.value=(await allPages<{id:number;name:string}>('/api/hr/departments/')).filter(v=>v.name && v.name!=='***')
  })
}
const route=(operation:string)=>'/api/pm/labor-shares/multi-'+operation+'/'
function select(){return {cost_id:cost.value,department_ids:chosen.value}}
async function loadBasis(){
  reset()
  await perform(async()=>{
    basis.value=await request<Review>(route('basis'),'POST',select())
    for(const group of basis.value.roles) manual.value[group.group]={}
  })
}
function inputs(){
  return Object.fromEntries(basis.value!.roles.map(g=>[g.group,{amount:budgets.value[g.group],
    ...(g.mode==='MANUAL'?{projects:manual.value[g.group]}:{})}]))
}
async function preview(){
  if(!ready.value) return
  await perform(async()=>{
    const response=await request<Review>(route('preview'),'POST',{...select(),roles:inputs(),basis:basis.value!.basis})
    calc.value=response.calculation
  })
}
async function history(){
  versions.value=(await request<{versions:Version[]}>(route('history'),'POST',{cost_id:cost.value})).versions
}
async function save(){
  if(!calc.value || !reason.value.trim()) return
  await perform(async()=>{
    const response=await request<{revision:number}>(route('confirm'),'POST',{...select(),roles:inputs(),basis:basis.value!.basis,
      prior_batch_id:basis.value!.prior_batch_id,reason:reason.value.trim()})
    reset();changed.value=true;success.value='已确认第 '+response.revision+' 版多岗人工分摊'
    await history()
  })
}
</script>

<template>
  <a-button @click="start">多岗人工分摊</a-button>
  <a-modal v-model:open="open" title="多岗人工分摊" :width="720" :footer="null" :mask-closable="false" :closable="!busy" :keyboard="!busy">
    <div class="multi-form">
      <label>已确认人员成本
        <select v-model="cost" :disabled="busy" @change="reset"><option disabled :value="undefined">请选择员工及成本月</option>
          <option v-for="c in costs" :key="c.id" :value="c.id">{{c.employee_name||'成本单'}} · {{c.period_month?.slice(0,7)}} · {{c.cost_amount}} 元 · #{{c.id}}</option>
        </select>
      </label>
      <p v-if="!busy && !costs.length && !error">当前范围没有已确认的人员成本。</p>
      <details v-if="props.chooseDepartments"><summary>经理岗分摊部门</summary>
        <label v-for="d in departments" :key="d.id" class="check"><input v-model="chosen" type="checkbox" :value="d.id" :disabled="busy" @change="reset">{{d.name}}</label>
      </details>
      <div class="tools">
        <a-button :disabled="!cost || busy" @click="loadBasis">读取岗位与原单</a-button>
        <a-button :disabled="!cost || busy" @click="perform(history)">查看历史版本</a-button>
      </div>
      <a-skeleton v-if="busy && !basis" active :paragraph="{rows:2}"/>
      <a-alert v-if="error" type="error" role="alert" :message="error" show-icon/>
      <a-alert v-if="success" type="success" role="status" :message="success" show-icon/>
      <template v-if="basis">
        <dl class="figures">
          <div><dt>可分摊成本</dt><dd>{{basis.cost_amount}} 元</dd></div>
          <div><dt>工资原单项目提成</dt><dd>{{basis.commission}} 元</dd></div>
          <div><dt>待核普通人工</dt><dd>{{basis.common}} 元</dd></div>
        </dl>
        <p v-for="(v,pk) in basis.direct" :key="pk">{{basis.names[Number(pk)]}} · 已计薪提成 {{v}} 元</p>
        <p v-if="basis.prior_batch_id">本次更正分摊批次 #{{basis.prior_batch_id}}。原版可从历史版本回查。</p>
        <fieldset v-for="g in basis.roles" :key="g.group" :disabled="busy">
          <legend>{{g.label}}</legend>
          <label>{{g.label}}普通人工（元）<input v-model="budgets[g.group]" inputmode="decimal" required @input="calc=undefined"></label>
          <small v-if="budgets[g.group] && currency(budgets[g.group]!)===undefined">请输入非负金额，最多两位小数。</small>
          <p>{{method[g.mode]}}</p>
          <div v-for="p in g.projects" :key="p.id" class="project">
            <span>{{basis.names[p.id]}}<small v-if="g.mode==='LIVE'"> · {{p.weight}} 秒</small></span>
            <small v-if="g.mode==='MANUAL'">有效期间 {{p.periods.map(x=>x.join(' 至 ')).join('、')}}，不含结束日</small>
            <label v-if="g.mode==='MANUAL'">{{g.label}} · {{basis.names[p.id]}}承担额（元）
              <input v-model="manual[g.group]![p.id]" inputmode="decimal" required @input="calc=undefined"></label>
          </div>
          <small v-if="g.mode==='MANUAL' && !matches(g)">本岗所有项目金额须填齐且合计等于岗位普通人工。</small>
        </fieldset>
        <p v-if="left!==undefined" role="status">待核差额 <strong>{{money(left)}} 元</strong></p>
        <a-button :disabled="!ready || busy" @click="preview">试算项目承担额</a-button>
        <template v-if="calc">
          <div class="scroll"><table><thead><tr><th>项目</th><th>已计薪提成（元）</th><th>承担合计（元）</th></tr></thead>
            <tbody><tr v-for="p in calc.projects" :key="p.id"><td>{{basis.names[p.id]}}</td><td>{{p.commission}}</td><td>{{p.amount}}</td></tr></tbody>
          </table></div>
          <details><summary>核对岗位分额与尾差</summary>
            <p v-for="g in calc.roles" :key="g.group">{{g.label}} · {{g.projects.map(p=>basis!.names[p.id]+' '+p.amount+' 元').join('、')}}</p>
            <small>按比例分到整分后，余数较大的项目先补一分，同余按项目编号顺序处理。</small>
          </details>
          <label>分摊依据或更正原因<input v-model="reason" :disabled="busy" required maxlength="1000"></label>
          <a-button type="primary" :disabled="busy || !reason.trim()" @click="save">确认多岗分摊</a-button>
        </template>
      </template>
      <section v-if="versions" aria-label="已确认版本">
        <p v-if="!versions.length">该成本月尚无多岗确认版本。</p>
        <details v-for="v in versions" :key="v.id"><summary>第 {{v.revision}} 版 · 批次 #{{v.id}}</summary>
          <p>成本单 #{{v.cost_id}} · {{v.reason}}</p>
          <p v-for="g in v.roles" :key="g.group">{{g.label}} {{g.amount}} 元 · {{g.projects.map(p=>v.names[p.id]+' '+p.amount+' 元').join('、')}}</p>
          <p v-for="p in v.projects" :key="p.id">{{v.names[p.id]}}合计 {{p.amount}} 元，其中提成 {{p.commission}} 元</p>
        </details>
      </section>
    </div>
  </a-modal>
</template>

<style scoped>
.multi-form,.multi-form label,.multi-form fieldset,.project {display:grid;gap:var(--space-2,.5rem);min-width:0}
.multi-form {gap:var(--space-4,1rem)}
.multi-form p,.multi-form dl,.multi-form dd{margin:0}
.tools,.figures,.check{display:flex;flex-wrap:wrap;gap:var(--space-3,.75rem)}
.figures>div{flex:1;min-width:7rem}
.figures dd,.multi-form input[inputmode=decimal],td:not(:first-child){font-family:var(--el-font-family-number,monospace);text-align:right;font-variant-numeric:tabular-nums}
.multi-form fieldset,.multi-form select,.multi-form input:not([type=checkbox]){border:1px solid var(--line);border-radius:var(--radius-md,.5rem);padding:var(--space-2,.5rem);background:var(--surface);color:inherit}
.multi-form select,.multi-form input{min-width:0;max-width:100%}
.scroll{overflow:auto;max-height:18rem}
table{border-collapse:collapse;width:100%}
th,td{padding:var(--space-2,.5rem);border-bottom:1px solid var(--line);text-align:left}
th{position:sticky;top:0;background:var(--surface)}tr:hover{background:var(--canvas)}
summary{cursor:pointer}small,dt{color:var(--muted)}
</style>
