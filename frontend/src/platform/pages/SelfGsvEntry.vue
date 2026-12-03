<script setup lang="ts">
import { computed, onBeforeUnmount, onMounted, ref, shallowRef } from 'vue'
import { Modal } from 'ant-design-vue'
import { ApiError, errorMessage, request, saveSelfGsv } from '../api'
import { decimalYuan, displayYuan, intervalLabel, microYuan, roleNames, statusNames, type ReadingTarget, type SelfGsvRow } from './selfGsv'
import GsvScreenshot from './GsvScreenshot.vue'
const props=defineProps<{row:SelfGsvRow; review:boolean; historyOnly:boolean}>()
const emit=defineEmits<{close:[]; saved:[notice:string]; refresh:[]}>()
const entry=props.row.entry
const before=ref(entry?.before??''), after=ref(entry?.after??'')
const file=shallowRef<File|null>(null), afterFile=shallowRef<File|null>(null)
const beforeReadable=ref(false), afterReadable=ref(false), checkingBefore=ref(false), checkingAfter=ref(false)
const editing=ref(!props.historyOnly && !props.review && props.row.can_write && (!entry || entry.status==='DRAFT'))
const portions=ref<Record<number,string>>({})
const historyRevision=ref<number|null>(props.historyOnly?props.row.history[0]?.revision??null:null)
const busy=ref(false), error=ref(''), conflict=ref(false)
const recognition=computed(()=>({participant:props.row.participant_id,revision:entry?.revision??0,before:before.value,after:after.value}))
function fillReading(target:ReadingTarget,amount:string) {
  if(!editing.value || busy.value || conflict.value) return
  if(target==='before') before.value=amount
  else after.value=amount
}
function refreshRequired(status:403|409) {
  conflict.value=true
  error.value=status===409 ? '这段登记或经营区间已更新，请重新读取后核对。' : '当前登记权限已变化，请重新读取。'
}
const intervals=props.row.intervals??[]
const split=computed(()=>props.review && props.row.can_review && intervals.length>1)
const difference=computed(()=>{
  const a=microYuan(before.value), b=microYuan(after.value)
  return a===null || b===null || b<a ? null : b-a
})
const hasProof=computed(()=>Boolean(file.value || afterFile.value || entry?.screenshot_url || entry?.screenshot_after_url))
const checkingImages=computed(()=>checkingBefore.value || checkingAfter.value)
const imagesReady=computed(()=>hasProof.value &&
  (!entry?.screenshot_url || beforeReadable.value) && (!entry?.screenshot_after_url || afterReadable.value))
