<script setup lang="ts">
/** 项目名单和排班关系独立记录。多个直播间只保存经办人逐间选定的角色。 */
import { computed, watch } from 'vue'
import LedgerField from './LedgerField.vue'

type Option = {value:number; label:string}
export type RoomAssignment = {room_id:number; employee_id:number; role_code:'HOST'|'CONTROL'}
const props = defineProps<{roomIds:number[]; hostIds:number[]; rooms:Option[]; employees:Option[]; disabled:boolean}>()
const assignments = defineModel<RoomAssignment[]>({required:true})
const single = computed(()=>props.roomIds.length===1)
const hosts = computed(()=>props.employees.filter(item=>props.hostIds.includes(item.value)))
const unassigned = computed(()=>hosts.value.filter(host=>!assignments.value.some(item=>
  item.role_code==='HOST' && item.employee_id===host.value)))
function selected(room:number, role:RoomAssignment['role_code']) {
  return assignments.value.filter(item=>item.room_id===room && item.role_code===role).map(item=>item.employee_id)
}
function assign(room:number, role:RoomAssignment['role_code'], ids:number[]) {
  assignments.value = [...assignments.value.filter(item=>item.room_id!==room || item.role_code!==role),
    ...ids.map(employee_id=>({room_id:room, role_code:role, employee_id}))]
}
watch(()=>[props.roomIds, props.hostIds], ()=>{
  assignments.value=assignments.value.filter(item=>props.roomIds.includes(item.room_id)
    && (item.role_code==='CONTROL' || props.hostIds.includes(item.employee_id)))
  if(single.value) assign(props.roomIds[0], 'HOST', props.hostIds)
}, {immediate:true, deep:true})
</script>

<template>
  <section class="room-staff" aria-label="直播间排班人员">
    <strong>直播间排班人员</strong>
    <p v-if="single">已选项目主播将自动关联到该直播间，场控可选。关联从项目开始日生效。</p>
    <p v-else>按直播间分配主播和场控，未关联的人员暂不可排班。可在项目人员页补充。</p>
    <div v-for="room in roomIds" :key="room" class="room">
      <b>{{ rooms.find(item=>item.value===room)?.label ?? '直播间 #'+room }}</b>
      <div v-if="single" class="host-names">主播　{{ hosts.map(item=>item.label).join('、') || '请先选择项目主播' }}</div>
      <LedgerField v-else field="host_ids" label="主播" :input-id="'opening-hosts-'+room" :model-value="selected(room,'HOST')"
        :choices="hosts" :disabled="disabled || !hosts.length" :placeholder="hosts.length ? '从项目主播中选择' : '请先选择项目主播'"
        @update:model-value="assign(room,'HOST',$event ?? [])" />
      <LedgerField field="employee_id" multiple label="场控" :input-id="'opening-controls-'+room" :model-value="selected(room,'CONTROL')"
        :choices="employees" :disabled="disabled" placeholder="选择场控（可后补）" @update:model-value="assign(room,'CONTROL',$event ?? [])" />
    </div>
    <p v-if="!single && unassigned.length" class="pending">尚未关联直播间的主播有 {{ unassigned.map(item=>item.label).join('、') }}</p>
  </section>
</template>

<style scoped>
.room-staff {grid-column:1/-1;border:1px solid var(--line);border-radius:10px;padding:14px 16px;overflow-wrap:anywhere}
.room-staff strong {font-size:15px}
p {color:var(--muted);margin:4px 0 0;font-size:13px}
.room {display:grid;grid-template-columns:repeat(auto-fit,minmax(min(210px,100%),1fr));gap:8px 16px;align-items:center;margin-top:12px;padding-top:12px;border-top:1px solid var(--line)}
.room b {grid-column:1/-1;font-weight:500}
.room :deep(.ant-form-item), .host-names {min-width:0}
.pending {margin-top:10px;color:var(--warning-text,var(--muted))}
</style>
