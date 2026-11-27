<script setup lang="ts">
/** 按 Excel 物理行核对即将登记的标准或账单。金额均来自该行的后端预检。 */
import { nextTick, ref, shallowRef, watch } from 'vue'
import RosterSocialBills from './RosterSocialBills.vue'
import RosterWages from './RosterWages.vue'

type Wage = { kind:'wage'; valid_from:string; valid_to:string|null; total:string
  items:{name:string; amount:string; policy:'PRORATE'|'NOT_PRORATE'}[] }
type Social = { kind:'social'; period_month:string; contribution_base:string|null
  items:{name:string; personal:string; employer:string}[] }
export type PayrollReviewRow = {
  line:number; employee_no?:string; status:'READY'|'REUSE'|'ERROR'; messages:string[]
  review?: (Wage|Social) & {previous_version?:number; reason?:string}
  origin?:{assignment_id:number; id:number; version:number}
  personal_amount?:string; employer_amount?:string
}
const props = defineProps<{rows:PayrollReviewRow[]; committed:boolean; kind:'wage'|'social'}>()
const expanded = ref<number>()
const emit = defineEmits<{denied:[]}>()
const original = ref<PayrollReviewRow>()
const opener = shallowRef<HTMLElement>()
watch(() => props.rows, () => { expanded.value = undefined; original.value = undefined })
function openOriginal(row:PayrollReviewRow, event:MouseEvent) {
  opener.value = event.currentTarget as HTMLElement
  original.value = row
}
async function closeOriginal() {
  original.value = undefined
  await nextTick()
  opener.value?.focus({preventScroll:true})
}
function outcome(row:PayrollReviewRow) {
  if (row.status === 'ERROR') return row.messages.join(' ')
  if (row.status === 'REUSE') return '沿用原版本'
  return props.committed ? '已登记' : '待登记草稿'
}
</script>

<template>
  <table class="review" aria-label="逐行核对工资或社保">
    <thead><tr><th scope="col">工号 / Excel 行</th><th scope="col">{{kind==='wage'?'生效期':'所属月'}}</th>
      <th scope="col" class="amount">{{kind==='wage'?'工资标准合计（元）':'社保合计（元）'}}</th><th scope="col">处理结果</th></tr></thead>
    <tbody v-for="row in rows" :key="row.line">
      <tr class="summary">
        <th scope="row">{{row.employee_no || '—'}}<small>Excel 第 {{row.line}} 行</small></th>
        <td class="period">
          <template v-if="row.review?.kind==='wage'"><time :datetime="row.review.valid_from">{{row.review.valid_from}}</time> 起
            <small v-if="row.review.valid_to">至 {{row.review.valid_to}} 前</small></template>
          <template v-else-if="row.review?.kind==='social'">{{row.review.period_month}}</template><template v-else>—</template>
        </td>
        <td class="amount">
          <template v-if="row.review?.kind==='wage'"><span class="narrow">标准合计 </span>{{row.review.total}}</template>
          <template v-else-if="row.review?.kind==='social'">个人 {{row.personal_amount}}<br/>单位 {{row.employer_amount}}</template>
          <template v-else>—</template>
        </td>
        <td class="outcome"><span>{{outcome(row)}}</span><template v-if="row.review"><br/>
          <button type="button" class="expand" :aria-expanded="expanded===row.line" :aria-controls="expanded===row.line?'payroll-review-'+row.line:undefined"
            :aria-label="(expanded===row.line?'收起':'核对')+' '+row.employee_no+' 的金额明细'"
            @click="expanded=expanded===row.line?undefined:row.line">{{expanded===row.line?'收起明细':'核对明细'}}</button></template>
          <template v-if="committed && row.origin"><br/><button type="button" class="expand"
            :aria-label="'查看 '+row.employee_no+' 的原单版本 '+row.origin.version" @click="openOriginal(row,$event)">查看原单 · 版本 {{row.origin.version}}</button></template></td>
      </tr>
      <tr v-if="row.review && expanded===row.line" :id="'payroll-review-'+row.line" class="detail"><td colspan="4">
        <p v-if="row.review.previous_version">更正版本 {{row.review.previous_version}} · {{row.review.reason}}</p>
        <table v-if="row.review.kind==='wage'" :aria-label="row.employee_no+' 工资构成'">
          <thead><tr><th scope="col">工资项目</th><th scope="col">出勤口径</th><th scope="col" class="amount">标准金额（元）</th></tr></thead>
          <tbody><tr v-for="item in row.review.items" :key="item.name"><th scope="row">{{item.name}}</th>
            <td>{{item.policy==='PRORATE'?'按出勤折算':'全额'}}</td><td class="amount">{{item.amount}}</td></tr></tbody>
        </table>
        <template v-else><p>缴费基数（元） <strong>{{row.review.contribution_base ?? '未登记'}}</strong></p>
          <table :aria-label="row.employee_no+' 社保分项'">
            <thead><tr><th scope="col">险种</th><th scope="col" class="amount">个人（元）</th><th scope="col" class="amount">单位（元）</th></tr></thead>
            <tbody><tr v-for="item in row.review.items" :key="item.name"><th scope="row">{{item.name}}</th>
              <td class="amount">{{item.personal}}</td><td class="amount">{{item.employer}}</td></tr></tbody>
          </table>
        </template>
      </td></tr>
    </tbody>
  </table>
  <template v-if="original?.origin">
    <RosterWages v-if="kind==='wage'" :assignment="original.origin.assignment_id" :source-id="original.origin.id"
      :employee="original.employee_no || '本次任用'" @closed="closeOriginal" @denied="emit('denied')" />
    <RosterSocialBills v-else-if="original.review?.kind==='social'" :assignment="original.origin.assignment_id"
      :source-id="original.origin.id" :source-month="original.review.period_month" :employee="original.employee_no || '本次任用'"
      @closed="closeOriginal" @denied="emit('denied')" />
  </template>
</template>

<style scoped>
table{width:100%;border-collapse:collapse;font-variant-numeric:tabular-nums}
.review{margin-top:8px}td,th{text-align:left;vertical-align:top;padding:8px;border-bottom:1px solid var(--line);overflow-wrap:anywhere}
small{display:block;font-size:13px;color:var(--muted);font-weight:400}th[scope=row]{font-weight:600}
.amount{text-align:right}.narrow{display:none}.expand{padding:3px 0;color:var(--primary);background:transparent;border:0;cursor:pointer;font:inherit}
.detail>td{padding:8px 16px;background:var(--canvas)}.detail p{margin:4px 0 8px}.detail table{background:var(--surface)}
@media(max-width:560px){
  .review>thead{position:absolute;width:1px;height:1px;clip-path:inset(50%);overflow:hidden}
  .review,.review>tbody,.detail,.detail>td{display:block}
  .review>tbody{border-bottom:1px solid var(--line)}
  .summary{display:grid;grid-template-columns:minmax(0,1fr) minmax(0,1fr);gap:6px 12px;padding:10px 2px}
  .summary>td,.summary>th{border:0;padding:0}.period{text-align:right}
  .summary>.amount{text-align:left}.outcome{text-align:right}.narrow{display:inline}
  .detail>td{padding:6px}.detail th,.detail td{padding:5px}.expand{min-height:36px}
}
</style>
