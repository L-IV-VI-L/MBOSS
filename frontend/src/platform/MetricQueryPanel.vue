<script setup lang="ts">
/** 经营月报筛选按提交生效。图形使用表格同一页已授权的行，原始金额保留六位小数。 */
import { computed, ref, watch } from 'vue'
import { formatDecimal } from '../shared/decimal'
import ProjectGmvChart from '../business/ProjectGmvChart.vue'
import type { GmvValue } from '../business/project-gmv'

const props = defineProps<{ fields: string[]; rows: Record<string,unknown>[]; loading: boolean; pageTotal?:string;
  totals?:{total_gmv?:string|null; final_gsv?:string|null}; reportCount:number }>()
const emit = defineEmits<{ apply: [values: Record<string,string>] }>()
const draft = ref<Record<string,string>>({})
const applied = ref<Record<string,string>>({})
const error = ref('')
const expanded = ref(false)
const inputs = [
  {key:'project_name',label:'项目名称',type:'search',limit:128}, {key:'department_name',label:'月报所属部门',type:'search',limit:64},
  {key:'period_month',label:'起始月份',type:'month'}, {key:'end_month',label:'结束月份',type:'month'},
]
const visible = computed(() => inputs.filter(item => props.fields.includes(item.key)))
watch(() => props.fields, fields => {
  for (const filters of [draft.value, applied.value]) {
    for (const key of Object.keys(filters)) if (!fields.includes(key)) delete filters[key]
  }
})
function search(clear = false) {
  if (clear) draft.value = {}
  error.value = ''
  const values = Object.fromEntries(Object.entries(draft.value).filter(([key,value]) => props.fields.includes(key) && value.trim())
    .map(([key,value]) => [key,value.trim()]))
  if (values.end_month && (!values.period_month || values.end_month < values.period_month)) {
    error.value = '请选择起始月份，结束月份须与起始月相同或在其之后。'
    return
  }
  applied.value = values
  emit('apply', values)
}
const chartRows = computed(() => props.rows.filter(row => Object.hasOwn(row,'total_gmv')).map(row => {
  const value = row.total_gmv
  const gmv = typeof value === 'string' && /^-?\d+(?:\.\d+)?$/.test(value) ? value : null
  const status: GmvValue['gmv_status'] = gmv !== null ? 'CONFIRMED' : value === '***' ? 'MASKED'
    : row.requires_source_review === true ? 'NEEDS_REVIEW' : 'UNAVAILABLE'
  const project = typeof row.project_name === 'string' ? row.project_name
    : typeof row.project_id === 'number' ? '项目 #' + row.project_id : '月报 #' + row.id
  const month = typeof row.period_month === 'string' ? row.period_month.slice(0,7) : ''
  return {key:String(row.id), label:[project,month].filter(Boolean).join(' · '), gmv, gmv_status:status, gmv_source:null}
}))
</script>

<template>
  <form v-if="visible.length" class="metric-filters" aria-label="项目 GMV 筛选" @submit.prevent="search()">
    <label v-for="item in visible" :key="item.key">{{ item.label }}
      <input v-model="draft[item.key]" :type="item.type" :maxlength="item.limit">
    </label>
    <a-button class="query-action" html-type="submit">查询</a-button>
    <a-button :disabled="!Object.keys(applied).length && !Object.values(draft).some(Boolean)" @click="search(true)">清除筛选</a-button>
  </form>
  <p v-if="error" role="alert">{{ error }}</p>
  <section v-if="!loading && totals && Object.keys(totals).length" class="metric-summary" aria-label="经营指标汇总">
    <header><h3>经营指标汇总</h3><span>当前条件共 {{ reportCount }} 份已确认月报</span></header>
    <dl>
      <div v-if="'total_gmv' in totals"><dt>总 GMV（元）</dt><dd>{{ formatDecimal(totals.total_gmv, {empty:'待核对'}) }}</dd>
        <small v-if="totals.total_gmv === null">部分月报缺少成交金额或实播来源待复核</small></div>
      <div v-if="'final_gsv' in totals"><dt>总 GSV（元）</dt><dd>{{ formatDecimal(totals.final_gsv, {empty:'待核对'}) }}</dd>
        <small v-if="totals.final_gsv === null">部分月报缺少最终 GSV 或确认依据</small></div>
    </dl>
  </section>
  <div v-if="!loading && chartRows.length" class="metric-chart">
    <a-button :aria-expanded="expanded" @click="expanded = !expanded">{{ expanded ? '收起 GMV 图表' : '查看 GMV 图表' }}</a-button>
    <span v-if="pageTotal !== undefined" class="gmv-subtotal">本页 GMV 小计 {{ formatDecimal(pageTotal) }} 元</span>
    <ProjectGmvChart v-if="expanded" title="本页项目月 GMV" :items="chartRows" :page-size="20" />
  </div>
</template>

<style scoped>
.metric-filters { display:flex; flex-wrap:wrap; align-items:end; gap:10px 16px; padding:0 16px 12px; }
.metric-filters label { display:grid; gap:4px; font-size:13px; min-width:0; }
.metric-filters input { width:10rem; max-width:100%; min-height:36px; border:1px solid var(--line); border-radius:6px; padding:4px 8px; background:var(--surface); color:inherit; font:inherit; }
.metric-summary { margin:0 16px 12px; padding:12px 16px; border:1px solid var(--line); border-radius:8px; }
.metric-summary header { display:flex; align-items:baseline; gap:4px 12px; flex-wrap:wrap; }
.metric-summary h3 { font-size:15px; margin:0; }
.metric-summary span,.metric-summary dt,.metric-summary small { color:var(--muted); }
.metric-summary dl { display:grid; grid-template-columns:repeat(auto-fit,minmax(min(100%,175px),1fr)); gap:12px 24px; margin:12px 0 0; }
.metric-summary dd { margin:4px 0 0; font-size:20px; font-weight:600; font-variant-numeric:tabular-nums; overflow-wrap:anywhere; }
.metric-summary small { display:block; margin-top:4px; }
.metric-chart { padding:0 16px 12px; }
@media(max-width:640px) { .metric-filters label { flex:1 1 9rem; } .metric-filters input { width:100%; } }
.gmv-subtotal { display:inline-block; margin-inline:12px; font-variant-numeric:tabular-nums; }
.metric-chart > section { margin-top: 8px; }
</style>
