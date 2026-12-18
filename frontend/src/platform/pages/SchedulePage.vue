<script setup lang="ts">
/** 周月视图共用正式班次。周排期可申请换人并在独立复核后同步发布。 */
import { computed, onMounted, onUnmounted, ref, shallowRef, watch } from 'vue'
import { useRoute, useRouter } from 'vue-router'
import { message } from 'ant-design-vue'
import { ApiError, errorMessage, request } from '../api'
import { session } from '../session'
import { businessToday, offsetDay } from '../shiftDates'
import { dayLabel, editable, hostId, hosts, md, names, readAll, shiftsPath, slotLabel, slotTime, weekDay, type Slot } from '../scheduleBoard'
import { businessResources, type Resource } from '../businessResources'
import LedgerPage from './LedgerPage.vue'
import ScheduleTemplateDialog from '../ScheduleTemplateDialog.vue'
import ScheduleCrewDialog from '../ScheduleCrewDialog.vue'
import ShiftReplacement from '../ShiftReplacement.vue'
const replacing=shallowRef<Slot>()

defineProps<{resource:Resource}>()
type Project={ id:number; name?:string; project_code?:string }
type Room={ id:number; room_name?:string; valid_from?:string; valid_to?:string }
const route=useRoute(), router=useRouter()
// 周排期针对一个房间，原发布表单可跨房间、跨自然周选择同一项目的班次。
const releaseResource={...businessResources.find(r=>r.menu==='pm.schedule_release.menu.manage')!,createLabel:'跨房间发布'}
const view=ref<'week'|'month'|'ledger'>(route.query.from_project || route.query.view_shift?'ledger':route.hash==='#month'?'month':'week')
const today=businessToday(), focus=ref(today)
const projects=shallowRef<Project[]>([]), rooms=shallowRef<Room[]>([]), rows=shallowRef<Slot[]>([])
const project=ref<number>(), room=ref<number>(), picked=ref<number[]>([]), range=ref('work')
// 从场次登记回到同一个业务周。编号只用于预选，仍以服务端可见项目与房间列表为准。
if(typeof route.query.day==='string' && /^\d{4}-\d\d-\d\d$/.test(route.query.day)
   && Number.isFinite(Date.parse(route.query.day))){
  focus.value=route.query.day
  project.value=Number(route.query.project)||undefined
  room.value=Number(route.query.room)||undefined
}
const projectLabel=(p:Project)=>p.name || p.project_code || '项目 #'+p.id
const roomLabel=(r:Room)=>r.room_name || '项目直播间 #'+r.id
const activeRoom=computed(()=>rooms.value.find(r=>r.id===room.value))
const label=computed(()=>[...projects.value.filter(p=>p.id===project.value).map(projectLabel),
  ...rooms.value.filter(r=>r.id===room.value).map(roomLabel)].join(' · '))
const menu=(key:string)=>session.menus.some(m=>m.code==='pm.'+key+'.menu.manage')
const historyOpen=computed(()=>route.hash==='#history' && menu('schedule_release'))
const loading=ref(false), saving=ref(false), error=ref(''), readOnly=ref(false)
const dialog=ref<''|'template'|'manual'|'edit'|'remove'|'publish'|'notice'|'withdraw'>(''), day=ref<string>()
const editing=shallowRef<Slot[]>([]), releaseIds=ref<number[]>([]), noticeIds=ref<number[]>([])
const dialogError=ref(''), reason=ref('排期调整，移除草稿时段')
const days=computed(()=>{
  const month=view.value==='month', start=month?focus.value.slice(0,7)+'-01':offsetDay(focus.value,-weekDay(focus.value))
  const count=month?new Date(Date.UTC(Number(start.slice(0,4)),Number(start.slice(5,7)),0)).getUTCDate():7
  return Array.from({length:count},(_,i)=>offsetDay(start,i))
})
const weekDays=computed(()=>view.value==='month'?days.value.slice(0,7).sort((a,b)=>weekDay(a)-weekDay(b)):days.value)
const dateTitle=computed(()=>view.value==='month'?focus.value.slice(0,7).replace('-',' 年 ')+' 月':
  days.value[0].slice(0,4)+' 年 '+md(days.value[0])+' – '+(days.value[6].slice(0,4)!==days.value[0].slice(0,4)?days.value[6].slice(0,4)+' 年 ':'')+md(days.value[6]))
