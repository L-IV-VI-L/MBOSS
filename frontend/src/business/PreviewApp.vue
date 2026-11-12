<script setup lang="ts">
/** 导航复用平台工作区样式，页面在独立的隔离预览入口中运行。 */
import { defineAsyncComponent, nextTick, onMounted, onUnmounted, ref, shallowRef } from 'vue'
import zhCN from 'ant-design-vue/es/locale/zh_CN'
import UiIcon from '../shared/UiIcon.vue'
import { mbossTheme } from '../shared/theme'
import ProjectsPage from './ProjectsPage.vue'
import './records.css'

const sections = [
  { id: 'projects', name: '项目管理', icon: 'modules', component: ProjectsPage },
  { id: 'schedule', name: '计划排班', icon: 'departments', component: defineAsyncComponent(() => import('./SchedulePage.vue')) },
  { id: 'operating', name: '实播与经营', icon: 'home', component: defineAsyncComponent(() => import('./OperatingPage.vue')) },
  { id: 'monthly-metrics', name: '月度经营', icon: 'check', component: defineAsyncComponent(() => import('./MonthlyMetricsPage.vue')) },
  { id: 'finance-sources', name: '财务来源与违规', icon: 'roles', component: defineAsyncComponent(() => import('./FinanceSourcesPage.vue')) },
  { id: 'project-lifecycle', name: '项目维护', icon: 'departments', component: defineAsyncComponent(() => import('./ProjectLifecyclePage.vue')) },
  { id: 'month-results', name: '月度经营结果', icon: 'check', component: defineAsyncComponent(() => import('./MonthResultPage.vue')) },
  { id: 'project-overview', name: '经营看板', icon: 'home', component: defineAsyncComponent(() => import('./ProjectOverviewPage.vue')) },
  { id: 'labor-allocations', name: '人工成本分摊', icon: 'roles', component: defineAsyncComponent(() => import('./LaborAllocationPage.vue')) },
  { id: 'project-catalog', name: '客户与直播间', icon: 'departments', component: defineAsyncComponent(() => import('./ProjectCatalogPage.vue')) },
  { id: 'roster', name: '人力资源', icon: 'accounts', component: defineAsyncComponent(() => import('./RosterPage.vue')) },
  { id: 'attendance', name: '月度出勤', icon: 'check', component: defineAsyncComponent(() => import('./AttendancePage.vue')) },
  { id: 'performance', name: '绩效输入', icon: 'roles', component: defineAsyncComponent(() => import('./PerformancePage.vue')) },
  { id: 'special-events', name: '专项事实', icon: 'modules', component: defineAsyncComponent(() => import('./SpecialEventPage.vue')) },
  { id: 'performance-results', name: '绩效结果', icon: 'check', component: defineAsyncComponent(() => import('./PerformanceResultsPage.vue')) },
  { id: 'payroll-inputs', name: '工资与社保输入', icon: 'accounts', component: defineAsyncComponent(() => import('./PayrollInputsPage.vue')) },
  { id: 'payroll', name: '工资核算', icon: 'roles', component: defineAsyncComponent(() => import('./PayrollPage.vue')) },
  { id: 'employee-costs', name: '人员成本', icon: 'modules', component: defineAsyncComponent(() => import('./EmployeeCostPage.vue')) },
] as const
const hrStart = sections.findIndex(entry => entry.id === 'roster')
const groups = [
  { id: 'project-navigation', label: '项目运营', entries: sections.slice(0, hrStart) },
  { id: 'hr-navigation', label: '人事管理', entries: sections.slice(hrStart) },
]
const sectionFromHash = () => sections.find(entry => location.hash === `#/${entry.id}`)
const section = shallowRef(sectionFromHash() ?? sections[0])
const content = ref<HTMLElement | null>(null)
const currentPage = ref<{ confirmLeave?: () => boolean } | null>(null)

function groupLabel() {
  return groups.find(group => group.entries.includes(section.value))?.label
}

