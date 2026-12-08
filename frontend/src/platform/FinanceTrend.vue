<script setup lang="ts">
/** 按零轴区分正负金额。空值保留在逐月明细中，不画作零。 */
import { computed } from 'vue'
import { metricColors, metricLabels, money, type Metric, type Trend } from './financeAnalysis'
const props=defineProps<{title:string;rows:Trend[];metrics:Metric[];hint?:string}>()
function caption(key:Metric) {
  return ({balance:'月末应收余额',unapplied:'月末未核销'} as Partial<Record<Metric,string>>)[key]||metricLabels[key]
}
const shape=computed(()=>{
  const amounts=props.rows.flatMap(row=>props.metrics.flatMap(k=>{
    const value=row[k]
    return value!=null && Number.isFinite(Number(value))?[Number(value)]:[]
  }))
  const lo=Math.min(0,...amounts), hi=Math.max(0,...amounts)
  const span=hi-lo || 1
  const zero=110*hi/span
  const missing=props.rows.some(row=>props.metrics.some(k=>row[k]==null||!Number.isFinite(Number(row[k]))))
  const note=!amounts.length?'当前月份的金额待核对。':hi===0&&lo===0?
    (missing?'已确认金额均为 0，部分月份待核。':'所选期间各月金额均为 0。'):''
  return {zero,lo,hi,span,note}
})
const scale=(val:number)=>Math.abs(val)*110/shape.value.span
const axis=new Intl.NumberFormat('zh-CN',{maximumFractionDigits:2,notation:'compact'})
function coordinates(row:Trend,key:Metric){
  const raw=row[key]
  if(raw==null||!Number.isFinite(Number(raw)))return null
  const val=Number(raw),height=scale(val)
  return {height,top:val>0?shape.value.zero-height:shape.value.zero}
}
</script>
<template>
  <section class="trend" :aria-label="title">
    <header><h2>{{title}}</h2><ul class="legend"><li v-for="k in metrics" :key="k"><i :style="{'--series':metricColors[k]}"></i>{{caption(k)}}</li></ul></header>
    <p v-if="hint">{{hint}}</p>
    <p v-if="shape.note" class="chart-state">{{shape.note}}</p>
    <div v-else class="chart-body">
      <div class="axis" aria-hidden="true"><span>{{axis.format(shape.hi)}} 元</span><span>{{axis.format(shape.lo)}}</span></div>
      <div class="chart-scroll" role="group" :aria-label="title+'，单位元'">
      <div class="plot" :style="{minWidth:'calc(var(--space-10) * '+rows.length+')'}">
        <div v-for="row in rows" :key="row.period_month" class="period">
          <svg viewBox="0 -2 100 114" preserveAspectRatio="none" role="img" :aria-label="row.period_month+' '+metrics.map(k=>caption(k)+' '+money(row[k])).join('，')">
            <line x1="0" x2="100" :y1="shape.zero" :y2="shape.zero"/>
            <template v-for="(k,i) in metrics" :key="k">
              <rect v-if="coordinates(row,k)" :x="16+68*i/metrics.length" :y="coordinates(row,k)!.top"
                :width="56/metrics.length" :height="coordinates(row,k)!.height" :fill="metricColors[k]">
                <title>{{row.period_month}} {{caption(k)}} {{money(row[k])}} 元</title>
              </rect>
            </template>
          </svg>
          <span>{{row.period_month}}</span>
        </div>
      </div>
      </div>
    </div>
    <details><summary>查看逐月金额</summary><div class="scroll"><table><thead><tr><th>月份</th><th v-for="k in metrics" :key="k">{{caption(k)}}（元）</th></tr></thead>
      <tbody><tr v-for="r in rows" :key="r.period_month"><td>{{r.period_month}}</td><td v-for="k in metrics" :key="k">{{money(r[k])}}</td></tr></tbody></table></div>
    </details>
  </section>
</template>
<style scoped>
.trend{display:grid;gap:var(--space-3);min-width:0;align-content:start}
header,.legend{display:flex;align-items:center;justify-content:space-between;flex-wrap:wrap;gap:var(--space-2)}
h2{font-size:var(--el-font-size-medium);font-weight:var(--fw-medium);margin:0}
ul,p{margin:0;padding:0}p{color:var(--muted);font-size:var(--el-font-size-small)}
.legend{justify-content:start;list-style:none;font-size:var(--el-font-size-extra-small);gap:var(--space-3)}
.legend li{display:inline-flex;align-items:center;gap:var(--space-1)}
.legend i{background:var(--series);height:var(--space-2);width:var(--space-2);border-radius:var(--radius-bar)}
.chart-body{display:grid;grid-template-columns:max-content minmax(0,1fr);gap:var(--space-2)}
.chart-state{display:grid;place-items:center;min-height:calc(var(--space-10)*3.5);background:var(--el-fill-color-lighter)}
.axis{height:calc(var(--space-10)*3.5);display:flex;flex-direction:column;justify-content:space-between;font:var(--el-font-size-extra-small)/var(--line-height-none) var(--el-font-family-number);color:var(--muted)}
.chart-scroll,.scroll{max-width:100%;overflow:auto}
.plot{display:flex;gap:0}.period{flex:1;min-width:0;text-align:center}
.period svg{display:block;width:100%;height:calc(var(--space-10)*3.5)}
line{stroke:var(--chart-axis-domain);vector-effect:non-scaling-stroke}
.period span,details{font-size:var(--el-font-size-extra-small);color:var(--muted)}
summary{cursor:pointer;color:var(--primary)}table{width:100%;border-collapse:collapse}
th,td{padding:var(--space-2);text-align:right;font-family:var(--el-font-family-number);border-bottom:1px solid var(--line)}
th:first-child,td:first-child{text-align:left}
</style>
