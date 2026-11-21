<script setup lang="ts">
/** 同一组授权链接用于桌面侧栏、图标浮层与移动抽屉。分组按钮只控制显示。 */
import { computed, nextTick, onMounted, onUnmounted, ref, watch } from 'vue'
import { useRoute, useRouter } from 'vue-router'
import UiIcon from '../shared/UiIcon.vue'
import { systemLinks, visibleSystems } from './resourceMenus'

const props = defineProps<{ compact: boolean; mobile: boolean; currentSystem?: string }>()
const emit = defineEmits<{ toggleSize: []; dismiss: []; navigate: [] }>()
const route = useRoute()
const router = useRouter()
const groups = computed(() => visibleSystems().map(area => ({ ...area, links: systemLinks(area.key) })))
const openGroup = ref(props.currentSystem ?? '')
const flyout = ref('')
const flyoutTop = ref(76)
const navigation = ref<HTMLElement>()
const shown = computed(() => props.compact ? flyout.value : openGroup.value)
let requestedPath = ''

function groupButton(key: string) {
  return navigation.value?.querySelector<HTMLButtonElement>(`[data-system="${key}"]`)
}
function closeFlyout(restoreFocus = false) {
  const trigger = groupButton(flyout.value)
  flyout.value = ''
  if (restoreFocus) trigger?.focus()
}
function positionFlyout() {
  const trigger = groupButton(flyout.value)
  const panel = navigation.value?.querySelector<HTMLElement>('.nav-flyout')
  if (trigger && panel) {
    const bottomLimit = window.innerHeight - panel.offsetHeight - 12
    flyoutTop.value = Math.max(12, Math.min(trigger.getBoundingClientRect().top, bottomLimit))
  }
}
function toggleGroup(key: string) {
  if (props.compact) {
    flyout.value = flyout.value === key ? '' : key
    void nextTick(positionFlyout)
  } else {
    openGroup.value = openGroup.value === key ? '' : key
  }
}
function handleOutside(event: PointerEvent) {
  const group = groupButton(flyout.value)?.parentElement
  if (group && event.target instanceof Node && !group.contains(event.target)) closeFlyout()
}
function leaveGroup(event: FocusEvent) {
  const group = groupButton(flyout.value)?.parentElement
  if (group && event.relatedTarget instanceof Node && !group.contains(event.relatedTarget)) closeFlyout()
}
function escapeFlyout(event: KeyboardEvent) {
  if (!flyout.value) return
  event.preventDefault()
  event.stopPropagation()
  closeFlyout(true)
}
function choose(event: MouseEvent, path: string) {
  // 新标签页保留当前导航。切换页面由成功后的路由监听收起，重复点当前页也应退出浮层。
  if (event.metaKey || event.ctrlKey || event.shiftKey || event.altKey || event.button !== 0) return
  if (route.path === path) {
    closeFlyout()
    emit('navigate')
  } else {
    requestedPath = path
    if (props.compact && flyout.value) openGroup.value = flyout.value
  }
}
watch(() => [route.path, props.currentSystem], () => {
  closeFlyout()
  // 站内路由会等待后端重验。慢请求返回时，保留用户在等待期间刚刚打开或收起的分组。
  if (props.currentSystem && requestedPath !== route.path) openGroup.value = props.currentSystem
  requestedPath = ''
})
const stopObserving = router.afterEach((to, _from, failure) => {
  if (failure && requestedPath === to.path) requestedPath = ''
})
watch(() => props.compact, () => closeFlyout())
// 授权刷新时移除已经失效的展开项，恢复授权后须重新点选。
watch(groups, areas => {
  if (!areas.some(area => area.key === openGroup.value)) openGroup.value = ''
  if (!areas.some(area => area.key === flyout.value)) closeFlyout()
})
onMounted(() => {
  document.addEventListener('pointerdown', handleOutside)
  window.addEventListener('resize', positionFlyout)
})
onUnmounted(() => {
  stopObserving()
  document.removeEventListener('pointerdown', handleOutside)
  window.removeEventListener('resize', positionFlyout)
})
</script>

<template>
  <div class="nav-head">
    <router-link class="brand" to="/" aria-label="MBOSS 工作台" @click="choose($event, '/')">
      <span class="brand-icon" aria-hidden="true">M</span>
      <span v-if="!compact" class="brand-word" translate="no">MBOSS</span>
    </router-link>
    <button v-if="mobile" class="shell-icon" aria-label="关闭导航" @click="emit('dismiss')"><UiIcon name="close" /></button>
  </div>
  <nav ref="navigation" class="workspace-nav" aria-label="主导航" @keydown.esc="escapeFlyout" @focusout="leaveGroup" @scroll.passive="positionFlyout">
    <router-link class="nav-entry nav-home" :class="{ 'is-current': route.path === '/' }" to="/" aria-label="工作台"
      :title="compact ? '工作台' : undefined" @click="choose($event, '/')">
      <UiIcon name="home" /><span v-if="!compact">工作台</span>
    </router-link>
    <div v-if="groups.length" class="nav-divider"></div>
    <div v-for="group in groups" :key="group.key" class="nav-group">
      <button type="button" class="nav-entry group-trigger" :class="{ 'is-area': currentSystem === group.key }"
        :data-system="group.key" :aria-label="group.name" :title="compact ? group.name : undefined"
        :aria-expanded="shown === group.key" :aria-controls="shown === group.key ? 'nav-' + group.key : undefined"
        @click="toggleGroup(group.key)">
        <UiIcon :name="group.icon" /><span v-if="!compact" class="group-name">{{ group.name }}</span>
        <UiIcon v-if="!compact" name="chevron" class="disclosure-chevron" />
      </button>
      <ul v-if="shown === group.key" :id="'nav-' + group.key" :aria-label="group.name" class="nav-children"
        :class="{ 'nav-flyout': compact }" :style="compact ? { top: flyoutTop + 'px' } : undefined">
        <li><router-link :to="group.path" class="sub-entry" :class="{ 'is-current': route.path === group.path }"
          @click="choose($event, group.path)">{{ group.name }}概览</router-link></li>
        <li v-for="entry in group.links" :key="entry.path">
          <router-link :to="entry.path" class="sub-entry"
            :class="{ 'is-current': route.path === entry.path || route.path.startsWith(entry.path + '/') }"
            @click="choose($event, entry.path)">{{ entry.name }}</router-link>
        </li>
      </ul>
    </div>
  </nav>
  <div v-if="!mobile" class="nav-foot">
    <button type="button" class="nav-entry" :aria-label="compact ? '展开侧栏' : '收起侧栏'"
      :title="compact ? '展开侧栏' : undefined" @click="emit('toggleSize')">
      <UiIcon :name="compact ? 'panelOpen' : 'panelClose'" /><span v-if="!compact">收起侧栏</span>
    </button>
  </div>
</template>
