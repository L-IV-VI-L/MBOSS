<script setup lang="ts">
/** 登记、补录与确认共用一组已提交条件，翻页时仍可找到同一人月。 */
import { ref, watch } from 'vue'

const props = defineProps<{ fields: string[]; applied:Record<string,string> }>()
const emit = defineEmits<{ apply: [values: Record<string, string>] }>()
const empty = { period_month: '', employee_name: '', employee_no: '', work_state: '' }
const form = ref({ ...empty })
// 从出勤文件定位某位员工时，同时显示台账实际使用的月份与工号。
watch(() => props.applied, values => { form.value = { ...empty, ...values } }, { immediate:true })

function apply() {
  const values: Record<string, string> = {}
  for (const [key, raw] of Object.entries(form.value)) {
    if (props.fields.includes(key) && raw.trim()) values[key] = raw.trim()
  }
  emit('apply', values)
}
function clear() {
  form.value = { ...empty }
  apply()
}
</script>

<template>
  <form class="attendance-filters" aria-label="月度出勤筛选" @submit.prevent="apply">
    <label v-if="fields.includes('period_month')">所属月份 <input v-model="form.period_month" type="month" /></label>
    <label v-if="fields.includes('employee_name')">员工姓名 <input v-model="form.employee_name" maxlength="128" /></label>
    <label v-if="fields.includes('employee_no')">工号 <input v-model="form.employee_no" placeholder="完整工号" maxlength="128" /></label>
    <label v-if="fields.includes('work_state')">办理进度
      <select v-model="form.work_state">
        <option value="">全部记录</option>
        <option value="pending_actual">待补实际出勤</option>
        <option value="pending_confirmation">待确认出勤</option>
      </select>
    </label>
    <a-button class="query-action" html-type="submit">查询</a-button>
    <a-button @click="clear">清除筛选</a-button>
  </form>
</template>

<style scoped>
.attendance-filters { display: flex; flex-wrap: wrap; align-items: end; gap: 8px 12px; }
.attendance-filters label { display: grid; gap: 4px; color: var(--muted); }
.attendance-filters :is(input, select) {
  box-sizing: border-box; width: 10em; max-width: 100%; min-height: 36px; padding: 4px 8px;
  border: 1px solid var(--control-border, #a6b2c3); border-radius: 8px;
  color: var(--ink); background: var(--surface); font: inherit;
}
</style>
