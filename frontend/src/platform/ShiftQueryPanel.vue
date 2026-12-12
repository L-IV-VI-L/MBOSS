<script setup lang="ts">
import { computed, ref, watch } from 'vue'

const props = defineProps<{ fields: string[]; applied: Record<string, string> }>()
const emit = defineEmits<{ apply: [values: Record<string, string>] }>()
const draft = ref<Record<string, string>>({})
const error = ref('')
const canClear = computed(() => Object.keys(props.applied).length > 0 || Object.values(draft.value).some(Boolean))
watch(() => props.fields, fields => {
  for (const key of Object.keys(draft.value)) if (!fields.includes(key)) delete draft.value[key]
})
function submit() {
  error.value = ''
  const values: Record<string, string> = {}
  for (const key of props.fields) {
    const value = draft.value[key]?.trim()
    if (value) values[key] = value
  }
  if (values.end_date && (!values.business_date || values.end_date < values.business_date)) {
    error.value = '请先选择业务日期，结束日期须在该日或之后。'
    return
  }
  emit('apply', values)
}
function clear() {
  draft.value = {}
  submit()
}
</script>

<template>
  <form v-if="fields.length" class="shift-query" aria-label="排班筛选" @submit.prevent="submit">
    <label v-if="fields.includes('project_name')">项目名称<input v-model="draft.project_name" type="search" maxlength="128"></label>
    <label v-if="fields.includes('employee_name')">排班人员姓名<input v-model="draft.employee_name" type="search" maxlength="64"></label>
    <label v-if="fields.includes('business_date')">业务日期<input v-model="draft.business_date" type="date"></label>
    <label v-if="fields.includes('end_date')">结束日期（可选）<input v-model="draft.end_date" type="date" :min="draft.business_date"></label>
    <label v-if="fields.includes('status_code')">排班状态
      <select v-model="draft.status_code">
        <option :value="undefined">全部状态</option>
        <option value="DRAFT">草稿</option><option value="PUBLISHED">已发布</option><option value="CANCELLED">已取消</option>
      </select>
    </label>
    <div class="query-actions">
      <a-button class="query-action" html-type="submit" type="primary">查询</a-button>
      <a-button :disabled="!canClear" @click="clear">清除筛选</a-button>
    </div>
    <p v-if="error" role="alert">{{ error }}</p>
  </form>
</template>

<style scoped>
.shift-query { display:flex; flex-wrap:wrap; align-items:end; gap:10px 16px; padding:0 16px 16px; }
label { display:grid; gap:4px; font-size:13px; min-width:0; }
input,select { box-sizing:border-box; width:10rem; max-width:100%; min-height:36px; border:1px solid var(--line); border-radius:6px; padding:4px 8px; background:var(--surface); color:inherit; font:inherit; }
.query-actions { display:flex; gap:8px; align-items:center; }
p { flex-basis:100%; margin:0; }
@media (max-width:640px) {
  label { flex:1 1 9rem; }
  input,select { width:100%; }
}
</style>
