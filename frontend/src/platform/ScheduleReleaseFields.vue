<script setup lang="ts">
/** 逐日扩大本次发布范围，选择的是经办人核对过的具体班次版本。 */
import { computed, ref, watch } from 'vue'
import { formatDateTime } from '../shared/dateTime'
import type { Page } from '../shared/types'
import { allPages, errorMessage, request } from './api'
import ScheduleCrew, {type SchedulePerson} from './ScheduleCrew.vue'

type Plan = {id:number; business_date:string; shift_code:string; project_room_id:number; room_name?:string; planned_start_at:string;
  planned_end_at:string; base_revision_no:number; status_code:string; release_crew?:SchedulePerson[]; staffing_status?:string}
function needsReview(plan:Plan) {return !!plan.staffing_status && plan.staffing_status!=='CLEAR' && plan.status_code!=='CANCELLED'}
type Selection = {id:number; revision_no:number}
const props = defineProps<{project?:number; batch?:number; disabled?:boolean}>()
const first = defineModel<string>('first')
const last = defineModel<string>('last')
const chosen = defineModel<Selection[]>('chosen')
const plans = ref<Plan[]>([]), loading = ref(false), error = ref('')
const oneDay = 86400000
let generation = 0
let pendingSelection: Selection[] = []
const days = computed(() => first.value && last.value ? 1 + (Date.parse(last.value)-Date.parse(first.value))/oneDay : 0)

function setFirst(value:string) {
  const start = value || undefined
  first.value = start
  last.value = start
}
function extend(delta:number) {
  if (!last.value || days.value+delta < 1 || days.value+delta > 7) return
  last.value = new Date(Date.parse(last.value) + delta*oneDay).toISOString().slice(0,10)
}
function select(plan:Plan, checked:boolean) {
  const other = (chosen.value ?? []).filter(row=>row.id !== plan.id)
  pendingSelection = checked ? [...other, {id:plan.id,revision_no:plan.base_revision_no}] : other
  chosen.value = pendingSelection
}

watch(() => [props.project, props.batch, first.value, last.value] as const, async ([project,batch,start,end], old) => {
  const token = ++generation
  if (project!==old?.[0] || batch!==old?.[1] || start!==old?.[2]) pendingSelection = []
  chosen.value = []
  plans.value = []
  error.value = ''
  loading.value = false
  if (!project || !start || !end || !(days.value >= 1 && days.value <= 7)) return
  loading.value = true
  try {
    const path = '/api/pm/schedule-releases/'+(batch ? batch+'/' : '')+'options/'
    const params = new URLSearchParams({project_id:String(project), date_from:start, date_to:end, page_size:'100'})
    const firstPage = await request<Page<Plan>>(path+'?'+params)
    const rows = await allPages(path,firstPage)
    if (token !== generation) return
    const revisions = new Map(rows.filter(row=>!needsReview(row)).map(row=>[row.id,row.base_revision_no]))
    plans.value = rows
    pendingSelection = pendingSelection.filter(row=>row.revision_no===revisions.get(row.id))
    chosen.value = pendingSelection
  } catch (reason) {
    if (token===generation) error.value = errorMessage(reason)
  } finally {
    if (token===generation) loading.value=false
  }
}, {immediate:true})
</script>
<template>
  <section class="release-fields" aria-label="发布范围与班次">
    <label class="first-day">首个业务日<input type="date" :value="first" :disabled="disabled" @input="setFirst(($event.target as HTMLInputElement).value)"></label>
    <div v-if="days" class="range-tools"><span>至 {{ last }}，共 {{ days }} 天</span>
      <a-button size="small" :disabled="disabled || days<=1" @click="extend(-1)">减少一天</a-button>
      <a-button size="small" :disabled="disabled || days>=7" @click="extend(1)">增加一天</a-button>
    </div>
    <a-alert v-if="error" role="alert" type="error" :message="error" show-icon />
    <p v-else-if="loading" role="status">正在读取班次…</p>
    <p v-else-if="project && days && !plans.length" role="status">所选日期没有可发布的班次。</p>
    <fieldset v-else-if="plans.length" :disabled="disabled"><legend>选择发布班次</legend>
      <label v-for="plan in plans" :key="plan.id" class="release-plan">
        <input type="checkbox" :disabled="needsReview(plan)" :checked="chosen?.some(row=>row.id===plan.id)" @change="select(plan,($event.target as HTMLInputElement).checked)">
        <span>{{ plan.business_date }} · {{ plan.shift_code }} 班 · {{ plan.room_name ?? ('直播间关联 #'+plan.project_room_id) }}
          <small>{{ formatDateTime(plan.planned_start_at) }} 至 {{ formatDateTime(plan.planned_end_at) }} · 第 {{ plan.base_revision_no }} 版{{ plan.status_code==='CANCELLED' ? ' · 已取消' : '' }}</small>
          <ScheduleCrew v-if="plan.release_crew?.length" :people="plan.release_crew" />
          <small v-if="needsReview(plan)" class="review-note">{{plan.staffing_status==='REVIEW_REQUIRED' ? '任职有变动，请先到排班列表复核任职。' : plan.staffing_status==='BLOCKED' ? '任职未覆盖整班，请到排班列表核对任职。' : '请联系排班经办人核对人员任职。'}}</small>
        </span>
      </label>
    </fieldset>
  </section>
</template>
<style scoped>
.release-fields { grid-column:1 / -1; min-width:0; display:grid; gap:10px }
.first-day { display:grid; gap:5px }
.first-day input { width:100%; min-height:34px; border:1px solid var(--border,#d9d9d9); border-radius:6px; padding:4px 9px }
.range-tools,.release-plan { display:flex; gap:8px; align-items:center; flex-wrap:wrap }
fieldset { margin:0; padding:0; border:0; min-width:0 }
.release-plan { flex-wrap:nowrap; padding:7px 0; border-bottom:1px solid var(--border,#e5e7eb) }
.release-plan small { display:block }
.review-note { color:#92400e; font-weight:500 }
</style>
