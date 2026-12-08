<script setup lang="ts">
/** 当班任务与月台账独立查询，跨日交班按业务日定位；深链只采用服务端返回的本人班次。 */
import { computed, onBeforeUnmount, onMounted, ref, watch } from 'vue'
import { useRoute } from 'vue-router'
import { ApiError, errorMessage } from '../api'
import { onVisibleRefresh, narrowed } from '../refresh'
import { displayYuan, intervalLabel, roleNames } from './selfGsv'
import { defaultDutyTask, gsvStates, loadDuty, readingStatus, type DutyMode, type DutySide, type DutyTask, type DutyWorkspace } from './liveDuty'
import DutyReadingForm from './DutyReadingForm.vue'
import DutyRecord from './DutyRecord.vue'
const props=defineProps<{month:string}>()
const route=useRoute(), data=ref<DutyWorkspace|null>(null), loading=ref(false), error=ref(''), notice=ref('')
const picked=ref(''), opsOpen=ref(false), manuallyPicked=ref(false)
const shiftFilter=computed(()=>{
  const id=route.query.shift_id
  return typeof id==='string' && /^[1-9]\d*$/.test(id) && Number.isSafeInteger(Number(id))?Number(id):undefined
})
const active=computed(()=>data.value?.tasks.find(t=>t.key===picked.value))
const form=ref<{task?:DutyTask;side:DutySide;shared?:boolean}|null>(null), formRef=ref<InstanceType<typeof DutyReadingForm>|null>(null)
const record=ref<{task:DutyTask;mode:DutyMode;side?:DutySide}|null>(null)
let generation=0
async function load(quiet=false, checkAccess=false) {
  if (quiet && (loading.value || document.hidden || (!checkAccess && (form.value || record.value)))) return
  const token=++generation
  if (!quiet) {data.value=null; error.value=''; form.value=null; record.value=null}
  if(!/^\d{4}-\d{2}$/.test(props.month)) return
  if (!quiet) loading.value=true
  try {
    const result=await loadDuty(props.month,shiftFilter.value)
    if(token!==generation) return
    if (quiet && (form.value || record.value)) {
      if (!checkAccess) return
      const task = form.value?.task ?? record.value?.task
      const candidates = record.value?.mode === 'review' ? result.reviews : record.value?.mode === 'manager'
        ? result.manager_queue : [...result.tasks,...result.ledger]
      const available = task && candidates.find(row=>row.key===task.key)
      const formAllowed = !form.value || (task ? available?.can_write : result.can_register && result.temporary.length>0)
      const recordAllowed = !record.value || (available && (record.value.mode!=='review' || result.can_review)
        && (record.value.mode!=='manager' || result.can_confirm_gsv)
        && (record.value.mode!=='ack' || record.value.side && available[record.value.side]?.can_ack))
      if (formAllowed && recordAllowed && (!task || !narrowed(task,available))
        && (task || !narrowed(data.value?.temporary,result.temporary))) return
      form.value=null; record.value=null
      notice.value='当前可办理范围已有变化，请按最新记录选择操作。'
    }
    if(!data.value && !result.can_register && result.can_review) opsOpen.value=true
    data.value=result; error.value=''
    if(!manuallyPicked.value || !result.tasks.some(task=>task.key===picked.value)) {
      manuallyPicked.value=false
      picked.value=defaultDutyTask(result.tasks)
    }
  } catch(reason) {
    if(token===generation && (!quiet || reason instanceof ApiError && reason.status===403)) {
      data.value=null
      form.value=null; record.value=null
      error.value=reason instanceof ApiError && reason.status===403?'当前账号无法办理直播交接。':errorMessage(reason)
    }
  } finally {if(token===generation) loading.value=false}
}
watch(()=>[props.month,shiftFilter.value],()=>{manuallyPicked.value=false; void load()},{immediate:true})
function refreshVisible() {if(data.value) void load(true)}
onVisibleRefresh(()=>{if(data.value) void load(true,true)})
let timer:number
onMounted(()=>{
  timer=window.setInterval(refreshVisible,45000)
})
onBeforeUnmount(()=>{generation++; window.clearInterval(timer)})
defineExpose({canLeave:()=>formRef.value?.canLeave()??true,refresh:load})
function updated(message:string) {notice.value=message; void load()}
function begin(task:DutyTask,side:DutySide,shared=false) {record.value=null; form.value={task,side,shared}}
function detail(task:DutyTask,mode:DutyMode,side?:DutySide) {record.value={task,mode,side}}
function correct(side:DutySide) {if(record.value) begin(record.value.task,side)}
function taskStatus(task:DutyTask) {
  if(task.gsv) return gsvStates[task.gsv.status]
  if(task.reviewed) return '运营已核准'
  if(task.start?.can_ack || task.end?.can_ack) return '待我核对'
  if(task.start?.status==='DISPUTED' || task.end?.status==='DISPUTED') return '交接有差异'
  if(task.start?.status==='PENDING' || task.end?.status==='PENDING') return '待对方核对'
  if(task.start && task.end) return '待运营核准'
  if(task.start) return task.role_code==='HOST'?'待下播':'待交班'
  if(task.end) return '待补起始读数'
  return task.role_code==='HOST'?'待上播':'待接班'
}
const sides:DutySide[]=['start','end']
function canShare(task:DutyTask,side:DutySide) {return !task[side] && task.peers.some(peer=>peer.side===side)}
function actionLabel(task:DutyTask,side:DutySide) {
  return side==='start'?(task.role_code==='HOST'?'上播登记':'接班登记'):(task.role_code==='HOST'?'下播登记':'交班登记')
}
</script>
<template>
  <div class="live-workspace">
    <nav class="section-nav" aria-label="直播登记快捷定位">
      <a href="#duty-current">当前班次</a><a href="#duty-month">我的月度台账</a>
      <a v-if="data?.can_review" href="#duty-ops" @click="opsOpen=true">运营核准</a>
      <a v-if="data?.can_confirm_gsv" href="#duty-manager">部门经理确认</a>
    </nav>
    <p v-if="notice" role="status" class="notice">{{notice}}</p>
    <section id="duty-current" class="current" aria-label="当前班次">
      <header class="section-head"><h2>当前班次</h2>
        <a-button v-if="data?.can_register && data.temporary.length" @click="form={side:'start'}">临时顶班登记</a-button>
      </header>
      <p v-if="loading" role="status" class="quiet">正在读取本人班次…</p>
      <p v-else-if="error" role="alert" class="error">{{error}} <a-button size="small" @click="load()">重试</a-button></p>
      <template v-else-if="data">
        <label v-if="data.tasks.length>1" class="picker">选择本人班次<select v-model="picked" @change="manuallyPicked=true">
          <option disabled value="">选择项目、直播间和班次</option>
          <option v-for="t in data.tasks" :key="t.key" :value="t.key">{{t.project_name}} · {{t.room_name}} · {{roleNames[t.role_code]}} · {{t.business_date}} {{t.planned_start_at&&t.planned_end_at?intervalLabel(t.planned_start_at,t.planned_end_at):'临时顶班'}} · {{taskStatus(t)}}</option>
        </select></label>
        <article v-if="active" class="active-shift">
          <div class="shift-title"><h3>{{active.project_name}} · {{active.room_name}}</h3><span class="state">{{taskStatus(active)}}</span></div>
          <p>{{roleNames[active.role_code]}} · {{active.business_date}}　{{active.planned_start_at&&active.planned_end_at?intervalLabel(active.planned_start_at,active.planned_end_at):'临时顶班'}}</p>
          <div v-if="active.start||active.end" class="reading-summary">
            <template v-for="side in sides" :key="side">
              <span v-if="active[side]">{{side==='start'?'起始':'结束'}} {{displayYuan(active[side]!.amount)}} 元 · {{readingStatus(active[side]!)}}</span>
            </template>
          </div>
          <p v-if="active.issue" class="issue">{{active.issue}}</p>
          <div class="actions">
            <template v-for="side in sides" :key="side">
              <a-button v-if="active[side]?.can_ack" type="primary" @click="detail(active,'ack',side)">核对交接</a-button>
              <a-button v-if="active.can_write && (side==='start'||active.start) && canShare(active,side)" type="primary" @click="begin(active,side,true)">登记交接</a-button>
              <a-button v-if="active.can_write && !active[side] && (side==='start'||active.start)"
                :type="canShare(active,side)?'default':'primary'" @click="begin(active,side)">{{actionLabel(active,side)}}</a-button>
            </template>
            <a-button v-if="active.start||active.end" @click="detail(active,'detail')">查看记录</a-button>
          </div>
        </article>
        <p v-else-if="!data.tasks.length" class="quiet" role="status">{{shiftFilter?'未找到可办理的本人班次，请核对来源排班。':'当前没有本人已发布班次或未完成的交接。'}}<template v-if="data.temporary.length">实际来顶班时，可先从「临时顶班登记」留证。</template></p>
      </template>
    </section>
    <section v-if="data?.can_review" id="duty-ops" aria-label="运营核准" class="ops">
      <button class="ops-toggle" type="button" :aria-expanded="opsOpen" @click="opsOpen=!opsOpen">
        运营核准 <span>{{data.reviews.length}} 段待核</span><span aria-hidden="true">{{opsOpen?'−':'＋'}}</span>
      </button>
      <template v-if="opsOpen">
        <div v-for="task in data.reviews" :key="task.key" class="ledger-row">
          <div><strong>{{task.employee_name}} · {{roleNames[task.role_code]}}</strong><small>{{task.business_date}} · {{task.project_name}} · {{task.room_name}}</small>
          <small v-if="task.issue">{{task.issue}}</small></div>
          <a-button @click="detail(task,'review')">核准实际参与段</a-button>
        </div><p v-if="!data.reviews.length" class="quiet">本月暂无待核准记录。</p>
      </template>
    </section>
    <section v-if="data?.can_confirm_gsv" id="duty-manager" aria-label="部门经理确认" class="current">
      <header class="section-head"><h2>部门经理确认</h2><span>{{data.manager_queue.length}} 段待办</span></header>
      <div v-for="task in data.manager_queue" :key="task.key" class="ledger-row">
        <div><strong>{{task.employee_name}} · {{roleNames[task.role_code]}}</strong><small>{{task.business_date}} · {{task.project_name}} · {{task.room_name}}</small></div>
        <span class="money">{{displayYuan(task.gsv?.amount)}} 元</span>
        <a-button @click="detail(task,'manager')">核对个人 GSV</a-button>
      </div>
      <p v-if="!data.manager_queue.length" class="quiet">本月没有待确认的右栏读数。</p>
    </section>
    <section id="duty-month" aria-label="我的月度台账" class="month-ledger">
      <header class="section-head"><h2>我的月度台账</h2><slot name="month" /></header>
      <section v-if="data?.can_register || data?.ledger.length" class="pay-ledger" aria-label="支付读数台账">
        <h3>支付读数 · 待核时段差额</h3>
        <p class="ledger-note">右栏差额由部门经理确认后计入个人 GSV。本月交接已确认 <strong>{{displayYuan(data.confirmed_duty_gsv)}} 元</strong>。</p>
        <div v-for="task in data.ledger" :key="task.key" class="ledger-row">
          <div><strong>{{task.project_name}} · {{task.room_name}}</strong><small>{{task.business_date}} · {{roleNames[task.role_code]}} · {{taskStatus(task)}}</small>
            <small v-if="task.issue">{{task.issue}}</small></div>
          <span class="money">{{displayYuan(task.delta)}}<template v-if="task.delta!=null"> 元</template></span>
          <a-button @click="detail(task,'detail')">查看记录</a-button>
        </div><p v-if="!data.ledger.length" class="quiet">本月暂无交接读数。</p>
      </section>
      <slot />
    </section>
    <DutyReadingForm v-if="form && data" ref="formRef" :task="form.task" :side="form.side" :shared="form.shared" :temporary="data.temporary"
      @close="form=null" @saved="updated" @stale="updated" />
    <DutyRecord v-if="record" :task="record.task" :mode="record.mode" :side="record.side"
      @close="record=null" @saved="updated" @stale="updated" @correct="correct" />
  </div>
