<script setup lang="ts">
/** 工作台只持久化侧栏宽度偏好，入口始终从本次会话的授权清单读取。 */
import { computed, nextTick, onMounted, onUnmounted, ref, watch } from 'vue'
import { useRoute, useRouter } from 'vue-router'
import { errorMessage } from './api'
import { logout, session } from './session'
import UiIcon from '../shared/UiIcon.vue'
import WorkspaceNav from './WorkspaceNav.vue'
import FindEntry from './FindEntry.vue'
import { systemLinks, visibleSystems } from './resourceMenus'
import { financeReportLink } from './financeReportLink'
import { approvalInbox, approvalSummary, canReadReimbursements, clearApprovalCount, refreshApprovalCount } from './reimbursementApprovals'

const route = useRoute()
const router = useRouter()
const leaving = ref(false)
const error = ref('')
const activeArea = computed(() => visibleSystems().find(area =>
  route.path === area.path || systemLinks(area.key).some(link => route.path === link.path || route.path.startsWith(link.path + '/')),
))
const prefKey = 'mboss.ui.sidebar.compact'
const savedCompact = ref<boolean | null>(null)
try {
  const saved = localStorage.getItem(prefKey)
  if (saved === '1' || saved === '0') savedCompact.value = saved === '1'
} catch { /* 禁用存储时仍按当前窗口宽度布局。 */ }
const breakpoint = window.matchMedia('(max-width: 760px)')
const mobile = ref(breakpoint.matches)
// 平板分屏优先把空间留给表格，用户手动切换后沿用其选择。
const railBreakpoint = window.matchMedia('(max-width: 1100px)')
const useRail = ref(railBreakpoint.matches)
const compact = computed(() => savedCompact.value ?? useRail.value)
const navDialog = ref<HTMLDialogElement>()
const navLauncher = ref<HTMLButtonElement>()
const drawerOpen = ref(false)
const accountOpen = ref(false)
const account = ref<HTMLElement>()
const accountButton = ref<HTMLButtonElement>()
const desktopSide = ref<HTMLElement>()
const main = ref<HTMLElement>()
const displayName = computed(() => session.user?.display_name || session.user?.username || '')
let approvalTimer: number | undefined

// 登录、路由切换、窗口重新获得焦点和撤权都会通过公共会话重新读取身份。
watch([() => session.user?.id, canReadReimbursements], () => {
  clearApprovalCount()
  if (canReadReimbursements.value) void refreshApprovalCount()
}, {immediate:true})

function toggleCompact() {
  savedCompact.value = !compact.value
  try { localStorage.setItem(prefKey, compact.value ? '1' : '0') } catch { /* 仍然允许切换布局。 */ }
}
function openNavigation() {
  accountOpen.value = false
  navDialog.value?.showModal()
  drawerOpen.value = true
  navDialog.value?.querySelector<HTMLButtonElement>('[aria-label="关闭导航"]')?.focus()
}
function closeNavigation(toContent = false) {
  if (navDialog.value?.open) navDialog.value.close()
  drawerOpen.value = false
  void nextTick(() => (toContent ? main.value : navLauncher.value)?.focus({ preventScroll: true }))
}
function finishNavigation() {
  if (drawerOpen.value) closeNavigation(true)
  else if (compact.value) void nextTick(() => main.value?.focus({ preventScroll: true }))
}
function breakpointChanged() {
  const focusWasInNav = desktopSide.value?.contains(document.activeElement)
    || document.activeElement === navLauncher.value
  if (drawerOpen.value) closeNavigation(true)
  accountOpen.value = false
  mobile.value = breakpoint.matches
  if (focusWasInNav) {
    void nextTick(() => (mobile.value ? navLauncher.value : main.value)?.focus({ preventScroll: true }))
  }
}
function railChanged() { useRail.value = railBreakpoint.matches }
function dismissAccount(event: PointerEvent | FocusEvent) {
  const next = event instanceof FocusEvent ? event.relatedTarget : event.target
  if (accountOpen.value && next instanceof Node && !account.value?.contains(next)) accountOpen.value = false
}
function accountEscape(event: KeyboardEvent) {
  if (!accountOpen.value) return
  event.stopPropagation()
  accountOpen.value = false
  accountButton.value?.focus()
}
function goToPassword() {
  // 再次打开当前页不会触发路由更新，也应正确关闭账号菜单并归还焦点。
  accountOpen.value = false
  if (route.path === '/password') accountButton.value?.focus()
}
async function leave() {
  if (leaving.value) return
  leaving.value = true
  try { await logout(); await router.replace('/login') }
  catch (reason) {
    error.value = errorMessage(reason)
    accountOpen.value = false
    accountButton.value?.focus()
  } finally { leaving.value = false }
}
watch(() => route.path, () => {
  accountOpen.value = false
  if (drawerOpen.value || (compact.value && desktopSide.value?.contains(document.activeElement))) finishNavigation()
})
onMounted(() => {
  // 另一岗位完成签审后，停留在当前可见页面的经办人也能收到下一环节提醒。
  approvalTimer = window.setInterval(() => {
    if (document.visibilityState === 'visible' && canReadReimbursements.value) void refreshApprovalCount()
  }, 30000)
  breakpoint.addEventListener('change', breakpointChanged)
  railBreakpoint.addEventListener('change', railChanged)
  document.addEventListener('pointerdown', dismissAccount)
})
onUnmounted(() => {
  window.clearInterval(approvalTimer)
  clearApprovalCount()
  breakpoint.removeEventListener('change', breakpointChanged)
  railBreakpoint.removeEventListener('change', railChanged)
  document.removeEventListener('pointerdown', dismissAccount)
})
</script>