function focusContent() { content.value?.focus() }
function selectSection(event: HashChangeEvent) {
  const next = sectionFromHash() ?? (location.hash ? undefined : sections[0])
  if (!next || next.id === section.value.id) return
  if (currentPage.value?.confirmLeave?.() === false) {
    // 取消离开时还原地址，保留当前组件中的项目草稿。
    history.replaceState(history.state, '', event.oldURL)
    return
  }
  section.value = next
  void nextTick(focusContent)
}
onMounted(() => window.addEventListener('hashchange', selectSection))
onUnmounted(() => window.removeEventListener('hashchange', selectSection))
</script>

<template>
  <a-config-provider :locale="zhCN" :auto-insert-space-in-button="false" :theme="mbossTheme">
    <div class="app-frame business-preview">
      <a class="skip-link" href="#main-content" @click.prevent="focusContent">跳到主要内容</a>
      <aside class="sidebar business-sidebar">
        <div class="brand"><span class="brand-icon" aria-hidden="true">M</span><span translate="no">MBOSS</span></div>
        <div class="business-nav">
          <nav v-for="group in groups" :key="group.id" class="business-nav-group" :aria-labelledby="group.id">
            <div :id="group.id" class="business-nav-label">{{ group.label }}</div>
            <a v-for="entry in group.entries" :key="entry.id" :href="`#/${entry.id}`" class="nav-link"
               :class="{ active: section.id === entry.id }" :aria-current="section.id === entry.id ? 'page' : undefined">
              <UiIcon :name="entry.icon" /><span>{{ entry.name }}</span>
            </a>
          </nav>
        </div>
      </aside>
      <div class="workspace">
        <header class="topbar business-topbar">
          <div class="breadcrumbs"><span>{{ groupLabel() }}</span><UiIcon name="chevron" /><strong>{{ section.name }}</strong></div>
          <span class="preview-status"><UiIcon name="lock" />隔离预览 · 样例数据</span>
        </header>
        <main ref="content" id="main-content" class="main-content" tabindex="-1">
          <component :is="section.component" ref="currentPage" />
        </main>
      </div>
    </div>
  </a-config-provider>
</template>

<style scoped>
.business-sidebar .brand { margin-bottom: 28px; }
.business-nav { display: grid; gap: 20px; }
.business-nav-group { display: grid; gap: 4px; }
.business-nav-label { margin: 0 12px 4px; color: var(--muted); font-size: 12px; font-weight: 600; }
.business-nav .nav-link { position: relative; min-height: 40px; margin: 0; padding: 8px 12px; gap: 8px; }
.business-nav .nav-link .ui-icon { width: 18px; height: 18px; flex: 0 0 auto; }
.business-nav .nav-link.active::before {
  content: ''; position: absolute; inset: 8px auto 8px 0; width: 3px;
  background: var(--primary); border-radius: 4px;
}
.business-topbar { min-height: 64px; }
.business-topbar .breadcrumbs { display: flex; gap: 8px; font-size: 13px; min-width: 0; }
.business-topbar .breadcrumbs .ui-icon { flex: 0 0 auto; }
.business-topbar .breadcrumbs strong { font-weight: 650; }
.preview-status {
  display: inline-flex; align-items: center; gap: 6px; flex-shrink: 0;
  padding: 4px 8px; border: 1px solid var(--line); border-radius: 8px;
  color: var(--muted); background: var(--canvas); font-size: 12px; line-height: 1.5;
}
.preview-status .ui-icon { width: 14px; height: 14px; }
@media (max-width: 760px) {
  .business-sidebar .brand { margin: 0 4px 12px; }
  .business-nav { gap: 8px; }
  .business-nav .business-nav-group { display: flex; flex-wrap: wrap; gap: 0 4px; }
  .business-nav-label { flex-basis: 100%; margin: 0 4px; }
  .business-nav .nav-link { min-height: 44px; padding-inline: 8px; }
  .business-nav .nav-link .ui-icon { width: 16px; height: 16px; }
  .business-topbar { min-height: 0; padding: 8px 18px; gap: 8px; }
  .business-topbar .breadcrumbs { flex-wrap: wrap; gap: 4px; }
}
</style>
