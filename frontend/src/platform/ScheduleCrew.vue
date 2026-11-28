<script setup lang="ts">
/** 候选班次和历史快照共用同一顺序。重名或姓名不可见时可核对获准的员工编号。 */
import { computed } from 'vue'

export type SchedulePerson = {
  full_name?:string; host_id?:number; second_host_id?:number; control_id?:number
  host_share_percent?:string; second_host_share_percent?:string
}
const props = defineProps<{people:SchedulePerson[]}>()
const lines = computed(() => {
  const names = new Map<string,number>()
  for (const row of props.people) if (row.full_name) names.set(row.full_name, (names.get(row.full_name) ?? 0)+1)
  return props.people.map(row => {
    const id = row.host_id ?? row.second_host_id ?? row.control_id
    const role = row.control_id ? '场控' : row.second_host_id ? '第二名主播' : '主播'
    const name = row.full_name || '员工 #'+id
    const duplicate = (names.get(name) ?? 0) > 1
    const person = duplicate ? name+' · #'+id : name
    const share = row.host_share_percent ?? row.second_host_share_percent
    return {id:role+'-'+id, role, person, share}
  })
})
</script>
<template>
  <span class="schedule-crew" role="group" aria-label="计划人员">
    <span v-for="line in lines" :key="line.id" class="crew-line">
      <span class="role">{{line.role}}</span> {{line.person}}
      <span v-if="line.share != null" class="share">计划份额 {{line.share}}{{/^\d+(\.\d+)?$/.test(line.share) ? '%' : ''}}</span>
    </span>
  </span>
</template>
<style scoped>
.schedule-crew { display:grid; gap:2px; min-width:0; white-space:normal; overflow-wrap:anywhere }
.crew-line { display:block }.role,.share { color:var(--muted) }.share { font-variant-numeric:tabular-nums }
</style>
