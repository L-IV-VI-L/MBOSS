<script setup lang="ts">
import { computed } from 'vue'
import LedgerField from './LedgerField.vue'
import { lineFields } from './businessResources'
const props = defineProps<{ modelValue: Record<string, any>[]; allowed:string[]; projects?:{value:number;label:string}[] }>()
const emit = defineEmits<{ 'update:modelValue':[rows:Record<string, any>[]] }>()
const fields = computed(() => lineFields.filter(key => props.allowed.includes('line_' + key)))
const required = ['amount','category_code','subcategory_code']
function set(index:number, field:string, value:any) {
  emit('update:modelValue',props.modelValue.map((row,i)=> i === index ? {...row,[field]:value} : row))
}
function addLine() { emit('update:modelValue', [...props.modelValue, {uiKey:crypto.randomUUID()}]) }
</script>
<template>
  <section aria-label="费用明细">
    <div v-for="(line,index) in modelValue" :key="line.uiKey" class="line">
      <div class="table-toolbar"><h3>费用明细 {{ index + 1 }}</h3><a-button v-if="modelValue.length > 1" danger type="link" @click="emit('update:modelValue',modelValue.filter((_,i)=>i!==index))">移除</a-button></div>
      <div class="form-grid"><LedgerField v-for="key in fields" :key="key" :field="key" :input-id="'expense-' + line.uiKey + '-' + key"
        :required="required.includes(key)" :choices="key === 'project_id' ? projects : undefined"
        :model-value="line[key]" @update:model-value="v => set(index,key,v)" /></div>
    </div><a-button v-if="modelValue.length < 100" @click="addLine">添加费用明细</a-button>
  </section>
</template>
<style scoped>.line { border-top:1px solid #dfe5ec; margin-block:12px; padding-top:12px }</style>
