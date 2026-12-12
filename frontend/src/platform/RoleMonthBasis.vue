<script setup lang="ts">
/** 项目经理核对本人业绩、实播时长，或将一笔确认结款拆给当月项目成员。 */
import { computed, ref, watch } from 'vue'
import { ApiError, errorMessage, readQuery, request } from './api'
import { useLatestQuery } from './search'
import UiIcon from '../shared/UiIcon.vue'
import { display } from './businessResources'
const props=defineProps<{projectId:number; roles:string[]}>()
const now=new Date()
const month=ref(now.getFullYear()+'-'+String(now.getMonth()+1).padStart(2,'0'))
const role=ref(props.roles.includes('HOST')?'HOST':props.roles[0]||'HOST'),kind=ref('SETTLEMENT'),source=ref('')
type Person={employee:number;name?:string;seconds?:number;gsv?:string|null;amount?:string|null;issue:string;
  members:number[];participants?:number[];attributions?:number[];duty?:number[]}
type Sheet={rows?:Person[];settlements:{id:number;label:string}[];version?:string;revision?:number;note?:string;settlement_amount?:string;other_allocated?:string|null;writable:boolean}
const sheet=ref<Sheet>(),amounts=ref<Record<string,string>>({}),note=ref(''),loading=ref(false),saving=ref(false),error=ref(''),notice=ref('')
const query=useLatestQuery()
const choices=ref<Sheet['settlements']>([])
// 未选原单时接口只返回可见的候选项，不能将缺少 rows 理解为没有成员。
const empty=computed(()=>{
  if (!month.value) return { icon:'document', title:'请选择业务月份', hint:'选择月份后可查看对应的业绩归属。' }
  if (kind.value==='SETTLEMENT' && !source.value) {
    if (!choices.value.length) return {
      icon:'document', title:'本月暂无可选结算单',
      hint:'可切换业务月份，或与财务核对该项目的结算确认情况。', refresh:true,
    }
    return { icon:'document', title:'请选择结算单', hint:'本月有 '+choices.value.length+' 笔可选结算。选择上方结算单后，可核对金额和人员明细。' }
  }
  if (!sheet.value?.rows?.length) return {
    icon:'accounts', title:'该月没有此角色的已确认成员。', hint:'请切换项目角色或业务月份，也可以在“项目人员”中核对成员和生效日期。', refresh:true,
  }
  return null
})
const path=computed(()=>'/api/pm/projects/'+props.projectId+'/role-month-basis/')
function cents(value:string) {
  if(!/^\d+(\.\d{1,2})?$/.test(value))return undefined
  const [yuan, jiao='']=value.split('.')
  return BigInt(yuan)*100n+BigInt(jiao.padEnd(2,'0'))
}
const remaining=computed(()=>{
  const data=sheet.value
  if (!data?.settlement_amount || data.other_allocated==null)return undefined
  const applied=Object.values(amounts.value).filter(v=>v.trim()!=='').map(cents)
  if(applied.some(v=>v===undefined))return undefined
  const balance=cents(data.settlement_amount)!-cents(data.other_allocated)!-applied.reduce<bigint>((a,v)=>a+v!,0n)
  const magnitude=balance<0n?-balance:balance
  return (balance<0n?'-':'')+String(magnitude/100n)+'.'+String(magnitude%100n).padStart(2,'0')
})
async function load(){
  const signal=query.begin()
  sheet.value=undefined;error.value='';amounts.value={};note.value='';loading.value=true
  if(!month.value || !role.value){loading.value=false;return}
  const q=new URLSearchParams({period_month:month.value,role_code:role.value,kind:kind.value})
  if(kind.value==='SETTLEMENT' && source.value)q.set('settlement_id',source.value)
  try{
    const result=await readQuery<Sheet>(path.value+'?'+q,signal)
    if(signal.aborted)return
    choices.value=result.settlements
    sheet.value=result;note.value=result.note??''
    for(const row of result.rows??[])if(row.amount!=null)amounts.value[row.employee]=row.amount
  }catch(e){
    if (signal.aborted) return
    if (e instanceof ApiError && e.status===403) choices.value=[]
    error.value=errorMessage(e)
  }
  finally{if(!signal.aborted)loading.value=false}
}
// 同步清理上一个条件的单号，合并同一轮的变化，只发起一次读取。
const filters=[month,role,kind,()=>props.projectId] as const
watch(filters,()=>{source.value='';choices.value=[]},{flush:'sync'})
watch([...filters,source],()=>{notice.value='';void load()},{immediate:true})
const ready=computed(()=>sheet.value?.writable && sheet.value.version && sheet.value.rows?.length &&
  !sheet.value.rows.some(r=>r.issue) && !!note.value.trim() && !loading.value && !saving.value)
