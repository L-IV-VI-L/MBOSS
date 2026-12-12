<script setup lang="ts">
/** 只通过同源接口查询和提交。引用来自本次答复，不执行模型 HTML。 */
import { computed, nextTick, onBeforeUnmount, onMounted, ref } from 'vue'
import { useRouter } from 'vue-router'
import { ApiError, errorMessage, request } from '../api'
import { onVisibleRefresh } from '../refresh'
import './assistant-page.css'

type Citation = { id: string | number; title: string; path: string }
type ReplyMode = 'manual' | 'model' | 'chat' | 'general' | 'rag'
type Message = { role: 'user' | 'assistant'; text: string; citations: Citation[]; mode?: ReplyMode }
type Thread = { id: number; title: string }
type ManualSection = Citation & { revision: string | number; body: string }
type Category = 'usage' | 'missing' | 'bug'
type Status = { enabled: boolean; provider: string; can_review?: boolean; can_resolve?: boolean; manual_ai?: boolean
  general_chat?: boolean; can_feedback?: boolean; can_forget?: boolean; can_ask?: boolean; suggestions?: string[] }
type FeedbackItem = { id: number; description: string; category: Category; status: string }
type AskResult = { thread_id: number; answer: string; citations: Citation[]; mode: ReplyMode }

const router = useRouter()
const base = '/api/assistant/'
const status = ref<Status | null>(null)
const threads = ref<Thread[]>([])
const active = ref<number>()
const messages = ref<Message[]>([])
const question = ref('')
const channel = ref<'manual' | 'general'>('manual')
const useManualAI = ref(false)
const confirmForget = ref(false)
const deleting = ref(false)
const initialized = ref(false)
const reading = ref(false)
const asking = ref(false)
const problem = ref('')
const notice = ref('')
const scrollPane = ref<HTMLElement>()
const input = ref<HTMLTextAreaElement>()
const historyExpanded = ref(false)
const manualOpen = ref(false)
const manualLoading = ref(false)
const manualProblem = ref('')
const manualSections = ref<ManualSection[]>([])
const manualSelected = ref<string>()
const manualOrigin = ref<HTMLElement>()
const currentManualSection = computed(() => manualSections.value.find(item => String(item.id) === manualSelected.value))
const queueOpen = ref(false)
const queueLoading = ref(false)
const queueProblem = ref('')
const queueItems = ref<FeedbackItem[]>([])
const queueSaving = ref<number>()
const queueTrigger = ref<HTMLButtonElement>()
const queueLabels: Record<string, string> = { new: '待处理', submitted: '待处理', open: '待处理', handling:'处理中', resolved:'已解决' }
const categoryLabels: Record<Category, string> = { usage:'操作指引', missing:'手册缺漏', bug:'疑似系统问题' }
let queueGeneration = 0
let queueKey: { signature: string; key: string } | undefined
const feedbackOpen = ref(false)
const feedbackSaving = ref(false)
const feedbackText = ref('')
const feedbackCategory = ref<Category>('usage')
const feedbackProblem = ref('')
const feedbackTrigger = ref<HTMLButtonElement>()
// 示例文字只用于填入输入框，不自动发送或执行任何业务。
const prompts = computed(() => [
  { label: '首次登录', question: '我第一次登录，应该从哪里开始？' },
  { label: '核对回款', question: '怎么筛选并核对回款记录？', article: 'cash-receipt' },
  { label: '出勤与工资', question: '工资采用的出勤是哪一版？', article: 'payroll-attendance-basis' },
].filter(item => !item.article || status.value?.suggestions?.includes(item.article)))
let live = true
let generation = 0
let statusGeneration = 0
let askKey: { signature: string; key: string } | undefined
let feedbackKey: { signature: string; key: string } | undefined

const ready = computed(() => status.value?.enabled === true)
const pendingTitle = computed(() => threads.value.find(t => t.id === active.value)?.title || '新对话')
const busy = computed(() => reading.value || asking.value || feedbackSaving.value || deleting.value)
const manualAI = computed(() => channel.value === 'manual' && status.value?.manual_ai === true && useManualAI.value)
const welcome = computed(() => !messages.value.length && !reading.value && !asking.value)
const statusLabel = computed(() => {
  if (!initialized.value) return '正在连接'
  if (!ready.value) return '暂不可用'
  return /deepseek/i.test(status.value?.provider || '') ? 'DeepSeek 已配置' : '手册问答'
})

