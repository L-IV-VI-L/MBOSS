<script setup lang="ts">
/** 部门经理可按月登记，旧版依据可在同一项目内回查。 */
import { computed, onBeforeUnmount, ref, watch } from 'vue'
import { message } from 'ant-design-vue'
import { ApiError, errorMessage, request } from './api'
import { formatDateTime } from '../shared/dateTime'

type Entry = { sales_expense:string; sales_reference?:string; expense_version?:number }
type Report = { expense_month:string; sales_expense:string|null; expense_version?:number; editable:boolean;
  results:Entry[]; previous:string|null; next:string|null }
const props = defineProps<{projectId:number}>()
const month = ref(''), report = ref<Report>(), unavailable = ref(false), page = ref(1)
const editing = ref(false), busy = ref(false), saving = ref(false), failure = ref('')
const amount = ref(''), basis = ref(''), submitKey = ref('')
const validAmount = computed(()=>/^\d{1,16}(?:\.\d{1,2})?$/.test(amount.value.trim()))
const base = computed(()=>'/api/pm/projects/'+props.projectId+'/sales-expenses/')
const active = computed(()=>report.value?.expense_month === month.value ? report.value : undefined)
let generation = 0
async function read(selected = month.value, requested = 1) {
  const token = ++generation
  editing.value = false
  report.value = undefined
  busy.value = true
  failure.value = ''
  unavailable.value = false
  try {
    const query = new URLSearchParams({page:String(requested),page_size:'10'})
    if(selected) query.set('expense_month',selected)
    const result = await request<Report>(base.value+'?'+query)
    if(token === generation) {
      month.value = result.expense_month
      report.value = result
      page.value = requested
    }
  } catch(err) {
    if(token !== generation) return
    // 当月缺少可核验的项目版本或账号范围受限时，服务端都可拒绝读取。保留按月重查入口。
    unavailable.value = err instanceof ApiError && err.status === 403
    if (unavailable.value && !selected) month.value = formatDateTime(new Date()).slice(0,7)
    failure.value = unavailable.value
      ? '当前账号无法查看该月的销售费用。请切换业务月份，或核对项目归属和查看权限。'
      : errorMessage(err)
  } finally {
    if(token === generation) busy.value = false
  }
}
function begin() {
  if(!active.value?.editable) return
  amount.value = active.value.sales_expense ?? ''
  basis.value = ''
  submitKey.value = crypto.randomUUID()
  editing.value = true
}
async function save() {
  const source = active.value
  if(!source?.editable || !validAmount.value || !basis.value.trim() || saving.value) return
  const token = generation
  saving.value = true
  try {
    await request(base.value+'register/','POST',{expense_month:source.expense_month,expense_version:source.expense_version,
      sales_expense:amount.value.trim(),sales_reference:basis.value.trim()},submitKey.value)
    if(token !== generation) return
    message.success('销售费用已保存')
    await read(source.expense_month)
  } catch(err) {
    if(token === generation) {
      failure.value = errorMessage(err)
      report.value = undefined
      editing.value = false
    }
  } finally { saving.value = false }
}
watch(()=>props.projectId,()=>read(''),{immediate:true})
onBeforeUnmount(()=>{ ++generation })
</script>

<template>
  <section class="sales-panel" aria-label="项目销售费用">
    <form class="row" @submit.prevent="read()">
      <label>业务月份<a-input v-model:value="month" type="month" required :disabled="busy || editing" /></label>
      <a-button class="query-action" html-type="submit" :disabled="!month || busy || editing">查询</a-button>
    </form>
    <p v-if="busy" role="status">正在读取销售费用…</p>
    <a-alert v-if="failure" :type="unavailable ? 'warning' : 'error'" :message="failure" show-icon role="alert">
      <template v-if="!unavailable" #action><a-button class="query-action" size="small" @click="read()">重新查询</a-button></template>
    </a-alert>
    <template v-if="active">
      <div class="summary row">
        <div><h3>本月销售费用（元）</h3><strong>{{ active.sales_expense ?? '未登记' }}</strong></div>
        <a-button v-if="active.editable && !editing" type="primary" @click="begin">
          {{ active.sales_expense === null ? '登记费用' : '更正费用' }}
        </a-button>
      </div>
      <form v-if="editing" class="editor" aria-label="登记销售费用" @submit.prevent="save">
        <label>本月费用总额（元）<a-input v-model:value="amount" inputmode="decimal" placeholder="0.00" required :disabled="saving" /></label>
        <p v-if="amount && !validAmount" role="alert">请输入非负金额，最多两位小数、十六位整数。</p>
        <label>登记或更正依据<a-input v-model:value="basis" required :maxlength="255" :disabled="saving" /></label>
        <div class="row"><a-button :disabled="saving" @click="editing=false">取消</a-button>
          <a-button html-type="submit" type="primary" :loading="saving" :disabled="!validAmount || !basis.trim()">保存费用</a-button></div>
      </form>
      <h3>本月手工登记记录</h3>
      <p v-if="!active.results.length">本月暂无手工登记记录。</p>
      <ol v-else>
        <li v-for="(entry,index) in active.results" :key="entry.expense_version ?? index">
          <div><span v-if="entry.expense_version">第 {{ entry.expense_version }} 版</span>
            <p v-if="entry.sales_reference">{{ entry.sales_reference }}</p></div>
          <b>{{ entry.sales_expense }} 元</b>
        </li>
      </ol>
      <div v-if="active.previous || active.next" class="row">
        <a-button :disabled="!active.previous || editing" @click="read(month,page-1)">上一页</a-button>
        <a-button :disabled="!active.next || editing" @click="read(month,page+1)">下一页</a-button>
      </div>
    </template>
  </section>
</template>

<style scoped>
.sales-panel{max-width:640px;min-width:0}.row,li{display:flex;align-items:flex-end;gap:12px;flex-wrap:wrap}
label,.editor{display:grid;gap:6px}.editor{gap:12px;margin:16px 0}.editor .row{justify-content:flex-end}
.summary,li{justify-content:space-between;padding:12px 0;border-bottom:1px solid var(--line);align-items:center}
h3{font-size:14px;margin:16px 0 4px}.summary h3{margin:0}strong{font-size:22px}strong,b{font-variant-numeric:tabular-nums}
ol{padding:0;margin:0}li div{min-width:0;flex:1;overflow-wrap:anywhere}li p{margin:4px 0}li b{margin-left:auto}
</style>
