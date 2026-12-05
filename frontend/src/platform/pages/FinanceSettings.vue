<script setup lang="ts">
/** 财务逐笔核对四个月份，查看归属历史后办理登记或更正。 */
import { computed, onMounted, ref } from 'vue'
import { formatDateTime } from '../../shared/dateTime'
import type { Page } from '../../shared/types'
import { errorMessage, request } from '../api'

interface History { id: number; revision?: number; item_id: number; cost_month?: string; reason?: string; at: string;
  performance_month?: string; confirmation_month?: string; payment_month?: string | null }
interface Row {
  id: number; project_name?: string; employee_name?: string; amount?: string; performance_month?: string;
  confirmation_month?: string; payment_month?: string | null; cost_month?: string | null;
  state?: string; revision?: number; basis_id?: number; can_assign: boolean; history?: History[];
}
const api = '/api/finance/settings/commission-costs/'
const labels = { project_name:'项目', employee_name:'员工', amount:'确认提成（元）', performance_month:'业绩月',
  confirmation_month:'确认月', payment_month:'实际发薪月', cost_month:'成本归属月', state:'状态' } as const
type Field = keyof typeof labels
const months: Field[] = ['performance_month','confirmation_month','payment_month','cost_month']
const statusText: Record<string,string> = {PENDING:'待选月份', ASSIGNED:'已归属', REVISED:'绩效已更正，待财务核对'}
const rows = ref<Row[]>([]), filters = ref<string[]>([])
const total = ref(0), page = ref(1), pageSize = 20
const month = ref(''), bookedMonth = ref(''), state = ref(''), selected = ref<Row>(), detailOpen = ref(false)
const costMonth = ref(''), reason = ref(''), working = ref(false), loading = ref(false)
const error = ref(''), detailError = ref(''), notice = ref('')
let listRequest = 0, detailRequest = 0

const columns = computed(() => (Object.keys(labels) as Field[])
  .filter(key => rows.value.some(row => Object.hasOwn(row, key)))
  .map(key => ({key, title: labels[key], align: key === 'amount' ? 'right' as const : 'left' as const})))

function show(row: Row, key: Field) {
  const value = row[key]
  if (key === 'state' && value) return statusText[value] || value
  if (key === 'payment_month' && value === null) return '待发薪'
  if (key === 'cost_month' && value === null) return '待选择'
  return value ?? '—'
}

async function load(number = 1) {
  const seq = ++listRequest
  loading.value = true
  error.value = ''
  const params = new URLSearchParams({page:String(number), page_size:String(pageSize)})
  if (month.value) params.set('performance_month',month.value)
  if (bookedMonth.value) params.set('cost_month',bookedMonth.value)
  if (state.value) params.set('state',state.value)
  try {
    const result = await request<Page<Row> & {filters:string[]}>(api + '?' + params)
    if (seq !== listRequest) return
    rows.value = result.results
    filters.value = result.filters
    total.value = result.count
    page.value = number
  } catch (cause) {
    if (seq === listRequest) { rows.value = []; total.value = 0; error.value = errorMessage(cause) }
  } finally { if (seq === listRequest) loading.value = false }
}

async function open(row: Row) {
  const seq = ++detailRequest
  detailOpen.value = true
  detailError.value = ''
  selected.value = undefined
  notice.value = ''
  reason.value = ''
  costMonth.value = ''
  try {
    const detail = await request<Row>(api + row.id + '/')
    if (seq !== detailRequest || !detailOpen.value) return
    selected.value = detail
    costMonth.value = detail.cost_month || ''
  } catch (cause) { if (seq === detailRequest) detailError.value = errorMessage(cause) }
}

function close() {
  if (working.value) return
  detailRequest++
  detailOpen.value = false
}

async function save() {
  const row = selected.value
  if (!row?.can_assign || !costMonth.value || working.value) return
  if (row.revision && !reason.value.trim()) { detailError.value = '请填写更正原因。'; return }
  working.value = true
  detailError.value = ''
  try {
    await request(api + row.id + '/', 'POST', {cost_month:costMonth.value, revision:row.revision,
      ...(reason.value.trim() ? {reason:reason.value.trim()} : {})})
    notice.value = '绩效原单 #' + row.id + ' 已归入 ' + costMonth.value + ' 的项目人工成本。'
    detailOpen.value = false
    await load(1)
  } catch (cause) { detailError.value = errorMessage(cause) }
  finally { working.value = false }
}
onMounted(() => { void load() })
</script>