const byDay=computed(()=>{
  const map=new Map(days.value.map(d=>[d,[] as Slot[]]))
  for(const row of rows.value) map.get(row.business_date)?.push(row)
  return map
})
const pending=computed(()=>rows.value.filter(s=>!hosts(s).length))
const live=computed(()=>rows.value.filter(s=>s.status_code==='PUBLISHED'))
const selected=computed(()=>rows.value.filter(s=>picked.value.includes(s.id)))
const ready=computed(()=>rows.value.filter(s=>s.status_code==='DRAFT' && !s.pending && !s.staffing_status && hosts(s).length))
const batches=computed(()=>rows.value.filter(s=>s.notice_ready))
const quick=computed(()=>{
  const groups=new Map<string,number[]>()
  for(const row of rows.value){
    if(!editable(row) || (range.value==='work' && weekDay(row.business_date)>4) || (range.value==='weekend' && weekDay(row.business_date)<5)) continue
    const key=slotTime(row)
    if(!groups.has(key)) groups.set(key,[])
    groups.get(key)!.push(row.id)
  }
  return [...groups.entries()].sort(([a],[b])=>a.localeCompare(b))
})
function toggle(ids:number[]) {
  picked.value=ids.every(id=>picked.value.includes(id))?picked.value.filter(id=>!ids.includes(id)):[...new Set([...picked.value,...ids])]
}
const validDay=(d:string)=>d>=today && (!activeRoom.value?.valid_from || activeRoom.value.valid_from<=d)
  && (!activeRoom.value?.valid_to || activeRoom.value.valid_to>d)