<template>
  <div class="app-frame" :data-area="activeArea?.key" :class="{ 'compact-shell': compact && !mobile }">
    <a class="skip-link" href="#main-content">跳到主要内容</a>
    <aside v-if="!mobile" ref="desktopSide" class="sidebar">
      <WorkspaceNav :compact="compact" :mobile="false" :current-system="activeArea?.key"
        @toggle-size="toggleCompact" @navigate="finishNavigation" />
    </aside>
    <dialog v-else id="mobile-navigation" ref="navDialog" class="mobile-navigation" aria-label="工作区导航"
      @cancel.prevent="closeNavigation()" @click.self="closeNavigation()">
      <WorkspaceNav :compact="false" mobile :current-system="activeArea?.key" @dismiss="closeNavigation()" @navigate="finishNavigation" />
    </dialog>
    <div class="workspace">
      <header class="topbar">
        <div class="topbar-context">
          <button v-if="mobile" ref="navLauncher" class="shell-icon" aria-label="打开导航"
            aria-haspopup="dialog" aria-controls="mobile-navigation" :aria-expanded="drawerOpen" @click="openNavigation">
            <UiIcon name="menu" />
          </button>
          <div class="breadcrumbs" aria-label="当前位置">
            <template v-if="route.path !== '/'"><router-link to="/">工作台</router-link><UiIcon name="chevron" /></template>
            <template v-if="activeArea && route.path !== activeArea.path"><router-link :to="financeReportLink(route,activeArea.path)">{{ activeArea.name }}</router-link><UiIcon name="chevron" /></template>
            <strong aria-current="page">{{ route.meta.title }}</strong>
          </div>
        </div>
        <FindEntry />
        <router-link v-if="canReadReimbursements && approvalSummary?.count" class="approval-reminder"
          :to="approvalInbox" :aria-label="'报销待办 ' + approvalSummary.count"
          :aria-current-value="route.query.pending_approval === '1' ? 'page' : 'false'">
          报销待办 <span>{{ approvalSummary.count }}</span>
        </router-link>
        <div ref="account" class="account-bar" @focusout="dismissAccount" @keydown.esc="accountEscape">
          <button ref="accountButton" type="button" class="account-trigger" aria-label="账号菜单"
            :aria-expanded="accountOpen" :aria-controls="accountOpen ? 'account-actions' : undefined"
            @click="accountOpen = !accountOpen">
            <span class="avatar" aria-hidden="true">{{ displayName.slice(0, 1).toUpperCase() }}</span>
            <span class="account-name">{{ displayName }}</span><UiIcon name="chevron" class="disclosure-chevron" />
          </button>
          <div v-if="accountOpen" id="account-actions" class="account-actions" role="group" aria-label="账号操作">
            <strong class="account-identity">{{ displayName }}</strong>
            <router-link class="action-entry" to="/password" @click="goToPassword"><UiIcon name="lock" />修改密码</router-link>
            <button type="button" class="action-entry" :disabled="leaving" @click="leave"><UiIcon name="signOut" />退出登录</button>
          </div>
        </div>
      </header>
      <main id="main-content" ref="main" class="main-content" :data-page="route.path" tabindex="-1">
        <a-alert v-if="error" :message="error" type="error" show-icon closable @close="error = ''" />
        <router-view :key="route.path" />
      </main>
    </div>
  </div>
</template>
<style src="./page-layouts.css"></style>

<style scoped>
.approval-reminder {
  flex-shrink: 0; min-height: 44px; display: inline-flex; align-items: center; gap: 6px;
  font-size: 13px; font-weight: 600; color: var(--primary); white-space: nowrap;
}
.approval-reminder:hover { text-decoration: underline; }
.approval-reminder span {
  padding: 1px 6px; border-radius: 5px; background: var(--primary-soft); font-variant-numeric: tabular-nums;
}
</style>
