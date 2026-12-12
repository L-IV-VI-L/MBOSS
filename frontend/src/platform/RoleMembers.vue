<script setup lang="ts">
/** 角色成员在当前页按需查找，保留跨查询选择，统一提交增减。 */
import { computed, onBeforeUnmount, ref } from 'vue'
import { message } from 'ant-design-vue'
import type { Identity } from '../shared/types'
import { errorMessage, readQuery, request } from './api'
import { useLatestQuery } from './search'
import { usePage } from './usePage'

const props = defineProps<{ roleId: number }>()
const emit = defineEmits<{ saved: []; saving: [value: boolean] }>()
const path = `/api/rbac/roles/${props.roleId}/members/`
const { rows, total, page, busy, error, load } = usePage<Identity>(path)
const choices = ref<Identity[]>([]), chosen = ref<number[]>([]), removal = ref<number[]>([])
const found = ref(new Map<number, Identity>())
const term = ref(''), searchPage = ref(0), more = ref(false), fetching = ref(false), saving = ref(false), failure = ref('')
const menuOpen = ref(false)
const choicesQuery = useLatestQuery()
let generation = 0, timer: number | undefined
const label = (u: Identity) => `${u.display_name || u.username} (${u.username})`
const options = computed(() => [...new Map([...chosen.value.flatMap(id => {
  const item = found.value.get(id)
  return item ? [item] : []
}), ...choices.value].map(u => [u.id, u])).values()].map(u => ({ value:u.id, label:label(u) })))

async function fetchChoices(next = 1) {
  const token = ++generation
  fetching.value = true; failure.value = ''
  if (next === 1) { choices.value = []; more.value = false }
  try {
    const data = await readQuery<{ results: Identity[]; more: boolean }>(path + 'search/', choicesQuery.begin(), { query: term.value, page: next })
    if (token !== generation) return
    choices.value = next === 1 ? data.results : [...choices.value, ...data.results]
    found.value = new Map([...chosen.value.flatMap(id => {
      const saved = found.value.get(id)
      return saved ? [[id, saved] as const] : []
    }), ...choices.value.map(u => [u.id, u] as const)])
    searchPage.value = next; more.value = data.more
  } catch (reason) { if (token === generation) failure.value = errorMessage(reason) }
  finally { if (token === generation) fetching.value = false }
}
function search(value: string) {
  generation++; window.clearTimeout(timer)
  choicesQuery.cancel()
  term.value = value.trim(); choices.value = []; more.value = false
  timer = window.setTimeout(() => void fetchChoices(), 180)
}
async function change(operation: 'add' | 'remove', ids: number[]) {
  if (saving.value || !ids.length || ids.length > 100) return
  saving.value = true; emit('saving', true); failure.value = ''
  try {
    const result = await request<{ changed: number }>(path + 'batch/', 'POST', { operation, user_ids: ids })
    message.success(`已${operation === 'add' ? '添加' : '移除'} ${result.changed} 位成员`)
    chosen.value = []; removal.value = []; term.value = ''
    window.clearTimeout(timer)
    await Promise.all([load(1), fetchChoices()])
    emit('saved')
  } catch (reason) { failure.value = errorMessage(reason) }
  finally { saving.value = false; emit('saving', false) }
}
function opened(open: boolean) {
  menuOpen.value = open
  if (open && !choices.value.length && !fetching.value) void fetchChoices()
}
function memberKey(event: KeyboardEvent) {
  if (event.key === 'Escape' && menuOpen.value) {
    event.stopPropagation()
    menuOpen.value = false
  }
}
onBeforeUnmount(() => { generation++; window.clearTimeout(timer) })
</script>
<template>
  <a-alert v-if="failure || error" type="error" :message="failure || error" show-icon role="alert" class="form-alert">
    <template #action><a-button type="link" @click="load(); fetchChoices()">重新读取</a-button></template>
  </a-alert>
  <label for="role-member">选择账号</label>
  <div class="inline-form">
    <a-select id="role-member" v-model:value="chosen" mode="multiple" show-search :filter-option="false" :open="menuOpen" @input-key-down="memberKey"
      :max-tag-count="4" :options="options" :loading="fetching" :disabled="saving" placeholder="按姓名或登录名查找，可选择多人"
      style="flex:1;min-width:min(100%,210px)" @search="search" @dropdown-visible-change="opened" />
    <a-popconfirm v-if="chosen.length > 1" :title="`确认给选中的 ${chosen.length} 个账号分配此角色？`" @confirm="change('add', chosen)">
      <a-button type="primary" :loading="saving" :disabled="chosen.length > 100">添加 {{ chosen.length }} 位成员</a-button>
    </a-popconfirm>
    <a-button v-else type="primary" :disabled="!chosen.length" :loading="saving" @click="change('add', chosen)">添加成员</a-button>
  </div>
  <a-button v-if="more" type="link" :loading="fetching" @click="fetchChoices(searchPage + 1)">加载更多候选账号</a-button>
  <p v-if="chosen.length > 100 || removal.length > 100" role="status">每次可调整 100 个账号。</p>
  <div class="section-heading member-heading"><h3>现有成员 <span class="count-badge">{{ total }}</span></h3>
    <a-popconfirm v-if="removal.length" :title="`确认移除选中 ${removal.length} 位成员的此角色？`" @confirm="change('remove', removal)">
      <a-button danger :disabled="saving || removal.length > 100">移除所选（{{ removal.length }}）</a-button>
    </a-popconfirm>
  </div>
  <a-spin :spinning="busy"><ul v-if="rows.length" class="member-list">
    <li v-for="member in rows" :key="member.id">
      <a-checkbox :checked="removal.includes(member.id)" :disabled="saving"
        @change="removal = $event.target.checked ? [...removal, member.id] : removal.filter(id => id !== member.id)">
        <strong>{{ member.display_name || member.username }}</strong> <span class="cell-secondary">{{ member.username }}</span>
      </a-checkbox>
      <a-popconfirm title="确认移除此角色关联？" @confirm="change('remove', [member.id])">
        <a-button type="link" danger :disabled="saving">移除成员</a-button>
      </a-popconfirm>
    </li>
  </ul><a-empty v-else-if="!busy && !error" description="暂无角色成员" /></a-spin>
  <div v-if="total > 20" class="pagination"><a-pagination :current="page" :total="total" :page-size="20" :show-size-changer="false" @change="load" /></div>
</template>
<style scoped>.member-heading { margin-top:24px } .member-list { padding-inline:0 } .inline-form { margin-top:8px }</style>