</template>
<style scoped>
.live-workspace,.month-ledger{min-width:0;display:grid;gap:14px}.section-nav,.section-head,.shift-title,.actions,.reading-summary{display:flex;align-items:center;gap:10px;flex-wrap:wrap}
.section-nav{gap:20px;border-bottom:1px solid var(--line)}.section-nav a{color:var(--primary);padding:8px 0;font-weight:550}
.current,.pay-ledger,.ops{min-width:0;background:var(--surface);border:1px solid var(--line);border-radius:10px}
.section-head{justify-content:space-between}.section-head h2,.shift-title h3,.pay-ledger h3{margin:0;font-size:1.08rem}
.current>.section-head,.pay-ledger>h3{padding:15px 18px 10px}.current>.section-head{border-bottom:1px solid var(--line);padding-bottom:14px}
.active-shift,.picker{padding:14px 18px}.active-shift{display:grid;gap:9px}.shift-title h3{font-size:1.2rem}.active-shift p,.quiet,.notice,.ledger-note,.error{margin:0}
.active-shift p,.reading-summary,.ledger-note,.quiet,.ledger-row small,.ops-toggle span{color:var(--muted)}.quiet,.notice,.error{padding:14px 18px}
.error,.issue{color:#925023}.notice{color:var(--success);border:1px solid var(--line);border-radius:8px;background:var(--surface)}
.state{color:var(--primary);background:var(--primary-soft);font-size:.83rem;border-radius:5px;padding:2px 7px}
.actions{margin-top:3px}.actions .ant-btn{min-height:36px}.picker{display:grid;gap:5px}.picker select{width:100%;font:inherit;padding:8px;border-radius:6px;border:1px solid #a6b2c3;background:var(--surface)}
.ops-toggle{display:flex;align-items:center;gap:10px;text-align:left;padding:12px 18px;background:none;border:0;width:100%;cursor:pointer;font-weight:600}.ops-toggle span:last-child{margin-left:auto}
.month-ledger{margin-top:6px}.ledger-note{padding:0 18px 12px;font-size:.88rem}
.ledger-row{padding:12px 18px;border-top:1px solid var(--line);display:flex;align-items:center;gap:12px}.ledger-row>div{min-width:0;flex:1}.ledger-row small{display:block}.money,.reading-summary{font-variant-numeric:tabular-nums}
@media(max-width:640px){.current>.section-head,.active-shift,.picker,.ledger-row{padding:12px}.actions .ant-btn,.section-nav a{min-height:42px}.ledger-row{flex-wrap:wrap}.ledger-row>div{min-width:min(100%,160px)}}
</style>
