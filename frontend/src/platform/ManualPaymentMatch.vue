<script setup lang="ts">
/** 经办人按原单核对付款，明确选定后才写入更正草稿。 */
import { ref, watch } from 'vue'
import { errorMessage, request } from './api'

const props = defineProps<{recordId:number; version:string; currentId?:number; currentLabel?:string; disabled:boolean}>()
const emit = defineEmits<{'update:modelValue':[value:number | undefined]}>()
const choices = ref<{id:number;label:string}[]>([])
const selected = ref(''), loading = ref(false), error = ref('')
let generation = 0
async function load() {
  const token = ++generation
  choices.value = []; selected.value = ''; error.value = ''; loading.value = true
  emit('update:modelValue', undefined)
  try {
    const data = await request<{options:{id:number;label:string}[];action_version:string}>(
      '/api/finance/manual-expenses/'+props.recordId+'/match_payment/')
    if (token !== generation) return
    if (data.action_version !== props.version) throw new Error('原单版本已变化，请刷新费用台账。')
    choices.value = data.options
  } catch (reason) { if (token === generation) error.value = errorMessage(reason) }
  finally { if (token === generation) loading.value = false }
}
watch(() => [props.recordId, props.version], load, {immediate:true})
</script>
<template>
  <div class="payment-choice">
    <p v-if="currentLabel">当前关联 · {{currentLabel}}</p>
    <label for="manual-payment">对应报销实付</label>
    <select id="manual-payment" v-model="selected" :disabled="disabled || loading || !!error"
      @change="emit('update:modelValue', selected === '' ? undefined : Number(selected))">
      <option disabled value="">请选择付款凭据</option>
      <option v-if="currentId" value="0">解除关联，恢复为独立费用</option>
      <option v-for="item in choices" :key="item.id" :value="String(item.id)" :disabled="item.id===currentId">{{item.label}}</option>
    </select>
    <p v-if="loading" role="status">正在读取已付款的报销行…</p>
    <p v-else-if="error" role="alert">{{error}} <button type="button" @click="load">重试</button></p>
    <p v-else-if="!choices.length">暂无与本单主体、月份、科目及承担金额相符的可选实付。共享付款按本项目份额核对。</p>
    <p v-if="selected && selected!=='0'">{{choices.find(item => item.id===Number(selected))?.label}}</p>
  </div>
</template>
<style scoped>
.payment-choice{display:grid;gap:.45rem;min-width:0;margin-bottom:1rem}
.payment-choice p{margin:0;overflow-wrap:anywhere}
.payment-choice select{width:100%;min-width:0;min-height:36px;border:1px solid var(--line);border-radius:6px;background:var(--surface);color:inherit;padding:.3rem .5rem;font:inherit}
</style>
