<script setup lang="ts">
/** 导航复用平台工作区样式，页面在独立的隔离预览入口中运行。 */
import { computed, defineAsyncComponent, nextTick, onMounted, onUnmounted, ref, shallowRef } from 'vue'
import zhCN from 'ant-design-vue/es/locale/zh_CN'
import UiIcon from '../shared/UiIcon.vue'
import { useWorkspaceTheme } from '../shared/theme'
import './records.css'

const sections = [
  { id: 'projects', name: '项目管理', icon: 'modules', component: defineAsyncComponent(() => import('./ProjectsPage.vue')) },
  { id: 'schedule', name: '计划排班', icon: 'departments', component: defineAsyncComponent(() => import('./SchedulePage.vue')) },
  { id: 'operating', name: '实播与经营', icon: 'home', component: defineAsyncComponent(() => import('./OperatingPage.vue')) },
  { id: 'monthly-metrics', name: '月度经营', icon: 'check', component: defineAsyncComponent(() => import('./MonthlyMetricsPage.vue')) },
  { id: 'finance-sources', name: '财务来源与违规', icon: 'roles', component: defineAsyncComponent(() => import('./FinanceSourcesPage.vue')) },
  { id: 'receivables', name: '正式应收', icon: 'modules', component: defineAsyncComponent(() => import('./ReceivablesPage.vue')) },
  { id: 'reimbursements', name: '费用报销', icon: 'roles', component: defineAsyncComponent(() => import('./ReimbursementsPage.vue')) },
  { id: 'project-lifecycle', name: '项目维护', icon: 'departments', component: defineAsyncComponent(() => import('./ProjectLifecyclePage.vue')) },
  { id: 'month-results', name: '月度经营结果', icon: 'check', component: defineAsyncComponent(() => import('./MonthResultPage.vue')) },
  { id: 'project-overview', name: '经营看板', icon: 'home', component: defineAsyncComponent(() => import('./ProjectOverviewPage.vue')) },
  { id: 'labor-allocations', name: '人工成本分摊', icon: 'roles', component: defineAsyncComponent(() => import('./LaborAllocationPage.vue')) },
  { id: 'project-catalog', name: '客户与直播间', icon: 'departments', component: defineAsyncComponent(() => import('./ProjectCatalogPage.vue')) },
  { id: 'roster', name: '人力资源', icon: 'accounts', component: defineAsyncComponent(() => import('./RosterPage.vue')) },
  { id: 'attendance', name: '月度出勤', icon: 'check', component: defineAsyncComponent(() => import('./AttendancePage.vue')) },
  { id: 'hr-achievement', name: '业绩来源查询', icon: 'modules', component: defineAsyncComponent(() => import('./HrAchievementPage.vue')) },
  { id: 'performance', name: '绩效输入', icon: 'roles', component: defineAsyncComponent(() => import('./PerformancePage.vue')) },
  { id: 'special-events', name: '专项事实', icon: 'modules', component: defineAsyncComponent(() => import('./SpecialEventPage.vue')) },
  { id: 'performance-results', name: '绩效结果', icon: 'check', component: defineAsyncComponent(() => import('./PerformanceResultsPage.vue')) },
  { id: 'payroll-inputs', name: '工资与社保输入', icon: 'accounts', component: defineAsyncComponent(() => import('./PayrollInputsPage.vue')) },
  { id: 'payroll', name: '工资核算', icon: 'roles', component: defineAsyncComponent(() => import('./PayrollPage.vue')) },
  { id: 'employee-costs', name: '人员成本', icon: 'modules', component: defineAsyncComponent(() => import('./EmployeeCostPage.vue')) },
] as const
const hrStart = sections.findIndex(entry => entry.id === 'roster')
const groups = [
  { id: 'project-navigation', area: 'pm', label: '项目运营', icon: 'modules', entries: sections.slice(0, hrStart) },
  { id: 'hr-navigation', area: 'hr', label: '人事管理', icon: 'accounts', entries: sections.slice(hrStart) },
]
const sectionFromHash = () => sections.find(entry => location.hash === `#/${entry.id}`)
const section = shallowRef(sectionFromHash() ?? sections[0])
const activeGroup = computed(() => groups.find(group => group.entries.includes(section.value))!)
const expanded = ref<Record<string, boolean>>({ [activeGroup.value.id]: true })
const content = ref<HTMLElement | null>(null)
const currentPage = ref<{ confirmLeave?: () => boolean } | null>(null)

function toggleGroup(id: string) {
  expanded.value[id] = !expanded.value[id]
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
  expanded.value[activeGroup.value.id] = true
  void nextTick(focusContent)
}
onMounted(() => window.addEventListener('hashchange', selectSection))
onUnmounted(() => window.removeEventListener('hashchange', selectSection))
const mbossTheme = useWorkspaceTheme()
</script>

