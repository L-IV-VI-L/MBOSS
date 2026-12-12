<script setup lang="ts">
/** 手册只检索本次请求返回的可读章节，关闭即丢弃目录、正文和查询词。 */
import { computed, nextTick, onMounted, ref, watch } from 'vue'
import UiIcon from '../../shared/UiIcon.vue'
import { errorMessage, request } from '../api'
import AssistantArticle from './AssistantArticle.vue'

type Chapter = { id: string; title: string; body: string; path: string; revision: string }
const props = defineProps<{ initialId?: string; linkFor: (path: string, chapter?: string) => string | null }>()
const emit = defineEmits<{ close: [] }>()
const sections = ref<Chapter[]>([])
const loading = ref(false)
const problem = ref('')
const missing = ref(false)
const query = ref('')
const selected = ref(props.initialId)
const directory = ref<HTMLElement>()
const names: Record<string,string> = { pm: '项目管理', hr: '人力资源', finance: '财务管理' }
const groups = ['入门与帮助', ...Object.values(names), '平台设置']

function normalize(text: string) {
  return text.normalize('NFKC').toLowerCase().replace(/\s+/g, '')
}
// 输入时只遍历规范化过的文本。标题命中优先，正文可按多个关键字交叉查找。
const index = computed(() => sections.value.map(item => {
  const area = item.path.split('/')[1]
  const group = !area || area === 'assistant' ? groups[0] : names[area] ?? '平台设置'
  const title = normalize(item.title)
  return { item, group, title, full: normalize(group + item.title + item.body) }
}))
const terms = computed(() => query.value.trim().split(/\s+/).filter(Boolean).map(normalize))
const matches = computed(() => {
  if (!terms.value.length) return index.value
  const score = (row: typeof index.value[number]) => terms.value.filter(term => row.title.includes(term)).length
  return index.value.filter(row => terms.value.every(term => row.full.includes(term)))
    .sort((a, b) => score(b) - score(a))
})
const categories = computed(() => terms.value.length ? [{ name: '搜索结果', rows: matches.value }]
  : groups.map(name => ({ name, rows: matches.value.filter(row => row.group === name) })).filter(group => group.rows.length))
const current = computed(() => matches.value.find(row => row.item.id === selected.value)?.item)
const target = computed(() => current.value && current.value.path !== '/assistant' ? props.linkFor(current.value.path, current.value.id) : null)

/** 引用打开时让当前条目进入目录视口，不改变外层页面的滚动位置。 */
function reveal() {
  void nextTick(() => {
    const list = directory.value
    const active = list?.querySelector('[aria-current="true"]')
    if (list && active) {
      const { top, bottom } = active.getBoundingClientRect()
      const rect = list.getBoundingClientRect()
      if (top < rect.top || bottom > rect.bottom) list.scrollTop += top - rect.top - list.clientHeight / 3
    }
  })
}
function select(id: string) {
  missing.value = false
  selected.value = id
}
watch(terms, words => {
  const first = matches.value[0]
  if (first && (words.length || !current.value)) select(first.item.id)
  if (directory.value) directory.value.scrollTop = 0
  reveal()
})

async function load() {
  loading.value = true
  problem.value = ''
  try {
    const page = await request<{ results: Chapter[] }>('/api/assistant/manual/')
    sections.value = page.results
    missing.value = !!props.initialId && !current.value
    if (!props.initialId) selected.value = sections.value[0]?.id
  } catch (cause) {
    problem.value = errorMessage(cause)
  } finally {
    loading.value = false
    reveal()
  }
}
onMounted(load)
</script>

