<script setup lang="ts">
import { computed } from 'vue'
import { formatDateTime } from '../../shared/dateTime'
import { displayYuan, intervalLabel, roleNames } from './selfGsv'
import { metricNames, type DutyTask } from './liveDuty'

const props = defineProps<{ task: DutyTask; manager?: boolean }>()
defineEmits<{ open: [] }>()

// 读数时间与计划排班分开标注；同人同段也可能采用不同的罗盘口径。
const period = computed(() => {
  const task = props.task
  const start = task.start?.at, end = task.end?.at
  if (start && end) {
    const firstDay = formatDateTime(start).slice(0, 10)
    return '读数 ' + (firstDay === task.business_date ? '' : firstDay + ' ') + intervalLabel(start, end)
  }
  if (start || end) return (start ? '起始读数 ' : '结束读数 ') + formatDateTime(start || end)
  if (task.planned_start_at && task.planned_end_at) return '排班 ' + intervalLabel(task.planned_start_at, task.planned_end_at)
  return '临时顶班'
})
const basis = computed(() => {
  const start = props.task.start?.metric, end = props.task.end?.metric
  if (start && end && start !== end) return '起始：' + metricNames[start] + '；结束：' + metricNames[end]
  const metric = start || end
  return metric ? metricNames[metric] : ''
})
</script>
<template>
  <article class="ledger-row queue-row">
    <div class="person"><strong>{{task.employee_name}}</strong><span class="role">{{roleNames[task.role_code]}}</span></div>
    <p class="place">{{task.project_name}} · {{task.room_name}}</p>
    <p class="queue-time"><span>{{task.business_date}}</span><span>{{period}}</span></p>
    <div class="basis-line"><span v-if="basis">{{basis}}</span>
      <span v-if="manager && task.gsv" class="queue-amount">待确认 GSV　{{displayYuan(task.gsv.amount)}} 元</span>
    </div>
    <p v-if="task.issue && !manager && task.issue!=='待运营核准实际参与段'" class="issue">{{task.issue}}</p>
    <a-button class="queue-action" size="small" @click="$emit('open')">{{manager?'核对个人 GSV':'核准实际参与段'}}</a-button>
  </article>
</template>
<style scoped>
.queue-row { display:grid; grid-template-columns:minmax(0,1fr) auto; align-items:start; gap:var(--space-1) var(--space-3); padding:var(--space-3) var(--space-4); border-top:1px solid var(--line); }
.queue-row p { margin:0; overflow-wrap:anywhere; }
.person,.basis-line { display:flex; align-items:baseline; flex-wrap:wrap; gap:var(--space-2); }
.person strong { font-size:var(--el-font-size-medium); font-weight:var(--fw-medium); overflow-wrap:anywhere; }
.role { padding:0 var(--space-2); color:var(--muted); background:var(--el-fill-color); border-radius:var(--radius-xs); font-size:var(--el-font-size-extra-small); }
.queue-action { grid-column:2; grid-row:1; align-self:center; }
.place,.queue-time,.basis-line,.issue { grid-column:1/-1; }
.place { padding-inline-end:0; font-size:var(--el-font-size-small); }
.queue-time,.basis-line,.issue { font-size:var(--el-font-size-small); color:var(--muted); }
.queue-time { display:flex; flex-wrap:wrap; gap:var(--space-2); }
.queue-time,.queue-amount { font-variant-numeric:tabular-nums; }
.basis-line { justify-content:space-between; }
.queue-amount { font-weight:var(--fw-medium); color:var(--el-color-primary-dark-2); }
.issue { color:var(--el-color-warning-text); }
@media (max-width:760px) { .queue-action { min-height:var(--el-component-size); } }
@container (min-width:48rem) {
  .queue-row { grid-template-columns:minmax(12rem,1.4fr) minmax(9rem,.8fr) minmax(10rem,1fr) auto; align-items:center; column-gap:var(--space-5); }
  .person,.place { grid-column:1; }
  .person { grid-row:1; }
  .place { grid-row:2; color:var(--muted); }
  .queue-time,.basis-line { display:grid; align-content:center; gap:var(--space-1); grid-row:1/3; justify-content:start; }
  .queue-time { grid-column:2; }
  .basis-line { grid-column:3; }
  .queue-action { grid-column:4; grid-row:1/3; }
}
</style>
