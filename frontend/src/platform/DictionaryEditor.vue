<script setup lang="ts">
/** 字典表单只提交可写且变化的字段；隐藏字段不回填，原始编码不可改。 */
import { computed, onMounted, onUnmounted, reactive, ref } from 'vue'
import { onBeforeRouteLeave, onBeforeRouteUpdate } from 'vue-router'
import { Modal, message } from 'ant-design-vue'
import type { DictionaryRecord } from '../shared/types'
import { request, errorMessage } from './api'
import { session } from './session'

const props = defineProps<{ path: string; row: DictionaryRecord | null; createFields: string[] }>()
const emit = defineEmits<{ close: []; saved: [] }>()
const keys = ['code', 'name', 'description', 'sort_order', 'is_active'] as const
const labels = { code: '编码', name: '名称', description: '说明', sort_order: '排序', is_active: '启用' }
const form = reactive({ code: '', name: '', description: '', sort_order: 0, is_active: true })
const original = ref<DictionaryRecord | null>(props.row), error = ref(''), busy = ref(false), saving = ref(false)
const editable = computed(() => props.row ? original.value?.editable_fields ?? [] : props.createFields)
const visible = computed(() => keys.filter(key => props.row ? original.value?.[key] !== undefined : editable.value.includes(key)))
const dirty = computed(() => visible.value.some(key => editable.value.includes(key) && form[key] !== (props.row ? original.value?.[key] : { code: '', name: '', description: '', sort_order: 0, is_active: true }[key])))
let disposed = false, generation = 0

/** 进入编辑及重新激活均读取最新权限；仅恢复仍可读写的草稿。 */
async function read() {
  if (!props.row) return
  const pending = Object.fromEntries(visible.value.filter(key => editable.value.includes(key) && form[key] !== original.value?.[key]).map(key => [key, form[key]]))
  const current = ++generation
  original.value = null; busy.value = true; error.value = ''
  try {
    const data = await request<DictionaryRecord>(`${props.path}${props.row.id}/`)
    if (disposed || current !== generation) return
    original.value = data
    for (const key of visible.value) Object.assign(form, { [key]: key in pending && editable.value.includes(key) ? pending[key] : data[key] })
  } catch (reason) { if (!disposed && current === generation) error.value = errorMessage(reason) }
  finally { if (!disposed && current === generation) busy.value = false }
}
function discard(): Promise<boolean> {
  if (!dirty.value) return Promise.resolve(true)
  return new Promise(resolve => Modal.confirm({ title: '放弃未保存的字典修改？', okText: '放弃修改', cancelText: '继续编辑', onOk: () => resolve(true), onCancel: () => resolve(false) }))
}
async function close() { if (!saving.value && await discard()) emit('close') }
async function submit() {
  if (busy.value || saving.value) return
  const values = Object.fromEntries(visible.value.filter(key => editable.value.includes(key) && (!props.row || form[key] !== original.value?.[key])).map(key => [key, form[key]]))
  if (!Object.keys(values).length) return
  const apply = async () => {
    saving.value = true; error.value = ''
    try { await request(props.row ? `${props.path}${props.row.id}/` : props.path, props.row ? 'PATCH' : 'POST', values); message.success('字典已保存'); emit('saved') }
    catch (reason) { error.value = errorMessage(reason) }
    finally { saving.value = false }
  }
  if (props.row && 'is_active' in values) Modal.confirm({ title: '确认修改启用状态？', content: '停用类型会阻止其选项继续维护，已有记录会保留。', okText: '确认修改', cancelText: '取消', onOk: apply })
  else await apply()
}
function unload(event: BeforeUnloadEvent) { if (dirty.value) { event.preventDefault(); event.returnValue = '' } }
function invalid(info: { errorFields: { name: (string | number)[] }[] }) {
  // 校验失败后将焦点送到首个错误字段，键盘用户无需逐项寻找。
  const key = info.errorFields[0]?.name[0]
  if (key) document.getElementById(`dictionary-${key}`)?.focus()
}
function refresh() { if (!busy.value && !saving.value && document.visibilityState === 'visible') void read() }
async function leave() {
  if (!session.user || session.user.must_change_password || !session.menus.some(menu => menu.code === 'infra.dictionary.menu.manage')) return true
  return !saving.value && await discard()
}
onBeforeRouteLeave(leave); onBeforeRouteUpdate(leave)
onMounted(() => {
  if (props.row) for (const key of keys) if (props.row[key] !== undefined) Object.assign(form, { [key]: props.row[key] })
  void read(); window.addEventListener('focus', refresh); window.addEventListener('beforeunload', unload); document.addEventListener('visibilitychange', refresh)
})
onUnmounted(() => { disposed = true; generation++; window.removeEventListener('focus', refresh); window.removeEventListener('beforeunload', unload); document.removeEventListener('visibilitychange', refresh) })
</script>
<template>
  <a-drawer open :title="row ? '编辑字典' : '新建字典'" :width="560" :mask-closable="false" :closable="!saving" :keyboard="!saving" @close="close">
    <a-alert v-if="error" :message="error" type="error" role="alert" show-icon class="form-alert" />
    <a-button v-if="row" :loading="busy" :disabled="saving" class="form-alert" @click="read">重新读取</a-button>
    <a-spin :spinning="busy"><a-form layout="vertical" :model="form" @finish="submit" @finish-failed="invalid">
      <a-form-item v-for="key in visible" :key="key" :label="labels[key]" :html-for="`dictionary-${key}`" :name="key" :rules="['code', 'name'].includes(key) ? [{ required: true, message: `请填写${labels[key]}` }] : []">
        <a-switch v-if="key === 'is_active'" :id="`dictionary-${key}`" v-model:checked="form.is_active" :aria-label="labels[key]" :disabled="!editable.includes(key) || saving || busy" />
        <a-input-number v-else-if="key === 'sort_order'" :id="`dictionary-${key}`" v-model:value="form.sort_order" :min="0" :max="2147483647" :precision="0" :disabled="!editable.includes(key) || saving || busy" />
        <a-input v-else :id="`dictionary-${key}`" v-model:value="form[key]" :name="`dictionary_${key}`" autocomplete="off" :spellcheck="key !== 'code'" :maxlength="key === 'code' ? 48 : key === 'name' ? 64 : 255" :disabled="!!row && key === 'code' || !editable.includes(key) || saving || busy" />
      </a-form-item>
      <p v-if="!row" class="muted">编码使用小写字母开头的字母、数字或下划线，保存后不可修改。</p>
      <a-button v-if="editable.length" type="primary" html-type="submit" :loading="saving" :disabled="busy">保存字典</a-button>
      <p v-else class="muted">当前没有可编辑字段。</p>
    </a-form></a-spin>
  </a-drawer>
</template>