<template>
  <header class="page-heading"><h1>财务配置</h1></header>
  <section class="data-panel commission-settings" aria-labelledby="cost-title">
    <h2 id="cost-title">利润提成成本归属</h2>
    <p class="hint">财务选择的月份决定这笔提成计入哪一个月的项目人工成本。发薪月在实际付款后显示。</p>
    <div class="filters">
      <label v-if="filters.includes('state')">归属状态
        <select v-model="state" @change="load(1)"><option value="">全部</option>
          <option value="PENDING">待办理</option><option value="ASSIGNED">已归属</option></select>
      </label>
      <label v-if="filters.includes('performance_month')">业绩月
        <input v-model="month" type="month" @change="load(1)" />
      </label>
      <label v-if="filters.includes('cost_month')">成本归属月
        <input v-model="bookedMonth" type="month" @change="load(1)" />
      </label>
      <a-button v-if="state || month || bookedMonth" @click="state=''; month=''; bookedMonth=''; load(1)">清除筛选</a-button>
    </div>
    <p v-if="notice" role="status" class="saved">{{ notice }}</p>
    <a-alert v-if="error" role="alert" type="error" :message="error">
      <template #action><a-button @click="load()">重试</a-button></template>
    </a-alert>
    <p v-if="loading" role="status">正在读取提成原单…</p>
    <template v-else-if="rows.length">
      <a-table class="desktop" v-table-scroll="'利润提成成本归属'" size="small" :pagination="false"
        row-key="id" :columns="[...columns,{key:'open',title:'原单'}]" :data-source="rows" :scroll="{x:'max-content'}">
        <template #bodyCell="{column,record}">
          <a-button v-if="column.key==='open'" type="link" @click="open(record)">
            {{ record.can_assign && record.state!=='ASSIGNED' ? '选择月份' : '查看归属' }}
          </a-button>
          <template v-else>{{ show(record,column.key) }}</template>
        </template>
      </a-table>
      <div class="mobile">
        <article v-for="row in rows" :key="row.id">
          <strong>{{ row.project_name || '绩效原单 #' + row.id }}</strong>
          <dl><div v-for="c in columns.filter(c=>c.key!=='project_name')" :key="c.key">
            <dt>{{ c.title }}</dt><dd>{{ show(row,c.key) }}</dd>
          </div></dl>
          <a-button @click="open(row)">{{ row.can_assign && row.state!=='ASSIGNED' ? '选择月份' : '查看归属' }}</a-button>
        </article>
      </div>
      <a-pagination v-if="total>pageSize" :current="page" :total="total" :page-size="pageSize"
        :show-size-changer="false" @change="load" />
    </template>
    <a-empty v-else-if="!error" :description="month || bookedMonth || state ? '当前筛选下没有提成原单' : '暂无已确认的项目利润提成'" />
  </section>
  <a-modal :open="detailOpen" title="利润提成归属原单" :footer="null" :mask-closable="!working"
    :closable="!working" :keyboard="!working" @cancel="close">
    <a-alert v-if="detailError" role="alert" type="error" :message="detailError" />
    <template v-if="selected">
      <p><strong>{{ selected.project_name }}</strong> · 绩效原单 #{{ selected.id }}
        <span v-if="selected.basis_id"> · 月结 #{{ selected.basis_id }}</span></p>
      <dl class="period-facts">
        <div v-for="key in months.filter(key=>Object.hasOwn(selected!,key))" :key="key">
          <dt>{{ labels[key] }}</dt><dd>{{ show(selected,key) }}</dd>
        </div>
      </dl>
      <form v-if="selected.can_assign" class="assign" @submit.prevent="save">
        <label>选择成本归属月<input v-model="costMonth" required type="month" /></label>
        <label v-if="selected.revision">更正原因<textarea v-model="reason" required maxlength="500" rows="2" /></label>
        <a-button type="primary" html-type="submit" :disabled="!costMonth" :loading="working">保存成本归属</a-button>
      </form>
      <template v-if="Array.isArray(selected.history) && selected.history.length">
        <h3>归属记录</h3><ol class="history"><li v-for="item in selected.history" :key="item.id">
          <strong>归属单 #{{ item.id }}<template v-if="item.revision"> · 第 {{ item.revision }} 版</template></strong>
          <small>登记于 {{ formatDateTime(item.at) }}</small>
          <dl class="history-months">
            <div v-if="item.cost_month"><dt>成本归属月</dt><dd>{{ item.cost_month }}</dd></div>
            <div v-if="item.performance_month"><dt>业绩月</dt><dd>{{ item.performance_month }}</dd></div>
            <div v-if="item.confirmation_month"><dt>确认月</dt><dd>{{ item.confirmation_month }}</dd></div>
            <div v-if="Object.hasOwn(item,'payment_month')"><dt>当时实际发薪月</dt><dd>{{ item.payment_month || '待发薪' }}</dd></div>
          </dl>
          <span v-if="item.reason">{{ item.reason }}</span>
        </li></ol>
      </template>
    </template>
    <p v-else-if="!detailError" role="status">正在读取原单…</p>
  </a-modal>
</template>

<style scoped>
.commission-settings h2 {margin:0;font-size:18px}
.hint, dt {color:var(--muted)}
.filters,.assign {display:flex;gap:12px;flex-wrap:wrap;align-items:end;margin:16px 0}
label {display:grid;gap:4px}
input,select,textarea {min-height:36px;padding:6px 10px;border:1px solid var(--border,#cbd5e1);border-radius:6px;font:inherit}
.period-facts,.mobile dl {display:grid;grid-template-columns:repeat(2,minmax(0,1fr));gap:12px}
dd {margin:2px 0 0;font-variant-numeric:tabular-nums}
.assign {display:grid;align-items:start}
.assign button {justify-self:start}
.history {padding-left:20px}
.history li {margin:8px 0}.history small,.history li>span {display:block}.history small {color:var(--muted)}
.history-months {display:flex;flex-wrap:wrap;gap:6px 18px;margin:4px 0}
.history-months dt,.history-months dd {font-size:13px}
.saved {color:var(--success,#18794e)}
.mobile {display:none}
@media (max-width:700px) {
  .desktop {display:none}.mobile {display:grid;gap:12px}
  .mobile article {padding:12px;border:1px solid var(--border,#dbe2ea);border-radius:6px}
  .filters input,.filters select,.mobile button,.assign input,.assign button {min-height:44px}
}
</style>
