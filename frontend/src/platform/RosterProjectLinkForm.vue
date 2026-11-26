<script setup lang="ts">
/** 从员工详情发起整批保存，角色与房间随每个项目单独选择。 */
import { computed, onUnmounted, ref } from 'vue'
import type { Page } from '../shared/types'
import { allPages, ApiError, errorMessage, request } from './api'

const props = defineProps<{assignment:number}>()
const emit = defineEmits<{saved:[]}>()
type Project = {id:number; name:string; management:boolean; rooms:{id:number;name:string}[]}
type Options = Page<Project> & {management_roles:Record<string,string>;room_roles:Record<string,string>}
const path = () => `/api/hr/employees/${props.assignment}/project-links/`
const open = ref(false), busy = ref(false), saving = ref(false), error = ref(''), notice = ref('')
const projects = ref<Project[]>([]), selected = ref<number[]>([]), roles = ref<Record<number,string>>({})
const managementRoles = ref<Options['management_roles']>({}), roomRoles = ref<Options['room_roles']>({})
const selectedProjects = computed(()=>selected.value.flatMap(id=>projects.value.filter(p=>p.id===id)))
const choices = computed(()=>projects.value.map(p=>({value:p.id, label:`${p.name} · #${p.id}`,
  disabled:selected.value.length>=10 && !selected.value.includes(p.id)})))
const ready = computed(()=>selected.value.length>0 && selectedProjects.value.every(p=>!!roles.value[p.id]))
const dropdownOpen = ref(false)
let generation = 0

/** 选项展开时先关闭下拉，保留已填的项目和角色。 */
function closeDropdown(event:KeyboardEvent) {
  if(event.key==='Escape' && dropdownOpen.value) {
    event.stopPropagation()
    dropdownOpen.value=false
  }
}

function close() {
  ++generation
  dropdownOpen.value=false
  open.value=false; projects.value=[]; selected.value=[]; roles.value={}; error.value=''; busy.value=false
}
onUnmounted(close)
async function load() {
  const token=++generation
  open.value=true; busy.value=true; notice.value=''; error.value=''
  try {
    const first = await request<Options>(path()+'?page_size=100')
    const rows = await allPages<Project>(path(),first)
    if(token===generation) {projects.value=rows; managementRoles.value=first.management_roles; roomRoles.value=first.room_roles}
  } catch(reason) {if(token===generation) error.value=errorMessage(reason)}
  finally {if(token===generation) busy.value=false}
}
async function save() {
  if(!ready.value || saving.value) return
  const token=generation
  saving.value=true; error.value=''
  const links = selected.value.map(project_id=>{
    const [scope,role_code]=roles.value[project_id].split('/')
    return {project_id,role_code,...(scope==='project' ? {} : {project_room_id:Number(scope)})}
  })
  try {
    await request(path(),'POST',{links})
    if(token===generation) {close(); notice.value=`已保存 ${links.length} 个项目的人员关联。`; emit('saved')}
  } catch(reason) {
    if(token!==generation) return
    error.value=reason instanceof ApiError && reason.status===409 ? '同一员工同一时段最多关联 10 个项目，本次所选项目均未保存。' :
      reason instanceof ApiError && reason.status===400 ? '请检查所选角色和生效期间是否与已有项目经历重叠。本次选择均未保存。' : errorMessage(reason)
  } finally {saving.value=false}
}
</script>
<template>
  <a-button @click="load">关联项目</a-button>
  <p v-if="notice" role="status">{{notice}}</p>
  <a-modal :open="open" title="关联项目" :width="560" :footer="null" :closable="!saving" :keyboard="!saving"
    :mask-closable="false" @cancel="close">
    <p>关联从今天生效。同一时段最多关联 10 个项目，同项目兼岗只计一次。</p>
    <a-alert v-if="error" role="alert" type="error" :message="error" show-icon />
    <p v-if="busy" role="status">正在读取项目…</p>
    <p v-else-if="!projects.length && !error">目前没有可关联的项目。</p>
    <form v-else-if="projects.length" class="link-form" @submit.prevent="save">
      <label for="roster-link-projects">选择项目</label>
      <a-select id="roster-link-projects" v-model:value="selected" mode="multiple" :options="choices" :open="dropdownOpen"
        @dropdown-visible-change="dropdownOpen=$event" @input-key-down="closeDropdown"
        option-filter-prop="label" placeholder="搜索项目名称，可多选" :disabled="saving" />
      <div v-for="p in selectedProjects" :key="p.id" class="role-field">
        <label :for="'roster-link-role-'+p.id">{{p.name}} · #{{p.id}} 的角色</label>
        <select :id="'roster-link-role-'+p.id" v-model="roles[p.id]" :disabled="saving">
          <option :value="undefined" disabled>选择角色</option>
          <optgroup v-if="p.management" label="项目管理">
            <option v-for="(name,code) in managementRoles" :key="code" :value="'project/'+code">{{name}}</option>
          </optgroup>
          <optgroup v-for="room in p.rooms" :key="room.id" :label="room.name+' · #'+room.id">
            <option v-for="(name,code) in roomRoles" :key="code" :value="room.id+'/'+code">{{room.name}} · {{name}}</option>
          </optgroup>
        </select>
      </div>
      <div class="actions"><a-button :disabled="saving" @click="close">取消</a-button>
        <a-button type="primary" html-type="submit" :loading="saving" :disabled="!ready">确认关联</a-button></div>
    </form>
  </a-modal>
</template>
<style scoped>
.link-form,.role-field {display:grid;gap:8px}.link-form {margin-top:16px;gap:12px}
label {font-weight:600}.role-field select {min-height:36px;width:100%;padding:4px 8px;border:1px solid var(--line);border-radius:6px;background:var(--surface);color:inherit}
.actions {display:flex;justify-content:flex-end;gap:8px;margin-top:8px}
</style>
