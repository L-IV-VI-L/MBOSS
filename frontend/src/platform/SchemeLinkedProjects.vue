<script setup lang="ts">
/** HR 从选定的方案查看可见项目；翻页或换方案时先清除前一次查询的数据。 */
import { onUnmounted, ref, watch } from 'vue'
import type { Page } from '../shared/types'
import { errorMessage, request } from './api'

type Project = {id:number; name:string; project_code?:string}
const props = defineProps<{schemeId:number; name:string}>()
const emit = defineEmits<{ close:[] }>()
const result = ref<Page<Project>>(), page = ref(1), busy = ref(false), error = ref('')
const pageSize = 10
let version = 0
async function read(number:number) {
  const token = ++version
  page.value = number
  busy.value = true
  result.value = undefined
  error.value = ''
  try {
    const path = '/api/hr/performance-schemes/'+props.schemeId+'/linked-projects/'
    const data = await request<Page<Project>>(path+'?'+new URLSearchParams({page:String(number),page_size:String(pageSize)}))
    if(token === version) result.value = data
  } catch(cause) {
    if(token === version) error.value = errorMessage(cause)
  } finally {
    if(token === version) busy.value = false
  }
}
watch(()=>props.schemeId, ()=>void read(1), {immediate:true})
onUnmounted(()=>{++version})
</script>
<template>
  <a-modal open :title="'已关联项目 · '+name" :width="520" @cancel="emit('close')">
    <p>方案 #{{schemeId}}<span v-if="result"> · 可见项目 {{result.count}} 个</span></p>
    <p v-if="busy" role="status">正在读取已关联项目…</p>
    <a-alert v-else-if="error" :message="error" type="error" role="alert" show-icon>
      <template #action><a-button @click="read(page)">重试</a-button></template>
    </a-alert>
    <template v-else-if="result">
      <p v-if="!result.count">当前可见范围内没有已关联项目。</p>
      <ul v-else class="projects" aria-label="已关联项目列表">
        <li v-for="project in result.results" :key="project.id">
          <strong>{{project.name}}</strong><span>{{project.project_code || '项目 #'+project.id}}</span>
        </li>
      </ul>
      <a-pagination v-if="result.count>pageSize" :current="page" :total="result.count" :page-size="pageSize"
        :show-size-changer="false" @change="read" />
    </template>
    <template #footer><a-button @click="emit('close')">关闭</a-button></template>
  </a-modal>
</template>
<style scoped>
.projects{padding:0;list-style:none}.projects li{display:flex;flex-wrap:wrap;justify-content:space-between;gap:4px 12px;padding:8px 0;border-bottom:1px solid var(--line);overflow-wrap:anywhere}
.projects span{color:var(--muted)}
</style>