async function confirm(){
  if(!ready.value)return
  saving.value=true;error.value='';notice.value=''
  try{
    const result=await request<{id:number;revision:number}>(path.value,'POST',{period_month:month.value,role_code:role.value,
      kind:kind.value,version:sheet.value!.version,note:note.value,amounts:kind.value==='SETTLEMENT'?amounts.value:{},
      ...(kind.value==='SETTLEMENT'?{settlement_id:Number(source.value)}:{})})
    await load();notice.value='已确认归属单 #'+result.id+'，第 '+result.revision+' 版'
  }catch(e){error.value=e instanceof ApiError && e.status===400?'请核对人员和金额、确认说明及最新原单。合计分配不得超过同笔项目结款。':errorMessage(e)}
  finally{saving.value=false}
}
</script>
<template>
  <section class="role-basis" aria-label="月度业绩归属" :aria-busy="loading">
    <div class="basis-fields">
      <label>业务月份<input v-model="month" type="month" :disabled="saving" /></label>
      <label>项目角色
        <select v-model="role" :disabled="saving">
          <option v-for="r in roles.length ? roles : [role]" :key="r" :value="r">{{ display('role_code',r) }}</option>
        </select>
      </label>
      <label>核对依据
        <select v-model="kind" :disabled="saving">
          <option value="SETTLEMENT">个人结款归属</option>
          <option value="HOURS">共享池实播时长</option>
          <option value="RANK">个人 GSV 排名</option>
        </select>
      </label>
      <label v-if="kind==='SETTLEMENT'">财务确认结算
        <select v-model="source" :disabled="loading || saving || !choices.length">
          <option value="">{{ loading ? '正在读取…' : choices.length ? '选择结算单' : '暂无可选结算单' }}</option>
          <option v-for="s in choices" :key="s.id" :value="String(s.id)">{{ s.label }}</option>
        </select>
      </label>
    </div>

    <p v-if="loading" class="basis-loading" role="status">正在读取当月原单…</p>
    <a-alert v-if="error" :message="error" type="error" show-icon role="alert">
      <template v-if="!sheet" #action><a-button size="small" @click="load">重试</a-button></template>
    </a-alert>
    <p v-if="notice" class="basis-success" role="status">{{ notice }}</p>

    <template v-if="!loading && (!error || sheet)">
      <div class="basis-heading">
        <h3>{{ kind==='SETTLEMENT' ? '结款归属明细' : kind==='RANK' ? '个人 GSV 排名依据' : '实播时长明细' }}</h3>
        <span v-if="sheet?.rows?.length" class="basis-count">{{ sheet.rows.length }} 人</span>
        <span v-if="sheet?.revision">最近确认版本 {{ sheet.revision }}</span>
        <span v-if="sheet && !sheet.writable" class="basis-access">只读</span>
      </div>

      <div v-if="sheet?.settlement_amount" class="basis-totals">
        <p>结算确认金额 <strong>{{ sheet.settlement_amount }}</strong> 元</p>
        <p v-if="remaining!=null" :class="{ over:remaining.startsWith('-') }">本单待归属余额 <strong>{{ remaining }}</strong> 元</p>
      </div>
      <div v-if="empty" class="basis-empty" role="status">
        <span class="basis-symbol"><UiIcon :name="empty.icon" /></span>
        <strong>{{ empty.title }}</strong>
        <p>{{ empty.hint }}</p>
        <p v-if="sheet?.note">确认依据 {{ sheet.note }}</p>
        <a-button v-if="empty.refresh" class="query-action" :disabled="saving" @click="load">
          <UiIcon name="refresh" />重新查询
        </a-button>
      </div>

      <template v-else-if="sheet?.rows?.length">
        <div class="basis-table">
          <table>
            <thead><tr>
              <th scope="col">员工</th>
              <th scope="col">{{ kind==='SETTLEMENT' ? '个人结款（元）' : kind==='RANK' ? '确认 GSV（元）' : '实播时长' }}</th>
              <th scope="col">原单依据</th>
            </tr></thead>
            <tbody>
              <tr v-for="r in sheet.rows" :key="r.employee">
                <td>{{ r.name || '员工 #'+r.employee }}</td>
                <td>
                  <input v-if="kind==='SETTLEMENT'" v-model="amounts[r.employee]" :aria-label="'个人结款 '+(r.name||r.employee)"
                    inputmode="decimal" maxlength="22" placeholder="待归属" :disabled="!sheet.writable || saving" />
                  <span v-else-if="kind==='RANK'">{{ r.gsv ?? '待核对' }}</span>
                  <span v-else-if="r.seconds==null">待核对</span>
                  <span v-else>{{ Math.floor(r.seconds/3600) }} 小时 {{ Math.floor((r.seconds%3600)/60) }} 分 {{ r.seconds%60 }} 秒</span>
                </td>
                <td :class="{ issue:r.issue }">{{ r.issue || ('成员 #'+r.members.join('、')) }}<span v-if="r.participants?.length"> · 参与段 #{{ r.participants.join('、') }}</span>
                  <span v-if="r.attributions?.length"> · 归因 #{{ r.attributions.join('、') }}</span><span v-if="r.duty?.length"> · 交接核准 #{{ r.duty.join('、') }}</span>
                </td>
              </tr>
            </tbody>
          </table>
        </div>
        <p v-if="kind==='SETTLEMENT' && sheet.writable" class="basis-help">未分清的个人金额留空。</p>
        <label>确认依据<textarea v-model="note" rows="3" maxlength="500" :disabled="!sheet.writable || saving" /></label>
        <div v-if="sheet.writable" class="basis-confirm">
          <span v-if="sheet.rows.some(r=>r.issue)">请先核对表中的原单问题。</span>
          <span v-else-if="!note.trim()">填写确认依据后即可提交。</span>
          <a-button type="primary" :disabled="!ready" :loading="saving" @click="confirm">确认月度归属</a-button>
        </div>
      </template>
    </template>
  </section>
