<script setup lang="ts">
/** 用原确认金额做可读标签，浏览器数值仅用于绘制条形比例。 */
import { computed, ref, watch } from 'vue'
import { Pagination } from 'ant-design-vue'
import { gmvStatus, type GmvValue } from './project-gmv'
import { formatDecimal } from '../shared/decimal'

const props = withDefaults(defineProps<{ title: string; items: (GmvValue & { key: string | number; label: string })[]; pageSize?: number }>(), {pageSize:12})
const bars = computed(() => {
  const max = Math.max(0, ...props.items.map(item => Math.abs(Number(item.gmv))))
  return props.items.map(item => {
    const amount = Number(item.gmv)
    return {
      ...item, width: max ? Math.abs(amount) / max * 100 : 0,
      negative: amount < 0, text: item.gmv === null ? gmvStatus[item.gmv_status] : `${formatDecimal(item.gmv)} 元`,
    }
  })
})
const hasNegative = computed(() => bars.value.some(item => item.negative))
const currentPage = ref(1)
const shown = computed(() => bars.value.slice((currentPage.value - 1) * props.pageSize, currentPage.value * props.pageSize))
watch(() => props.items, () => { currentPage.value = 1 })
</script>

<template>
  <section class="business-panel gmv-chart" :aria-label="title">
    <h2>{{ title }}</h2>
    <ul class="gmv-bars" :class="{ 'gmv-signed': hasNegative }">
      <li v-for="item in shown" :key="item.key">
        <span class="gmv-label">{{ item.label }}</span>
        <span class="gmv-track" aria-hidden="true">
          <span v-if="item.gmv !== null" class="gmv-bar" :class="{ negative: item.negative, zero: item.width === 0 }"
            :style="{ '--bar-width': item.width + '%' }" />
        </span>
        <span class="gmv-value" :class="{ muted: item.gmv === null }">{{ item.text }}</span>
      </li>
    </ul>
    <Pagination v-if="bars.length > pageSize" v-model:current="currentPage" :total="bars.length" :page-size="pageSize"
      :show-size-changer="false" size="small" class="gmv-chart-pages" />
  </section>
</template>

<style scoped>
.gmv-chart h2 { margin-bottom: 12px; }
.gmv-bars { margin: 0; padding: 0; list-style: none; }
.gmv-bars li {
  display: grid; grid-template-columns: minmax(120px, 1fr) minmax(80px, 3fr) minmax(140px, 1fr);
  align-items: center; gap: 8px 16px; padding-block: 8px; border-top: 1px solid var(--line);
}
.gmv-label, .gmv-value { overflow-wrap: anywhere; }
.gmv-value { text-align: end; font-variant-numeric: tabular-nums; }
.gmv-track { position: relative; height: 8px; border-radius: 4px; background: var(--canvas); }
.gmv-bar { position: absolute; inset-block: 0; inset-inline-start: 0; width: var(--bar-width); border-radius: 4px; background: var(--primary); }
.gmv-bar.zero { width: 2px; }
.gmv-signed .gmv-bar { inset-inline-start: 50%; width: calc(var(--bar-width) / 2); }
.gmv-signed .gmv-bar.negative { inset-inline: auto 50%; background: var(--muted); }
.gmv-signed .gmv-bar.zero { width: 2px; }
.gmv-chart-pages { margin-top: 12px; }
@media (max-width: 600px) {
  .gmv-bars li { grid-template-columns: minmax(0, 1fr) auto; }
  .gmv-track { grid-column: 1 / -1; grid-row: 2; }
}
</style>
