<script setup lang="ts">
/** 工资行对应已确认的手工绩效调整；源字段由服务端按调整单权限裁剪。 */
import { adjustmentLabels, display, labels } from './businessResources'
type Source = {line_no:number; id:number} & Record<string, string|number|null>
defineProps<{sources:Source[]}>()
const fields = ['business_month','period_month','original_amount','amount','reason','result_id','result_version',
  'result_kind','original_payroll_id','submitted_by','approved_by','confirmed_at']
</script>
<template>
  <section class="performance-sources" aria-label="手工绩效调整依据">
    <h3>手工绩效调整依据</h3>
    <details v-for="s in sources" :key="s.line_no">
      <summary>工资第 {{s.line_no}} 行 · 调整单 #{{s.id}}</summary>
      <dl class="source-fields">
        <template v-for="field in fields.filter(f=>Object.hasOwn(s,f))" :key="field">
          <dt>{{adjustmentLabels[field] ?? labels[field]}}</dt><dd>{{display(field,s[field])}}</dd>
        </template>
      </dl>
    </details>
  </section>
</template>
<style scoped>
.performance-sources{margin:20px 0;min-inline-size:0}
h3{margin:0 0 8px}
details{border-bottom:1px solid var(--line)}
summary{padding:12px 0;line-height:20px;cursor:pointer;overflow-wrap:anywhere}
.source-fields{display:grid;grid-template-columns:minmax(7rem,34%) minmax(0,1fr);gap:8px 16px;margin:0;padding:4px 0 16px;line-height:1.55}
dt{color:var(--muted)}
dd{margin:0;overflow-wrap:anywhere;font-variant-numeric:tabular-nums}
</style>
