<script setup lang="ts">
import { computed } from 'vue'
import LedgerField from './LedgerField.vue'
import { lineFields, options } from './businessResources'
import { groupSubjects } from '../business/reimbursementSubjects'
const props = defineProps<{ modelValue: Record<string, any>[]; allowed:string[]; projects?:{value:number;label:string}[] }>()
const emit = defineEmits<{ 'update:modelValue':[rows:Record<string, any>[]] }>()
const fields = computed(() => lineFields.filter(key => props.allowed.includes('line_' + key)))
const required = ['amount','category_code','subcategory_code']
const subjects = computed(() => Object.entries(options.subcategory_code)
  .filter(([value]) => value !== 'OTHER' || props.allowed.includes('line_remark')))
function subjectOptions(category:string|undefined) {
  return groupSubjects(category, subjects.value.map(([value,label]) => ({value,label}))) ?? Object.fromEntries(subjects.value)
}
function set(index:number, field:string, value:any) {
  const row = props.modelValue[index]
  const changed = {...row,[field]:value}
  // 主动换一级科目时重选本行明细。仅打开历史草稿或修改金额时沿用原组合。
  if (field==='category_code' && value!==row.category_code) delete changed.subcategory_code
  emit('update:modelValue',props.modelValue.map((original,i)=> i === index ? changed : original))
}
function addLine() { emit('update:modelValue', [...props.modelValue, {uiKey:crypto.randomUUID()}]) }
</script>
<template>
  <section aria-label="费用明细">
    <div v-for="(line,index) in modelValue" :key="line.uiKey" class="line">
      <div class="table-toolbar"><h3>费用明细 {{ index + 1 }}</h3><a-button v-if="modelValue.length > 1" danger type="link" @click="emit('update:modelValue',modelValue.filter((_,i)=>i!==index))">移除</a-button></div>
      <div class="form-grid"><LedgerField v-for="key in fields" :key="key" :field="key" :input-id="'expense-' + line.uiKey + '-' + key"
        :required="required.includes(key) || (key === 'remark' && line.subcategory_code === 'OTHER')"
        :label="key === 'remark' && line.subcategory_code === 'OTHER' ? '其他费用备注' : undefined"
        :choices="key === 'project_id' ? projects : undefined"
        :field-options="key === 'subcategory_code' ? subjectOptions(line.category_code) : undefined"
        :model-value="line[key]" @update:model-value="v => set(index,key,v)" /></div>
    </div><a-button v-if="modelValue.length < 100" @click="addLine">添加费用明细</a-button>
  </section>
</template>
<style scoped>.line { border-top:1px solid #dfe5ec; margin-block:12px; padding-top:12px }</style>
