<script setup lang="ts">
/** 当班任务与月台账独立查询，跨日交班按业务日定位；深链只采用服务端返回的本人班次。 */
import { computed, onBeforeUnmount, onMounted, ref, watch } from 'vue'
import { useRoute } from 'vue-router'
import { ApiError, errorMessage } from '../api'
import { onVisibleRefresh, narrowed } from '../refresh'
import { displayYuan, intervalLabel, roleNames } from './selfGsv'
import { defaultDutyTask, gsvStates, loadDuty, readingStatus, type DutyMode, type DutySide, type DutyTask, type DutyWorkspace } from './liveDuty'
import DutyReadingForm from './DutyReadingForm.vue'
import DutyHostQueue from './DutyHostQueue.vue'
import DutyRecord from './DutyRecord.vue'
import DutyQueueRow from './DutyQueueRow.vue'
import UiIcon from '../../shared/UiIcon.vue'
const props=defineProps<{month:string}>()
const route=useRoute(), data=ref<DutyWorkspace|null>(null), loading=ref(false), error=ref(''), notice=ref('')
const picked=ref(''), opsOpen=ref(false), manuallyPicked=ref(false)
const shiftFilter=computed(()=>{
  const id=route.query.shift_id
  return typeof id==='string' && /^[1-9]\d*$/.test(id) && Number.isSafeInteger(Number(id))?Number(id):undefined
})
// 待播行直接办理上播。下播、场控、跨日和待核对任务留在原办理区，避免筛选后找不到它们。
const queue=computed(()=>shiftFilter.value?undefined:data.value?.pending_hosts)
const otherTasks=computed(()=>{
  const queued=new Set(queue.value?.map(row=>row.key))
  return data.value?.tasks.filter(t=>!queued.has(t.key))??[]
})
const active=computed(()=>otherTasks.value.find(t=>t.key===picked.value))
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
    if(!manuallyPicked.value || !otherTasks.value.some(task=>task.key===picked.value)) {
      manuallyPicked.value=false
      picked.value=defaultDutyTask(otherTasks.value)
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
function updated(message:string) {
  // 上播后仍定位到刚办理的班次，多个班次时也能直接办理下播。
  if(form.value?.task?.role_code==='HOST' && form.value.side==='start') {
    picked.value=form.value.task.key
    manuallyPicked.value=true
  }
  notice.value=message
  void load()
}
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
      <a href="#duty-current">当前班次</a>
      <a v-if="data?.can_review" href="#duty-ops" @click="opsOpen=true">运营核准</a>
      <a v-if="data?.can_confirm_gsv" href="#duty-manager">部门经理确认</a>
      <a href="#duty-month">我的月度台账</a>
    </nav>
    <p v-if="notice" role="status" class="notice">{{notice}}</p>
    <section id="duty-current" class="current" :class="{'idle-shift':data && !data.tasks.length && !queue && !loading && !error}" aria-label="当前班次">
      <header class="section-head"><h2>当前班次</h2>
        <router-link v-if="shiftFilter" to="/pm/self-gsv">查看本人班次</router-link>
        <a-button v-if="data?.can_register && data.temporary.length" @click="form={side:'start'}">临时顶班登记</a-button>
      </header>
      <p v-if="loading" role="status" class="quiet">正在读取本人班次…</p>
      <p v-else-if="error" role="alert" class="error">{{error}} <a-button size="small" @click="load()">重试</a-button></p>
      <template v-else-if="data">
        <label v-if="otherTasks.length>1" class="picker">{{queue?'选择其他任务':'选择本人班次'}}<select v-model="picked" @change="manuallyPicked=true">
          <option disabled value="">选择项目、直播间和班次</option>
          <option v-for="t in otherTasks" :key="t.key" :value="t.key">{{t.project_name}} · {{t.room_name}} · {{roleNames[t.role_code]}} · {{t.business_date}} {{t.planned_start_at&&t.planned_end_at?intervalLabel(t.planned_start_at,t.planned_end_at):'临时顶班'}} · {{taskStatus(t)}}</option>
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
        <p v-else-if="!data.tasks.length && !queue" class="quiet" role="status">{{shiftFilter?'未找到可办理的本人班次，请核对来源排班。':'当前没有本人已发布班次或未完成的交接。'}}<template v-if="data.temporary.length">实际来顶班时，可先从「临时顶班登记」留证。</template></p>
        <DutyHostQueue v-if="queue && data.today" :rows="queue" :today="data.today" :tasks="data.tasks" v-slot="{task}">
          <a-button v-if="canShare(task,'start')" @click="begin(task,'start',true)">登记交接</a-button>
          <a-button type="primary" @click="begin(task,'start')">上播登记</a-button>
        </DutyHostQueue>
      </template>
    </section>
    <div v-if="data && (data.can_review || data.can_confirm_gsv)" class="duty-queues">
    <section v-if="data.can_review" id="duty-ops" aria-label="运营核准" class="ops">
      <button class="ops-toggle" type="button" :aria-expanded="opsOpen" aria-controls="duty-review-queue" @click="opsOpen=!opsOpen">
        运营核准 <span class="queue-count" :class="{'has-items':data.reviews.length}">{{data.reviews.length}} 段待核</span><UiIcon name="chevron" />
      </button>
      <div id="duty-review-queue"><template v-if="opsOpen">
        <DutyQueueRow v-for="task in data.reviews" :key="task.key" :task="task" @open="detail(task,'review')"/>
        <p v-if="!data.reviews.length" class="quiet">本月暂无待核准记录。</p>
      </template></div>
    </section>
    <section v-if="data.can_confirm_gsv" id="duty-manager" aria-label="部门经理确认" class="manager-queue">
      <header class="section-head"><h2>部门经理确认</h2><span class="queue-count" :class="{'has-items':data.manager_queue.length}">{{data.manager_queue.length}} 段待办</span></header>
      <DutyQueueRow v-for="task in data.manager_queue" :key="task.key" :task="task" manager @open="detail(task,'manager')"/>
      <p v-if="!data.manager_queue.length" class="quiet">本月没有待确认的右栏读数。</p>
    </section>
    </div>
    <section id="duty-month" aria-label="我的月度台账" class="month-ledger">
      <header class="section-head"><h2>我的月度台账</h2></header>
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
.live-workspace, .month-ledger { display:grid; min-width:0; gap:var(--space-3); }
.live-workspace section[id] { scroll-margin-top:5rem; }
.section-nav, .section-head, .shift-title, .actions, .reading-summary { display:flex; align-items:center; flex-wrap:wrap; gap:var(--space-2); }
.section-nav { gap:var(--space-1); padding:0 0 var(--space-2); border-bottom:1px solid var(--line); }
.section-nav a { padding:var(--space-2) var(--space-3); border-radius:var(--radius-md); color:var(--muted); font-size:var(--el-font-size-base); }
.section-nav a:hover, .section-nav a:focus-visible { background:var(--primary-soft); color:var(--el-color-primary-dark-2); }
.current, .duty-queues, .month-ledger { min-width:0; background:var(--surface); border:1px solid var(--line); border-radius:var(--radius-card); }
.section-head, .shift-title { justify-content:space-between; }
.section-head h2, .ops-toggle, .shift-title h3, .pay-ledger h3 { margin:0; font-size:var(--el-font-size-medium); font-weight:var(--fw-medium); }
.current>.section-head, .manager-queue>.section-head, .ops-toggle { padding:var(--space-3) var(--space-4); }
.current>.section-head { border-bottom:1px solid var(--line); }
.idle-shift { display:flex; flex-wrap:wrap; align-items:center; gap:var(--space-2) var(--space-4); padding:var(--space-3) var(--space-4); }
.idle-shift>.section-head, .idle-shift>.quiet { padding:0; border:0; }
.active-shift, .picker { display:grid; gap:var(--space-2); padding:var(--space-3) var(--space-4); }
.active-shift p, .quiet, .notice, .ledger-note, .error { margin:0; }
.active-shift p, .reading-summary, .ledger-note, .quiet, .ledger-row small { color:var(--muted); }
.quiet, .notice, .error { padding:var(--space-3) var(--space-4); font-size:var(--el-font-size-small); }
.error, .issue { color:var(--el-color-warning-text); }
.notice { color:var(--el-color-success-text); background:var(--tone-teal-bg); border-radius:var(--radius-md); }
.state { color:var(--el-color-primary-dark-2); background:var(--primary-soft); font-size:var(--el-font-size-small); border-radius:var(--radius-sm); padding:0 var(--space-2); }
.actions .ant-btn { min-height:var(--el-component-size-large); }
.picker select { width:100%; min-width:0; font:inherit; padding:var(--space-2); border-radius:var(--radius-md); border:1px solid var(--el-border-color-dark); background:var(--surface); }
.duty-queues { overflow:hidden; container-type:inline-size; }
.duty-queues>section+section { border-top:1px solid var(--line); }
.ops-toggle, .manager-queue>.section-head { display:flex; align-items:center; justify-content:flex-start; gap:var(--space-2); background:var(--el-fill-color-lighter); }
.ops-toggle { width:100%; border:0; text-align:left; color:var(--ink); font-family:inherit; cursor:pointer; }
.ops-toggle:focus-visible { outline:2px solid var(--primary); outline-offset:-2px; }
.ops-toggle>.ui-icon { width:1em; height:1em; margin-inline-start:auto; color:var(--muted); }
.ops-toggle[aria-expanded=true]>.ui-icon { transform:rotate(90deg); }
.queue-count { padding:0 var(--space-2); border-radius:var(--radius-pill); font-size:var(--el-font-size-extra-small); font-weight:var(--fw-regular); color:var(--muted); background:var(--el-fill-color); }
.queue-count.has-items { color:var(--tone-amber-fg); background:var(--tone-amber-bg); }
.manager-queue .queue-count.has-items { color:var(--tone-blue-fg); background:var(--tone-blue-bg); }
.month-ledger { padding:var(--space-4); }
.pay-ledger>h3 { padding:var(--space-2) 0; }
.ledger-note { padding-bottom:var(--space-2); font-size:var(--el-font-size-small); }
.pay-ledger .ledger-row { display:flex; align-items:center; flex-wrap:wrap; gap:var(--space-3); padding:var(--space-3) 0; border-top:1px solid var(--line); }
.pay-ledger .ledger-row>div { flex:1; min-width:min(100%,10rem); }
.pay-ledger .ledger-row small { display:block; overflow-wrap:anywhere; }
.money, .reading-summary { font-variant-numeric:tabular-nums; }
@media(max-width:640px){
  .section-nav { gap:0; justify-content:space-between; }
  .section-nav a { padding:var(--space-2) var(--space-1); font-size:var(--el-font-size-small); }
  .active-shift, .picker, .month-ledger { padding:var(--space-3); }
}
</style>