let controller:AbortController|undefined
async function reload(scope:'all'|'rooms'|'slots'='slots'){
  controller?.abort()
  controller=new AbortController()
  const {signal}=controller
  loading.value=true; error.value=''; picked.value=[]; rows.value=[]
  try{
    if(scope==='all'){
      const result=await readAll<Project>(shiftsPath+'project-options/',signal)
      if(signal.aborted) return
      projects.value=result.filter(p=>Number.isInteger(p.id)).reverse()
      if(!projects.value.some(p=>p.id===project.value)) project.value=projects.value[0]?.id
    }
    if(scope!=='slots'){
      rooms.value=[]
      if(!project.value) return
      const result=await readAll<Room>(shiftsPath+'projects/'+project.value+'/room-options/',signal)
      if(signal.aborted) return
      rooms.value=result.filter(r=>Number.isInteger(r.id))
      if(!rooms.value.some(r=>r.id===room.value))
        room.value=(rooms.value.find(r=>(!r.valid_from||r.valid_from<=today) && (!r.valid_to||r.valid_to>today)) ?? rooms.value[0])?.id
    }
    if(!room.value || view.value==='ledger') return
    const params=new URLSearchParams({project_room_id:String(room.value),date_from:days.value[0],date_to:days.value[days.value.length-1]})
    const result=await readAll<Slot>(shiftsPath+'calendar/?'+params,signal)
    if(!signal.aborted) rows.value=result
  }catch(e){
    if(signal.aborted) return
    if(e instanceof ApiError && e.status===403){readOnly.value=true;view.value='ledger'}
    else error.value=errorMessage(e)
  }finally{if(!signal.aborted)loading.value=false}
}
function switchTo(next:'week'|'month'|'ledger',d?:string){
  if(d) focus.value=d
  view.value=next
  if(historyOpen.value) {
    void router.replace({path:route.path,query:route.query,hash:next==='month'?'#month':''})
    return
  }
  if(next==='ledger') {controller?.abort();loading.value=false}
  else reload(project.value?'slots':'all')
}
function move(step:number){
  if(!step) focus.value=today
  else if(view.value==='month'){
    const d=new Date(focus.value.slice(0,7)+'-01T00:00:00Z')
    d.setUTCMonth(d.getUTCMonth()+step)
    focus.value=d.toISOString().slice(0,10)
  }else focus.value=offsetDay(focus.value,step*7)
  reload()
}
function showTemplate(d?:string){
  day.value=d;dialog.value='template'
}
function addSlots(d:string){
  day.value=d;dialog.value='manual'
}
function edit(slots:Slot[]){
  editing.value=slots;dialog.value='edit'
}
function saved(){dialog.value='';reload()}
function remove(s:Slot){
  editing.value=[s];reason.value='排期调整，移除草稿时段';dialogError.value='';dialog.value='remove'
}
function withdraw(s:Slot) {
  if(!s.withdrawal) return
  editing.value=[s];reason.value='撤销发布，重新核对排班';dialogError.value='';dialog.value='withdraw'
}
async function confirmWithdrawal() {
  const s=editing.value[0]
  if(!s.withdrawal || saving.value || !reason.value.trim()) return
  saving.value=true;dialogError.value=''
  try {
    const result=await request<{pending:boolean}>(shiftsPath+s.id+'/withdraw-publication/','POST',{
      project_room_id:s.project_room_id,base_revision_no:s.base_revision_no,release_id:s.withdrawal.release_id,
      change_reason:reason.value.trim(),
    })
    message.success(result.pending?'已提交撤销申请，审核通过后退回草稿':'已撤销该时段的发布，时间和人员已保留')
    saved()
  } catch(e) {
    dialogError.value=e instanceof ApiError && e.status===409
      ? '排班或执行状态已变化，请刷新后核对。已有交接或实播记录的班次无法撤销。'
      : errorMessage(e,'撤销未完成，请核对发布版本和撤销原因。')
  } finally {saving.value=false}
}
async function confirmRemove(){
  if(!reason.value.trim() || saving.value)return
  const s=editing.value[0]
  saving.value=true;dialogError.value=''
  try{
    await request(shiftsPath+s.id+'/cancel/','POST',{base_revision_no:s.base_revision_no,change_reason:reason.value.trim()},crypto.randomUUID())
    message.success('已移除时段，历史记录可在排班台账查看');saved()
  }catch(e){dialogError.value=errorMessage(e,'当前版本不可移除，请刷新核对。')}
  finally{saving.value=false}
}
const releaseKey=ref('')
function resetReleaseKey(){releaseKey.value=crypto.randomUUID()}
function openPublish(){
  releaseIds.value=ready.value.filter(s=>!picked.value.length || picked.value.includes(s.id)).map(s=>s.id)
  dialogError.value='';releaseKey.value=crypto.randomUUID();dialog.value='publish'
}
async function publish(){
  const records=ready.value.filter(s=>releaseIds.value.includes(s.id))
  if(saving.value || !records.length)return
  saving.value=true;dialogError.value=''
  try{
    await request('/api/pm/schedule-releases/','POST',{project_id:project.value,date_from:records[0].business_date,
      date_to:records[records.length-1].business_date,shift_revisions:records.map(s=>({id:s.id,revision_no:s.base_revision_no}))},releaseKey.value)
    message.success('排班已发布')
    dialog.value=''
    await reload()
    noticeIds.value=batches.value.filter(s=>records.some(r=>r.id===s.id && r.base_revision_no===s.base_revision_no)).map(s=>s.id)
    if(noticeIds.value.length)dialog.value='notice'
  }catch(e){dialogError.value=errorMessage(e,'班次、人员或版本已变化，请刷新后核对。')}
  finally{saving.value=false}
}
function notices(){noticeIds.value=batches.value.map(s=>s.id);dialog.value='notice'}
const notifications=computed(()=>{
  const people=new Map<number,{name:string;lines:string[]}>()
  for(const s of batches.value.filter(s=>noticeIds.value.includes(s.id))) for(const p of hosts(s)){
    const id=hostId(p)!
    if(!people.has(id))people.set(id,{name:p.full_name || '员工 #'+id,lines:[]})
    people.get(id)!.lines.push(s.business_date+' '+dayLabel(s.business_date)+' '+slotTime(s))
  }
  return [...people.entries()].map(([id,p])=>({id,name:p.name,text:p.name+'，你好！'+label.value+' 的排班已发布。\n'+p.lines.join('\n')+'\n请确认以上直播时间。'}))
})
async function copy(text:string){
  try{await navigator.clipboard.writeText(text);message.success('已复制该主播的排班通知')}
  catch{message.warning('未能读取系统剪贴板，请手动选择文案复制')}
}
// 发布记录保留独立的权限与历史快照，退出时按当前项目重新取排期。
watch(historyOpen,open=>{
  if(open){controller?.abort();loading.value=false;dialog.value=''}
  else if(view.value!=='ledger')reload(project.value?'slots':'all')
})
onMounted(()=>{if(!historyOpen.value && view.value!=='ledger')reload('all')})
onUnmounted(()=>controller?.abort())
</script>

