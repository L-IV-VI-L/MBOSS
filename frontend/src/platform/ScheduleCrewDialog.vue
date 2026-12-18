<script setup lang="ts">
import { computed, reactive, ref } from 'vue'
import { message } from 'ant-design-vue'
import { ApiError, errorMessage, request } from './api'
import { control, dayLabel, hostId, hosts, md, names, personName, shiftsPath, slotTime,
  type Slot, type Person, type CrewEdit, type Role } from './scheduleBoard'

const props=defineProps<{ slots:Slot[]; label:string }>()
const emit=defineEmits<{ close:[]; saved:[] }>()
type Mode='same'|'rotate'|'dual'|'clear'
type Plan={ active:boolean; mode:Mode; ids:number[]; replace:boolean; first:number; second:number }
const batch=props.slots.length>1, first=props.slots[0]
const roles:Role[]=['HOST','CONTROL']
const title={HOST:'主播',CONTROL:'场控'}
const allowed=(r:Role)=>props.slots.every(s=>s.choices[r]!==undefined)
const members=(r:Role)=>{
  const people=new Map<number,Person>()
  for(const s of props.slots) for(const p of s.choices[r] ?? []) people.set(p.employee_id,p)
  return people
}
const options={HOST:members('HOST'),CONTROL:members('CONTROL')}
const plans=reactive<Record<Role,Plan>>({
  HOST:{active:false,mode:'same',ids:[],replace:!batch,first:50,second:50},
  CONTROL:{active:false,mode:'same',ids:[],replace:!batch,first:50,second:50},
})
const saving=ref(false), error=ref('')
const opened=reactive<Record<Role,boolean>>({HOST:false,CONTROL:false})
const current=(s:Slot,role:Role)=>role==='HOST'?hosts(s).map(p=>hostId(p)!):control(s)?[control(s)!.control_id!]:[]
for(const role of roles) {
  if(!batch) {
    const ids=current(first,role)
    plans[role].ids=ids
    if(ids.length===2 && role==='HOST') {
      plans.HOST.mode='dual'
      plans.HOST.first=Number(hosts(first)[0].host_share_percent)
      plans.HOST.second=Number(hosts(first)[1].second_host_share_percent)
    }
  }
}
function mode(role:Role,value:Mode) {
  opened[role]=false
  plans[role].active=true
  plans[role].mode=value
  plans[role].ids=[]
  error.value=''
}
function select(role:Role,ids:number[]) {
  const plan=plans[role]
  plan.ids=ids
  // 双主播选满即收起下拉框，露出份额输入。轮班仍可继续选人。
  if(plan.mode==='dual' && ids.length===2) opened[role]=false
  plan.active=true
  error.value=''
}
const result=computed(()=>{
  const entries:{ body:CrewEdit; label:string; HOST:string; CONTROL:string; issue:string; changed:boolean }[]=[]
  const counters={HOST:0,CONTROL:0}
  for(const s of props.slots) {
    const body:CrewEdit={id:s.id,base_revision_no:s.base_revision_no}
    const entry={body,label:md(s.business_date)+' '+dayLabel(s.business_date)+' '+slotTime(s),
      HOST:names(s,'HOST')||'待排',CONTROL:names(s,'CONTROL')||'待排',issue:'',changed:false}
    const assigned={HOST:current(s,'HOST'),CONTROL:current(s,'CONTROL')}
    for(const role of roles) {
      const plan=plans[role]
      if(!plan.active || !allowed(role) || (!plan.replace && assigned[role].length)) continue
      const ids=plan.mode==='rotate' && plan.ids.length ? [plan.ids[counters[role]++%plan.ids.length]] : plan.ids
      if(plan.mode!=='clear' && (!ids.length || (plan.mode==='dual' && ids.length!==2))) {
        entry.issue='请选择'+(plan.mode==='dual'?'两名':'')+title[role]
        continue
      }
      if(ids.some(id=>!s.choices[role]?.some(p=>p.employee_id===id))) entry.issue=title[role]+'不覆盖全时段'
      if(plan.mode==='dual' && !(plan.first>=10 && plan.second>=10 && plan.first+plan.second<=100)) entry.issue='两人各至少 10%，合计不超过 100%'
      assigned[role]=ids
      entry[role]=ids.map(id=>options[role].get(id)?.full_name || '员工 '+id).join('、') || '待排'
      entry.changed=true
      if(role==='CONTROL') body.control_id=ids[0] ?? null
      else body.hosts=ids.map((employee_id,i)=>plan.mode==='dual'?{employee_id,share_percent:i?plan.second:plan.first}:{employee_id})
    }
    if(assigned.HOST.some(id=>assigned.CONTROL.includes(id))) entry.issue='主播和场控重复'
    entries.push(entry)
  }
  return entries
})
const edits=computed(()=>result.value.filter(e=>e.changed).map(e=>e.body))
const issue=computed(()=>result.value.find(e=>e.issue)?.issue)
const active=computed(()=>roles.some(r=>plans[r].active))
async function submit(){
  if(saving.value || issue.value || !edits.value.length) return
  saving.value=true;error.value=''
  try {
    const response=await request<{changed:number}>(shiftsPath+'crew/','POST',
      {project_room_id:props.slots[0].project_room_id,items:edits.value},crypto.randomUUID())
    message.success(response.changed?'已更新 '+response.changed+' 个时段':'安排与原计划一致')
    emit('saved')
  }catch(e){
    error.value=e instanceof ApiError && e.status===409?'人员时间冲突或排期已更新，本次未保存，请刷新后核对。':
      errorMessage(e,'请核对人员有效期及计划份额。本次未保存。')
  }finally{saving.value=false}
}
</script>

