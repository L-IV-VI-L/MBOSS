<script setup lang="ts">
/** 方案适用范围以实际项目直播间为单位，人员及项目名称遵循各来源的读取权限。 */
import { computed, onMounted, ref, watch } from 'vue'
import { allPages, ApiError, errorMessage } from './api'
import { roiPlanRoles } from './businessResources'
import LedgerField from './LedgerField.vue'
import { session } from './session'

const props = defineProps<{ validFrom?:string; validTo?:string; disabled?:boolean }>()
const roomId = defineModel<number>('roomId')
const role = defineModel<string>('role')
type Period = {valid_from?:string; valid_to?:string|null}
type Binding = Period & {id:number; room_id?:number; project_id?:number}
type Member = Period & {project_room_id?:number; role_code?:string; status_code?:string}
type Named = {id:number; name?:string}
const bindings = ref<Binding[]>([]), members = ref<Member[] | null>(null)
const projectNames = ref(new Map<number,string>()), roomNames = ref(new Map<number,string>())
const loading = ref(true), failure = ref('')

/** 读取关联资料时允许显示获准的编号。具有独立房间授权的经办人仍可选择已知角色。 */
async function optionalRows<T>(resource:string, menu:string) {
  if (!session.menus.some(item => item.code === menu)) return null
  try { return await allPages<T>('/api/pm/'+resource+'/') }
  catch (error) { if (error instanceof ApiError && error.status===403) return null; throw error }
}
function names(rows:Named[] | null) {
  return new Map((rows ?? []).flatMap(row => row.name && row.name !== '***' ? [[row.id,row.name] as const] : []))
}
async function load() {
  loading.value = true; failure.value = ''
  try {
    const [links, projects, rooms, people] = await Promise.all([allPages<Binding>('/api/pm/project-rooms/'),
      optionalRows<Named>('projects','pm.project.menu.manage'), optionalRows<Named>('rooms','pm.room.menu.manage'),
      optionalRows<Member>('members','pm.member.menu.manage')])
    bindings.value = links
    projectNames.value = names(projects); roomNames.value = names(rooms)
    members.value = people
  } catch (error) { failure.value = errorMessage(error) }
  finally { loading.value = false }
}
function overlaps(record:Period) {
  return !(props.validFrom && record.valid_to && record.valid_to !== '***' && record.valid_to <= props.validFrom)
    && !(props.validTo && record.valid_from && record.valid_from !== '***' && record.valid_from >= props.validTo)
}
const rooms = computed(() => bindings.value.filter(overlaps).map(row => {
  const project = row.project_id && (projectNames.value.get(row.project_id) || '项目 #'+row.project_id)
  const room = row.room_id && (roomNames.value.get(row.room_id) || '直播间 #'+row.room_id)
  return {value:row.id, label:[project,room,'绑定 #'+row.id].filter(Boolean).join(' · ')}
}))
const roles = computed(() => {
  if (!roomId.value) return {}
  // 可见成员可能仅覆盖部分部门。优先列出已核对的角色，提交时由后端检查实际绑定。
  const available = new Set((members.value ?? [])
    .filter(r => r.project_room_id === roomId.value && r.status_code === 'CONFIRMED' && overlaps(r)).map(r => r.role_code))
  return Object.fromEntries(Object.entries(roiPlanRoles).sort(([a],[b]) => Number(available.has(b)) - Number(available.has(a)))
    .map(([code,name]) => [code,available.has(code) ? name+'（有确认成员）' : name]))
})
watch(rooms, options => { if (!options.some(option => option.value === roomId.value)) roomId.value = undefined })
watch(roles, options => { if (role.value && !Object.hasOwn(options,role.value)) role.value = undefined })
onMounted(load)
</script>
<template>
  <LedgerField v-model="roomId" field="project_room_id" input-id="business-project_room_id" label="适用项目与直播间"
    :choices="rooms" :disabled="disabled || loading || !!failure" required />
  <LedgerField v-if="Object.keys(roles).length" v-model="role" field="role_code" input-id="business-role_code" label="适用直播间角色"
    :field-options="roles" :disabled="disabled" required />
  <a-form-item v-else label="适用直播间角色" html-for="business-role_code" required>
    <a-select id="business-role_code" disabled placeholder="先选择项目与直播间" />
  </a-form-item>
  <p v-if="loading" role="status">正在读取可用直播间…</p>
  <p v-else-if="failure" role="alert">{{ failure }} <a-button @click="load" :disabled="disabled">重试</a-button></p>
  <p v-else-if="!rooms.length">所选期间没有可用的项目直播间，请核对项目绑定和读取权限。</p>
</template>
