<script setup lang="ts">
import { computed, onBeforeUnmount, ref, watch } from 'vue'
import { onBeforeRouteLeave, useRoute } from 'vue-router'
import { errorMessage, request } from '../api'
import { session } from '../session'
import SelfGsvEntry from './SelfGsvEntry.vue'
import DutyWorkspace from './DutyWorkspace.vue'
import ShiftRegistrations from './ShiftRegistrations.vue'
import { displayYuan, intervalLabel, roleNames, statusNames, type SelfGsvRow } from './selfGsv'
type Mode='self'|'review'
type MonthData={rows:SelfGsvRow[]; total_gsv:string|null; confirmed_gsv:string|null; can_review:boolean}
const mode=ref<Mode>('self')
const month=ref(new Intl.DateTimeFormat('sv-SE',{timeZone:'Asia/Shanghai'}).format(new Date()).slice(0,7))
const route=useRoute(), duty=ref<InstanceType<typeof DutyWorkspace>|null>(null)
const board=ref<InstanceType<typeof ShiftRegistrations>|null>(null),busy=ref(false)
const legacy=ref(Boolean(route.query.shift_id || route.query.pending || route.hash.startsWith('#duty') || route.query.view==='readings'))
const menu=(name:string)=>session.menus.some(m=>m.code==='pm.'+name+'.menu.manage')
async function switchView(){
  if(!legacy.value) {legacy.value=true; return}
  if((await (editor.value?.canLeave()??duty.value?.canLeave()??true))) {opened.value=null;legacy.value=false}
}
watch(()=>route.query.month,value=>{if(typeof value==='string'&&/^\d{4}-\d{2}$/.test(value)) month.value=value},{immediate:true})
const data=ref<MonthData|null>(null), reviewAllowed=ref(false), loading=ref(false), error=ref(''), notice=ref('')
const opened=ref<SelfGsvRow|null>(null), editor=ref<InstanceType<typeof SelfGsvEntry>|null>(null)
const historyOnly=ref(false)
const pending=computed(()=>data.value?.rows.filter(r=>!r.entry || r.entry.status==='DRAFT').length??0)
let generation=0
async function load() {
  const token=++generation
  data.value=null; error.value=''; loading.value=false
  if(!legacy.value || !/^\d{4}-\d{2}$/.test(month.value)) return
  loading.value=true
  try {
    const query=new URLSearchParams({month:month.value,mode:mode.value})
    const result=await request<MonthData>('/api/pm/self-gsv/?'+query)
    if(token===generation) {data.value=result; reviewAllowed.value=result.can_review}
  } catch(reason) {if(token===generation) error.value=errorMessage(reason)}
  finally {if(token===generation) loading.value=false}
}
watch([month,mode,legacy],()=>{notice.value=''; void load()},{immediate:true})
onBeforeUnmount(()=>{generation++})
onBeforeRouteLeave(()=>{
  if(!session.user || session.user.must_change_password || !session.menus.some(item=>item.code==='pm.self_gsv.menu.manage')) return true
  return legacy.value ? editor.value?.canLeave()??duty.value?.canLeave()??true : board.value?.canLeave()??true
})
function saved(text:string) {opened.value=null; notice.value=text; void load()}
function openRow(row:SelfGsvRow, history=false) {historyOnly.value=history; opened.value=row}
function action(row:SelfGsvRow) {
  if(mode.value==='review') return row.can_review?'核对登记':'查看登记'
  if(!row.entry && row.can_write) return '登记读数'
  if(row.entry?.status==='DRAFT' && row.can_write) return '继续填写'
  return '查看登记'
}
</script>
<template>
  <section aria-labelledby="gsv-title" class="self-gsv">
    <header class="page-heading gsv-heading"><h1 id="gsv-title">{{legacy?'直播业绩登记':'场次登记'}}</h1>
      <div class="toolbar"><label>业务月份 <input v-model="month" type="month" required :disabled="busy" /></label>
        <a-button :loading="loading" :disabled="!month||busy" @click="legacy?(load(),duty?.refresh()):board?.refresh()">刷新</a-button>
        <a-button v-if="legacy" :disabled="busy" @click="switchView">返回场次登记</a-button>
        <details class="ledger-links">
          <summary>原始台账</summary>
          <nav>
            <button v-if="!legacy" type="button" :disabled="busy" @click="switchView">交接与历史读数</button>
            <router-link v-if="menu('live_session')" to="/pm/live-sessions">实播场次</router-link>
            <router-link v-if="menu('participant')" to="/pm/participants">实播参与段</router-link>
          </nav>
        </details>
      </div>
    </header>
    <ShiftRegistrations ref="board" v-show="!legacy" :month="month" :active="!legacy" @legacy="legacy=true" @busy="busy=$event"/>
    <DutyWorkspace v-if="legacy" ref="duty" :month="month">
    <div v-if="reviewAllowed" class="views" aria-label="登记视图">
      <button type="button" :aria-pressed="mode==='self'" @click="mode='self'">我的登记</button>
      <button type="button" :aria-pressed="mode==='review'" @click="mode='review'">登记复核</button>
    </div>
    <p v-if="notice" role="status" class="notice">{{notice}}</p>
    <a-alert v-if="error" type="error" role="alert" :message="error" show-icon />
    <p v-else-if="loading" role="status">正在读取本月登记…</p>
    <p v-else-if="!month" role="status">请选择业务月份。</p>
    <template v-if="data">
      <section v-if="mode==='self'&&data.total_gsv!=null" class="summary" aria-label="本人月累计">
        <div class="summary-amount" role="group" aria-label="已提交登记"><h2>本人月累计 GSV</h2><strong>{{displayYuan(data.total_gsv)}} <small>元</small></strong><p>各段最近提交的差额，含待复核</p></div>
        <div v-if="data.confirmed_gsv!=null" class="summary-amount" role="group" aria-label="已复核登记"><h2>已复核登记 GSV</h2><strong>{{displayYuan(data.confirmed_gsv)}} <small>元</small></strong><p>按当前有效的个人业绩归因汇总</p></div>
      </section>
      <section class="list" :aria-label="mode==='self'?'我的参与时段':'复核名单'">
        <header><h2>{{mode==='self'?'我的参与时段':'待复核登记'}}</h2><span>{{data.rows.length}} 段<template v-if="mode==='self'&&pending"> · {{pending}} 段待填写或补充</template></span></header>
        <p v-if="!data.rows.length" role="status" class="empty">{{mode==='self'?'本月没有可登记的本人主播或场控参与段。':'本月没有待复核的个人 GSV 登记。'}}</p>
        <ul v-else>
          <li v-for="row in data.rows" :key="row.participant_id">
            <div class="row-main"><strong>{{row.project_name}} · {{row.room_name}}</strong>
              <span>{{row.business_date}}　{{intervalLabel(row.joined_at,row.left_at)}}</span>
              <span>{{mode==='review'?row.employee_name+' · ':''}}{{roleNames[row.role_code]}}</span>
            </div>
            <div class="row-data"><span class="state" :data-state="row.entry?.status">{{row.entry?statusNames[row.entry.status]:'待登记'}}</span>
              <span v-if="row.confirmation_stale" class="state">复核来源已变更</span>
              <span>{{displayYuan(row.entry?.delta)}}<template v-if="row.entry?.delta!=null"> 元</template></span></div>
            <div class="row-actions">
              <a-button v-if="row.can_write||row.entry" @click="openRow(row)">{{action(row)}}</a-button>
              <a-button v-if="row.history?.length" type="link" size="small" @click="openRow(row,true)">历史登记</a-button>
            </div>
          </li>
        </ul>
      </section>
    </template>
    <SelfGsvEntry v-if="opened" ref="editor" :row="opened" :review="mode==='review'" :history-only="historyOnly" @close="opened=null" @saved="saved" @refresh="opened=null; load()" />
    </DutyWorkspace>
  </section>
