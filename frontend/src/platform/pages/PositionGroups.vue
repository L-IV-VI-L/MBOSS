<script setup lang="ts">
/** 岗位按可见的部门标识分组。岗位同名或部门同名时仍分别归入各自部门。 */
import { computed, ref } from 'vue'
import UiIcon from '../../shared/UiIcon.vue'
import { display } from '../businessResources'

type Position = Record<string, any>
type Group = { id:number | null; title:string; positions:Position[] }
const props = defineProps<{ rows:Position[]; names:Map<number,string>; loading:boolean; failed:boolean }>()
const fields = [
  { key:'name', title:'岗位名称' }, { key:'code', title:'岗位编码' }, { key:'default_grade_level', title:'默认岗级' },
  { key:'is_active', title:'启用状态' },
]
const groups = computed(() => {
  const byId = new Map<number | null, Group>()
  for (const row of props.rows) {
    const id = Number.isSafeInteger(row.department_id) && row.department_id > 0 ? row.department_id as number : null
    let group = byId.get(id)
    if (!group) {
      const title = id === null ? '部门未显示' : props.names.get(id) || ('部门 #' + id)
      group = {id, title, positions:[]}
      byId.set(id, group)
    }
    group.positions.push(row)
  }
  const ordered = [...byId.values()].sort((a,b) =>
    Number(a.id === null) - Number(b.id === null) || a.title.localeCompare(b.title,'zh-CN',{numeric:true}) || Number(a.id) - Number(b.id))
  const titles = new Set<string>(), duplicates = new Set<string>()
  for (const group of ordered) {
    if (titles.has(group.title)) duplicates.add(group.title)
    titles.add(group.title)
  }
  return ordered.map(group => ({
    ...group,
    title: duplicates.has(group.title) && group.id !== null ? group.title + ' · #' + group.id : group.title,
    columns: fields.filter(field => group.positions.some(row => Object.hasOwn(row,field.key))),
    hasActions:group.positions.some(row=>row.actions?.length && Number.isSafeInteger(row.id)),
  }))
})

// 刷新或重新聚焦窗口时保留每个部门的折叠选择。首次进入仅展开排在首位的组。
const expanded = ref(new Map<number | null, boolean>())
function isOpen(id:number | null) { return expanded.value.get(id) ?? (groups.value[0]?.id === id) }
function expand(id:number) { expanded.value.set(id,true) }
defineExpose({expand})
</script>
<template>
  <div v-if="loading" class="position-empty" role="status"><a-spin aria-label="正在加载岗位" /></div>
  <a-empty v-else-if="!failed && !groups.length" class="position-empty" description="暂无岗位" />
  <section v-for="group in groups" :key="group.id ?? 'hidden'" class="position-group" :data-department-id="group.id">
    <h3>
      <button class="position-toggle" type="button" :aria-expanded="isOpen(group.id)" :aria-controls="'position-list-' + (group.id ?? 'hidden')" @click="expanded.set(group.id,!isOpen(group.id))">
        <UiIcon name="chevron" /><span class="group-name">{{ group.title }}</span><span class="group-count">{{ group.positions.length }} 个岗位</span>
      </button>
    </h3>
    <div :id="'position-list-' + (group.id ?? 'hidden')" :hidden="!isOpen(group.id)" class="position-list">
      <table v-if="isOpen(group.id) && (group.columns.length || group.hasActions)" :aria-label="group.title + '岗位'">
        <colgroup><col v-for="col in group.columns" :key="col.key" :class="'position-'+col.key"><col v-if="group.hasActions" class="position-actions"></colgroup>
        <thead><tr><th v-for="col in group.columns" :key="col.key" scope="col">{{ col.title }}</th><th v-if="group.hasActions" scope="col">操作</th></tr></thead>
        <tbody><tr v-for="(row,i) in group.positions" :key="row.id ?? i" :data-row-key="row.id">
          <td v-for="col in group.columns" :key="col.key">{{ display(col.key,row[col.key]) }}</td>
          <td v-if="group.hasActions"><slot name="actions" :row="row" /></td>
        </tr></tbody>
      </table>
      <p v-else-if="isOpen(group.id)" class="position-empty">无可显示的岗位字段</p>
    </div>
  </section>
</template>
<style scoped>
.position-empty { margin:0; padding:28px 12px; text-align:center; color:var(--muted) }
.position-group { border-top:1px solid var(--line) }
.position-group h3 { margin:0 }
.position-toggle { display:flex; align-items:center; gap:10px; width:100%; min-height:46px; padding:10px 16px; border:0; background:var(--surface); color:var(--ink); text-align:start; font:inherit; cursor:pointer }
.position-toggle:hover { background:var(--canvas) }
.position-toggle:focus-visible { outline:2px solid var(--primary); outline-offset:-2px }
.position-toggle .ui-icon { flex:none; width:16px; height:16px; color:var(--muted) }
.position-toggle[aria-expanded=true] .ui-icon { transform:rotate(90deg); color:var(--primary) }
.group-name { font-size:15px; font-weight:600; overflow-wrap:anywhere }
.group-count { margin-inline-start:auto; white-space:nowrap; font-size:13px; font-weight:400; color:var(--muted); font-variant-numeric:tabular-nums }
.position-list { overflow-x:auto;container-type:inline-size }
.position-list table { width:100%; border-collapse:collapse; table-layout:fixed; font-variant-numeric:tabular-nums }
.position-list th,.position-list td { padding:8px 16px; text-align:start; overflow-wrap:anywhere }
.position-list th:first-child,.position-list td:first-child { padding-inline-start:42px }
.position-list th { background:var(--canvas); color:var(--muted); font-size:13px; font-weight:500 }
.position-list td { border-top:1px solid var(--line); font-size:14px }
/* 按岗位面板的实际宽度分配列宽，保留部门折叠和已授权的岗位字段。 */
@container (max-width:600px) {
  .position-list th,.position-list td { padding:6px 5px }
  .position-list th:first-child,.position-list td:first-child { padding-inline-start:10px }
  .position-is_active { width:54px }
  .position-actions { width:76px }
}
</style>