<template>
  <a-modal open :title="batch?'批量安排人员':'编辑时段'" :width="780" :mask-closable="false" :closable="!saving"
    :keyboard="!saving" :footer="null" @cancel="emit('close')">
    <p class="desc">{{label}} · {{batch?'已选 '+slots.length+' 个时段':result[0].label}}　只修改勾选的角色</p>
    <div class="panels">
      <section v-for="r in roles" :key="r" :class="{active:plans[r].active,control:r==='CONTROL'}">
        <div class="line">
          <label class="role"><input v-model="plans[r].active" type="checkbox" :disabled="saving || !allowed(r)" @change="error=''"> 安排{{title[r]}}</label>
          <label v-if="batch && plans[r].active" class="replace"><input v-model="plans[r].replace" type="checkbox" :disabled="saving"> 替换已有{{title[r]}}</label>
        </div>
        <div v-if="!allowed(r)" class="desc">所选时段不支持修改此角色</div>
        <template v-else>
          <div class="modes">
            <button type="button" :class="{picked:plans[r].mode==='same'}" :disabled="saving" @click="mode(r,'same')">{{batch?'同一'+title[r]:'单人'}}</button>
            <button v-if="batch" type="button" :class="{picked:plans[r].mode==='rotate'}" :disabled="saving" @click="mode(r,'rotate')">多人轮班</button>
            <button v-if="r==='HOST'" type="button" :class="{picked:plans[r].mode==='dual'}" :disabled="saving" @click="mode(r,'dual')">双主播</button>
            <button v-if="!batch && current(first,r).length" type="button" :class="{picked:plans[r].mode==='clear'}" :disabled="saving" @click="mode(r,'clear')">清空</button>
          </div>
          <div v-if="plans[r].mode==='clear'" class="desc">保存后此角色将变为待排</div>
          <template v-else>
            <a-select v-if="plans[r].mode==='same'" show-search option-filter-prop="label" :aria-label="'选择'+title[r]"
              :value="plans[r].ids[0]" :placeholder="'选择'+title[r]" :disabled="saving"
              :options="[...options[r].values()].map(p=>({label:personName(p),value:p.employee_id}))" @change="(value:number)=>select(r,[value])"/>
            <a-select v-else mode="multiple" option-filter-prop="label" :aria-label="'选择多名'+title[r]"
              :open="opened[r]" @dropdown-visible-change="(value:boolean)=>opened[r]=value"
              :value="plans[r].ids" :placeholder="'按顺序选择'+title[r]" :disabled="saving"
              :options="[...options[r].values()].map(p=>({label:personName(p),value:p.employee_id,
                disabled:plans[r].mode==='dual' && plans[r].ids.length>=2 && !plans[r].ids.includes(p.employee_id)}))"
              @change="(value:number[])=>select(r,value)"/>
            <div v-if="!options[r].size" class="desc">没有符合任职和房间有效期的{{title[r]}}，请核对项目成员。</div>
            <div v-else-if="plans[r].mode==='dual' && options[r].size<2" class="desc">当前直播间只有一名可选主播，请先在项目成员中补充主播。</div>
            <div v-if="plans[r].mode==='rotate'" class="desc">按所选人员顺序轮班，跳过保留原安排的时段。</div>
            <div v-if="plans[r].mode==='dual'" class="shares">计划份额
              <input v-model.number="plans[r].first" type="number" min="10" max="90" aria-label="第一名主播占比" :disabled="saving">%
              <input v-model.number="plans[r].second" type="number" min="10" max="90" aria-label="第二名主播占比" :disabled="saving">%
            </div>
          </template>
        </template>
      </section>
    </div>
    <div class="changes">
      <table><thead><tr><th>日期与时段</th><th>主播</th><th>场控</th><th>本次安排</th></tr></thead>
        <tbody><tr v-for="row in result" :key="row.body.id"><td>{{row.label}}</td><td>{{row.HOST}}</td><td>{{row.CONTROL}}</td>
          <td :class="{warn:row.issue}">{{row.issue || (row.changed?'更新':'保留')}}</td></tr></tbody>
      </table>
    </div>
    <a-alert v-if="error" type="error" :message="error" show-icon role="alert"/>
    <footer><span class="desc">{{issue || (!active?'选择人员后自动勾选对应角色':edits.length?'将提交 '+edits.length+' 个时段':'已有人员已保留，可勾选替换')}}</span>
      <a-button :disabled="saving" @click="emit('close')">取消</a-button>
      <a-button type="primary" :disabled="!!issue || !edits.length" :loading="saving" @click="submit">确认安排</a-button>
    </footer>
  </a-modal>
