<script setup lang="ts">
/** 财务页通过项目财务来源服务登记、复核到账原单，确认后凭证可用于应收核销。 */
import { formatBeijingDateTime } from '../shared/dateTime'
import { reactive, ref, watch } from 'vue'
import { errorMessage, request } from '../platform/api'

const props = defineProps<{ projectId?: number; projectName?: string; today?: string }>()
const endpoint = '/api/preview/finance-sources/'
interface Receipt {
  id: number
  financial_record_key: string
  status_code: string
  can_confirm: boolean
  is_effective: boolean
  revision_no: number
  collection_amount: string | null
  occurred_at: string
  business_period_month: string
  settlement_period_month: string
}
interface Register { items: Receipt[]; total_count: number; page_size: number }
const columns = [
  { title: '到账凭证号', dataIndex: 'financial_record_key' },
  { title: '到账时间', key: 'occurred_at', width: 142 },
  { title: '到账金额（元）', dataIndex: 'collection_amount', width: 116 },
  { title: '版本', dataIndex: 'revision_no', width: 60 },
  { title: '登记状态', key: 'status', width: 90 },
  { title: '操作', key: 'action', width: 95 },
]
const statuses: Record<string, string> = { DRAFT: '待确认', CONFIRMED: '已确认', INCOMPLETE: '待补齐', VOID: '已作废' }
const ledgerOpen = ref(false)
const editOpen = ref(false)
const selected = ref<Receipt>()
const register = ref<Register>()
const page = ref(1)
const saving = ref(false)
const loading = ref(false)
const listError = ref('')
const formError = ref('')
const notice = ref('')
const form = reactive({ voucher: '', amount: '', occurredAt: '', businessMonth: '', settlementMonth: '', reference: '' })
let listToken = 0

async function load(targetPage = 1) {
  if (!props.projectId) return
  const token = ++listToken
  const query = new URLSearchParams({ project_id: String(props.projectId), page: String(targetPage) })
  loading.value = true
  listError.value = ''
  try {
    const data = await request<Register>(`${endpoint}project-receipts/?${query}`)
    if (token === listToken) {
      register.value = data
      page.value = targetPage
    }
  } catch (error) {
    if (token === listToken) {
      register.value = undefined
      listError.value = errorMessage(error)
    }
  } finally {
    if (token === listToken) loading.value = false
  }
}

function showRegister() {
  notice.value = ''
  ledgerOpen.value = true
  void load()
}

function addReceipt() {
  const month = props.today?.slice(0, 7) ?? ''
  Object.assign(form, { voucher: '', amount: '', occurredAt: '', businessMonth: month, settlementMonth: month, reference: '' })
  formError.value = ''
  notice.value = ''
  editOpen.value = true
}

async function save() {
  const projectId = props.projectId
  if (!projectId || saving.value) return
  const voucher = form.voucher.trim()
  if (!voucher || !form.occurredAt || !form.businessMonth || !form.settlementMonth) {
    formError.value = '请填写到账凭证号、实际到账时间、业务月和结算月。'
    return
  }
  if (!/^\d{1,16}(\.\d{1,2})?$/.test(form.amount) || !/[1-9]/.test(form.amount)) {
    formError.value = '到账金额须大于零，最多保留两位小数。'
    return
  }
  saving.value = true
  formError.value = ''
  try {
    // 同一手录来源采用稳定的原单号与首版号，网络重送时后端仍能核对原内容。
    const row = await request<{ status_code: string }>(`${endpoint}settlements/`, 'POST', {
      project_id: projectId, feedback_kind_code: 'COLLECTION', financial_record_key: voucher,
      source_record_key: voucher, feedback_key: voucher, source_version_key: '1',
      occurred_at: form.occurredAt, business_period_month: form.businessMonth + '-01',
      settlement_period_month: form.settlementMonth + '-01', collection_amount: form.amount,
      ...(form.reference.trim() ? { source_reference: form.reference.trim() } : {}),
    })
    if (projectId !== props.projectId) return
    editOpen.value = false
    ledgerOpen.value = true
    notice.value = row.status_code === 'CONFIRMED' ? '这笔到账已确认。' : '回款已登记，请核对原单后确认到账。'
    await load()
  } catch (error) {
    formError.value = errorMessage(error)
  } finally {
    saving.value = false
  }
}

function review(row: Receipt) {
  formError.value = ''
  selected.value = row
}

function receiptStatus(row: Receipt) {
  if (row.status_code === 'CONFIRMED' && !row.is_effective) return '已被更正'
  if (row.status_code === 'DRAFT' && !row.can_confirm) return '历史草稿'
  return statuses[row.status_code] ?? row.status_code
}