<template>
  <section class="assistant-manual" aria-label="使用手册章节">
    <div v-if="loading" class="assistant-state" role="status" aria-label="正在加载使用手册"><span/><span/><span/></div>
    <div v-else-if="problem" class="assistant-problem" role="alert">{{ problem }} <a-button size="small" @click="load">重新加载</a-button></div>
    <p v-else-if="!sections.length" role="status">当前没有可阅读的手册章节，请联系管理员核对菜单和查看权限。</p>
    <div v-else class="manual-reader">
      <aside>
        <a-input v-model:value="query" allow-clear aria-label="搜索手册" placeholder="搜索章节或操作步骤">
          <template #prefix><UiIcon name="search"/></template>
        </a-input>
        <nav ref="directory" aria-label="手册目录">
          <div v-for="group in categories" :key="group.name">
            <h3>{{ group.name }} <span>{{ group.rows.length }}</span></h3>
            <button v-for="{ item } in group.rows" :key="item.id" type="button"
              :aria-current="item.id === selected ? 'true' : undefined" @click="select(item.id)">{{ item.title }}</button>
          </div>
        </nav>
      </aside>
      <article v-if="current" :key="current.id" class="assistant-manual-content" aria-live="polite" tabindex="0">
        <header>
          <h2>{{ current.title }}</h2>
          <RouterLink v-if="target" :to="target" @click="emit('close')">打开功能页 <UiIcon name="arrow"/></RouterLink>
        </header>
        <AssistantArticle :body="current.body"/>
      </article>
      <div v-else class="manual-unavailable" role="status">
        <p v-if="!matches.length">没有匹配的章节，试试页面名称或更短的关键词。</p>
        <p v-else-if="missing">这条引用当前不可见，请从目录选择其他章节。</p>
        <a-button v-if="query" @click="query=''">清空搜索</a-button>
      </div>
    </div>
    <footer>
      <span v-if="sections.length" :title="current && '章节版本 ' + current.revision" role="status">
        {{ terms.length ? '找到 ' + matches.length + ' 个章节' : '共 ' + sections.length + ' 个可读章节' }}
      </span>
      <a-button @click="emit('close')">关闭手册</a-button>
    </footer>
  </section>
</template>

<style scoped>
.assistant-manual { color:var(--ink); min-inline-size:0; }
.manual-reader { display:grid; grid-template-columns:17.5rem minmax(0,1fr); height:min(62dvh,38rem); border-block-end:1px solid var(--line); }
.manual-reader aside { display:flex; flex-direction:column; min-block-size:0; padding:0 var(--space-3) 0 0; border-right:1px solid var(--line); }
.manual-reader :deep(.ui-icon) { width:var(--space-4); height:var(--space-4); }
.manual-reader :deep(.ant-input-prefix) { color:var(--muted); margin-right:var(--space-2); }
.manual-reader nav { margin-block-start:var(--space-2); overflow:auto; padding-block-end:var(--space-4); }
.manual-reader h3 { color:var(--muted); margin:var(--space-3) var(--space-2) var(--space-1); font-size:var(--el-font-size-extra-small); font-weight:var(--fw-medium); }
.manual-reader h3 span { margin-left:var(--space-1); }
.manual-reader nav button { display:block; width:100%; text-align:start; padding:var(--space-2); color:var(--ink); background:transparent; border:0; border-radius:var(--radius-sm); font:inherit; font-size:var(--el-font-size-small); cursor:pointer; }
.manual-reader nav button:hover { background:var(--canvas); }
.manual-reader nav button[aria-current] { color:var(--el-color-primary-dark-2); background:var(--primary-soft); font-weight:var(--fw-medium); }
.manual-reader :focus-visible { outline-offset:calc(-1 * var(--space-1)); }
.assistant-manual-content { overflow:auto; padding:var(--space-1) var(--space-2) var(--space-5) var(--space-6); }
.assistant-manual-content header, .assistant-manual footer { display:flex; flex-wrap:wrap; align-items:center; justify-content:space-between; gap:var(--space-2); }
.assistant-manual-content header { margin-block-end:var(--space-4); }
.assistant-manual-content h2 { font-size:var(--el-font-size-large); margin:0; }
.assistant-manual-content a { display:inline-flex; align-items:center; gap:var(--space-1); color:var(--el-color-primary-dark-2); font-size:var(--el-font-size-small); }
.manual-unavailable { text-align:center; color:var(--muted); align-self:center; padding:var(--space-4); }
.assistant-manual footer { margin-top:var(--space-3); color:var(--muted); font-size:var(--el-font-size-extra-small); }
@media(max-width:760px) {
  .manual-reader { grid-template-columns: minmax(0,1fr); grid-template-rows: min(22dvh,11rem) 1fr; height:66dvh; }
  .manual-reader aside { border-right:0; border-block-end:1px solid var(--line); padding:var(--space-2) 0 0; }
  .manual-reader h3 { margin-top:0; }
  .assistant-manual-content { padding:var(--space-4) var(--space-1); }
  .manual-unavailable { min-height:0; overflow:auto; }
}
</style>