function clearIfDenied(cause: unknown) {
  if (cause instanceof ApiError && [401, 403, 404].includes(cause.status)) {
    generation++
    status.value = null
    threads.value = []
    messages.value = []
    active.value = undefined
    reading.value = false
    feedbackOpen.value = false
    closeManual()
    closeQueue()
  }
}
async function lists() {
  const page = await request<{ results: Thread[] }>(base + 'threads/')
  if (live && ready.value) threads.value = page.results
}
async function connect(quiet = false) {
  const ticket = ++statusGeneration
  if (!quiet) problem.value = ''
  try {
    const result = await request<Status>(base)
    if (!live || ticket !== statusGeneration) return
    status.value = result
    if (!result.general_chat) channel.value = 'manual'
    if (!result.manual_ai) useManualAI.value = false
    if (!result.can_feedback) feedbackOpen.value = false
    if (!result.can_forget) confirmForget.value = false
    if (!result.enabled || !result.can_review) closeQueue()
    if (result.enabled) {
      await lists()
    } else {
      generation++
      active.value = undefined
      messages.value = []
      threads.value = []
      reading.value = false
      feedbackOpen.value = false
      closeManual()
    }
  } catch (cause) {
    if (!live || ticket !== statusGeneration) return
    clearIfDenied(cause)
    if (!quiet || !ready.value) problem.value = errorMessage(cause)
  } finally {
    if (live && ticket === statusGeneration) initialized.value = true
  }
}
function focusBottom() {
  void nextTick(() => {
    if (scrollPane.value) scrollPane.value.scrollTop = scrollPane.value.scrollHeight
  })
}
function newThread() {
  if (busy.value) return
  generation++
  active.value = undefined
  messages.value = []
  question.value = ''
  channel.value = 'manual'
  useManualAI.value = false
  confirmForget.value = false
  askKey = undefined
  notice.value = ''
  problem.value = ''
  historyExpanded.value = false
  void nextTick(() => input.value?.focus())
}
async function openThread(id: number) {
  if (busy.value || active.value === id) return
  confirmForget.value = false
  useManualAI.value = false
  channel.value = 'manual'
  const ticket = ++generation
  reading.value = true
  problem.value = ''
  notice.value = ''
  try {
    const item = await request<Thread & { messages: Message[] }>(base + 'threads/' + id + '/')
    if (!live || generation !== ticket) return
    active.value = item.id
    messages.value = item.messages
    historyExpanded.value = false
    focusBottom()
  } catch (cause) {
    if (live && generation === ticket) {
      clearIfDenied(cause)
      problem.value = errorMessage(cause)
    }
  } finally {
    if (live && generation === ticket) reading.value = false
  }
}
async function forgetThread() {
  const id = active.value
  if (id == null || busy.value || !confirmForget.value || !status.value?.can_forget) return
  deleting.value = true
  try {
    await request(base + 'threads/' + id + '/', 'DELETE')
    if (!live) return
    threads.value = threads.value.filter(thread => thread.id !== id)
    deleting.value = false
    newThread()
    notice.value = '本次对话已删除。'
  } catch (cause) {
    if (live) { clearIfDenied(cause); problem.value = errorMessage(cause) }
  } finally {
    deleting.value = false
    confirmForget.value = false
  }
}
function idempotency<T>(body: T, old?: { signature: string; key: string }) {
  const signature = JSON.stringify(body)
  return old?.signature === signature ? old : { signature, key: crypto.randomUUID() }
}
async function ask() {
  const text = question.value.trim()
  if (!text || !ready.value || busy.value) return
  const ticket = ++generation
  const body = { question: text, channel: channel.value, ...(manualAI.value ? { manual_ai: true } : {}),
      ...(active.value ? { thread_id: active.value } : {}) }
  askKey = idempotency(body, askKey)
  asking.value = true
  notice.value = ''
  problem.value = ''
  try {
    const result = await request<AskResult>(base + 'ask/', 'POST', body, askKey.key)
    if (!live || generation !== ticket) return
    const first = !active.value
    active.value = result.thread_id
    if (first && !threads.value.some(item => item.id === result.thread_id)) {
      threads.value.unshift({ id: result.thread_id, title: text.slice(0, 40) })
    }
    messages.value.push({ role: 'user', text, citations: [] },
      { role: 'assistant', text: result.answer, citations: result.citations, mode: result.mode })
    question.value = ''
    askKey = undefined
    focusBottom()
  } catch (cause) {
    if (live && generation === ticket) {
      clearIfDenied(cause)
      problem.value = channel.value === 'general' && cause instanceof ApiError && [0, 400, 503].includes(cause.status)
        ? cause.status === 400
          ? '这条消息没能发送。请去掉公司数据或个人资料；MBOSS 操作问题请切回手册。'
          : 'DeepSeek 暂时没有返回回答，请稍后重试。手册问答仍可使用。'
        : errorMessage(cause)
    }
  } finally {
    if (live) asking.value = false
  }
}
function onComposerKey(event: KeyboardEvent) {
  if (event.key === 'Enter' && !event.shiftKey && !event.isComposing && event.keyCode !== 229) {
    event.preventDefault()
    void ask()
  }
}
function choosePrompt(prompt: string) {
  channel.value = 'manual'
  question.value = prompt
  void nextTick(() => input.value?.focus())
}

