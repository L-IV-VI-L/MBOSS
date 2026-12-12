<script setup lang="ts">
/** 工作台入口和卡片中的业务名称随服务端菜单刷新。 */
import { computed, onMounted, ref } from 'vue'
import { errorMessage, request } from '../api'
import { session } from '../session'
import UiIcon from '../../shared/UiIcon.vue'
import DutyShortcut from './DutyShortcut.vue'
import TodayWork from './TodayWork.vue'
import { systemGroups, visibleSystems, workbenchTasks } from '../resourceMenus'
const health = ref('正在检查…'), error = ref('')
const entries = computed(() => visibleSystems().map(area => {
  const groups = systemGroups(area.key)
  return {
    ...area, groups: groups.map(group => group.name).join(' · '),
    count: groups.reduce((sum, group) => sum + group.links.length, 0),
  }
}))
const tasks = computed(workbenchTasks)
onMounted(async () => {
  try { const data = await request<{ status: string }>('/api/infra/health/'); health.value = data.status === 'ok' ? '服务在线' : '状态未知' }
  catch (reason) { health.value = '连接异常'; error.value = errorMessage(reason) }
})
</script>
<template>
  <div class="page-heading"><div><h1>工作台</h1></div><div class="health-pill" role="status"><span class="status-dot" :class="{ offline: health !== '服务在线' }"></span>{{ health }}</div></div>
  <a-alert v-if="error" :message="error" type="warning" class="form-alert" />
  <TodayWork />
  <DutyShortcut />
  <section v-if="tasks.length" class="home-work" aria-labelledby="work-heading">
    <div class="section-heading"><h2 id="work-heading">常用功能</h2></div>
    <div class="home-work-list" :data-count="tasks.length">
      <router-link v-for="task in tasks" :key="task.path" :to="task.path" class="home-task" :data-area="task.system">
        <span class="quick-icon" :class="task.icon"><UiIcon :name="task.icon" /></span>
        <div><small>{{ task.area }}</small><strong>{{ task.name }}</strong></div><UiIcon name="chevron" />
      </router-link>
    </div>
  </section>
  <div class="home-columns">
    <section aria-labelledby="system-heading"><div class="section-heading"><h2 id="system-heading">我的系统</h2>
      <router-link to="/password" class="desktop-only home-password"><UiIcon name="lock" />修改登录密码</router-link>
    </div>
      <div v-if="entries.length" class="quick-grid">
        <router-link v-for="entry in entries" :key="entry.key" :to="entry.path" class="quick-card" :data-area="entry.key">
          <span class="quick-icon" :class="entry.icon"><UiIcon :name="entry.icon" /></span>
          <div><h3>{{ entry.name }}<small class="desktop-only">{{ entry.count }} 项功能</small></h3><p>{{ entry.groups }}</p></div><UiIcon name="arrow" />
        </router-link>
      </div><div v-else class="panel business-empty">暂无可用业务入口。开通后将在这里显示。</div>
    </section>
    <aside class="home-aside"><section class="panel identity-panel"><h2>当前账号</h2><div class="identity-summary"><span class="avatar">{{ (session.user?.display_name || session.user?.username || 'M').slice(0, 1) }}</span><div><strong>{{ session.user?.display_name || session.user?.username }}</strong><p>{{ session.user?.username }}</p></div></div><router-link to="/password" class="text-link"><UiIcon name="lock" />修改登录密码<UiIcon name="chevron" /></router-link></section></aside>
  </div>
</template>
<style scoped>
.home-work { padding:var(--space-4); background:var(--surface); border:1px solid var(--line); border-radius:var(--radius-card); }
.home-work .section-heading { margin:0 0 var(--space-2); }
.home-work-list .home-task { padding:var(--space-2); border:0; border-radius:var(--radius-md); min-height:var(--el-component-size-large); }
.home-work-list .home-task:hover, .home-work-list .home-task:focus-visible { background:var(--primary-soft); }
.home-columns .quick-card { align-items:flex-start; }
</style>
