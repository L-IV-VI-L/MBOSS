<script setup lang="ts">
/** 从人事档案或工资单选择同一员工的工资月，每笔及整月金额均由服务器按权限返回。 */
import { computed, onBeforeUnmount, ref } from 'vue'
import { errorMessage, request } from './api'
import { session } from './session'

type Amounts = {gross_amount?:string; net_amount?:string}
type Slip = Amounts & {id:number; employee_no?:string; batch_code?:string; currency_code?:string}
type Month = {period_month:string; results:Slip[]; totals:(Amounts & {currency_code:string})[]
  count:number; previous:string|null; next:string|null}
const props = defineProps<{source:string; payroll?:number; initialMonth:string}>()
const payrollMenu = computed(()=>session.menus.find(menu=>menu.code==='hr.payroll.menu.manage'))
const emit = defineEmits<{open:[id:number]}>()
const selected = ref(props.initialMonth), data = ref<Month>(), page = ref(1)
const busy = ref(false), error = ref('')
const active = computed(()=>data.value?.period_month === selected.value ? data.value : undefined)
let generation = 0
async function read(number=1) {
  const token = ++generation
  error.value = ''; data.value = undefined
  if(!selected.value) { busy.value = false; return }
  busy.value = true
  try {
    const query = new URLSearchParams({period_month:selected.value,page:String(number),page_size:'10'})
    const result = await request<Month>(props.source+'?'+query)
    if(token === generation) { data.value = result; page.value = number }
  } catch(err) { if(token === generation) error.value = errorMessage(err) }
  finally { if(token === generation) busy.value = false }
}
function toggle(event:Event) {
  if((event.currentTarget as HTMLDetailsElement).open) read()
  else { ++generation; data.value = undefined; busy.value = false; error.value = '' }
}
onBeforeUnmount(()=>{ ++generation })
</script>
<template>
  <details class="income-calendar" @toggle="toggle">
    <summary>个人收入日历</summary>
    <section aria-label="按月查询个人收入">
      <form class="controls" @submit.prevent="read()">
        <label>工资月份<a-input v-model:value="selected" type="month" required /></label>
        <a-button class="query-action" html-type="submit" :disabled="!selected">查询收入</a-button>
      </form>
      <p v-if="busy" role="status">正在读取所选月份的工资…</p>
      <a-alert v-if="error" type="error" :message="error" show-icon role="alert" />
      <template v-if="active">
        <p v-if="!active.count" role="status">{{active.period_month}} 没有可查看的已确认工资单。</p>
        <template v-else>
          <div v-for="group in active.totals" :key="group.currency_code" class="totals">
            <h4>{{active.period_month}} 可见工资合计（{{group.currency_code}}）</h4>
            <dl><div v-if="group.gross_amount !== undefined"><dt>综合收入（应发）</dt><dd>{{group.gross_amount}}</dd></div>
              <div v-if="group.net_amount !== undefined"><dt>实发</dt><dd>{{group.net_amount}}</dd></div></dl>
          </div>
          <ul class="slips" aria-label="所选月份的工资单">
            <li v-for="slip in active.results" :key="slip.id">
              <div><strong>{{slip.batch_code || '工资单 #'+slip.id}}</strong><span v-if="slip.employee_no"> · 工号 {{slip.employee_no}}</span>
                <dl><div v-if="slip.gross_amount !== undefined"><dt>应发</dt><dd>{{slip.gross_amount}}</dd></div>
                  <div v-if="slip.net_amount !== undefined"><dt>实发</dt><dd>{{slip.net_amount}}</dd></div>
                  <div v-if="slip.currency_code"><dt>币种</dt><dd>{{slip.currency_code}}</dd></div></dl></div>
              <span v-if="slip.id===payroll">当前工资单</span>
              <a-button v-else-if="payroll" size="small" @click="emit('open',slip.id)">查看工资单</a-button>
              <router-link v-else-if="payrollMenu" :to="{path:payrollMenu.path,query:{view_payroll:String(slip.id)}}">查看工资单</router-link>
            </li>
          </ul>
          <div v-if="active.previous || active.next" class="controls">
            <a-button :disabled="!active.previous" @click="read(page-1)">上一页</a-button>
            <span>第 {{page}} 页，共 {{active.count}} 笔</span>
            <a-button :disabled="!active.next" @click="read(page+1)">下一页</a-button>
          </div>
        </template>
      </template>
    </section>
  </details>
</template>
<style scoped>
.income-calendar{margin:16px 0;border-block:1px solid var(--line);min-width:0}
summary{cursor:pointer;padding:12px 0;font-weight:600}section{padding:0 0 16px}.controls,dl,li{display:flex;gap:12px;flex-wrap:wrap}
.controls{align-items:flex-end}label{display:grid;gap:4px}h4{margin:14px 0 4px}
dl{margin:4px 0;column-gap:20px}dl div{display:flex;gap:6px;align-items:baseline}dt,li>span{color:var(--muted)}
dd{margin:0;font-variant-numeric:tabular-nums}.totals dd{font-size:18px;font-weight:600}
.slips{list-style:none;margin:12px 0 0;padding:0}.slips li{align-items:center;justify-content:space-between;border-top:1px solid var(--line);padding:10px 0;overflow-wrap:anywhere}
</style>