/** 不接收跨域或业务 API；站内目标仍由原路由和接口重新授权。 */
function linkFor(path: string) {
  if (!path?.startsWith('/') || path.startsWith('//') || /[\\\u0000-\u001f]/.test(path)) return null
  try {
    const url = new URL(path, window.location.origin)
    if (url.origin !== window.location.origin || url.pathname === '/api' || url.pathname.startsWith('/api/')) return null
    const route = router.resolve(url.pathname + url.search + url.hash)
    return route.matched.length && !route.matched.some(record => record.path.includes(':pathMatch')) ? route.fullPath : null
  } catch {
    return null
  }
}
async function openManual(id?: string | number) {
  if (!ready.value || manualLoading.value) return
  if (!manualOpen.value && document.activeElement instanceof HTMLElement) manualOrigin.value = document.activeElement
  manualOpen.value = true
  manualLoading.value = true
  manualProblem.value = ''
  manualSections.value = []
  manualSelected.value = id == null ? undefined : String(id)
  try {
    const result = await request<{ results: ManualSection[] }>(base + 'manual/')
    if (!live || !manualOpen.value) return
    manualSections.value = result.results
    if (!manualSelected.value && result.results[0]) manualSelected.value = String(result.results[0].id)
    if (id != null && !currentManualSection.value) manualProblem.value = '此手册章节当前不可见，请选择其他章节。'
  } catch (cause) {
    if (live && manualOpen.value) manualProblem.value = errorMessage(cause)
  } finally {
    if (live) manualLoading.value = false
  }
}
function closeManual() {
  if (!manualOpen.value) return
  manualOpen.value = false
  manualSections.value = []
  void nextTick(() => manualOrigin.value?.focus())
}
async function openQueue() {
  if (!ready.value || !status.value?.can_review || queueLoading.value) return
  const ticket = ++queueGeneration
  queueOpen.value = true
  queueLoading.value = true
  queueProblem.value = ''
  try {
    const data = await request<{ results: FeedbackItem[] }>(base + 'queue/')
    if (live && ticket === queueGeneration) queueItems.value = data.results
  } catch (cause) {
    if (!live || ticket !== queueGeneration) return
    if (cause instanceof ApiError && [401, 403].includes(cause.status)) {
      queueItems.value = []
      closeQueue()
      void connect(true)
    } else {
      queueProblem.value = errorMessage(cause)
    }
  } finally {
    if (live && ticket === queueGeneration) queueLoading.value = false
  }
}
function closeQueue() {
  queueGeneration++
  queueLoading.value = false
  queueSaving.value = undefined
  queueItems.value = []
  if (!queueOpen.value) return
  queueOpen.value = false
  void nextTick(() => queueTrigger.value?.focus())
}
async function changeQueue(item: FeedbackItem, next: 'handling' | 'resolved') {
  if (!status.value?.can_resolve || queueSaving.value || !queueOpen.value) return
  const ticket = queueGeneration
  queueSaving.value = item.id
  queueProblem.value = ''
  queueKey = idempotency({ id: item.id, status: next }, queueKey)
  try {
    const result = await request<{ id:number; status:string }>(base + 'queue/' + item.id + '/', 'POST', { status: next }, queueKey.key)
    if (live && ticket === queueGeneration) {
      queueItems.value = queueItems.value.map(row => row.id === result.id ? { ...row, status: result.status } : row)
      queueKey = undefined
    }
  } catch (cause) {
    if (!live || ticket !== queueGeneration) return
    if (cause instanceof ApiError && [401, 403].includes(cause.status)) {
      closeQueue()
      void connect(true)
    } else {
      queueProblem.value = errorMessage(cause)
    }
  } finally {
    if (live && ticket === queueGeneration) queueSaving.value = undefined
  }
}
function openFeedback() {
  notice.value = ''
  feedbackProblem.value = ''
  feedbackOpen.value = true
}
function closeFeedback() {
  if (feedbackSaving.value) return
  feedbackOpen.value = false
  void nextTick(() => feedbackTrigger.value?.focus())
}
async function submitFeedback() {
  const description = feedbackText.value.trim()
  if (!ready.value || !description || feedbackSaving.value) return
  const body = { description, category: feedbackCategory.value, ...(active.value ? { thread_id: active.value } : {}) }
  feedbackKey = idempotency(body, feedbackKey)
  feedbackSaving.value = true
  feedbackProblem.value = ''
  try {
    const receipt = await request<{ id: number; status: string }>(base + 'feedback/', 'POST', body, feedbackKey.key)
    if (!live) return
    feedbackText.value = ''
    feedbackKey = undefined
    notice.value = '问题已登记 · 编号 ' + receipt.id
    feedbackOpen.value = false
    void nextTick(() => feedbackTrigger.value?.focus())
  } catch (cause) {
    if (live) {
      clearIfDenied(cause)
      feedbackProblem.value = errorMessage(cause)
      if (!feedbackOpen.value) problem.value = feedbackProblem.value
    }
  } finally {
    if (live) feedbackSaving.value = false
  }
}
onMounted(() => void connect())
onVisibleRefresh(() => { if (!busy.value) void connect(true) })
onBeforeUnmount(() => { live = false; generation++; statusGeneration++; queueGeneration++ })
</script>

