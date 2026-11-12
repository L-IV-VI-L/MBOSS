<script setup lang="ts">
/** 工作台只展示真实身份、服务状态和当前菜单，不制造业务数据或权限推断。 */
import { onMounted, ref } from 'vue'
import { errorMessage, request } from '../api'
import { session } from '../session'
import UiIcon from '../../shared/UiIcon.vue'
import { resourceMenus } from '../resourceMenus'
const health = ref('正在检查…'), error = ref('')
async function check() {
  try { const data = await request<{ status: string }>('/api/infra/health/'); health.value = data.status === 'ok' ? '服务在线' : '状态未知' }
  catch (reason) { health.value = '连接异常'; error.value = errorMessage(reason) }
}
onMounted(check)
const entries = [{ path: '/accounts', title: '账号管理', description: '创建账号、维护身份与登录状态', icon: 'accounts' }, { path: '/roles', title: '角色与权限', description: '配置角色、访问授权与管理委派', icon: 'roles' }, { path: '/departments', title: '部门管理', description: '维护部门信息与组织归属', icon: 'departments' }, { path: '/modules', title: '模块管理', description: '查看已接入模块，管理启停状态', icon: 'modules' }]
</script>
<template>
  <div class="page-heading"><div><h1>你好，{{ session.user?.display_name || session.user?.username }}</h1><p>欢迎回到工作台，开始今天的管理工作。</p></div><div class="health-pill" role="status"><span class="status-dot" :class="{ offline: health !== '服务在线' }"></span>{{ health }}</div></div>
  <a-alert v-if="error" :message="error" type="warning" class="form-alert" />
  <section class="welcome-banner"><div><span class="banner-kicker">你的团队，一个工作空间</span><h2>管理有条理，工作更从容。</h2><p>让账号、组织和权限各归其位。</p><router-link v-if="session.platformControl" to="/accounts" class="banner-link">管理团队账号 <UiIcon name="arrow" /></router-link><router-link v-else to="/password" class="banner-link">管理账号安全 <UiIcon name="arrow" /></router-link></div><div class="workspace-art" aria-hidden="true"><div class="art-core">M</div><span class="art-node node-a"><UiIcon name="accounts" /></span><span class="art-node node-b"><UiIcon name="roles" /></span><span class="art-node node-c"><UiIcon name="departments" /></span></div></section>
  <div class="home-columns">
    <div>
      <section v-if="session.platformControl" aria-labelledby="management-heading"><div class="section-heading"><h2 id="management-heading">平台管理</h2><span>常用入口</span></div><div class="quick-grid"><router-link v-for="entry in entries" :key="entry.path" :to="entry.path" class="quick-card"><span class="quick-icon" :class="entry.icon"><UiIcon :name="entry.icon" /></span><div><h3>{{ entry.title }}</h3><p>{{ entry.description }}</p></div><UiIcon name="arrow" /></router-link></div></section>
      <section class="panel business-panel"><div class="section-heading"><h2>我的业务入口</h2><span class="count-badge">{{ session.menus.length }} 个菜单</span></div><div v-if="!session.menus.length" class="business-empty"><span class="empty-icon"><UiIcon name="modules" /></span><div><h3>业务空间，等待开启</h3><p>暂无可用业务入口。开通后将在这里显示。</p></div></div>
        <ul v-else class="menu-list"><li v-for="menu in session.menus" :key="menu.code"><router-link v-if="resourceMenus.some(entry => entry.code === menu.code)" :to="resourceMenus.find(entry => entry.code === menu.code)!.path" class="text-link">{{ menu.name }}<UiIcon name="arrow" /></router-link><template v-else><strong>{{ menu.name }}</strong><span class="muted">对应页面尚未接入</span></template></li></ul>
      </section>
    </div>
    <aside class="home-aside">
      <section class="panel identity-panel"><h2>当前账号</h2><div class="identity-summary"><span class="avatar">{{ (session.user?.display_name || session.user?.username || 'M').slice(0, 1) }}</span><div><strong>{{ session.user?.display_name || session.user?.username }}</strong><p>{{ session.user?.username }}</p></div></div><dl><div><dt>管理入口</dt><dd>{{ session.platformControl ? '平台管理' : '个人工作台' }}</dd></div><div><dt>账号状态</dt><dd>已登录</dd></div></dl><router-link to="/password" class="text-link"><UiIcon name="lock" />修改登录密码<UiIcon name="chevron" /></router-link></section>
      <section class="workspace-note"><UiIcon name="roles" /><div><h3>恰当的权限，清晰的分工</h3><p>管理入口和业务访问分别授权。如需新的业务入口，请联系平台管理员。</p></div></section>
    </aside>
  </div>
</template>