<template>
  <div class="scheduling">
    <div v-if="!readOnly || menu('schedule_release')" class="board-top">
      <nav aria-label="排班视图">
        <button v-if="!readOnly" type="button" :class="{on:!historyOpen && view==='week'}" @click="switchTo('week')">周排期</button>
        <button v-if="!readOnly" type="button" :class="{on:!historyOpen && view==='month'}" @click="switchTo('month')">月排班</button>
        <router-link v-if="menu('self_gsv')" :to="{path:'/pm/self-gsv',query:{month:focus.slice(0,7)}}">场次登记</router-link>
        <router-link v-else-if="menu('live_session')" to="/pm/live-sessions">实播场次</router-link>
        <button type="button" :class="{on:!historyOpen && view==='ledger'}" @click="switchTo('ledger')">排班台账</button>
        <router-link v-if="menu('schedule_release')" :class="{on:historyOpen}" to="/pm/shifts#history">发布记录</router-link>
      </nav>
      <div v-if="!historyOpen" class="actions">
        <a-button v-if="view!=='ledger' && batches.length" @click="notices">通知主播</a-button>
        <a-button v-if="view==='week' && menu('schedule_release')" :disabled="!ready.length || loading" @click="openPublish">发布排班</a-button>
        <a-button v-if="view==='week'" type="primary" :disabled="!room || loading || !!error" @click="showTemplate()">＋ 批量套用模板</a-button>
      </div>
    </div>
    <LedgerPage v-if="historyOpen" key="history" :resource="releaseResource"/>
    <LedgerPage v-else-if="view==='ledger'" key="ledger" :resource="resource"/>
    <section v-else class="board">
      <header>
        <div class="location">
          <a-select v-model:value="project" aria-label="排班项目" placeholder="选择项目" show-search option-filter-prop="label"
            :options="projects.map(p=>({value:p.id,label:projectLabel(p)}))" @change="reload('rooms')"/>
          <a-select v-model:value="room" aria-label="项目直播间" placeholder="选择直播间" show-search option-filter-prop="label"
            :options="rooms.map(r=>({value:r.id,label:roomLabel(r)}))" @change="reload()"/>
        </div>
        <div class="calendar-nav">
          <a-button aria-label="上一期" @click="move(-1)">‹</a-button>
          <strong>{{dateTitle}}</strong>
          <a-button aria-label="下一期" @click="move(1)">›</a-button>
          <a-button @click="move(0)">{{view==='month'?'本月':'本周'}}</a-button>
          <a-button :loading="loading" @click="reload('all')">刷新</a-button>
        </div>
      </header>
      <a-alert v-if="error" :message="error" type="error" show-icon role="alert"/>
      <div v-else-if="!loading && (!project || !room || !rooms.length)" class="empty">
        {{!project?'暂无可排班的项目':'此项目暂无已确认的直播间，请先在项目房间中确认关联。'}}
      </div>
      <div v-else-if="loading" class="empty"><a-spin/>　正在读取排期…</div>
      <template v-else>
        <div class="totals">
          <b>{{view==='month'?'月排班':'周排期表'}}</b>
          <span>共 <strong>{{rows.length}}</strong> 个时段</span>
          <span class="pending">待排主播 {{pending.length}}</span><span class="draft">草稿 {{rows.length-live.length}}</span>
          <span class="published">已发布 {{live.length}}</span>
          <span class="grow"/>
          <small v-if="view==='week'">勾选可编辑草稿，单独安排主播、场控或同时安排</small>
          <small v-else>点击日期进入当周排期</small>
        </div>
        <div v-if="view==='week'" class="quick">
          <strong>快捷勾选</strong>
          <select v-model="range" aria-label="快捷勾选范围"><option value="work">周一至周五</option><option value="week">整周</option><option value="weekend">周末</option></select>
          <button v-for="[key,ids] in quick" :key="key" class="group" :class="{all:ids.every(id=>picked.includes(id))}" @click="toggle(ids)">{{key}} · {{ids.length}}</button>
          <small v-if="!quick.length">此范围没有可选草稿</small>
          <span class="grow"/>
          <span>已选 <b>{{picked.length}}</b> 段</span>
          <button class="link" :disabled="!picked.length" @click="picked=[]">清空</button>
          <a-button type="primary" :disabled="!selected.length" @click="edit(selected)">批量安排人员</a-button>
        </div>
        <div class="calendar-wrap">
          <div v-if="view==='week'" class="week">
            <section v-for="d in days" :key="d" :class="{today:d===today,weekend:weekDay(d)>4}">
              <div class="day-heading">
                <b>{{dayLabel(d)}}</b> {{md(d)}}<span v-if="d===today" class="today-chip">今</span>
                <button v-if="validDay(d)" class="link plus" :aria-label="d+'添加时间段'" title="添加时间段" @click="addSlots(d)">＋</button>
              </div>
              <div class="stack">
                <article v-for="s in byDay.get(d)" :key="s.id" :class="{selected:picked.includes(s.id),
                  released:s.status_code==='PUBLISHED',vacant:!hosts(s).length,review:s.pending || s.staffing_status,
                  'linked-shift':String(s.id)===route.query.slot}">
                  <label class="time" :class="{clickable:editable(s)}">
                    <input v-if="editable(s)" v-model="picked" type="checkbox" :value="s.id" :aria-label="d+' '+slotTime(s)">
                    <span>{{slotTime(s)}}</span>
                  </label>
                  <div class="staff-line">
                    <div class="staff host"><em>主播</em><span :class="{missing:!names(s,'HOST')}">{{names(s,'HOST') || '待安排'}}</span></div>
                    <div class="staff"><em>场控</em><span :class="{missing:!names(s,'CONTROL')}">{{names(s,'CONTROL') || '待安排'}}</span></div>
                  </div>
                  <footer>
                    <small>{{slotLabel(s)}}</small>
                    <button v-if="editable(s)" class="link" @click="edit([s])">编辑</button>
                    <button v-if="s.can_replace" type="button" class="link" @click="replacing=s">换人</button>
                    <button v-if="s.removable" class="link remove" @click="remove(s)">移除</button>
                    <button v-if="s.withdrawal && menu('schedule_release')" type="button" class="link withdraw"
                      title="撤销此时段的发布，保留时间和人员" @click="withdraw(s)">撤销排班</button>
                    <button v-if="!editable(s) && !s.removable && !s.can_replace" class="link" @click="switchTo('ledger')">台账</button>
                  </footer>
                </article>
                <div v-if="validDay(d)" class="day-actions">
                  <button class="add direct" @click="addSlots(d)">＋ 添加时间段</button>
                  <button class="add" @click="showTemplate(d)">套用模板</button>
                </div>
                <span v-else-if="!byDay.get(d)?.length" class="muted">{{d<today?'无排班':'房间未生效'}}</span>
              </div>
            </section>
          </div>
          <div v-else class="month">
            <strong v-for="d in weekDays" :key="d">{{dayLabel(d)}}</strong>
            <span v-for="i in weekDay(days[0])" :key="'empty'+i"></span>
            <button v-for="d in days" :key="d" :class="{today:d===today}" @click="switchTo('week',d)">
              <b>{{Number(d.slice(8))}}</b><small v-if="d===today"> 今天</small>
              <span v-for="s in byDay.get(d)?.slice(0,3)" :key="s.id" :class="s.status_code==='PUBLISHED'?'published':'draft'">{{slotTime(s)}} {{names(s,'HOST') || '待排主播'}}</span>
              <small v-if="(byDay.get(d)?.length||0)>3">共 {{byDay.get(d)?.length}} 段</small>
            </button>
          </div>
        </div>
        <div class="board-note">北京时间 · 换人通过后同步场次登记。审核、历史回改和任职核对请到<button class="link" @click="switchTo('ledger')">排班台账</button>办理。
          <span v-if="view==='week' && live.length && menu('schedule_release')">已有交接或实播记录的时段无法撤销。</span>
        </div>
      </template>
    </section>
  </div>
  <ScheduleTemplateDialog v-if="(dialog==='template' || dialog==='manual') && room" :room="room" :label="label" :days="days" :day="day"
    :manual="dialog==='manual'" :occupied="rows"
    :valid-from="activeRoom?.valid_from" :valid-to="activeRoom?.valid_to" @close="dialog=''" @applied="(date:string)=>{focus=date;saved()}"/>
  <ScheduleCrewDialog v-if="dialog==='edit'" :slots="editing" :label="label" @close="dialog=''" @saved="saved"/>
  <a-modal v-if="dialog==='withdraw'" open title="撤销排班" :width="492" :mask-closable="false" :closable="!saving" :keyboard="!saving"
    :ok-text="editing[0].withdrawal?.mode==='REVIEW'?'提交审核':'确认撤销'" cancel-text="取消"
    :ok-button-props="{disabled:!reason.trim(),danger:true}" :confirm-loading="saving" :cancel-button-props="{disabled:saving}"
    @cancel="dialog=''" @ok="confirmWithdrawal">
    <div class="withdraw-summary">
      <span>{{label}}</span>
      <strong>{{editing[0].business_date}}　{{dayLabel(editing[0].business_date)}}　{{slotTime(editing[0])}}</strong>
      <span>主播　{{names(editing[0],'HOST') || '未显示'}}　　场控　{{names(editing[0],'CONTROL') || '未显示'}}</span>
    </div>
    <p v-if="editing[0].withdrawal?.mode==='REVIEW'">历史排班需审核。审核通过前，原排班继续有效。</p>
    <p>撤销后仅此时段退回草稿，保留原时间和人员，同批其他班次不变。</p>
    <p>原批次的待发通知会停止发送，已发消息无法收回。请按最新排班通知主播。</p>
    <label>撤销原因<a-input v-model:value="reason" :maxlength="4000" :disabled="saving" placeholder="请填写撤销原因"/></label>
    <a-alert v-if="dialogError" type="error" :message="dialogError" show-icon role="alert"/>
  </a-modal>
  <a-modal v-if="dialog==='remove'" open title="移除时段" :mask-closable="false" :closable="!saving" :keyboard="!saving"
    :confirm-loading="saving" ok-text="确认移除" cancel-text="取消" :cancel-button-props="{disabled:saving}" @cancel="dialog=''" @ok="confirmRemove">
    <p>{{label}} · {{editing[0].business_date}} {{slotTime(editing[0])}}</p>
    <p>此时段及其人员安排将从排期表移除，历史版本仍可追溯。</p>
    <a-input v-model:value="reason" placeholder="请填写移除原因" :disabled="saving"/>
    <a-alert v-if="dialogError" type="error" :message="dialogError"/>
  </a-modal>
  <a-modal v-if="dialog==='publish'" open title="发布排班" :width="670" :mask-closable="false" :closable="!saving" :keyboard="!saving"
    :confirm-loading="saving" ok-text="确认发布" cancel-text="取消" :ok-button-props="{disabled:!releaseIds.length}" :cancel-button-props="{disabled:saving}"
    @cancel="dialog=''" @ok="publish">
    <p>{{label}} · 已选 {{releaseIds.length}} 个时段</p>
    <p>只发布勾选的草稿。发布后可逐人复制通知，公众号尚未自动发送。</p>
    <div class="release-list">
      <label v-for="s in ready" :key="s.id">
        <input v-model="releaseIds" :disabled="saving" type="checkbox" :value="s.id" @change="resetReleaseKey">
        <b>{{md(s.business_date)}} {{slotTime(s)}}</b>
        <span>主播 {{names(s,'HOST')}}</span><span>场控 {{names(s,'CONTROL') || '未安排'}}</span>
      </label>
    </div>
    <a-alert v-if="dialogError" type="error" :message="dialogError"/>
  </a-modal>
  <a-modal v-if="dialog==='notice'" open title="通知主播" :width="620" :footer="null" @cancel="dialog=''">
    <p>按已发布版本汇总，共 {{notifications.length}} 名主播。公众号未接通，请复制后按人发送。</p>
    <div class="notice-list">
      <section v-for="item in notifications" :key="item.id">
        <b>{{item.name}} · #{{item.id}}</b>
        <a-button type="link" @click="copy(item.text)">复制通知</a-button>
        <p>{{item.text}}</p>
      </section>
    </div>
  </a-modal>
  <ShiftReplacement v-if="replacing" :shift="replacing.id" :label="replacing.business_date+' · '+slotTime(replacing)+' · '+label"
    sync-release @close="replacing=undefined" @saved="replacing=undefined;reload()" />