</template>
<style scoped>
.role-basis { display:grid; gap:12px; grid-template-columns:minmax(0,1fr) }
.basis-fields { display:flex; gap:12px; flex-wrap:wrap }
.role-basis label { display:grid; gap:4px; min-width:0 }
.basis-fields :is(select,input), .role-basis textarea { min-width:0; max-width:100% }
.role-basis p, .role-basis h3 { margin:0 }
.basis-heading, .basis-totals, .basis-confirm { display:flex; flex-wrap:wrap; gap:8px 12px; align-items:center; color:var(--muted); font-size:13px }
.basis-heading h3 { color:var(--ink); font-size:16px; font-weight:600 }
.basis-access { margin-left:auto }
.basis-symbol { display:none }
.basis-empty { display:grid; justify-items:center; text-align:center; gap:8px; padding:20px 8px }
.basis-empty p, .basis-help { color:var(--muted) }
.basis-success { color:var(--tone-teal-fg) }
.basis-table { overflow:auto }
.basis-table table { width:100%; border-collapse:collapse }
.basis-table th, .basis-table td { text-align:left; padding:8px; border-bottom:1px solid var(--line); overflow-wrap:anywhere }
.basis-table input { width:9em }
.basis-totals strong { color:var(--ink); font-size:16px }
.basis-table .issue, .basis-totals .over strong { color:var(--el-color-danger-text) }
.basis-confirm button { margin-left:auto }
@media screen and (min-width:761px) {
  .role-basis { gap:16px; font-variant-numeric:tabular-nums }
  .role-basis label { gap:6px; color:var(--muted); font-size:13px }
  .basis-fields {
    display:grid; gap:12px; align-items:end; grid-template-columns:minmax(156px,1fr) minmax(114px,.8fr) minmax(166px,1.15fr) minmax(0,1.5fr);
    background:var(--web-surface-quiet); border-radius:var(--radius-lg); padding:16px
  }
  .basis-fields:not(:has(label:nth-child(4))) { grid-template-columns:repeat(3,minmax(0,1fr)) }
  .basis-fields :is(select,input) { width:100%; height:var(--web-field-height); text-overflow:ellipsis }
  .basis-fields select:enabled { cursor:pointer }
  .basis-heading { margin-top:4px }
  .basis-count, .basis-access { background:var(--primary-soft); color:var(--web-blue); border-radius:var(--radius-sm); padding:2px 8px }
  .basis-loading { text-align:center; padding:40px 0; color:var(--muted) }
  .basis-empty { align-content:center; border:1px solid var(--line); border-radius:var(--radius-lg); padding:40px 24px; min-height:240px }
  .basis-symbol { display:grid; place-items:center; width:48px; height:48px; margin-bottom:6px; color:var(--web-blue); background:var(--primary-soft); border-radius:50% }
  .basis-symbol .ui-icon { width:24px; height:24px }
  .basis-empty strong { font-size:16px; color:var(--ink) }
  .basis-empty p { line-height:1.6; max-width:min(100%,36em); overflow-wrap:anywhere }
  .basis-empty button { margin-top:8px }
  .basis-empty button .ui-icon { width:16px; height:16px }
  .basis-totals { gap:12px 32px }
  .basis-totals strong { font-size:20px; margin-inline:4px }
  .basis-totals p + p:not(.over) strong { color:var(--web-blue) }
  .basis-table { border:1px solid var(--line); border-radius:var(--radius-lg) }
  .basis-table :is(th,td) { padding:12px 16px; line-height:1.5 }
  .basis-table th { font-weight:var(--fw-medium); background:var(--el-table-header-bg-color); color:var(--el-table-header-text-color) }
  .basis-table th:first-child { width:22% }
  .basis-table th:nth-child(2) { width:30% }
  .basis-table tbody tr:hover { background:var(--el-table-row-hover-bg-color) }
  .basis-table tbody tr:last-child td { border-bottom:0 }
  .basis-table input { text-align:right; width:100% }
  .basis-help { margin-top:-8px; font-size:13px }
  .role-basis textarea { resize:vertical; width:100% }
  .basis-confirm { border-top:1px solid var(--line); padding-top:16px }
}
</style>
