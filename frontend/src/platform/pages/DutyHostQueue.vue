<script setup lang="ts">
/** 主播按本人业务日查看待播排班，切换范围不重取月度台账，也不改变下播或交接任务。 */
import { computed, ref, watch } from 'vue'
import { useRoute, useRouter } from 'vue-router'
import { intervalLabel } from './selfGsv'
import type { DutyTask, PendingHost } from './liveDuty'

const props=defineProps<{ rows:PendingHost[]; today:string; tasks:DutyTask[] }>()
const route=useRoute(), router=useRouter()
const all=computed(()=>route.query.pending==='all')
const todayRows=computed(()=>props.rows.filter(row=>row.business_date===props.today))
const filtered=computed(()=>all.value?props.rows:todayRows.value)
const size=6, page=ref(1)
const showing=computed(()=>{
  const writable=new Map(props.tasks.filter(task=>task.can_write && !task.start && !task.end).map(task=>[task.key,task]))
  return filtered.value.slice((page.value-1)*size,page.value*size).map(row=>({...row,task:writable.get(row.key)}))
})
watch([all,()=>props.today],()=>{page.value=1})
// 自动刷新或登记完成可能令原来的末页消失。
watch(()=>filtered.value.length,count=>{page.value=Math.min(page.value,Math.max(1,Math.ceil(count/size)))})
function switchRange(showAll:boolean) {
  void router.replace({query:{...route.query,pending:showAll?'all':undefined},hash:route.hash})
}
</script>
<template>
  <section class="host-queue" aria-label="我的待播班次">
    <div class="ranges" role="group" aria-label="待播范围">
      <button type="button" :aria-pressed="!all" @click="switchRange(false)">今日待播 <span>{{todayRows.length}}</span></button>
      <button type="button" :aria-pressed="all" @click="switchRange(true)">全部待播 <span>{{rows.length}}</span></button>
      <small>{{all?'今天及以后 · 仅显示已发布的本人班次':today+' · 北京时间'}}</small>
    </div>
    <ul v-if="showing.length">
      <li v-for="row in showing" :key="row.key">
        <div class="time"><strong>{{intervalLabel(row.planned_start_at,row.planned_end_at)}}</strong>
          <small>{{row.business_date}} · {{row.shift_code}} 班</small>
        </div>
        <div class="room"><strong>{{row.project_name}}</strong><small>{{row.room_name}}</small></div>
        <template v-if="row.business_date===today">
          <span class="due">待上播</span>
          <slot v-if="row.task" :task="row.task" />
        </template>
        <span v-else class="later">当日可登记</span>
      </li>
    </ul>
    <p v-else role="status">
      <template v-if="rows.length">今天没有待播班次。<a-button type="link" @click="switchRange(true)">查看全部待播</a-button></template>
      <template v-else>暂无待播班次。新的排班发布后会显示在这里。</template>
    </p>
    <a-pagination v-if="filtered.length>size" v-model:current="page" :page-size="size" :total="filtered.length" :show-size-changer="false" size="small" />
  </section>
</template>
<style scoped>
.host-queue{padding:0 var(--space-4)}
.ranges,li{display:flex;flex-wrap:wrap;align-items:center;gap:var(--space-2) var(--space-4)}
.ranges{border-bottom:1px solid var(--line)}
.ranges button{display:flex;align-items:center;gap:var(--space-2);font:inherit;color:var(--muted);background:transparent;border:0;border-bottom:2px solid transparent;padding:var(--space-3) 0;cursor:pointer}
.ranges button[aria-pressed=true]{border-bottom-color:var(--primary);color:var(--el-color-primary-dark-2);font-weight:var(--fw-medium)}
.ranges button:hover{color:var(--el-color-primary-dark-2)}
.ranges span,.due{padding:0 var(--space-2);font-size:var(--el-font-size-small);border-radius:var(--radius-pill);background:var(--el-fill-color);font-variant-numeric:tabular-nums}
.ranges button[aria-pressed=true] span{background:var(--primary-soft)}
.ranges small{margin-left:auto}
ul,p{margin:0;padding:0}
li{padding:var(--space-3) 0}
li+li{border-top:1px solid var(--line)}
.time,.room{display:grid;gap:var(--space-1);overflow-wrap:anywhere}
.time{min-width:11rem;font-variant-numeric:tabular-nums}
.room{flex:1 1 12rem;min-width:0}
strong{font-weight:var(--fw-medium)}
small,.later,p{color:var(--muted);font-size:var(--el-font-size-small)}
.due{color:var(--tone-amber-fg);background:var(--tone-amber-bg);border-radius:var(--radius-sm)}
p,.ant-pagination{padding:var(--space-3) 0}
.ant-pagination{text-align:right}
</style>
