<script setup lang="ts">
/** 新建和调整上级共用选择器。部门级别由服务端返回的可见上级链决定。 */
import { computed, onBeforeUnmount, onMounted, ref, watch } from 'vue'
import type { Page } from '../shared/types'
import { allPages, errorMessage, readQuery } from './api'
import { useLatestQuery } from './search'
type Department = { id: number; name?: string; code?: string; parent_id?: number | null; hierarchy_level?: number; is_active?: boolean; can_create_child?: boolean }
const props = defineProps<{ editingId?: number; initialParent?: number | null; disabled?: boolean }>()
const parent = defineModel<number | null>()
const emit = defineEmits<{ ready: [value: boolean] }>()
const departments = ref<Department[]>([])
const rootAllowed = ref(false)
const loading = ref(true), error = ref('')
const query = useLatestQuery()
async function load() {
  const signal = query.begin()
  loading.value = true
  error.value = ''
  try {
    const url = '/api/hr/departments/'
    const mode = props.editingId ? '1' : 'create'
    // 上级选择只需要层级和目标创建权，沿用服务端分页链接，不装载部门行操作。
    const first = await readQuery<Page<Department> & { capabilities: { can_create_root?: boolean } }>(
      url + '?hierarchy=' + mode + '&page_size=100&choices=1', signal)
    const rows = await allPages(url, first, signal)
    if (signal.aborted) return
    departments.value = rows
    rootAllowed.value = !!props.editingId || first.capabilities.can_create_root === true
  } catch (cause) { if (!signal.aborted) error.value = errorMessage(cause) }
  finally { if (!signal.aborted) loading.value = false }
}
onMounted(load)
const options = computed(() => {
  // 依据获准读取的上下级关系排除本部门和后代，写入时服务端再核对完整组织树。
  const children = new Map<number, number[]>()
  for (const row of departments.value) {
    if (typeof row.parent_id !== 'number') continue
    const list = children.get(row.parent_id) ?? []
    list.push(row.id)
    children.set(row.parent_id, list)
  }
  const excluded = new Set<number>()
  const pending = props.editingId ? [props.editingId] : []
  while (pending.length) {
    const id = pending.pop()!
    if (excluded.has(id)) continue
    excluded.add(id)
    for (const child of children.get(id) ?? []) pending.push(child)
  }
  const root = rootAllowed.value ? [{ value: 'root', label: '无上级（顶级部门）' }] : []
  return [...root, ...departments.value
    .filter(row => row.is_active !== false && !excluded.has(row.id) && (props.editingId || row.can_create_child))
    .map(row => ({ value: row.id, label: [row.name, row.code, '#' + row.id].filter(Boolean).join(' · ') }))]
})
// 看不到原上级时必须主动选定。新建或查看到根节点时可以直接按一级保存。
const selected = computed(() => parent.value ?? (rootAllowed.value && (parent.value === null || !props.editingId || props.initialParent === null) ? 'root' : undefined))
const ready = computed(() => !loading.value && !error.value && options.value.some(option => option.value === selected.value))
const level = computed(() => {
  if (selected.value === 'root') return 1
  const ancestor = departments.value.find(row => row.id === selected.value)
  return ancestor?.hierarchy_level ? ancestor.hierarchy_level + 1 : undefined
})
function choose(value: number | string) { parent.value = value === 'root' ? null : Number(value) }
function popupRoot(node: HTMLElement) { return node.closest<HTMLElement>('.ant-modal-content') ?? document.body }
watch(ready, value => emit('ready', value), { immediate: true })
onBeforeUnmount(() => emit('ready', false))
</script>

<template>
  <a-form-item label="上级部门" html-for="business-parent_id">
    <a-select id="business-parent_id" :value="selected" :options="options" show-search option-filter-prop="label"
      placeholder="选择上级部门" :disabled="disabled || loading || !!error" :get-popup-container="popupRoot" @change="choose" />
    <p v-if="error" role="alert">{{ error }} <a-button @click="load">重试</a-button></p>
    <p v-else-if="loading" role="status">正在读取部门…</p>
    <p v-else-if="ready" role="status">{{ level ? '保存后为第 ' + level + ' 级部门' : '当前可见范围内无法核对完整层级' }}</p>
    <p v-else role="status">{{ options.length ? '请选择上级部门。' : '当前没有可选的上级部门。' }}</p>
  </a-form-item>
</template>
<style scoped>
p { margin:4px 0 0; color:var(--muted) }
</style>