<template>
  <section class="mboss-assistant" aria-labelledby="mboss-assistant-title">
    <header class="assistant-top">
      <h1 id="mboss-assistant-title">MBOSS 使用助手</h1>
      <span class="assistant-status" :data-online="ready">{{ statusLabel }}</span>
    </header>

    <div v-if="!initialized" class="assistant-state" role="status" aria-label="正在读取助手">
      <span></span><span></span><span></span>
    </div>
    <div v-else-if="!ready" class="assistant-state">
      <h2>暂时无法使用助手</h2>
      <p>{{ problem || '当前未启用助手。需要使用时，请联系管理员检查助手设置和授权。' }}</p>
      <a-button @click="connect()">重新连接</a-button>
    </div>

    <div v-else class="assistant-layout">
      <aside class="assistant-rail" aria-label="对话">
        <div class="assistant-rail-head">
          <button type="button" class="assistant-create" :disabled="busy" @click="newThread"><span aria-hidden="true">＋</span>新对话</button>
          <button type="button" class="assistant-history-toggle" :aria-expanded="historyExpanded" aria-controls="assistant-history" @click="historyExpanded=!historyExpanded">对话记录</button>
        </div>
        <div id="assistant-history" :class="{ 'assistant-history-open': historyExpanded }">
          <h2>对话记录</h2>
          <p v-if="!threads.length">还没有对话</p>
          <ul v-else>
            <li v-for="thread in threads" :key="thread.id">
              <button type="button" :aria-current="active === thread.id ? 'true' : undefined" :disabled="busy"
                :title="thread.title" @click="openThread(thread.id)">{{ thread.title }}</button>
            </li>
          </ul>
        </div>
      </aside>

      <div class="assistant-conversation" :class="{ 'assistant-conversation-empty': welcome }">
        <header class="assistant-conversation-head">
          <h2 v-if="!welcome">{{ pendingTitle }}</h2>
          <div class="assistant-head-actions">
            <button type="button" class="assistant-feedback-button" :disabled="manualLoading" @click="openManual()">使用手册</button>
            <button v-if="status?.can_review" ref="queueTrigger" type="button" class="assistant-feedback-button" @click="openQueue">问题队列</button>
            <button v-if="status?.can_feedback" ref="feedbackTrigger" type="button" class="assistant-feedback-button" :disabled="busy" @click="openFeedback">提交问题</button>
            <button v-if="active && status?.can_forget" type="button" class="assistant-feedback-button destructive" :disabled="busy" @click="confirmForget=true">删除对话</button>
          </div>
        </header>
        <div v-if="notice" class="assistant-notice" role="status">{{ notice }}</div>
        <div v-if="problem" class="assistant-problem" role="alert">{{ problem }}</div>

        <div ref="scrollPane" class="assistant-chat-scroll" :tabindex="welcome ? undefined : 0" aria-label="聊天记录"
          :aria-busy="asking || reading">
          <div v-if="reading" class="assistant-wait" role="status">正在打开对话…</div>
          <div v-else-if="welcome" class="assistant-empty">
            <h2>你想在 MBOSS 里做什么？</h2>
            <p>按使用手册给出操作步骤和出处。</p>
          </div>
          <ol v-else class="assistant-messages" aria-label="对话消息">
            <li v-for="(item, i) in messages" :key="i" :class="'assistant-message-' + item.role">
              <article>
                <span v-if="item.role === 'user'" class="assistant-composer-label">你的消息：</span>
                <header v-else>MBOSS 使用助手
                  <small v-if="item.mode === 'general'">DeepSeek</small>
                  <small v-else-if="item.mode === 'rag'">AI · 手册引用</small>
                  <small v-else-if="item.citations?.length">手册摘录</small>
                </header>
                <p>{{ item.text }}</p>
                <ul v-if="item.citations?.length" class="assistant-citations" aria-label="手册来源">
                  <li v-for="citation in item.citations" :key="citation.id">
                    <button type="button" :disabled="manualLoading" @click="openManual(citation.id)">{{ citation.title }}</button>
                    <RouterLink v-if="linkFor(citation.path)" :to="linkFor(citation.path)!">打开功能页</RouterLink>
                  </li>
                </ul>
              </article>
            </li>
          </ol>
          <p v-if="asking" class="assistant-wait" role="status">{{ channel === 'general' ? 'DeepSeek 正在回答…' : '正在整理答复…' }}</p>
        </div>

        <form v-if="status?.can_ask" class="assistant-composer" @submit.prevent="ask">
          <div class="assistant-modes" role="group" aria-label="问答模式">
            <button type="button" :aria-pressed="channel === 'manual'" :disabled="busy" @click="channel='manual'">MBOSS 手册</button>
            <button v-if="status?.general_chat" type="button" :aria-pressed="channel === 'general'" :disabled="busy" @click="channel='general'">通用聊天</button>
            <label v-if="channel === 'manual' && status?.manual_ai" class="assistant-ai-toggle">
              <input v-model="useManualAI" type="checkbox" :disabled="busy"> AI 辅助
            </label>
          </div>
          <label for="assistant-question" class="assistant-composer-label">问一个操作问题</label>
          <div class="assistant-input-row">
            <textarea id="assistant-question" ref="input" v-model="question" rows="2" maxlength="300" autocomplete="off"
              :placeholder="channel === 'general' ? '例如：给我推荐两本科幻小说' : '例如：如何查回款原单？'" :disabled="asking"
              aria-describedby="assistant-privacy" @keydown="onComposerKey"></textarea>
            <a-button type="primary" html-type="submit" :loading="asking" :disabled="!question.trim() || busy">发送</a-button>
          </div>
          <div class="assistant-composer-footer">
            <p id="assistant-privacy">{{ channel === 'general' ? '本条消息会发给 DeepSeek，请勿填写公司数据或个人资料。' : manualAI ? 'DeepSeek 可处理本轮问题与相关手册摘录，请勿输入敏感数据。' : '手册问答在本地处理，请勿输入密码或个人资料。' }}</p>
            <details class="assistant-privacy-details">
              <summary>隐私说明</summary>
              <p>关闭 AI 辅助时，手册问答不外发。开启时，仅本轮非敏感问题和你有权查看的相关手册摘录发给 DeepSeek。通用聊天只发送本条消息。不发送聊天历史或账号信息，助手也不代办业务。</p>
            </details>
          </div>
        </form>
        <div v-if="welcome && status?.can_ask" class="assistant-prompts" role="group" aria-label="常见问题">
          <button v-for="prompt in prompts" :key="prompt.label" type="button" @click="choosePrompt(prompt.question)">{{ prompt.label }}</button>
        </div>
      </div>
    </div>

    <a-modal :open="confirmForget" title="删除本次对话？" ok-text="删除对话" cancel-text="取消"
      :ok-button-props="{ danger: true }" :confirm-loading="deleting" @ok="forgetThread" @cancel="confirmForget=false">
      将清除本次问答记录和办理上下文。已单独提交的问题继续留在反馈队列。
    </a-modal>
    <a-modal :open="manualOpen" title="MBOSS 使用手册" :footer="null" width="50rem" @cancel="closeManual">
      <section class="assistant-manual" aria-label="使用手册章节">
        <p v-if="manualLoading" role="status">正在加载使用手册…</p>
        <p v-if="manualProblem" class="assistant-problem" role="alert">{{ manualProblem }}</p>
        <template v-if="manualSections.length">
          <label for="assistant-manual-section">选择章节</label>
          <select id="assistant-manual-section" v-model="manualSelected" @change="manualProblem=''">
            <option v-for="section in manualSections" :key="section.id" :value="String(section.id)">{{ section.title }}</option>
          </select>
          <article v-if="currentManualSection" class="assistant-manual-content" aria-live="polite">
            <header>
              <div><h2>{{ currentManualSection.title }}</h2><small v-if="currentManualSection.revision">版本 {{ currentManualSection.revision }}</small></div>
              <RouterLink v-if="linkFor(currentManualSection.path)" :to="linkFor(currentManualSection.path)!" @click="closeManual">打开功能页</RouterLink>
            </header>
            <p>{{ currentManualSection.body }}</p>
          </article>
        </template>
        <p v-else-if="!manualLoading && !manualProblem" role="status">当前没有可阅读的手册章节。</p>
        <div class="assistant-feedback-actions"><a-button @click="closeManual">关闭手册</a-button></div>
      </section>
    </a-modal>

    <a-modal :open="queueOpen" title="使用问题队列" :footer="null" width="42rem" @cancel="closeQueue">
      <section class="assistant-queue" aria-label="使用问题">
        <p v-if="queueLoading" role="status">正在加载待办问题…</p>
        <div v-if="queueProblem" class="assistant-problem" role="alert">{{ queueProblem }}
          <a-button size="small" @click="openQueue">刷新队列</a-button>
        </div>
        <p v-if="!queueLoading && !queueItems.length && !queueProblem" role="status">没有可查看的使用问题。</p>
        <ol v-if="queueItems.length">
          <li v-for="item in queueItems" :key="item.id">
            <header><strong>#{{ item.id }} · {{ categoryLabels[item.category] }}</strong><span role="status">{{ queueLabels[item.status] || item.status }}</span></header>
            <p>{{ item.description }}</p>
            <div v-if="status?.can_resolve && item.status !== 'resolved'" class="assistant-feedback-actions">
              <a-button v-if="item.status !== 'handling'" size="small" :disabled="queueSaving !== undefined" @click="changeQueue(item, 'handling')">开始处理</a-button>
              <a-button v-else size="small" :disabled="queueSaving !== undefined" @click="changeQueue(item, 'resolved')">标为已解决</a-button>
            </div>
          </li>
        </ol>
      </section>
    </a-modal>

    <a-modal :open="feedbackOpen" title="提交使用问题" :footer="null" :mask-closable="!feedbackSaving"
      :closable="!feedbackSaving" :keyboard="!feedbackSaving" @cancel="closeFeedback">
      <form class="assistant-feedback-form" @submit.prevent="submitFeedback">
        <p>确认你希望维护人员看到的内容。本次说明会单独登记，不会附上完整聊天记录。</p>
        <label for="assistant-feedback-category">问题类别</label>
        <select id="assistant-feedback-category" v-model="feedbackCategory" :disabled="feedbackSaving">
          <option value="usage">不知道怎么操作</option>
          <option value="missing">手册缺少说明</option>
          <option value="bug">疑似系统问题</option>
        </select>
        <label for="assistant-feedback-text">问题说明</label>
        <textarea id="assistant-feedback-text" v-model="feedbackText" rows="4" maxlength="1000" required
          :disabled="feedbackSaving" placeholder="写下页面、想完成的操作和遇到的问题。不要填写密码、个人资料或财务数据。"></textarea>
        <p v-if="feedbackProblem" class="assistant-problem" role="alert">{{ feedbackProblem }}</p>
        <div class="assistant-feedback-actions">
          <a-button :disabled="feedbackSaving" @click="closeFeedback">取消</a-button>
          <a-button type="primary" html-type="submit" :loading="feedbackSaving" :disabled="!feedbackText.trim() || feedbackSaving">确认提交</a-button>
        </div>
      </form>
    </a-modal>
  </section>
</template>
