<script setup lang="ts">
/** 功能检索只使用当前会话可见的入口，收回菜单后即时移除结果。 */
import { computed, nextTick, onMounted, onUnmounted, ref, watch } from 'vue'
import { useRoute, useRouter } from 'vue-router'
import UiIcon from '../shared/UiIcon.vue'
import { monthlyWorkspace, systemLinks, visibleSystems } from './resourceMenus'
import { financeReportLink } from './financeReportLink'

const router = useRouter()
const route = useRoute()
const dialog = ref<HTMLDialogElement>()
const trigger = ref<HTMLButtonElement>()
const field = ref<HTMLInputElement>()
const query = ref('')
const opened = ref(false)
let choosing = false
// 每次权限、路由上下文变化时更新目录。按键不再遍历授权清单或重复解析链接。
const directory = computed(() => visibleSystems().map(area => {
  const workspace = monthlyWorkspace(area.key)
  const entries = systemLinks(area.key)
  if (workspace) entries.unshift(workspace)
  return {
    name: area.name, key: area.key, icon: area.icon,
    entries: entries.map(entry => ({
      ...entry, key: (area.name + ' ' + entry.name).toLocaleLowerCase(),
      href: router.resolve(financeReportLink(route, entry.path)).href,
    })),
  }
}))
const groups = computed(() => {
  const term = query.value.trim().toLocaleLowerCase()
  if (!term) return directory.value
  const words = term.split(/\s+/)
  return directory.value.map(group => ({
    ...group, entries: group.entries.filter(entry => words.every(word => entry.key.includes(word))),
  })).filter(group => group.entries.length)
})
const count = computed(() => groups.value.reduce((sum, group) => sum + group.entries.length, 0))

/** 方向键沿可见链接移动，Tab 仍使用浏览器原生顺序。 */
function move(event: KeyboardEvent) {
  if (event.isComposing || event.keyCode === 229 || event.altKey || event.ctrlKey || event.metaKey) return
  const links = Array.from(dialog.value?.querySelectorAll<HTMLAnchorElement>('.entry-results a') ?? [])
  if (!links.length) return
  const index = links.indexOf(document.activeElement as HTMLAnchorElement)
  if (index < 0 && document.activeElement !== field.value) return
  event.preventDefault()
  const next = index + (event.key === 'ArrowDown' ? 1 : -1)
  if (next === -1 || next === links.length) field.value?.focus()
  else links[next < 0 ? links.length - 1 : next].focus()
}
function open() {
  if (opened.value) return
  query.value = ''
  dialog.value?.showModal()
  opened.value = true
  void nextTick(() => field.value?.focus())
}
function close() { dialog.value?.close() }
function closed() {
  opened.value = false
  if (!choosing) trigger.value?.focus({ preventScroll: true })
  choosing = false
}
async function choose(path: string, event?: MouseEvent) {
  if (event && (event.button !== 0 || event.metaKey || event.ctrlKey || event.shiftKey || event.altKey)) return
  event?.preventDefault()
  choosing = true
  close()
  await router.push(financeReportLink(route,path))
  await nextTick()
  document.querySelector<HTMLElement>('#main-content')?.focus({ preventScroll: true })
}
function first(event: KeyboardEvent) {
  // 中文输入法第一次回车用于确认候选字，确认后才能选择搜索结果。
  if (event.isComposing || event.keyCode === 229) return
  event.preventDefault()
  const entry = groups.value[0]?.entries[0]
  if (entry) void choose(entry.path)
}
function shortcut(event: KeyboardEvent) {
  if (!(event.ctrlKey || event.metaKey) || event.key.toLowerCase() !== 'k' || event.altKey) return
  if (!opened.value && document.querySelector('dialog[open], .ant-modal-wrap:not([style*="display: none"]), .ant-drawer-open')) return
  event.preventDefault()
  open()
}
watch(() => route.path, () => { if (opened.value) close() })
onMounted(() => window.addEventListener('keydown', shortcut))
onUnmounted(() => window.removeEventListener('keydown', shortcut))
</script>
<template>
  <button ref="trigger" class="entry-search-button" type="button" aria-label="查找功能" aria-haspopup="dialog"
    :aria-expanded="opened" @click="open"><UiIcon name="search" /><span>查找功能</span><kbd>Ctrl K</kbd></button>
  <dialog ref="dialog" class="entry-search" aria-labelledby="entry-search-title" @close="closed" @click.self="close"
    @keydown.down="move" @keydown.up="move">
    <section v-if="opened"><header><h2 id="entry-search-title">查找功能</h2><span v-if="count" class="entry-count desktop-only" role="status">{{ count }} 项</span><button class="shell-icon" type="button" aria-label="关闭功能查找" @click="close"><UiIcon name="close" /></button></header>
      <input ref="field" v-model="query" type="search" placeholder="输入系统或功能名称" aria-label="系统或功能名称" @keydown.enter="first">
      <div class="entry-results">
        <div v-for="group in groups" :key="group.key" :data-area="group.key"><h3><UiIcon :name="group.icon" class="desktop-only" />{{ group.name }}</h3>
          <a v-for="entry in group.entries" :key="entry.path" :href="entry.href" @click="choose(entry.path,$event)">{{ entry.name }}</a>
        </div>
        <p v-if="!groups.length" role="status">{{ query ? '没有匹配的功能，请更换关键词。' : '当前账号暂无可用功能。' }}</p>
      </div>
      <footer class="desktop-only"><span>↑ ↓ 选择</span><span>Enter 打开</span><span>Esc 关闭</span></footer>
    </section>
  </dialog>
</template>