</template>

<style scoped>
.desc,.replace{color:#617188;font-size:13px}
.panels{display:grid;grid-template-columns:repeat(2,minmax(0,1fr));gap:12px}
section{--role:#5a47b0;--pale:#f4f1ff;display:flex;flex-direction:column;gap:11px;border:1px solid #dfe6ef;border-radius:12px;padding:15px}
.control{--role:#0a766c;--pale:#eaf9f6}
.active{border-color:var(--role);background:var(--pale)}
.line,footer,.modes,.shares{display:flex;align-items:center;gap:8px}
.line,footer{justify-content:space-between}
.role{font-weight:600;color:var(--role);font-size:15px}
input{accent-color:var(--role);vertical-align:middle}
.modes button{border:1px solid #dae0e9;background:white;color:#5b6a7f;border-radius:7px;cursor:pointer;font-size:13px;padding:4px 9px}
.modes .picked{background:var(--role);border-color:var(--role);color:white}
.shares input{width:64px;padding:4px;border:1px solid #ced8e7;border-radius:6px}
.changes{max-height:32vh;overflow:auto;border:1px solid #e4e9f0;border-radius:10px;margin:16px 0}
table{border-collapse:collapse;width:100%;font-size:13px}
th,td{padding:9px 12px;text-align:left}
th{position:sticky;top:0;background:#f3f6fa;color:#52617b}
td{border-top:1px solid #e7ecf2}
.warn{color:#b34b0c}
footer{margin-top:14px}
footer span{margin-right:auto}
</style>
