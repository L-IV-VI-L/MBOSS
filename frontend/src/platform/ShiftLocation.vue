<script setup lang="ts">
/** 按已授权项目联动直播间。表单向排班接口提交的是项目直播间关联编号。 */
import { computed, onBeforeUnmount, onMounted, ref, watch } from 'vue'
import { allPages, errorMessage } from './api'
import LedgerField from './LedgerField.vue'

const props = defineProps<{initialProject?:number; businessDate?:string; disabled?:boolean}>()
const room = defineModel<number>()
const emit=defineEmits<{location:[label:string]}>()
type Project = {id:number; name?:string; project_code?:string}
type Link = {id:number; room_name?:string; room_id?:number; valid_from?:string; valid_to?:string|null}
const project = ref<number>(), projects = ref<Project[]>([]), links = ref<Link[]>([])
const projectLoading = ref(true), roomLoading = ref(false), projectError = ref(''), roomError = ref('')
let generation = 0, active = true
const projectOptions = computed(() => projects.value.map(row => {
  const code = row.project_code && row.project_code !== '***' ? row.project_code : '项目 #'+row.id
  return {value:row.id, label:row.name && row.name!=='***' ? row.name+' · '+code : code}
}))
function coversBusinessDate(row:Link) {
  const day = props.businessDate
  if (!day) return true
  const beforeStart = row.valid_from && row.valid_from!=='***' && day<row.valid_from
  const ended = row.valid_to && row.valid_to!=='***' && day>=row.valid_to
  return !beforeStart && !ended
}
const roomOptions = computed(() => links.value.filter(coversBusinessDate).map(row => ({value:row.id, label:[
  row.room_name || (typeof row.room_id==='number' ? '直播间 #'+row.room_id : undefined),
  row.valid_from && row.valid_from!=='***' ? row.valid_from+' 起' : undefined,
  row.valid_to && row.valid_to!=='***' ? row.valid_to+' 止（不含）' : undefined,
  '关联 #'+row.id,
].filter(Boolean).join(' · ')})))

async function loadProjects() {
  projectLoading.value=true
  projectError.value=''
  try {
    const available = await allPages<Project>('/api/pm/shifts/project-options/')
    if (!active) return
    projects.value=available
    if (props.initialProject && available.some(row => row.id===props.initialProject)) project.value=props.initialProject
  } catch (cause) { if (active) projectError.value=errorMessage(cause) }
  finally { if (active) projectLoading.value=false }
}
async function loadRooms() {
  const token=++generation
  room.value=undefined
  links.value=[]
  roomError.value=''
  roomLoading.value=false
  if (!project.value) return
  roomLoading.value=true
  try {
    const result=await allPages<Link>('/api/pm/shifts/projects/'+project.value+'/room-options/')
    if (token===generation) links.value=result
  } catch (cause) { if (token===generation) roomError.value=errorMessage(cause) }
  finally { if (token===generation) roomLoading.value=false }
}
watch(project, loadRooms, {flush:'sync'})
watch([room, links, project, projects],()=>{
  const link=links.value.find(row=>row.id===room.value)
  const brand=projectOptions.value.find(item=>item.value===project.value)
  emit('location',link ? [brand?.label,link.room_name || '直播间关联 #'+link.id].filter(Boolean).join(' / ') : '')
},{immediate:true})
watch(roomOptions, options => {
  if (!options.some(option => option.value===room.value)) room.value=options.length===1 ? options[0].value : undefined
})
onMounted(loadProjects)
onBeforeUnmount(() => { active=false; ++generation })
</script>
<template>
  <div>
    <LedgerField v-model="project" field="project_id" input-id="shift-project" label="排班项目"
      :choices="projectOptions" :disabled="disabled || projectLoading || !!projectError || !projects.length" required />
    <small v-if="projectLoading" role="status">正在读取项目…</small>
    <small v-else-if="projectError" role="alert">{{projectError}} <a-button size="small" @click="loadProjects">重试</a-button></small>
    <small v-else-if="!projects.length" role="status">当前没有可排班的项目。</small>
    <small v-else-if="initialProject && !project" role="status">原项目当前不可排班，请重新选择。</small>
  </div>
  <div>
    <LedgerField v-model="room" field="project_room_id" input-id="business-project_room_id" label="项目直播间"
      :choices="roomOptions" :disabled="disabled || !project || roomLoading || !!roomError || !roomOptions.length" required />
    <small v-if="roomLoading" role="status">正在读取项目直播间…</small>
    <small v-else-if="roomError" role="alert">{{roomError}} <a-button size="small" @click="loadRooms">重试</a-button></small>
    <small v-else-if="project && !roomOptions.length" role="status">{{businessDate ? '该业务日没有可选的项目直播间。' : '该项目没有可选的直播间。'}}</small>
  </div>
</template>
