<script setup lang="ts">
/** 单一字段的输入控件。下拉数据只来自当前账号可访问的正式接口。 */
import { computed, ref } from 'vue'
import { labels, options, relations } from './businessResources'
const props = defineProps<{
  field: string; modelValue?: any; inputId: string; required?: boolean
  choices?: {value:number;label:string}[]; disabled?: boolean; label?:string
  multiple?:boolean; placeholder?:string; errorText?:string; conditionalRequired?:boolean
  fieldOptions?:Record<string,string> | {label:string; options:{value:string;label:string}[]}[]
}>()
const emit = defineEmits<{ 'update:modelValue': [value:any] }>()
const value = computed({get:() => props.modelValue, set:v => emit('update:modelValue', v)})
// 成组填写的可选资料也会动态标为必填，仍可清空下拉后放弃整组登记。
const markedRequired = computed(()=>props.required || props.conditionalRequired)
const accessibility = computed(()=>({
  'aria-required':markedRequired.value || undefined,
  'aria-invalid':props.errorText ? true : undefined,
  'aria-describedby':props.errorText ? props.inputId+'-error' : undefined,
}))
const multi = computed(() => props.multiple || props.field.endsWith('_ids'))
const dropdownOpen = ref(false)

/** 先收起当前字段选项；列表已收起时，Escape 继续交给外层表单弹窗。 */
function handleSelectKey(event: KeyboardEvent) {
  if (event.key === 'Escape' && dropdownOpen.value) {
    event.stopPropagation()
    dropdownOpen.value = false
  }
}
const selectOptions = computed(() => Array.isArray(props.fieldOptions) ? props.fieldOptions
  : Object.entries(props.fieldOptions ?? options[props.field] ?? {}).map(([value,label]) => ({value,label})))
const inputType = computed(() => {
  if (props.field.endsWith('_at')) return 'datetime-local'
  if (props.field.endsWith('_month')) return 'month'
  if (props.field.endsWith('_on') || ['valid_from','valid_to','business_date','reimbursement_date'].includes(props.field)) return 'date'
  if (props.field === 'identity_number') return 'password'
  if (['mobile','emergency_contact_phone'].includes(props.field)) return 'tel'
  return 'text'
})
const gradeField = computed(() => ['position_grade_level','default_grade_level'].includes(props.field))
const numeric = computed(() => gradeField.value || props.field.endsWith('_id') || ['attachment_count','invoice_count','probation_months','voucher_line'].includes(props.field))
const minimum = computed(() => gradeField.value ? undefined : props.field.endsWith('_id') || ['probation_months','voucher_line'].includes(props.field) ? 1 : 0)
// 挂到弹窗的定位层，费用明细正文滚动时选项仍在焦点范围内，靠近边缘也能展开。
function popupRoot(node:HTMLElement) { return node.closest<HTMLElement>('.ant-modal-content') ?? document.body }
</script>
<template>
  <a-form-item :label="label ?? labels[field] ?? field" :html-for="inputId" :required="markedRequired"
    :validate-status="errorText ? 'error' : undefined">
    <a-select v-if="selectOptions.length" :id="inputId" v-model:value="value" :open="dropdownOpen" :allow-clear="!required"
      v-bind="accessibility" :placeholder="placeholder"
      :show-search="field==='expense_subject'" option-filter-prop="label" :virtual="field==='expense_subject' ? false : undefined"
      @dropdown-visible-change="dropdownOpen = $event" @input-key-down="handleSelectKey" :options="selectOptions" :disabled="disabled" :get-popup-container="popupRoot" />
    <a-select v-else-if="field in relations && choices" :id="inputId" v-model:value="value" :mode="multi ? 'multiple' : undefined" v-bind="accessibility"
      :open="dropdownOpen" @dropdown-visible-change="dropdownOpen = $event" @input-key-down="handleSelectKey"
      :placeholder="placeholder ?? (field==='applicant_id' ? '输入姓名或工号搜索' : undefined)"
      :options="choices" show-search option-filter-prop="label" :allow-clear="!required" :disabled="disabled" :get-popup-container="popupRoot" />
    <a-input v-else-if="multi" :id="inputId" :value="Array.isArray(value) ? value.join(',') : value" placeholder="填写编号，用逗号分隔" :disabled="disabled" @update:value="(v: string) => value = v" />
    <a-input-number v-else-if="numeric" :id="inputId" v-model:value="value" :min="minimum" :precision="0" v-bind="accessibility"
      :placeholder="field.endsWith('_id') ? '填写记录编号' : placeholder" :disabled="disabled" style="width:100%" />

    <a-input v-else :id="inputId" v-model:value="value" :type="inputType" :step="inputType === 'datetime-local' ? 1 : undefined"
      v-bind="accessibility" :placeholder="placeholder ?? (field==='room_code' ? '填写 1 至 20 的直播间编号' : inputType==='tel' ? '11 位中国大陆手机号' : undefined)"
      :autocomplete="field==='identity_number' || field==='employee_no' ? 'off' : undefined" :disabled="disabled" />
    <div v-if="errorText" :id="inputId+'-error'" class="field-error">{{errorText}}</div>
  </a-form-item>
</template>
<style scoped>
.ant-form-item { min-inline-size:0 }
.field-error {color:var(--el-color-danger-text);font-size:13px;margin-top:4px}
.ant-select,.ant-input,.ant-input-number { max-inline-size:100% }
</style>
