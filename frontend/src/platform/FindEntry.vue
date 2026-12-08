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
const groups = computed(() => {
  const term = query.value.trim().toLocaleLowerCase()
  return visibleSystems().map(area => {
    const workspace = monthlyWorkspace(area.key)
    const entries = systemLinks(area.key)
    if (workspace) entries.unshift(workspace)
    return {name:area.name, entries:entries.filter(entry => (area.name + ' ' + entry.name).toLocaleLowerCase().includes(term))}
  }).filter(group => group.entries.length)
})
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
  <dialog ref="dialog" class="entry-search" aria-labelledby="entry-search-title" @close="closed" @click.self="close">
    <section><header><h2 id="entry-search-title">查找功能</h2><button class="shell-icon" type="button" aria-label="关闭功能查找" @click="close"><UiIcon name="close" /></button></header>
      <input ref="field" v-model="query" type="search" placeholder="输入系统或功能名称" aria-label="系统或功能名称" @keydown.enter="first">
      <div class="entry-results">
        <div v-for="group in groups" :key="group.name"><h3>{{ group.name }}</h3>
          <a v-for="entry in group.entries" :key="entry.path" :href="router.resolve(financeReportLink(route,entry.path)).href" @click="choose(entry.path,$event)">{{ entry.name }}<UiIcon name="chevron" /></a>
        </div>
        <p v-if="!groups.length" role="status">{{ query ? '没有匹配的功能，请更换关键词。' : '当前账号暂无可用功能。' }}</p>
      </div>
    </section>
  </dialog>
</template>
