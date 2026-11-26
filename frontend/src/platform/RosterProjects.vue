<script setup lang="ts">
/** 只加载所选任用的可见经历，切换员工或撤权时清除旧结果。 */
import { computed, onMounted, onUnmounted, ref } from 'vue'
import { session } from './session'
import { errorMessage, request } from './api'
import RosterProjectLinkForm from './RosterProjectLinkForm.vue'
const props = defineProps<{assignment:number;canLink?:boolean}>()
type Period = {project_id:number;project_name:string;role:string;room_name:string|null;starts_on:string;ends_on:string|null}
const projectMenu = computed(()=>session.menus.find(item=>item.code==='pm.project.menu.manage'))
const rows = ref<Period[]>([]), count = ref(0), page = ref(1), loading = ref(false), error = ref('')
const pageSize = 10
let version = 0
async function load(number:number) {
  const token = ++version
  rows.value=[]; count.value=0; loading.value=true; error.value=''
  try {
    const data=await request<{results:Period[];count:number}>(`/api/hr/employees/${props.assignment}/projects/?page=${number}&page_size=${pageSize}`)
    if (token===version) {rows.value=data.results;count.value=data.count;page.value=number}
  } catch (reason) {if(token===version) error.value=errorMessage(reason)}
  finally {if(token===version) loading.value=false}
}
onMounted(()=>void load(1))
onUnmounted(()=>{++version})
</script>
<template>
  <section aria-label="本次任用的项目经历">
    <h3>本次任用的项目经历</h3>
    <RosterProjectLinkForm v-if="canLink" :assignment="assignment" @saved="load(1)" />
    <p v-if="loading" role="status">正在读取项目经历…</p>
    <a-alert v-else-if="error" :message="error" type="error" show-icon />
    <p v-else-if="!rows.length">此任用期间暂无可见的项目经历。</p>
    <ul v-else><li v-for="(row,index) in rows" :key="index">
      <router-link v-if="projectMenu" :to="{path:projectMenu.path,query:{view_project:String(row.project_id)}}">{{row.project_name}}</router-link>
      <strong v-else>{{row.project_name}}</strong> · {{row.role}}<template v-if="row.room_name"> · {{row.room_name}}</template><br>
      <span>{{row.starts_on}} 至 {{row.ends_on ?? '未设结束日'}}</span>
    </li></ul>
    <a-pagination v-if="count>pageSize" :current="page" :page-size="pageSize" :total="count" :show-size-changer="false" @change="load" />
  </section>
</template>
<style scoped>
ul{list-style:none;padding:0}li{padding:8px 0;border-bottom:1px solid var(--line);overflow-wrap:anywhere}li span{color:var(--muted)}
</style>