<template>
  <a-config-provider :locale="zhCN" :auto-insert-space-in-button="false" :theme="mbossTheme">
    <div class="app-frame business-preview">
      <a class="skip-link" href="#main-content" @click.prevent="focusContent">跳到主要内容</a>
      <aside class="sidebar business-sidebar">
        <div class="brand"><span class="brand-icon" aria-hidden="true">M</span><span translate="no">MBOSS</span></div>
        <div class="business-nav">
          <div v-for="group in groups" :key="group.id" class="business-nav-group" :data-area="group.area">
            <button :id="group.id + '-label'" type="button" class="business-nav-toggle"
              :class="{ 'current-group': activeGroup.id === group.id }" :aria-controls="group.id"
              :aria-expanded="!!expanded[group.id]" @click="toggleGroup(group.id)">
              <UiIcon :name="group.icon" /><span>{{ group.label }}</span><UiIcon name="chevron" class="group-chevron" />
            </button>
            <nav v-show="expanded[group.id]" :id="group.id" class="business-nav-links" :aria-labelledby="group.id + '-label'">
              <a v-for="entry in group.entries" :key="entry.id" :href="`#/${entry.id}`" class="nav-link"
                :class="{ active: section.id === entry.id }" :aria-current="section.id === entry.id ? 'page' : undefined">
                <UiIcon :name="entry.icon" /><span>{{ entry.name }}</span>
              </a>
            </nav>
          </div>
        </div>
      </aside>
      <div class="workspace">
        <header class="topbar business-topbar">
          <div class="breadcrumbs"><span>{{ activeGroup.label }}</span><UiIcon name="chevron" /><strong>{{ section.name }}</strong></div>
          <span class="preview-status"><UiIcon name="lock" />隔离预览 · 样例数据</span>
        </header>
        <main ref="content" id="main-content" class="main-content" :data-area="activeGroup.area" tabindex="-1">
          <component :is="section.component" ref="currentPage" />
        </main>
      </div>
    </div>
  </a-config-provider>
</template>

<style scoped>
.business-preview { --business-gutter: 24px; }
.business-preview .main-content { max-width: none; padding-inline: var(--business-gutter); }
.business-sidebar { overflow-y: auto; overscroll-behavior-y: contain; }
.business-sidebar .brand { margin-bottom: 24px; }
.business-nav { display: grid; gap: 12px; }
.business-nav-group { min-width: 0; }
.business-nav-toggle {
  display: flex; align-items: center; gap: 8px; width: 100%; min-height: 40px;
  padding: 8px 12px; border: 0; border-radius: 8px;
  background: var(--canvas); color: var(--ink); font-size: 14px; font-weight: 650;
  text-align: start; cursor: pointer;
}
.business-nav-toggle:hover, .business-nav-toggle.current-group[aria-expanded="false"] {
  color: var(--primary); background: var(--primary-soft);
}
.business-nav-toggle .ui-icon { width: 18px; height: 18px; }
.business-nav-toggle .group-chevron { margin-inline-start: auto; width: 14px; height: 14px; color: var(--muted); }
.business-nav-toggle[aria-expanded="true"] .group-chevron { transform: rotate(90deg); }
.business-nav .business-nav-links {
  display: grid; gap: 2px; margin: 6px 0 0 12px; padding-inline-start: 8px;
  border-inline-start: 1px solid var(--line);
}
.business-nav .nav-link { position: relative; min-height: 40px; margin: 0; padding: 8px 12px; gap: 8px; }
.business-nav .nav-link .ui-icon { width: 18px; height: 18px; flex: 0 0 auto; }
.business-nav .nav-link span { overflow-wrap: anywhere; }
.business-nav .nav-link.active::before {
  content: ''; position: absolute; inset: 8px auto 8px 0; width: 3px;
  background: var(--primary); border-radius: 4px;
}
.business-topbar { min-height: 64px; padding-inline: var(--business-gutter); }
.business-topbar .breadcrumbs { display: flex; gap: 8px; font-size: 13px; min-width: 0; }
.business-topbar .breadcrumbs .ui-icon { flex: 0 0 auto; }
.business-topbar .breadcrumbs strong { font-weight: 650; }
.preview-status {
  display: inline-flex; align-items: center; gap: 6px; flex-shrink: 0;
  padding: 4px 8px; border: 1px solid var(--line); border-radius: 8px;
  color: var(--muted); background: var(--canvas); font-size: 12px; line-height: 1.5;
}
.preview-status .ui-icon { width: 14px; height: 14px; }
@media screen and (min-width: 761px) {
  .business-sidebar { padding: var(--space-3); }
  .business-sidebar .brand { padding-inline: var(--space-2); margin-bottom: var(--space-4); }
  .business-nav .nav-link {
    display: flex;
    align-items: center;
    border-radius: var(--radius-md);
    font-size: var(--el-font-size-base);
  }
  .business-nav .nav-link:not(.active):hover {
    color: var(--area);
    background-color: var(--web-surface-quiet);
  }
  .business-nav-group .business-nav-toggle.current-group,
  .business-nav-group .nav-link.active { background: var(--area-soft); color: var(--area); }
  .business-nav-group .nav-link.active::before { background: var(--area); }
  .business-nav-group .business-nav-toggle .ui-icon:first-child { color: var(--area); }
}
@media (max-width: 760px) {
  .business-preview { --business-gutter: 16px; }
  /* 手机导航参与页面排版，展开时将业务表单向下推，两个区域随页面一起滚动。 */
  .business-sidebar {
    position: static; width: 100%; overflow: visible;
    padding: 12px var(--business-gutter); border: 0; border-bottom: 1px solid var(--line);
  }
  .business-sidebar .brand { margin: 0 4px 12px; }
  .business-nav { gap: 8px; }
  .business-nav-toggle { min-height: 44px; }
  .business-nav .business-nav-links { grid-template-columns: repeat(2, minmax(0, 1fr)); gap: 0 4px; }
  .business-nav .nav-link { min-height: 44px; padding-inline: 8px; }
  .business-nav .nav-link .ui-icon { width: 16px; height: 16px; }
  .business-topbar { min-height: 0; padding-block: 8px; gap: 8px; }
  .business-topbar .breadcrumbs { flex-wrap: wrap; gap: 4px; }
}
</style>