const formatError=computed(()=>{
  if([before.value,after.value].some(value=>value && microYuan(value)===null))
    return '请填写非负金额，整数最多 16 位，小数最多 6 位。'
  if(before.value && after.value && difference.value===null) return '下播读数须大于或等于上播前读数。'
  return ''
})
const draftChanged=computed(()=>before.value!==(entry?.before??'') || after.value!==(entry?.after??'') || !!file.value || !!afterFile.value)
const dirty=computed(()=>draftChanged.value || Object.values(portions.value).some(Boolean))
const canDraft=computed(()=>editing.value && !checkingImages.value && draftChanged.value && !formatError.value && !!(before.value || after.value || hasProof.value))
const canSubmit=computed(()=>editing.value && !checkingImages.value && difference.value!==null && imagesReady.value && (draftChanged.value || entry?.status==='DRAFT' || props.row.confirmation_stale))
const splitDone=computed(()=>{
  if(!split.value) return true
  let sum=0n
  for(const interval of intervals) {
    const value=microYuan(portions.value[interval.id]??'')
    if(value===null) return false
    sum+=value
  }
  return sum===difference.value
})
const title=computed(()=>props.historyOnly?'历史登记':props.review?'复核个人 GSV':editing.value?(entry&&entry.status!=='DRAFT'?'更正个人 GSV':'登记个人 GSV'):'查看个人 GSV')
function canLeave():boolean|Promise<boolean> {
  if(busy.value) return false
  if(!dirty.value) return true
  return new Promise(resolve=>Modal.confirm({title:'放弃本次填写？',content:'已选图片和未保存的读数将随窗口关闭。',
    okText:'放弃填写',cancelText:'继续填写',onOk:()=>resolve(true),onCancel:()=>resolve(false)}))
}
defineExpose({canLeave})
async function close() {if(await canLeave()) emit('close')}
function handleError(reason:unknown) {
  const status=reason instanceof ApiError?reason.status:0
  conflict.value=status===409
  if(conflict.value) error.value='这段登记或经营区间已更新，请重新读取后核对。'
  else if(status===413) error.value='上传文件超过服务器大小限制，请换用较小截图后重试。'
  else if(status===400 && (file.value || afterFile.value)) error.value='登记校验失败，请核对读数，并确认所选截图是可以打开的 PNG 或 JPG。'
  else error.value=errorMessage(reason)
}
async function refresh() {if(await canLeave()) emit('refresh')}
async function save(submit:boolean) {
  if(busy.value || conflict.value || !(submit?canSubmit.value:canDraft.value)) return
  busy.value=true; error.value=''
  try {
    const form=new FormData()
    form.set('expected_revision',String(entry?.revision??0))
    form.set('submit',submit?'1':'0'); form.set('before',before.value); form.set('after',after.value)
    if(file.value) form.set('screenshot',file.value)
    if(afterFile.value) form.set('screenshot_after',afterFile.value)
    await saveSelfGsv(props.row.participant_id,form)
    emit('saved',submit?'登记已提交，已更新本人月累计。':'已保存待补，可继续填写。')
  } catch(reason) {handleError(reason)}
  finally {busy.value=false}
}
async function confirmReview() {
  if(busy.value || conflict.value || !props.row.can_review || !props.row.review_token || !entry || !splitDone.value || props.row.review_issue || !imagesReady.value) return
  busy.value=true; error.value=''
  try {
    const payload={expected_revision:entry.revision,review_token:props.row.review_token,...(split.value?{portions:intervals.map(i=>({interval_id:i.id,amount:portions.value[i.id]}))}:{})}
    await request('/api/pm/self-gsv/'+props.row.participant_id+'/review/','POST',payload)
    emit('saved','复核已确认，个人 GSV 已计入正式业绩归因。')
  } catch(reason) {handleError(reason)}
  finally {busy.value=false}
}
function beforeUnload(e:BeforeUnloadEvent) {if(dirty.value || busy.value) e.preventDefault()}
onMounted(()=>window.addEventListener('beforeunload',beforeUnload))
onBeforeUnmount(()=>window.removeEventListener('beforeunload',beforeUnload))
</script>
<template>
  <a-modal :open="true" :title="title" :width="600" :mask-closable="false" :closable="!busy" @cancel="close">
    <div class="details">
      <div class="context">
        <strong>{{row.project_name}} · {{row.room_name}}</strong>
        <span>{{row.business_date}}　{{intervalLabel(row.joined_at,row.left_at)}}　{{row.employee_name}} · {{roleNames[row.role_code]}}</span>
        <span v-if="entry&&!historyOnly">第 {{entry.revision}} 版 · {{statusNames[entry.status]}}</span>
        <span v-if="row.confirmation_stale&&!historyOnly">此前复核的来源已变更，请重新提交复核。</span>
      </div>
      <template v-if="!historyOnly">
      <div class="readings">
        <label>上播前累计 GSV（元）<input v-model.trim="before" inputmode="decimal" placeholder="填写上播前读数" maxlength="23" :readonly="!editing" :disabled="busy" /></label>
        <label>下播时累计 GSV（元）<input v-model.trim="after" inputmode="decimal" placeholder="填写下播时读数" maxlength="23" :readonly="!editing" :disabled="busy" /></label>
      </div>
      <p v-if="editing&&formatError" role="alert" class="input-error">{{formatError}}</p>
      <div class="delta" aria-live="polite"><span>本段 GSV</span><strong>{{displayYuan(difference===null?null:decimalYuan(difference))}} <small>元</small></strong></div>
      <section aria-label="截图留存">
        <h3>截图留存</h3>
        <p v-if="editing" class="help">提交时至少上传一张抖音后台截图。两个读数分开截图时，可再添加下播截图。</p>
        <GsvScreenshot label="留存截图" :path="entry?.screenshot_url" :file="file" :editable="editing" :disabled="busy||conflict"
          :recognition="{...recognition,slot:'screenshot'}" @fill="fillReading" @unavailable="refreshRequired" @change="file=$event" @readable="beforeReadable=$event" @checking="checkingBefore=$event" />
        <GsvScreenshot v-if="editing||afterFile||entry?.screenshot_after_url" label="下播截图（选填）" :path="entry?.screenshot_after_url" :file="afterFile" :editable="editing" :disabled="busy||conflict"
          :recognition="{...recognition,slot:'screenshot_after'}" @fill="fillReading" @unavailable="refreshRequired" @change="afterFile=$event" @readable="afterReadable=$event" @checking="checkingAfter=$event" />
      </section>
      <p v-if="review&&row.review_issue" role="status" class="help">{{row.review_issue}}</p>
      <section v-else-if="split" aria-label="分摊经营区间">
        <h3>分摊至经营区间</h3><p class="help">按截图填写各区间的个人 GSV，合计须等于本段 GSV。</p>
        <label v-for="interval in intervals" :key="interval.id" class="portion">{{intervalLabel(interval.start_at,interval.end_at)}}（元）
          <input v-model.trim="portions[interval.id]" inputmode="decimal" maxlength="23" placeholder="填写区间金额" :disabled="busy" />
        </label>
      </section>
      </template>
      <section v-if="row.history?.length" aria-label="历史登记" class="history">
        <h3 v-if="!historyOnly">历史登记</h3>
        <div v-for="old in row.history" :key="old.id" class="history-row">
          <button type="button" :aria-expanded="historyRevision===old.revision"
            @click="historyRevision=historyRevision===old.revision?null:old.revision">第 {{old.revision}} 版 · {{statusNames[old.status]}} <span>{{historyRevision===old.revision?'收起':'查看'}}</span></button>
          <div v-if="historyRevision===old.revision" class="older">
            <p>上播前 {{displayYuan(old.before)}} 元 · 下播时 {{displayYuan(old.after)}} 元</p>
            <p>本段 GSV {{displayYuan(old.delta)}} 元</p>
            <GsvScreenshot v-if="old.screenshot_url" label="历史留存截图" :path="old.screenshot_url" :file="null" :editable="false" :disabled="false" />
            <GsvScreenshot v-if="old.screenshot_after_url" label="历史下播截图" :path="old.screenshot_after_url" :file="null" :editable="false" :disabled="false" />
          </div>
        </div>
      </section>
      <div v-if="error" role="alert" class="input-error">{{error}} <a-button v-if="conflict" type="link" @click="refresh">重新读取</a-button></div>
    </div>
    <template #footer>
      <div class="actions">
        <a-button :disabled="busy" @click="close">关闭</a-button>
        <a-button v-if="!historyOnly&&!review&&!editing&&row.can_write" type="primary" @click="editing=true">更正登记</a-button>
        <template v-if="editing">
          <a-button :disabled="!canDraft||busy||conflict" @click="save(false)">保存待补</a-button>
          <a-button type="primary" :disabled="!canSubmit||busy||conflict" :loading="busy" @click="save(true)">提交登记</a-button>
        </template>
        <a-button v-if="!historyOnly&&review&&row.can_review" type="primary" :disabled="!!row.review_issue||!row.review_token||!splitDone||busy||conflict||!imagesReady" :loading="busy" @click="confirmReview">确认复核</a-button>
      </div>
    </template>
  </a-modal>
