<script setup lang="ts">
/** 同屏对照冻结的本笔扣款与原账单的人月金额；表格只显示账单实际登记的险种。 */
import { computed } from 'vue'

type BillItem = {insurance_code:string; insurance:string; payer_code:'PERSONAL'|'EMPLOYER'; amount:string}
type Bill = {id:number; version:number; month:string; reference:string|null; contribution_base:string|null;
  personal:string|null; employer:string|null; items:BillItem[]}
const props = defineProps<{bill:Bill; deducted:string}>()
type AmountRow = {code:string; label:string; PERSONAL?:string; EMPLOYER?:string}
const order = ['PENSION','MEDICAL','UNEMPLOYMENT']
const rows = computed(()=>{
  const groups = new Map<string,AmountRow>()
  for (const item of props.bill.items) {
    const row:AmountRow = groups.get(item.insurance_code) ?? {code:item.insurance_code,label:item.insurance}
    row[item.payer_code] = item.amount
    groups.set(row.code,row)
  }
  // 旧账单可能包含其他险种，完整保留在三个常用险种之后。
  const rank=(code:string)=>order.includes(code)?order.indexOf(code):order.length
  return [...groups.values()].sort((a,b)=>rank(a.code)-rank(b.code)||a.label.localeCompare(b.label,'zh-CN'))
})
</script>

<template>
  <section class="source" aria-label="本笔工资采用的社保账单">
    <h3>本笔工资采用的社保账单</h3>
    <p>{{bill.month}} · 版本 {{bill.version}} · {{bill.reference || '账单记录 #'+bill.id}}</p>
    <dl><dt>缴费基数</dt><dd>{{bill.contribution_base === null ? '未登记' : bill.contribution_base+' 元'}}</dd></dl>
    <table aria-label="社保原账单明细">
      <thead><tr><th scope="col">险种</th><th scope="col">个人（元）</th><th scope="col">单位（元）</th></tr></thead>
      <tbody>
        <tr v-for="row in rows" :key="row.code"><th scope="row">{{row.label}}</th>
          <td>{{row.PERSONAL ?? '未登记'}}</td><td>{{row.EMPLOYER ?? '未登记'}}</td></tr>
        <tr v-if="!rows.length"><td colspan="3" class="empty">原账单仅登记合计。</td></tr>
      </tbody>
      <tfoot><tr><th scope="row">账单合计</th><td>{{bill.personal ?? '未登记'}}</td><td>{{bill.employer ?? '未登记'}}</td></tr></tfoot>
    </table>
    <p v-if="bill.personal !== null && deducted !== bill.personal">本月个人合计 {{bill.personal}} 元，本笔工资实扣 {{deducted}} 元。</p>
  </section>
</template>

<style scoped>
.source{margin:20px 0;overflow-wrap:anywhere}.source h3{margin:0 0 4px}.source p{margin:4px 0 12px;color:var(--muted)}
dl{display:flex;gap:12px;margin:8px 0}dd{margin:0;font-variant-numeric:tabular-nums}
table{width:100%;table-layout:fixed;border-collapse:collapse}
th,td{text-align:right;padding:6px 8px;font-variant-numeric:tabular-nums;border-bottom:1px solid var(--line)}
th:first-child,.empty{text-align:left}.empty{color:var(--muted)}tfoot{font-weight:600}
</style>
