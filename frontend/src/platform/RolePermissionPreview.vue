<script setup lang="ts">
/** 从已保存的角色配置逐项展示；同一操作在不同范围的字段保持独立。 */
import { computed, onMounted, ref } from 'vue'
import type { Authorizations, Department, GrantRule } from '../shared/types'
import { errorMessage, request } from './api'
import { indexPermissions, menuLabel, scopes, systemName } from './permissionCatalog'

export type PreviewCatalog = { catalog:ReturnType<typeof indexPermissions>; departments:Department[] }
const props = defineProps<{ roleId:number; readCatalog:() => Promise<PreviewCatalog> }>()
const source = ref<PreviewCatalog>()
const authorization = ref<Authorizations>()
const error = ref('')
async function load() {
  error.value = ''
  try {
    const [data, rules] = await Promise.all([
      props.readCatalog(), request<Authorizations>(`/api/rbac/roles/${props.roleId}/authorizations/`),
    ])
    source.value = data
    authorization.value = rules
  } catch (reason) { error.value = errorMessage(reason) }
}
const features = computed(() => {
  const groups = new Map<string,{ key:string; title:string; grants:GrantRule[] }>()
  for (const rule of authorization.value?.grants || []) {
    const p = source.value?.catalog.byCode.get(rule.action)
    const key = p?.resource ?? rule.action
    if (!groups.has(key)) groups.set(key,{key, title:p ? systemName(p.module,p.module_name) + ' / ' + p.resource_name : '功能名称待核对',grants:[]})
    groups.get(key)!.grants.push(rule)
  }
  return Array.from(groups.values()).sort((a,b) => a.title.localeCompare(b.title,'zh-CN'))
})
const menus = computed(() => (authorization.value?.menus || []).map(code => {
  const p = source.value?.catalog.byCode.get(code)
  return p ? menuLabel(p) : '菜单名称待核对'
}))
function range(rule: GrantRule) {
  if (rule.scope === 'CUSTOM') return '指定部门 · ' + rule.departments.map(id =>
    source.value?.departments.find(d => d.id === id)?.name || '部门名称待核对').join('、')
  return scopes.find(s => s.value === rule.scope)?.label || '范围待核对'
}
function shownFields(rule: GrantRule) {
  const catalog = source.value?.catalog.byCode
  return rule.fields.flatMap(f => {
    const p = catalog?.get(f.code)
    const access = []
    if (f.read_state === 'PLAIN') access.push('明文可见')
    if (f.read_state === 'MASKED' && p?.has_masker) access.push('脱敏可见')
    if (f.can_write) access.push('可写入')
    return access.length ? [{code:f.code,name:p?.name || '字段名称待核对',access:access.join('、')}] : []
  })
}
onMounted(load)
</script>

<template>
  <section class="role-preview" aria-label="角色授权明细">
    <a-alert v-if="error" type="error" :message="error" show-icon><template #action><a-button size="small" @click="load">重试</a-button></template></a-alert>
    <p v-else-if="!authorization" role="status">正在读取角色授权…</p>
    <template v-else>
      <h4>可见菜单</h4><p>{{ menus.join('；') || '未配置菜单入口' }}</p>
      <h4>功能与字段</h4>
      <p v-if="!features.length">未配置操作权限</p>
      <details v-for="feature in features" :key="feature.key" :open="features.length === 1">
        <summary>{{ feature.title }} · {{ feature.grants.length }} 项授权</summary>
        <div v-for="(rule,i) in feature.grants" :key="i" class="preview-rule">
          <strong>{{ source?.catalog.byCode.get(rule.action)?.name || '操作名称待核对' }}</strong><span>数据范围 · {{ range(rule) }}</span>
          <ul v-if="shownFields(rule).length"><li v-for="field in shownFields(rule)" :key="field.code">{{ field.name }} · {{ field.access }}</li></ul>
          <small v-else>此项未授予可读或可写的受控字段</small>
        </div>
      </details>
    </template>
  </section>
</template>

<style scoped>
.role-preview { margin:0 0 12px; padding:12px 16px; background:var(--canvas); border:1px solid var(--line); border-radius:8px; overflow-wrap:anywhere }
.role-preview h4 { margin:0 0 4px }
.role-preview p { margin:0 0 12px; color:var(--muted) }
.role-preview details { padding:8px 0; border-top:1px solid var(--line) }
.role-preview summary { cursor:pointer }
.preview-rule { display:grid; gap:4px; padding:8px 16px }
.preview-rule span,.preview-rule small { color:var(--muted) }
.preview-rule ul { margin:0; padding-left:16px }
</style>
