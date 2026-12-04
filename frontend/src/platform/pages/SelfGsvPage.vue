<script setup lang="ts">
import { computed, onBeforeUnmount, ref, watch } from 'vue'
import { onBeforeRouteLeave, useRoute } from 'vue-router'
import { errorMessage, request } from '../api'
import { session } from '../session'
import SelfGsvEntry from './SelfGsvEntry.vue'
import DutyWorkspace from './DutyWorkspace.vue'
import { displayYuan, intervalLabel, roleNames, statusNames, type SelfGsvRow } from './selfGsv'
type Mode='self'|'review'
type MonthData={rows:SelfGsvRow[]; total_gsv:string|null; confirmed_gsv:string|null; can_review:boolean}
const mode=ref<Mode>('self')
const month=ref(new Intl.DateTimeFormat('sv-SE',{timeZone:'Asia/Shanghai'}).format(new Date()).slice(0,7))
const route=useRoute(), duty=ref<InstanceType<typeof DutyWorkspace>|null>(null)
watch(()=>route.query.month,value=>{if(typeof value==='string'&&/^\d{4}-\d{2}$/.test(value)) month.value=value},{immediate:true})
const data=ref<MonthData|null>(null), reviewAllowed=ref(false), loading=ref(false), error=ref(''), notice=ref('')
const opened=ref<SelfGsvRow|null>(null), editor=ref<InstanceType<typeof SelfGsvEntry>|null>(null)
const historyOnly=ref(false)
const pending=computed(()=>data.value?.rows.filter(r=>!r.entry || r.entry.status==='DRAFT').length??0)
let generation=0
async function load() {
  const token=++generation
  data.value=null; error.value=''; loading.value=false
  if(!/^\d{4}-\d{2}$/.test(month.value)) return
  loading.value=true
  try {
    const query=new URLSearchParams({month:month.value,mode:mode.value})
    const result=await request<MonthData>('/api/pm/self-gsv/?'+query)
    if(token===generation) {data.value=result; reviewAllowed.value=result.can_review}
  } catch(reason) {if(token===generation) error.value=errorMessage(reason)}
  finally {if(token===generation) loading.value=false}
}
watch([month,mode],()=>{notice.value=''; void load()},{immediate:true})
onBeforeUnmount(()=>{generation++})
onBeforeRouteLeave(()=>{
  if(!session.user || session.user.must_change_password || !session.menus.some(item=>item.code==='pm.self_gsv.menu.manage')) return true
  return editor.value?.canLeave()??duty.value?.canLeave()??true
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
    <header class="page-heading"><div><h1 id="gsv-title">直播业绩登记</h1></div></header>
    <DutyWorkspace ref="duty" :month="month">
      <template #month><div class="toolbar"><label>业务月份 <input v-model="month" type="month" required /></label>
        <a-button :loading="loading" :disabled="!month" @click="load(); duty?.refresh()">刷新</a-button></div></template>
    <h2 class="gsv-section-heading">个人 GSV 登记</h2>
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
.self-gsv{display:grid;gap:16px;min-width:0}.self-gsv .page-heading{margin:0}
.gsv-section-heading{margin:8px 0 0;font-size:1.08rem}
.views,.toolbar,.toolbar label{display:flex;align-items:center;gap:12px;flex-wrap:wrap}.views{border-bottom:1px solid var(--line);gap:20px}
.views button{border:0;border-bottom:2px solid transparent;background:none;color:var(--muted);font:inherit;padding:8px 2px;cursor:pointer}
.views button[aria-pressed=true]{color:var(--primary,#165dff);border-bottom-color:currentColor;font-weight:600}
.toolbar{justify-content:space-between}.toolbar input{font:inherit;border:1px solid var(--line);background:var(--surface);color:inherit;border-radius:6px;padding:6px 9px;min-height:36px}
.summary,.list{border:1px solid var(--line);border-radius:10px;background:var(--surface)}
.summary{display:grid;grid-template-columns:repeat(auto-fit,minmax(min(100%,15rem),1fr));gap:18px;padding:18px 22px}
.summary-amount{display:grid;gap:3px}.summary-amount+.summary-amount{border-left:1px solid var(--line);padding-left:20px}
.summary h2,.list h2{margin:0;font-size:1rem}.summary strong{font-variant-numeric:tabular-nums;font-size:clamp(1.45rem,3vw,2rem);line-height:1.3}
.summary small{color:var(--muted);font-size:.84rem}.summary p,.empty{color:var(--muted);margin:0}
.list{overflow:hidden}.list header{display:flex;align-items:center;gap:10px;padding:16px 20px;border-bottom:1px solid var(--line)}.list header span{color:var(--muted);font-size:.87rem}
ul{list-style:none;padding:0;margin:0}li{display:grid;grid-template-columns:minmax(0,1fr) auto 90px;align-items:center;gap:16px;padding:14px 20px}
li+li{border-top:1px solid var(--line)}.row-main,.row-data{display:grid;gap:3px;min-width:0}.row-main strong{overflow-wrap:anywhere}.row-main span{font-size:.88rem;color:var(--muted)}
.row-data{text-align:right;font-variant-numeric:tabular-nums}.state{font-size:.84rem;color:var(--muted)}.state[data-state=SUBMITTED]{color:#875514}.state[data-state=CONFIRMED],.notice{color:#24734d}
.row-actions{display:grid;gap:4px}.notice,.empty{padding:12px 20px;margin:0}.notice{background:var(--surface);border:1px solid var(--line);border-radius:8px}
@media(max-width:640px){.summary,.list header,li{padding:12px 14px}.summary{grid-template-columns:1fr;gap:10px}.summary-amount+.summary-amount{border-left:0;border-top:1px solid var(--line);padding:10px 0 0}.summary p{font-size:.85rem}li{grid-template-columns:minmax(0,1fr) auto;gap:8px 10px}.row-actions{grid-column:1/-1;display:flex;align-items:center;justify-self:start}}
</style>
