<script setup lang="ts">
/** 月标准与本段核定额分别呈现，分段调薪时仍可复核实际计入金额。 */
type WageItem = {code:string; name:string; policy:string; amount:string}
type Segment = {line_no:number; version:number; start:string|null; end:string|null; amount:string;
  prorated_base:string|null; fixed_amount:string|null; items:WageItem[];
  attendance?:{required_units:string; credited_units:string; unit:string}}
defineProps<{segments:Segment[]}>()
const policies:Record<string,string> = {PRORATE:'按出勤',NOT_PRORATE:'全额',UNRESOLVED:'待确认'}
function lastPaidDay(end:string) {
  // 服务端工资期间右开，页面按实际最后计薪日展示，跨年和闰月用 UTC 日历换算。
  const day = new Date(end+'T00:00:00Z')
  if (!Number.isFinite(day.getTime())) return ''
  day.setUTCDate(day.getUTCDate()-1)
  return day.toISOString().slice(0,10)
}
function units(value:string) {
  return value.includes('.') ? value.replace(/0+$/,'').replace(/\.$/,'') : value
}
</script>

<template>
  <section class="composition" aria-label="薪资构成">
    <h3>薪资构成</h3>
    <article v-for="segment in segments" :key="segment.line_no">
      <h4>工资标准 · 版本 {{segment.version}}</h4>
      <p v-if="segment.start && segment.end">计薪日期 {{segment.start}} 至 {{lastPaidDay(segment.end)}}</p>
      <table aria-label="原工资标准分项">
        <thead><tr><th scope="col">工资项目</th><th scope="col">计入方式</th><th scope="col">月标准（元）</th></tr></thead>
        <tbody><tr v-for="item in segment.items" :key="item.code"><th scope="row">{{item.name}}</th>
          <td>{{policies[item.policy] ?? item.policy}}</td><td>{{item.amount}}</td></tr></tbody>
      </table>
      <p v-if="segment.prorated_base !== null && segment.fixed_amount !== null">
        <template v-if="segment.attendance">按出勤 {{segment.prorated_base}} 元
          × {{units(segment.attendance.credited_units)}} {{segment.attendance.unit}} ÷ {{units(segment.attendance.required_units)}} {{segment.attendance.unit}}，加全额 {{segment.fixed_amount}} 元。</template>
        <template v-else>本段出勤折算基数 {{segment.prorated_base}} 元，全额项目 {{segment.fixed_amount}} 元。</template>
      </p>
      <p v-else-if="segment.attendance">计薪出勤 {{units(segment.attendance.credited_units)}} {{segment.attendance.unit}} /
        应出勤 {{units(segment.attendance.required_units)}} {{segment.attendance.unit}}</p>
      <strong>本段计入应发 {{segment.amount}} 元</strong>
    </article>
  </section>
</template>

<style scoped>
.composition{margin:20px 0;overflow-wrap:anywhere}.composition h3{margin:0 0 8px}
article+article{margin-top:16px}h4{margin:0}p{margin:4px 0 8px;color:var(--muted)}
table{width:100%;table-layout:fixed;border-collapse:collapse;margin:8px 0}
th,td{text-align:left;padding:6px 8px;border-bottom:1px solid var(--line)}
th:last-child,td:last-child{text-align:right;font-variant-numeric:tabular-nums}
strong{font-variant-numeric:tabular-nums}
</style>
