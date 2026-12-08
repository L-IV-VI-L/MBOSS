<script setup lang="ts">
/** 系统首页直接展示获准功能，按日常工作顺序分组。 */
import { computed, defineAsyncComponent } from 'vue'
import { systemGroups, systems } from '../resourceMenus'
import { session } from '../session'
import UiIcon from '../../shared/UiIcon.vue'
const FinanceAnalysis = defineAsyncComponent(() => import('./FinanceAnalysis.vue'))
const props = defineProps<{ systemKey: string }>()
const area = computed(() => systems.find(s => s.key === props.systemKey)!)
const groups = computed(() => systemGroups(props.systemKey))
const showAmounts = computed(() => props.systemKey === 'finance'
  && session.menus.some(menu => menu.code === 'finance.reconciliation.menu.list'))
</script>
<template>
  <header class="page-heading"><h1>{{ area.name }}</h1></header>
  <FinanceAnalysis v-if="showAmounts" class="finance-overview" kind="overview" />
  <div class="system-directory">
    <section v-for="group in groups" :key="group.name" class="panel workflow" :aria-label="group.name">
      <h2>{{ group.name }}</h2>
      <router-link v-for="entry in group.links" :key="entry.path" :to="entry.path">
        {{ entry.name }}<UiIcon name="chevron" />
      </router-link>
    </section>
  </div>
</template>
<style scoped>
.finance-overview {margin-bottom:var(--space-6)}
.system-directory {display:grid;grid-template-columns:repeat(auto-fit,minmax(min(100%, 288px),1fr));gap:16px}
.workflow {padding:16px}
.workflow h2 {font-size:17px;margin:0 0 8px;padding:0 8px 12px;border-bottom:1px solid var(--line)}
.workflow a {display:flex;align-items:center;justify-content:space-between;gap:8px;min-height:44px;padding:8px;color:var(--ink);border-radius:8px}
.workflow a:hover,.workflow a:focus-visible {background:var(--primary-soft);color:var(--primary)}
.workflow .ui-icon {width:16px;color:var(--muted)}
</style>
