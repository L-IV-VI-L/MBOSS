<script setup lang="ts">
/** 首页和排班详情的同一办理入口，仅显示后端为当前账号返回的办理范围。 */
import { computed, onBeforeUnmount, onMounted, ref, watch } from 'vue'
import { session } from '../session'
import { temporaryFailure } from '../refresh'
import UiIcon from '../../shared/UiIcon.vue'
import { loadDutyEntry, type DutyEntry } from './liveDuty'
const props=defineProps<{shiftId?:number; businessDate?:string}>()
const data=ref<DutyEntry|null>(null)
const visible=computed(()=>!!data.value?.can_register)
const to=computed(()=>({path:'/pm/self-gsv',query:props.shiftId?{shift_id:String(props.shiftId),month:props.businessDate?.slice(0,7)}:data.value?.pending_ack?{view:'readings'}:{}}))
let generation=0
const hasMenu=computed(()=>session.menus.some(menu=>menu.code==='pm.self_gsv.menu.manage'))
async function load(quiet=false) {
  const token=++generation
  if(!quiet) data.value=null
  if(!hasMenu.value) return
  try {
    const result=await loadDutyEntry(props.shiftId)
    if(token===generation) data.value=result
  } catch (cause) { if(token===generation && (!quiet || !temporaryFailure(cause))) data.value=null }
}
watch([()=>props.shiftId,()=>props.businessDate,()=>session.user?.id,hasMenu],()=>{void load()},{immediate:true})
function refresh() {if(!props.shiftId && !document.hidden && hasMenu.value) void load(true)}
let timer:number
onMounted(()=>{
  window.addEventListener('focus',refresh)
  timer=window.setInterval(refresh,45000)
})
onBeforeUnmount(()=>{generation++;window.removeEventListener('focus',refresh);window.clearInterval(timer)})
</script>
<template>
  <router-link v-if="visible&&shiftId" class="shift-link" :to="to">登记本班业绩 <UiIcon name="arrow" /></router-link>
  <div v-else-if="visible" :class="{'host-entry':data?.pending_host_counts}">
    <router-link class="duty-shortcut" :to="to" aria-label="场次登记">
      <span class="quick-icon"><UiIcon name="check" /></span>
      <span class="shortcut-label"><strong>场次登记</strong><small>{{data?.pending_ack?'有交接读数待你核对':data?.pending_host_counts?'查看本人班次，登记上下播读数':'按排班填报金额、留存截图和查看实播'}}</small></span>
      <UiIcon name="arrow" />
    </router-link>
    <nav v-if="data?.pending_host_counts" aria-label="我的待播班次">
      <router-link :to="to">今日待播 <strong>{{data.pending_host_counts.today}}</strong><UiIcon name="chevron" /></router-link>
      <router-link :to="{path:to.path,query:{pending:'all'}}">全部待播 <strong>{{data.pending_host_counts.all}}</strong><UiIcon name="chevron" /></router-link>
    </nav>
  </div>
  <router-link v-if="data?.manager_entry && !shiftId" class="duty-shortcut" :to="{path:'/pm/self-gsv',hash:'#duty-manager'}" aria-label="确认个人 GSV">
    <span class="quick-icon"><UiIcon name="check" /></span>
    <span class="shortcut-label"><strong>确认个人 GSV</strong><small>按实际参与段核对交接原图和个人金额</small></span><UiIcon name="arrow" />
  </router-link>
</template>
<style scoped>
.duty-shortcut,.shift-link{display:flex;align-items:center;gap:12px;color:var(--primary);text-decoration:none}
.duty-shortcut{border:1px solid var(--line);border-radius:10px;background:var(--surface);padding:16px 18px;margin-bottom:16px;max-width:44rem}
.duty-shortcut:hover,.duty-shortcut:focus-visible{border-color:var(--primary);background:var(--primary-soft)}
.shortcut-label{display:grid;gap:2px;flex:1}.shortcut-label strong{color:var(--ink);font-size:1.05rem}.shortcut-label small{color:var(--muted)}
.shift-link{width:fit-content;margin-bottom:14px;font-weight:600}
.host-entry,.host-entry nav,.host-entry nav a{display:flex;gap:var(--space-3)}
.host-entry{margin-bottom:var(--space-4);flex-wrap:wrap}
.host-entry .duty-shortcut{flex:1 1 22rem;margin:0;max-width:none}
.host-entry nav{flex:1 1 22rem;flex-wrap:wrap}
.host-entry nav a{flex:1;align-items:center;justify-content:space-between;white-space:nowrap;gap:var(--space-2);padding:var(--space-4);background:var(--surface);color:var(--ink);border:1px solid var(--line);border-radius:var(--radius-lg);text-decoration:none}
.host-entry nav a:hover,.host-entry nav a:focus-visible{border-color:var(--primary);background:var(--primary-soft)}
.host-entry nav strong{margin-left:auto;font-size:var(--el-font-size-extra-large);font-weight:var(--fw-medium);font-variant-numeric:tabular-nums;color:var(--el-color-primary-dark-2)}
.host-entry nav .ui-icon{color:var(--muted);width:1em}
</style>
