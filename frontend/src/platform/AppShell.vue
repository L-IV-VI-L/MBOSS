<script setup lang="ts">
/** 导航使用当前后端入口能力，业务菜单不推导管理权限。 */
import { ref } from 'vue'
import { useRoute, useRouter } from 'vue-router'
import { errorMessage } from './api'
import { logout, session } from './session'
import UiIcon from '../shared/UiIcon.vue'
import { resourceMenus } from './resourceMenus'

const route = useRoute()
const router = useRouter()
const leaving = ref(false)
const error = ref('')
const links = [{ path: '/accounts', text: '账号管理', icon: 'accounts' }, { path: '/roles', text: '角色与权限', icon: 'roles' }, { path: '/departments', text: '部门管理', icon: 'departments' }, { path: '/modules', text: '模块管理', icon: 'modules' }]
async function leave() {
  leaving.value = true
  try { await logout(); await router.replace('/login') } catch (reason) { error.value = errorMessage(reason) }
  finally { leaving.value = false }
}
</script>

<template>
  <div class="app-frame">
    <a class="skip-link" href="#main-content">跳到主要内容</a>
    <aside class="sidebar">
      <router-link class="brand" to="/"><span class="brand-icon" aria-hidden="true">M</span><span translate="no">MBOSS<small>企业管理工作台</small></span></router-link>
      <nav aria-label="主导航">
        <div class="nav-caption">工作空间</div>
        <router-link class="nav-link" :class="{ active: route.path === '/' }" to="/"><UiIcon name="home" />工作台</router-link>
        <template v-if="session.platformControl && !session.user?.must_change_password">
          <div class="nav-caption">平台管理</div>
          <router-link v-for="link in links" :key="link.path" class="nav-link" :class="{ active: route.path === link.path }" :to="link.path"><UiIcon :name="link.icon" />{{ link.text }}</router-link>
        </template>
        <template v-if="resourceMenus.some(entry => session.menus.some(menu => menu.code === entry.code))">
          <div class="nav-caption">授权功能</div>
          <template v-for="entry in resourceMenus" :key="entry.code"><router-link v-if="session.menus.some(menu => menu.code === entry.code)" :to="entry.path" class="nav-link" :class="{ active: route.path === entry.path || route.path.startsWith(entry.path + '/') }"><UiIcon :name="entry.icon" />{{ entry.name }}</router-link></template>
        </template>
        <div class="nav-caption">个人设置</div>
        <router-link to="/password" class="nav-link" :class="{ active: route.path === '/password' }"><UiIcon name="lock" />修改密码</router-link>
      </nav>
      <div class="sidebar-footer"><span class="sidebar-footer-mark">M</span><div>让日常管理井然有序<small>MBOSS · v0.1.0</small></div></div>
    </aside>
    <div class="workspace">
      <header class="topbar">
        <div class="breadcrumbs">工作空间 <UiIcon name="chevron" /><strong>{{ route.meta.title }}</strong></div>
        <div class="account-bar"><span class="avatar">{{ (session.user?.display_name || session.user?.username || 'M').slice(0, 1).toUpperCase() }}</span><span>{{ session.user?.display_name || session.user?.username }}</span><a-button size="small" :loading="leaving" @click="leave">退出登录</a-button></div>
      </header>
      <main id="main-content" class="main-content" tabindex="-1">
        <a-alert v-if="error" :message="error" type="error" show-icon closable @close="error = ''" />
        <router-view />
      </main>
      <footer class="workspace-footer">MBOSS · 让日常管理井然有序 <span>企业业务支撑平台</span></footer>
    </div>
  </div>
</template>
