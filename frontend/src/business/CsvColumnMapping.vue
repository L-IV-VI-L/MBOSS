<script lang="ts">
/** 为原始 CSV 字段明确选定原列或固定值，不依赖列名唯一。 */
export interface CsvColumn { index: number; label: string }
export type CsvColumnSource = { column: number } | { value: string }
export type CsvMapping = Record<string, CsvColumnSource>
export interface CsvMappingField { key: string; label: string; required?: boolean; allowFixed?: boolean; hint?: string }
</script>

<script setup lang="ts">
import { computed } from 'vue'

const props = defineProps<{
  idPrefix: string; columns: CsvColumn[]; fields: CsvMappingField[]; mapping: CsvMapping; disabled?: boolean
}>()
const emit = defineEmits<{ 'update:mapping': [value: CsvMapping] }>()

const fixedSource = 'FIXED'
const omittedSource = 'OMIT'
const fixedOption = { value: fixedSource, label: '固定值' }
const omittedOption = { value: omittedSource, label: '不映射' }
const columnOptions = computed(() => props.columns.filter(column => column.label.trim()).map(column => ({
  value: column.index, label: `第 ${column.index} 列 · ${column.label}`,
})))
const popupContainer = (trigger: HTMLElement) => trigger.closest<HTMLElement>('.ant-modal-content') ?? document.body

function source(field: CsvMappingField) {
  const entry = props.mapping[field.key]
  return entry && ('column' in entry ? entry.column : fixedSource)
}

function fixedValue(field: CsvMappingField) {
  const entry = props.mapping[field.key]
  return entry && 'value' in entry ? entry.value : ''
}

function updateSource(field: CsvMappingField, value: number | string | undefined) {
  const mapping = { ...props.mapping }
  if (value == null || value === omittedSource) delete mapping[field.key]
  else if (typeof value === 'number') mapping[field.key] = { column: value }
  else if (value === fixedSource && field.allowFixed) mapping[field.key] = { value: '' }
  emit('update:mapping', mapping)
}

function sourceOptions(field: CsvMappingField) {
  return [...columnOptions.value, ...(field.allowFixed ? [fixedOption] : []), ...(field.required ? [] : [omittedOption])]
}

function updateFixed(field: CsvMappingField, value: string) {
  emit('update:mapping', { ...props.mapping, [field.key]: { value } })
}
</script>

<template>
  <div class="business-grid csv-column-mapping">
    <div v-for="field in fields" :key="field.key" class="csv-mapping-field">
      <a-form-item :label="`${field.label}来源`" :html-for="`${idPrefix}-${field.key}-source`" :required="field.required" :extra="field.hint">
        <a-select :id="`${idPrefix}-${field.key}-source`" :aria-label="`${field.label}来源`" :value="source(field)"
          :options="sourceOptions(field)" :disabled="disabled"
          :placeholder="field.required ? '选择来源' : '可留空'" allow-clear show-search option-filter-prop="label" :get-popup-container="popupContainer"
          @update:value="(value: number | string | undefined) => updateSource(field, value)" />
      </a-form-item>
      <a-form-item v-if="source(field) === fixedSource" :label="field.label" :html-for="`${idPrefix}-${field.key}-fixed`" required>
        <slot name="fixed" :field="field" :value="fixedValue(field)" :input-id="`${idPrefix}-${field.key}-fixed`" :set-value="(value: string) => updateFixed(field, value)">
          <a-input :id="`${idPrefix}-${field.key}-fixed`" :value="fixedValue(field)" :disabled="disabled"
            @update:value="(value: string) => updateFixed(field, value)" />
        </slot>
      </a-form-item>
    </div>
  </div>
</template>

<style scoped>
.csv-mapping-field { min-width: 0; }
.csv-mapping-field :deep(.ant-form-item-extra) { overflow-wrap: anywhere; }
</style>