</template>
<style scoped>
.details{display:grid;gap:16px;padding:4px 0}.context{display:grid;gap:3px;color:var(--muted);font-size:.88rem}.context strong{font-size:1rem;color:var(--ink)}
.readings{display:grid;grid-template-columns:1fr 1fr;gap:14px}label{display:grid;gap:5px;min-width:0;font-weight:500}
input{min-width:0;width:100%;height:38px;padding:6px 10px;border:1px solid var(--line);border-radius:6px;background:var(--surface);color:inherit;font:inherit;font-variant-numeric:tabular-nums}
input:read-only{background:var(--canvas)}input:focus-visible{outline:2px solid var(--primary);outline-offset:1px}
.delta,.actions{display:flex;align-items:center;gap:8px;flex-wrap:wrap}.delta{justify-content:space-between;padding:10px 14px;background:var(--canvas);border-radius:8px}
.delta strong{font-size:1.16rem;font-variant-numeric:tabular-nums}.delta small{color:var(--muted);font-weight:400}
.actions{justify-content:flex-end}.details h3{margin:0 0 6px;font-size:1rem}.help,.input-error{margin:0 0 8px}.help{color:var(--muted)}.input-error{color:#a13325}
.proof+.proof,.portion+.portion{margin-top:8px}
.history-row{border-top:1px solid var(--line)}.history-row>button{display:flex;width:100%;min-height:36px;align-items:center;justify-content:space-between;border:0;color:inherit;background:none;font:inherit;cursor:pointer}
.history-row>button span{color:var(--primary,#165dff)}.older{padding:6px 0 10px}.older p{margin:0 0 5px}
@media(max-width:480px){.readings{grid-template-columns:1fr}.details{gap:12px}.context span{overflow-wrap:anywhere}}
</style>
