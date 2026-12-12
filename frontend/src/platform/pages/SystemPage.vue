<script setup lang="ts">
/** 系统首页直接展示获准功能，按日常工作顺序分组。 */
import { computed, defineAsyncComponent } from 'vue'
import { useRoute } from 'vue-router'
import { financeReportLink } from '../financeReportLink'
import { monthlyWorkspace, systemGroups, systems } from '../resourceMenus'
import { session } from '../session'
import UiIcon from '../../shared/UiIcon.vue'
const FinanceAnalysis = defineAsyncComponent(() => import('./FinanceAnalysis.vue'))
const PayrollWorkspace = defineAsyncComponent(() => import('./PayrollWorkspace.vue'))
const ProjectMonthWorkspace = defineAsyncComponent(() => import('./ProjectMonthWorkspace.vue'))
const TodayWork = defineAsyncComponent(() => import('./TodayWork.vue'))
const props = defineProps<{ systemKey: string }>()
const route = useRoute()
const area = computed(() => systems.find(s => s.key === props.systemKey)!)
const groups = computed(() => systemGroups(props.systemKey))
const showAmounts = computed(() => props.systemKey === 'finance'
  && session.menus.some(menu => menu.code === 'finance.reconciliation.menu.list'))
const workspace = computed(() => monthlyWorkspace(props.systemKey))
</script>
<template>
  <header v-if="workspace?.path!=='/pm'" class="page-heading"><h1>{{ area.name }}</h1></header>
  <nav v-if="systemKey==='finance' && groups.some(g=>g.links.some(l=>['/finance/payment-queue','/finance/cash-days'].includes(l.path)))" class="daily-shortcuts" aria-label="当日资金办理">
    <router-link v-if="session.menus.some(m=>m.code==='finance.payment_queue.menu.list')" to="/finance/payment-queue">今日待付</router-link>
    <router-link v-if="session.menus.some(m=>m.code==='finance.cash_day.menu.list')" to="/finance/cash-days">日终资金核对</router-link>
  </nav>
  <FinanceAnalysis v-if="showAmounts" class="finance-overview" kind="overview" />
  <PayrollWorkspace v-if="workspace?.path==='/hr'" />
  <ProjectMonthWorkspace v-if="workspace?.path==='/pm'" />
  <TodayWork v-if="systemKey==='pm'" />
  <component :is="workspace ? 'details' : 'div'" :class="{'workspace-directory':workspace}">
    <summary v-if="workspace">全部{{ area.name }}功能</summary>
    <div class="system-directory">
      <section v-for="group in groups" :key="group.name" class="panel workflow" :aria-label="group.name">
        <h2>{{ group.name }}<small class="desktop-only">{{ group.links.length }}</small></h2>
        <router-link v-for="entry in group.links" :key="entry.path" :to="financeReportLink(route,entry.path)">
          {{ entry.name }}<UiIcon name="chevron" />
        </router-link>
      </section>
    </div>
  </component>
</template>
<style scoped>.daily-shortcuts{display:flex;gap:var(--space-4);margin-bottom:var(--space-3)}.daily-shortcuts a{color:var(--primary)}</style>
<style scoped>
.finance-overview {margin-bottom:var(--space-6)}
.workspace-directory {margin-top:var(--space-6)}
.workspace-directory > summary {width:fit-content;cursor:pointer;color:var(--primary);padding:var(--space-2) 0}
.workspace-directory[open] > summary {margin-bottom:var(--space-3)}
.system-directory {display:grid;grid-template-columns:repeat(auto-fit,minmax(min(100%, 288px),1fr));gap:16px}
.workflow {padding:16px}
.workflow h2 {font-size:17px;margin:0 0 8px;padding:0 8px 12px;border-bottom:1px solid var(--line)}
.workflow a {display:flex;align-items:center;justify-content:space-between;gap:8px;min-height:44px;padding:8px;color:var(--ink);border-radius:8px}
.workflow a:hover,.workflow a:focus-visible {background:var(--primary-soft);color:var(--primary)}
.workflow .ui-icon {width:16px;color:var(--muted)}
</style>
