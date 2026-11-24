<script setup lang="ts">
/** 从当前收入月份的依据取可办原单。单笔直达核销，多笔由财务按单号选择。 */
import { onMounted, onUnmounted, ref } from 'vue'
import { request, errorMessage } from './api'

interface Debt { source_type:string; source_resource?:string; source_id:number; document_no?:string
  remaining_amount?:string; as_of:string; can_allocate?:boolean }
const props = defineProps<{ projectId:number; month:string; asOf:string }>()
const emit = defineEmits<{ close:[]; select:[row:Record<string,any>] }>()
const debts = ref<Debt[]>([]), busy = ref(true), error = ref('')
let active = true
onUnmounted(() => { active = false })

async function select(debt:Debt) {
  busy.value = true
  error.value = ''
  try {
    const query = new URLSearchParams({as_of:debt.as_of})
    const row = await request<Record<string,any>>('/api/finance/receivables/' + debt.source_id + '/?' + query)
    if (!active) return
    if (row.id === debt.source_id && row.actions?.includes('allocate')) emit('select',row)
    else error.value = '应收单当前无法核销，请刷新台账后重试。'
  } catch (reason) { if (active) error.value = errorMessage(reason) }
  finally { if (active) busy.value = false }
}
onMounted(async () => {
  const query = new URLSearchParams()
  if (props.month) query.set('period_month',props.month)
  if (props.asOf) query.set('as_of',props.asOf)
  try {
    const report = await request<{sections?:{rows:Debt[]}[]}>('/api/finance/project-income/' + props.projectId + '/?' + query)
    if (!active) return
    debts.value = (report.sections ?? []).flatMap(s=>s.rows).filter(row=>row.source_resource==='finance.receivable'
      && row.can_allocate===true && Number.isSafeInteger(row.source_id))
    if (debts.value.length===1) await select(debts.value[0])
    else if (!debts.value.length) error.value='当前条件下没有可办理的应收单，请刷新台账。'
  } catch (reason) { if (active) error.value = errorMessage(reason) }
  finally { if (active) busy.value = false }
})
</script>
<template>
  <a-modal open title="选择待核销应收" :footer="null" @cancel="emit('close')">
    <p v-if="busy" role="status">正在核对应收单…</p>
    <a-alert v-if="error" type="error" :message="error" show-icon role="alert" />
    <ul v-if="debts.length > 1" class="debt-options">
      <li v-for="debt in debts" :key="debt.source_id">
        <a-button :disabled="busy" type="link" @click="select(debt)">{{ debt.document_no || '应收 #' + debt.source_id }}</a-button>
        <span v-if="debt.remaining_amount != null">剩余应收 {{ debt.remaining_amount }} 元</span>
      </li>
    </ul>
  </a-modal>
</template>
<style scoped>
.debt-options {list-style:none;margin:0;padding:0}
.debt-options li {display:flex;flex-wrap:wrap;align-items:center;justify-content:space-between;gap:4px 12px;padding:6px 0}
.debt-options span {font-variant-numeric:tabular-nums}
</style>
