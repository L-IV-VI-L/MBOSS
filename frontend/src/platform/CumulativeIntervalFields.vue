<script setup lang="ts">
/** 只渲染本次动作可写的读数；原区间的累计序列与起点在更正时锁定。 */
import { formatDateTime } from '../shared/dateTime'

type Pair = { opening: string; closing: string }
type Draft = { series: string; since: string; gmv: Pair; ad_spend: Pair }
const draft = defineModel<Draft>({ required: true })
defineProps<{ fields: string[]; disabled: boolean; revision: boolean }>()
const amounts = [{ key: 'gmv', name: '成交金额' }, { key: 'ad_spend', name: '投放金额' }] as const
</script>
<template>
  <fieldset :disabled="disabled" class="cumulative-form">
    <legend>平台累计读数</legend>
    <label>累计序列<input v-model.trim="draft.series" required maxlength="128" :disabled="revision" placeholder="平台账号或报表序列" /></label>
    <label>累计起点（北京时间）
      <input v-if="revision" :value="formatDateTime(draft.since)" disabled />
      <input v-else v-model="draft.since" required type="datetime-local" step="1" />
    </label>
    <template v-for="amount in amounts" :key="amount.key">
      <template v-if="fields.includes(amount.key)">
        <label>{{amount.name}}期初（元）<input v-model.trim="draft[amount.key].opening" inputmode="decimal" /></label>
        <label>{{amount.name}}期末（元）<input v-model.trim="draft[amount.key].closing" inputmode="decimal" /></label>
      </template>
    </template>
  </fieldset>
</template>
<style scoped>
.cumulative-form { display:grid; grid-template-columns:repeat(auto-fit,minmax(min(100%,200px),1fr)); gap:12px; border:0; padding:0; margin:0 0 16px }
legend { margin:0 0 8px; font-weight:600 } label { display:grid; gap:4px }
input { min-width:0; width:100%; padding:5px 9px; font:inherit; border:1px solid var(--line); border-radius:6px }
input:focus-visible { outline:2px solid var(--primary); outline-offset:1px }
</style>