</template>
<style scoped>
.linked-shift{outline:2px solid var(--el-color-primary);outline-offset:1px}
.scheduling{display:grid;gap:14px;min-width:0;color:var(--text,#172f49);font-size:14px}
.scheduling button{font:inherit;cursor:pointer}
.scheduling button:disabled{cursor:not-allowed}
.board-top,.actions,header,.location,.calendar-nav,.totals,.quick,.day-heading,footer,.time,.staff,.release-list label{display:flex;align-items:center}
.board-top,header,.totals,.quick{flex-wrap:wrap;gap:12px}
.board-top,header{justify-content:space-between}
.actions,.location,.calendar-nav{gap:9px}
.location{flex:1;min-width:300px}
.location .ant-select{min-width:0;width:clamp(148px,17vw,265px)}
.calendar-nav strong{font-size:16px;font-variant-numeric:tabular-nums}
.calendar-nav .ant-btn:first-child,.calendar-nav .ant-btn:nth-child(3){font-size:20px;padding:0 11px;line-height:1}
nav{display:inline-flex;align-items:center;gap:3px;border:1px solid #dbe3ed;padding:4px;background:#fff;border-radius:11px}
nav button,nav a,.link{border:0;background:transparent;color:#4b5c76;font-weight:500;line-height:1.5}
nav button,nav a{padding:6px 17px;border-radius:8px;text-decoration:none}
nav .on{background:#1e3354;color:#fff;font-weight:600}
nav :is(button,a):not(.on):hover{background:#edf3fd}
.board{min-width:0;border-radius:15px;border:1px solid #dce4ed;background:#fff;overflow:hidden;box-shadow:0 3px 12px #17395d06}
header{padding:18px 20px 12px}
.totals{padding:5px 20px 15px;color:#586881;font-size:13px}
.totals b{font-size:17px;color:#1d3554;font-weight:650}
.totals span:not(.grow){padding:4px 9px;border-radius:7px}
.totals small,.quick small,.board-note,.muted{font-size:12px;color:#65778c}
.pending{color:#9f5c0b;background:#fff4e2}.draft{color:#255caa;background:#ebf3ff}.published{color:#097563;background:#e5f7f2}
.grow{flex:1}
.quick{background:#f6f9fc;padding:11px 20px;border-top:1px solid #e3e9f1;font-size:13px;gap:9px}
.quick select,.group{padding:5px 9px;border:1px solid #cfdbea;background:#fff;color:#304963;border-radius:7px;font-size:13px;cursor:pointer}
.group:hover,.group.all{background:#e9f2ff;color:#1559bc;border-color:#76a1e4}
.link{padding:0 2px;color:#215fbe}.link:hover{text-decoration:underline}.link:disabled{color:#8699b1}
.calendar-wrap{overflow-x:auto}
.week,.month{display:grid;grid-template-columns:repeat(7,minmax(142px,1fr));min-width:994px;border-block:1px solid #dfe7ef}
.week>section{background:#fbfcfe;min-height:370px}
.week>section+section,.month>*{border-left:1px solid #e0e7ef}
.week .weekend{background:#f5f7fb}
.today,.month .today{background:#f1f7ff!important}
.day-heading,.month strong{padding:11px 10px;background:#f9fafc;min-height:43px;border-bottom:1px solid #e1e7ef;color:#52637c;gap:7px;font-size:13px}
.day-heading b{color:#263c55;font-size:14px}
.today .day-heading{background:#e6f0ff}
.today .day-heading,.today .day-heading b{color:#195cc6}
.today-chip{color:white;background:#316ad4;border-radius:6px;font-size:11px;padding:1px 4px}
.plus{margin-left:auto;font-weight:600}
.stack{display:grid;gap:8px;padding:8px 5px}
article{--tone:#356fce;--pale:#edf4ff;min-width:0;box-shadow:0 2px 4px #10274506;border:1px solid #dae3ec;border-radius:10px;overflow:hidden;background:#fff}
article.released{--tone:#08735e;--pale:#e5f6f0}
article.vacant{--tone:#a15b07;--pale:#fff2dd}
article.review{--tone:#7444ab;--pale:#f5edff}
article.selected{border-color:#2b69ce;box-shadow:0 0 0 2px #d7e8ff}
.time{gap:5px;background:var(--pale);color:var(--tone);font-size:13px;font-variant-numeric:tabular-nums;letter-spacing:-.2px;font-weight:650;min-height:36px;padding:7px 8px}
.clickable{cursor:pointer}
.time input,.release-list input{accent-color:#225ecc;margin:0}
/* 以角色和姓名为一组换行，窄列优先收紧留白，保留完整姓名。 */
.week article{container-type:inline-size}
.staff-line{display:flex;align-items:center;flex-wrap:wrap;gap:4px 8px;padding:6px}
.staff{min-width:0;gap:3px;font-size:12px;line-height:1.45;overflow-wrap:anywhere}
.staff em{font-style:normal;padding:1px 3px;color:#096c68;background:#ebf7f5;border-radius:5px;flex:none;font-size:11px}
@container (max-width:154px){
  .staff-line{padding-inline:4px;column-gap:4px}
  .staff{gap:2px}
  .staff em{padding-inline:2px}
}
.host em{color:#6545aa;background:#f3effc}
.missing{color:#996322}
footer{border-top:1px solid #edf1f5;padding:6px 7px;gap:4px;font-size:12px;flex-wrap:wrap}
footer small,footer .link{white-space:nowrap}
footer small{color:var(--tone);font-size:11px;margin-right:auto}
@container (max-width:154px){
  footer{padding-inline:4px;gap:3px}
  footer .link{padding-inline:0}
}
.remove,.withdraw{color:#ad462c}
.withdraw-summary{display:grid;gap:5px;margin:16px 0 12px;padding:13px 16px;background:#f5f8fc;border-radius:10px;color:#465a72;font-size:13px}
.withdraw-summary strong{color:#182f4a;font-size:16px}
.day-actions{display:grid;gap:6px}
.add{background:#fff;border:1px dashed #bccddd;border-radius:9px;color:#43648a;padding:8px 0;font-size:13px!important}
.direct{color:#235bb4;background:#eef5ff;border:1px solid #c8ddfb;font-weight:600}
.day-actions .direct:hover{background:#e2eeff;border-color:#6098e7}
.add:hover{color:#165db9;background:#f3f8ff;border-color:#3477cd}
.muted{text-align:center;margin-top:20px}
.board-note{padding:12px 20px}
.empty{padding:80px 24px;text-align:center;color:#617591}
.month>*{background:white;min-width:0}
.month button{text-align:left;min-height:110px;padding:9px;border:0;border-left:1px solid #e0e7ef;border-bottom:1px solid #e0e7ef;display:block;align-content:start;color:#16314f}
.month button:hover{background:#f8fafc}
.month span{display:block;text-overflow:ellipsis;white-space:nowrap;overflow:hidden;padding:4px;border-radius:5px;margin-top:4px;font-size:12px}
.release-list,.notice-list{max-height:56vh;overflow:auto}
.release-list label{gap:12px;padding:11px 8px;border-bottom:1px solid #e5eaf1;font-size:13px;cursor:pointer}
.notice-list section{padding:10px 15px;background:#f5f8fc;border-radius:10px;margin-top:10px}
.notice-list p{white-space:pre-line;margin-top:8px}
</style>