</template>
<style scoped>
.self-gsv { display:grid; min-width:0; gap:var(--space-3); }
.ledger-links{position:relative}
.ledger-links summary{cursor:pointer;color:var(--el-color-primary);padding:6px}
.ledger-links nav{display:grid;position:absolute;right:0;z-index:4;padding:5px;background:var(--surface);border:1px solid var(--line);border-radius:8px;min-width:128px;box-shadow:0 8px 24px #18356419}
.ledger-links a,.ledger-links button{padding:9px 14px;border-radius:5px;white-space:nowrap;color:var(--el-color-primary);background:transparent;border:0;text-align:left;cursor:pointer}
.ledger-links a:hover{background:var(--web-blue-soft)}
.self-gsv .gsv-heading { margin:0; align-items:center; gap:var(--space-3); }
.toolbar, .toolbar label { display:flex; flex-wrap:wrap; align-items:center; gap:var(--space-2); }
.toolbar { margin-inline-start:auto; }
.toolbar label { font-size:var(--el-font-size-small); color:var(--muted); }
.toolbar input { min-height:var(--el-component-size-large); font:inherit; color:var(--ink); background:var(--surface); border:1px solid var(--el-border-color-dark); border-radius:var(--radius-md); padding:0 var(--space-2); }
.views { display:inline-flex; justify-self:start; flex-wrap:wrap; gap:var(--space-1); padding:var(--space-1); background:var(--el-fill-color-light); border-radius:var(--radius-md); }
.views button { min-height:var(--el-component-size-small); padding:0 var(--space-3); border:0; border-radius:var(--radius-sm); background:transparent; color:var(--muted); font:inherit; cursor:pointer; }
.views button[aria-pressed=true] { color:var(--el-color-primary-dark-2); background:var(--el-color-primary-light-9); font-weight:var(--fw-medium); }
.summary { display:grid; grid-auto-flow:column; grid-auto-columns:minmax(0,1fr); overflow:hidden; border-radius:var(--radius-lg); background:var(--el-fill-color-light); }
.summary-amount { padding:var(--space-3) var(--space-4); min-width:0; }
.summary-amount+.summary-amount { border-inline-start:1px solid var(--line); background:var(--el-color-primary-light-9); }
.summary h2, .list h2 { margin:0; font-size:var(--el-font-size-base); font-weight:var(--fw-medium); }
.summary strong { display:block; color:var(--ink); margin-block:var(--space-1); font:var(--fw-medium) var(--font-size-display)/var(--line-height-base) var(--el-font-family); font-variant-numeric:tabular-nums; overflow-wrap:anywhere; }
.summary-amount+.summary-amount strong { color:var(--el-color-primary-dark-2); }
.summary small { color:var(--muted); font-size:var(--el-font-size-extra-small); font-weight:var(--fw-regular); }
.summary p, .empty { color:var(--muted); margin:0; font-size:var(--el-font-size-small); }
.list header { display:flex; align-items:center; flex-wrap:wrap; gap:var(--space-2); padding:var(--space-2) 0; border-bottom:1px solid var(--line); }
.list header span, .row-main span, .state { color:var(--muted); font-size:var(--el-font-size-small); }
ul { list-style:none; padding:0; margin:0; }
li { display:grid; grid-template-columns:minmax(0,1fr) auto auto; align-items:center; gap:var(--space-4); padding:var(--space-3) 0; }
li+li { border-top:1px solid var(--line); }
.row-main, .row-data, .row-actions { display:grid; gap:var(--space-1); min-width:0; }
.row-main strong { overflow-wrap:anywhere; font-weight:var(--fw-medium); }
.row-data { text-align:right; font-variant-numeric:tabular-nums; }
.state[data-state=SUBMITTED] { color:var(--tone-amber-fg); }
.state[data-state=CONFIRMED], .notice { color:var(--tone-teal-fg); }
.notice, .empty { padding-block:var(--space-2); margin:0; }
@media(max-width:640px) {
  .self-gsv .gsv-heading { flex-wrap:wrap; }
  .toolbar { margin-inline-start:0; }
  .summary { grid-auto-flow:row; }
  .summary-amount { display:grid; grid-template-columns:minmax(0,1fr) auto; align-items:baseline; gap:var(--space-1) var(--space-2); }
  .summary-amount+.summary-amount { border-inline-start:0; border-top:1px solid var(--line); }
  .summary strong { margin:0; text-align:right; font-size:var(--el-font-size-extra-large); }
  .summary p { grid-column:1/-1; }
  li { grid-template-columns:minmax(0,1fr) auto; gap:var(--space-2); }
  .row-actions { grid-column:1/-1; display:flex; flex-wrap:wrap; }
}
</style>