async function confirm() {
  const row = selected.value
  if (!row || saving.value) return
  saving.value = true
  formError.value = ''
  try {
    await request(`${endpoint}settlements/${row.id}/confirm/`, 'POST', {})
    if (selected.value?.id !== row.id) return
    selected.value = undefined
    notice.value = '到账已确认。'
    await load(page.value)
  } catch (error) {
    formError.value = errorMessage(error)
  } finally {
    saving.value = false
  }
}

watch(() => props.projectId, () => {
  ++listToken
  register.value = undefined
  ledgerOpen.value = false
  editOpen.value = false
  selected.value = undefined
})
</script>

<template>
  <a-button :disabled="!projectId" @click="addReceipt">添加回款</a-button>
  <a-button :disabled="!projectId" @click="showRegister">回款记录</a-button>
  <a-drawer v-model:open="ledgerOpen" :title="`回款记录 · ${projectName ?? ''}`" :width="'min(860px, 100vw)'">
    <a-alert v-if="notice" class="business-alert" type="success" :message="notice" show-icon role="status" />
    <a-alert v-if="listError" class="business-alert" type="error" :message="listError" show-icon />
    <a-button v-if="listError" @click="load(page)">重新查询</a-button>
    <a-table size="small" row-key="id" :columns="columns" :data-source="register?.items ?? []" :loading="loading"
      :scroll="{ x: 650 }" :locale="{ emptyText: '暂无到账记录' }"
      :pagination="register ? { current: page, total: register.total_count, pageSize: register.page_size, showSizeChanger: false, onChange: load } : false">
      <template #bodyCell="{ column, record }">
        <span v-if="column.key === 'occurred_at'">{{ formatBeijingDateTime(record.occurred_at) }}</span>
        <span v-else-if="column.key === 'status'">{{ receiptStatus(record) }}</span>
        <a-button v-else-if="column.key === 'action' && record.can_confirm" type="link" size="small" @click="review(record)">确认到账</a-button>
      </template>
    </a-table>
  </a-drawer>
  <a-modal v-model:open="editOpen" title="添加回款" ok-text="保存登记" cancel-text="取消" wrap-class-name="business-dialog"
    :z-index="1200" :confirm-loading="saving" :cancel-button-props="{ disabled: saving }" :closable="!saving" :keyboard="!saving" :mask-closable="false" @ok="save">
    <p>品牌项目 · {{ projectName }}</p>
    <a-alert v-if="formError" class="business-alert" type="error" :message="formError" show-icon />
    <a-form layout="vertical" class="business-grid" @submit.prevent="save">
      <a-form-item label="到账凭证号" html-for="cash-voucher" required><a-input id="cash-voucher" v-model:value="form.voucher" :maxlength="128" /></a-form-item>
      <a-form-item label="到账金额（元）" html-for="cash-amount" required><a-input id="cash-amount" v-model:value="form.amount" inputmode="decimal" /></a-form-item>
      <a-form-item label="实际到账时间（北京时间）" html-for="cash-time" required><a-input id="cash-time" v-model:value="form.occurredAt" type="datetime-local" step="1" /></a-form-item>
      <a-form-item label="业务归属月" html-for="cash-business" required><a-input id="cash-business" v-model:value="form.businessMonth" type="month" /></a-form-item>
      <a-form-item label="结算确认月" html-for="cash-settlement" required><a-input id="cash-settlement" v-model:value="form.settlementMonth" type="month" /></a-form-item>
      <a-form-item label="来源说明" html-for="cash-reference"><a-input id="cash-reference" v-model:value="form.reference" :maxlength="255" /></a-form-item>
    </a-form>
  </a-modal>
  <a-modal :open="!!selected" title="确认到账" ok-text="确认到账" cancel-text="返回" wrap-class-name="business-dialog"
    :z-index="1200" :confirm-loading="saving" @ok="confirm" @cancel="!saving && (selected = undefined)">
    <a-alert v-if="formError" class="business-alert" type="error" :message="formError" show-icon />
    <template v-if="selected">
      <p>{{ projectName }} · {{ selected.financial_record_key }}</p>
      <p>到账 {{ selected.collection_amount }} 元 · {{ formatBeijingDateTime(selected.occurred_at) }}</p>
      <p>业务月 {{ selected.business_period_month.slice(0, 7) }} · 结算月 {{ selected.settlement_period_month.slice(0, 7) }}</p>
    </template>
  </a-modal>
</template>
