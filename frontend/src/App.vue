<script setup lang="ts">
/** 全局中文组件配置；失效事件清空身份，返回页面时重新读取后端能力。 */
import { onMounted, onUnmounted } from 'vue'
import zhCN from 'ant-design-vue/es/locale/zh_CN'
import { useWorkspaceTheme } from './shared/theme'
import { systemLinks } from './platform/resourceMenus'
import { router } from './platform/router'
import { clearSession, refreshSession, session } from './platform/session'
import { temporaryFailure } from './platform/refresh'

const mbossTheme = useWorkspaceTheme()

function expired() {
  // 匿名首次加载的 401 由路由守卫处理，不能再次导航登录页造成请求循环。
  if (!session.user) return
  clearSession(); void router.replace('/login')
}
async function revalidate() {
  if (!session.user || document.visibilityState !== 'visible') return
  try {
    await refreshSession()
    if (!session.user) await router.replace('/login')
    else if (session.user.must_change_password) await router.replace('/password')
    else if (typeof router.currentRoute.value.meta.system === 'string' && !systemLinks(router.currentRoute.value.meta.system).length) await router.replace('/')
    else if (router.currentRoute.value.meta.control && !session.platformControl) await router.replace('/')
    else if (router.currentRoute.value.meta.menu && !session.menus.some(menu => menu.code === router.currentRoute.value.meta.menu)) await router.replace('/')
  } catch (error) {
    if (!session.user || !temporaryFailure(error)) await router.replace('/unavailable')
  }
}
onMounted(() => {
  window.addEventListener('mboss:unauthorized', expired)
  window.addEventListener('mboss:forbidden', revalidate)
  window.addEventListener('focus', revalidate)
  window.addEventListener('online', revalidate)
  document.addEventListener('visibilitychange', revalidate)
})
onUnmounted(() => {
  window.removeEventListener('mboss:unauthorized', expired)
  window.removeEventListener('mboss:forbidden', revalidate)
  window.removeEventListener('focus', revalidate)
  window.removeEventListener('online', revalidate)
  document.removeEventListener('visibilitychange', revalidate)
})
</script>

<template>
  <a-config-provider :locale="zhCN" :auto-insert-space-in-button="false" :theme="mbossTheme">
    <router-view :key="session.user?.id ?? 'guest'" />
  </a-config-provider>
</template>
