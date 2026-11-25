<script setup lang="ts">
import { onUnmounted, ref } from 'vue'
import { errorMessage, request } from './api'

const props = defineProps<{ assignment:number }>()
type Segment = { effective_on:string; position_name?:string|null; position_grade_level:number|null }
const rows = ref<Segment[]>([]), total = ref(0), page = ref(1)
const loading = ref(false), error = ref('')
const pageSize = 10
let sequence = 0
async function load(nextPage:number) {
  const token = ++sequence
  rows.value = []; total.value = 0; error.value = ''; loading.value = true
  try {
    const data = await request<{results:Segment[];count:number}>(
      `/api/hr/employees/${props.assignment}/grade-history/?page=${nextPage}&page_size=${pageSize}`)
    if (token === sequence) { rows.value = data.results; total.value = data.count; page.value = nextPage }
  } catch (reason) {
    if (token === sequence) error.value = errorMessage(reason)
  } finally {
    if (token === sequence) loading.value = false
  }
}
function toggle(event:Event) {
  if ((event.currentTarget as HTMLDetailsElement).open) void load(1)
  else { ++sequence; rows.value = []; total.value = 0 }
}
onUnmounted(() => { ++sequence })
</script>
<template>
  <details class="grade-history" @toggle="toggle">
    <summary>本次任用的岗级记录</summary>
    <p v-if="loading" role="status">正在读取岗级记录…</p>
    <a-alert v-else-if="error" type="error" show-icon :message="error" />
    <ul v-else-if="rows.length" aria-label="任职岗级记录">
      <li v-for="row in rows" :key="row.effective_on"><time>{{ row.effective_on }}</time>
        <span v-if="row.position_name">{{ row.position_name }}</span>
        <strong>{{ row.position_grade_level == null ? '岗级未登记' : row.position_grade_level+' 级' }}</strong></li>
    </ul>
    <p v-else>暂无可见的岗级记录。</p>
    <a-pagination v-if="total>pageSize" :current="page" :page-size="pageSize" :total="total" :show-size-changer="false" @change="load" />
  </details>
</template>
<style scoped>
.grade-history { margin:16px 0; border-block:1px solid var(--line); }
.grade-history[open] { inline-size:auto; }
.grade-history summary { padding:12px 0; cursor:pointer; font-weight:600; }
.grade-history ul { padding:0; margin:0 0 10px; list-style:none; }
.grade-history li { display:flex; flex-wrap:wrap; gap:4px 12px; padding:5px 0; overflow-wrap:anywhere; }
.grade-history time { color:var(--muted); font-variant-numeric:tabular-nums; }
</style>
