<script setup lang="ts">
/** 核验历史在经办人展开后读取。收起、换人或请求失败时清除先前载入的资料。 */
import { onUnmounted, ref } from 'vue'
import { errorMessage, request } from './api'
import { display } from './businessResources'
import { rosterLabels } from './rosterFields'
const props=defineProps<{assignment:number}>()
type Version={revision_no:number; values:Partial<Record<'verified_birth_on'|'verified_sex',string|null>>; source:string; actor_id:number|null; verified_at:string}
const rows=ref<Version[]>([]), count=ref(0), page=ref(1), busy=ref(false), error=ref('')
let sequence=0
async function load(number:number) {
  const id=++sequence
  rows.value=[]; busy.value=true; error.value=''
  try {
    const data=await request<{count:number;results:Version[]}>(`/api/hr/employees/${props.assignment}/verification-history/?page=${number}&page_size=10`)
    if(id===sequence){rows.value=data.results;count.value=data.count;page.value=number}
  }catch(reason){if(id===sequence){count.value=0;error.value=errorMessage(reason)}}
  finally{if(id===sequence)busy.value=false}
}
function toggle(event:Event){
  if((event.currentTarget as HTMLDetailsElement).open)void load(1)
  else{sequence++;rows.value=[];count.value=0;error.value=''}
}
onUnmounted(()=>{sequence++})
</script>
<template>
  <details class="verify-history" @toggle="toggle">
    <summary>出生日期与性别核验记录</summary>
    <p v-if="busy" role="status">正在读取核验记录…</p>
    <p v-else-if="error" role="alert">{{error}} <a-button size="small" @click="load(page)">重试</a-button></p>
    <ol v-else-if="rows.length"><li v-for="row in rows" :key="row.revision_no">
      <strong>第 {{row.revision_no}} 版</strong> · {{display('verified_at',row.verified_at)}} · 经办账号 #{{row.actor_id}}
      <div v-for="(value,key) in row.values" :key="key">{{rosterLabels[key]}}　{{value==null?'已清除':display(key,value)}}</div>
      <div>材料依据　{{row.source}}</div>
    </li></ol><p v-else>暂无 HR 核验记录。</p>
    <a-pagination v-if="count>10" :total="count" :current="page" :page-size="10" :show-size-changer="false" @change="load" />
  </details>
</template>
<style scoped>
.verify-history{margin:var(--space-4) 0;border-block:1px solid var(--line)}
summary{cursor:pointer;padding:var(--space-3) 0;font-weight:600}
ol{list-style:none;padding:0}li{padding:var(--space-2) 0;border-top:1px solid var(--line);overflow-wrap:anywhere}
</style>
