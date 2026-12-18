<script setup lang="ts">
/** 以排班为单位核对金额。仅在提交时读回当前发布版本，编辑中不主动替换输入。 */
import { computed, onMounted, onUnmounted, ref, watch } from 'vue'
import { message } from 'ant-design-vue'
import { dutyUpload, errorMessage, previewMetricScreenshot, request, type ScreenMetric } from '../api'
import GsvScreenshot from './GsvScreenshot.vue'
import { session } from '../session'
import { formatDateTime } from '../../shared/dateTime'
import { displayYuan, intervalLabel } from './selfGsv'

type Tab='OPEN'|'PENDING'|'CONFIRMED'
type Host={id:number; name:string; gmv:string|null; ad_spend:string|null}
type Row={
  shift_id:number; revision:number; registration_id:number|null; business_date:string; project:string; room:string
  planned_start:string; planned_end:string; actual_start:string; actual_end:string; status:Tab|'RETURNED'
  controls:string[]; hosts:Host[]; can_submit:boolean; can_review:boolean; note:string; reason:string; reporter:string; manual:boolean
  on_behalf:boolean; submitted_by_me:boolean
  schedule:{project?:number;room?:number}
  proofs:Partial<Record<ProofSlot,string>>
}
type ProofSlot='screenshot'|'screenshot_after'
type AmountKey='gmv'|'ad_spend'
type Entry=Host & {origin:Partial<Record<AmountKey,'auto'|'manual'>>}
const slots:ProofSlot[]=['screenshot','screenshot_after']
type Proof={file:File|null;checking:boolean;readable:boolean;scanning:boolean;hint:string;rows:ScreenMetric[]}
const blankProof=():Proof=>({file:null,checking:false,readable:false,scanning:false,hint:'',rows:[]})
const proof=ref<Record<ProofSlot,Proof>>({screenshot:blankProof(),screenshot_after:blankProof()})
const checking=computed(()=>slots.some(s=>proof.value[s].checking || proof.value[s].scanning))
const unreadable=computed(()=>slots.some(s=>opened.value?.proofs?.[s] && !proof.value[s].readable))
const extra=ref(false)
function fieldOf(metric:ScreenMetric):AmountKey {return metric.key==='gmv'?'gmv':'ad_spend'}
function cardTitle(metric:ScreenMetric){
  if(metric.label==='直播间成交金额'||metric.label==='投放消耗（店铺绑定）') return metric.label
  return metric.key==='gmv'?'GMV':'消耗'
}
async function chooseImage(slot:ProofSlot,file:File|null) {
  const item=proof.value[slot]
  // 换图或撤回时只清除上一张主图自动带入的值，手填和退回重核的金额始终保留。
  const single=entries.value.length===1 && slot==='screenshot'?entries.value[0]:undefined
  if(single) for(const key of ['gmv','ad_spend'] as const){
    if(single.origin[key]==='auto'){single[key]=null;delete single.origin[key]}
  }
  item.file=file;item.hint='';item.rows=[];item.scanning=false
  if(!file || !opened.value)return
  item.scanning=true
  try{
    const result=await previewMetricScreenshot(root+opened.value.shift_id+'/recognize/',file)
    if(proof.value[slot]!==item || item.file!==file || !opened.value)return
    item.rows=result.rows.filter(r=>['gmv','ad_spend'].includes(r.key)&&r.value!==null&&cents(r.value)!==null)
    if(!item.rows.length)item.hint='未识别到明确金额，请手填。原图将随单保存。'
    // 多主播和补充图需点选，避免整场累计被重复分给不同主播。识别期间也可手工输入。
    if(single) for(const metric of item.rows){
      const key=fieldOf(metric)
      if(!single[key] && !single.origin[key]){
        single[key]=metric.value
        single.origin[key]='auto'
      }
    }
  }catch{if(item.file===file)item.hint='识别未完成，请手工核对。原图将随单保存。'}
  finally{if(item.file===file)item.scanning=false}
}
function adopt(i:number,metric:ScreenMetric){
  if(metric.value===null)return
  const key=fieldOf(metric)
  entries.value[i][key]=metric.value
  entries.value[i].origin[key]='manual'
}
type Board={reviewer:boolean; rows:Row[]}
const props=defineProps<{month:string;active:boolean}>()
const emit=defineEmits<{legacy:[];busy:[value:boolean]}>()
const root='/api/pm/self-gsv/duty/registrations/'
const tabs=[{id:'OPEN',text:'待登记'},{id:'PENDING',text:'待确认'},{id:'CONFIRMED',text:'已实播'}] as const
const data=ref<Board>(),tab=ref<Tab>('OPEN'),project=ref(''),room=ref(''),day=ref('')
const opened=ref<Row>(),saving=ref(false),loading=ref(false),error=ref(''),entryError=ref(''),note=ref('')
const start=ref(''),end=ref(''),editingTime=ref(false),returning=ref(false),entries=ref<Entry[]>([])
const canShift=computed(()=>session.menus.some(m=>m.code==='pm.shift.menu.manage'))
const rows=computed(()=>data.value?.rows??[])
const projects=computed(()=>[...new Set(rows.value.map(row=>row.project))])
const byProject=computed(()=>rows.value.filter(row=>!project.value || row.project===project.value))
const rooms=computed(()=>[...new Set(byProject.value.map(row=>row.room))])
const filtered=computed(()=>byProject.value.filter(row=>(!room.value||row.room===room.value)&&(!day.value||row.business_date===day.value)))
const state=(r:Row):Tab=>r.status==='RETURNED'?'OPEN':r.status
const count=(key:Tab)=>filtered.value.filter(r=>state(r)===key).length
const list=computed(()=>filtered.value.filter(r=>state(r)===tab.value))
const toLocal=(s:string)=>formatDateTime(s).slice(0,16).replace(' ','T')
const editable=computed(()=>!!opened.value?.can_submit)
const busy=computed(()=>saving.value || !!opened.value && (editable.value || returning.value))
watch(busy,b=>emit('busy',b))
let generation=0
let openedOnce=false
let lastRead=0
async function load(prefer?:Tab, quiet=false) {
  if(busy.value||!props.active) return
  const current=++generation
  if(!quiet) {data.value=undefined;error.value='';opened.value=undefined}
  if(!/^\d{4}-\d\d$/.test(props.month)) return
  loading.value=!quiet
  try{
    const result=await request<Board>(root+'?month='+props.month)
    if(current!==generation || (quiet&&opened.value)) return
    lastRead=Date.now()
    data.value=result;error.value=''
    if(!projects.value.includes(project.value)) project.value=''
    if(!rooms.value.includes(room.value)) room.value=''
    if(prefer) tab.value=prefer
    else if(!quiet) {
      tab.value=result.reviewer && count('PENDING') ? 'PENDING' : count('OPEN') ? 'OPEN' :
        count('PENDING') ? 'PENDING' : count('CONFIRMED') ? 'CONFIRMED' : result.reviewer?'PENDING':'OPEN'
    }
    if(!openedOnce && !result.reviewer && !result.rows.length) emit('legacy')
    openedOnce=true
  }catch(e){if(current===generation){error.value=errorMessage(e);data.value=undefined}}
  finally{if(current===generation) loading.value=false}
}
function foreground() {
  if(document.visibilityState==='visible' && props.active && !opened.value && !loading.value && Date.now()-lastRead>2000)
    void load(tab.value,true)
}
onMounted(()=>{window.addEventListener('focus',foreground);document.addEventListener('visibilitychange',foreground)})
onUnmounted(()=>{generation++;window.removeEventListener('focus',foreground);document.removeEventListener('visibilitychange',foreground)})
watch(()=>[props.month,props.active],()=>{day.value='';project.value='';room.value='';void load()},{immediate:true})
function open(row:Row) {
  if(opened.value?.shift_id===row.shift_id) {close();return}
  opened.value=row;entries.value=row.hosts.map(host=>({...host,origin:{}}))
  proof.value={screenshot:blankProof(),screenshot_after:blankProof()};extra.value=false
  start.value=toLocal(row.actual_start);end.value=toLocal(row.actual_end)
  note.value='';editingTime.value=false;returning.value=false;entryError.value=''
}
function close() {if(!saving.value){opened.value=undefined;returning.value=false;entryError.value=''}}
function select(t:Tab) {if(!busy.value){close();tab.value=t}}
function canLeave(){return !saving.value && (!busy.value || window.confirm('放弃本次未提交的填写内容？'))}
defineExpose({refresh:()=>load(tab.value),canLeave})
// 金额以整数分预览，单人未填则合计和投产都不将缺项算为零。
function cents(s:string|null) {
  if(!s || !/^[0-9]{1,13}(?:\.[0-9]{1,2})?$/.test(s)) return null
  const [whole,fraction='']=s.split('.')
  return BigInt(whole)*100n+BigInt(fraction.padEnd(2,'0'))
}
function sum(hosts:Host[],k:'gmv'|'ad_spend') {
  if(!hosts.length) return null
  let n=0n
  for(const host of hosts){const x=cents(host[k]);if(x===null)return null;n+=x}
  return n
}
function money(n:bigint|null) {
  return n===null?'—':displayYuan(String(n/100n)+'.'+String(n%100n).padStart(2,'0'))
}
function roi(hosts:Host[]) {
  const g=sum(hosts,'gmv'),s=sum(hosts,'ad_spend')
  return g===null||!s?'—':money((g*100n+s/2n)/s)
}
const ready=computed(()=>sum(entries.value,'gmv')!==null && sum(entries.value,'ad_spend')!==null && start.value && end.value && end.value>start.value)
function label(row:Row) {
  if(row.can_submit) return row.status==='RETURNED'?'核对重提':'填写金额'
  if(row.can_review) return '核对金额'
  if(row.status==='OPEN') return '查看排班'
  return '查看明细'
}
async function save(action:'submit'|'confirm'|'return'){
  const row=opened.value
  if(!row||saving.value) return
  saving.value=true;entryError.value=''
  try{
    if(action==='submit'){
      if(!ready.value){entryError.value='请填齐每人的 GMV 和消耗，核对时间。没有消耗请填 0。';return}
      const form=new FormData()
      form.set('registration',JSON.stringify({shift_id:row.shift_id,revision:row.revision,registration_id:row.registration_id,
        actual_start:editingTime.value?start.value+':00+08:00':row.actual_start,
        actual_end:editingTime.value?end.value+':00+08:00':row.actual_end,
        entries:entries.value.map(({id,gmv,ad_spend})=>({id,gmv,ad_spend}))}))
      for(const slot of slots){const file=proof.value[slot].file;if(file)form.set(slot,file)}
      await dutyUpload('registrations',form)
    }else{
      await request(root+row.registration_id+'/review/','POST',{decision:action,note:action==='return'?note.value.trim():''})
    }
    message.success({submit:row.on_behalf?'已代填，请其他运营确认':'已交运营确认，尚未计入业绩',return:'已退回待登记，可核对后重提',confirm:'已确认实播，GMV 和消耗已归到对应主播'}[action])
    saving.value=false;close()
    await load(action==='submit'?'PENDING':action==='return'?'OPEN':'CONFIRMED')
  }catch(e){entryError.value=errorMessage(e)}
  finally{saving.value=false}
}
</script>

<template>
  <section class="registrations" aria-label="按排班登记实播">
    <div class="query">
      <label>项目<select v-model="project" :disabled="busy" @change="room='';close()"><option value="">全部项目</option><option v-for="p in projects" :key="p">{{p}}</option></select></label>
      <label>直播间<select v-model="room" :disabled="busy" @change="close"><option value="">全部直播间</option><option v-for="r in rooms" :key="r">{{r}}</option></select></label>
      <label>业务日<input v-model="day" type="date" :min="month+'-01'" :max="!month?undefined:new Date(Date.UTC(Number(month.slice(0,4)),Number(month.slice(5)),0)).toISOString().slice(0,10)" :disabled="busy" @change="close"></label>
      <button class="plain" :disabled="busy" @click="project='';room='';day='';close()">清空筛选</button>
      <router-link v-if="canShift" to="/pm/shifts">查看排班</router-link>
    </div>
    <nav aria-label="场次进度">
      <button v-for="t in tabs" :key="t.id" :data-state="t.id" :aria-pressed="tab===t.id" :disabled="busy" @click="select(t.id)">
        {{t.text}} <strong>{{count(t.id)}}</strong>
      </button>
      <span v-if="tab==='OPEN'">{{list.some(row=>row.on_behalf)?'下播后可由当班场控或运营填写金额':'下播后填写每位主播的 GMV 和消耗'}}</span>
      <span v-else-if="tab==='PENDING'">核对实际主播和金额，确认后计入业绩</span>
      <span v-else>按实际时间展示 · 金额单位为元</span>
    </nav>
    <a-alert v-if="error" type="error" :message="error" show-icon />
    <p v-else-if="loading" class="empty" role="status">正在读取排班…</p>
    <p v-else-if="!list.length" class="empty" role="status">
      {{tab==='OPEN'?'当前范围没有待登记场次。发布排班并安排场控后，这里会显示对应班次。':tab==='PENDING'?'暂无待确认的场次。场控或运营提交后，在这里核对。':'暂无已确认场次。运营确认后，实播和个人业绩会一起显示。'}}
    </p>
    <section v-else class="sheet" :class="{amounts:tab!=='OPEN'}" aria-label="场次列表">
      <div class="grid labels">
        <span>{{tab==='CONFIRMED'?'实播时间':'排班时间'}}</span><span>项目 / 直播间</span><span>主播</span><span>场控</span>
        <template v-if="tab!=='OPEN'"><span class="num">GMV（元）</span><span class="num">消耗（元）</span></template>
        <span>进度</span><span>操作</span>
      </div>
      <article v-for="row in list" :key="row.shift_id" :class="{selected:opened?.shift_id===row.shift_id}">
        <div class="grid record">
          <span><b>{{tab==='CONFIRMED'?intervalLabel(row.actual_start,row.actual_end):intervalLabel(row.planned_start,row.planned_end)}}</b><small>{{row.business_date}}</small></span>
          <span><b>{{row.room}}</b><small>{{row.project}}</small></span>
          <span class="people"><i v-for="h in row.hosts" :key="h.id">{{h.name}}</i></span>
          <span>{{row.controls.join('、')}}</span>
          <template v-if="tab!=='OPEN'">
            <b class="num">{{money(sum(row.hosts,'gmv'))}}</b><b class="num spend">{{money(sum(row.hosts,'ad_spend'))}}</b>
          </template>
          <span><em :data-state="row.status">{{row.status==='RETURNED'?'需重核':row.status==='PENDING'?'待确认':row.status==='CONFIRMED'?'已实播':row.reason||'待登记'}}</em></span>
          <a-button size="small" :type="row.can_submit||row.can_review?'primary':'link'" :disabled="busy&&opened?.shift_id!==row.shift_id || saving"
                    @click="open(row)">{{opened?.shift_id===row.shift_id?'收起':label(row)}}</a-button>
        </div>
        <div v-if="opened?.shift_id===row.shift_id" class="detail">
          <p v-if="row.reason||row.note" class="important">{{row.reason||row.note}}</p>
          <div class="timing">
            <b>{{row.status==='OPEN'&&!editable?'计划时段':'实播时段'}}</b>
            <template v-if="editingTime">
              <label>上播 <input v-model="start" type="datetime-local" :disabled="saving"></label>
              <label>下播 <input v-model="end" type="datetime-local" :disabled="saving"></label>
            </template>
            <span v-else>{{formatDateTime(row.actual_start).slice(0,10)}}　{{intervalLabel(row.actual_start,row.actual_end)}}</span>
            <button v-if="editable" class="plain" :disabled="saving" @click="editingTime=!editingTime;start=toLocal(row.actual_start);end=toLocal(row.actual_end)">{{editingTime?'恢复原时间':'调整时间'}}</button>
            <span v-if="row.reporter">填报人 {{row.reporter}}{{row.submitted_by_me?'（本人）':''}}</span>
            <router-link v-if="canShift && row.schedule.project" :to="{path:'/pm/shifts',query:{...row.schedule,day:row.business_date,slot:row.shift_id}}">人员有变，去排班换人</router-link>
          </div>
          <template v-if="!row.manual && (editable || row.status!=='OPEN')">
            <div class="evidence" v-if="editable||row.proofs?.screenshot||row.proofs?.screenshot_after">
              <template v-for="(slot,i) in slots" :key="slot">
                <div v-if="row.proofs?.[slot] || (editable && (!i || extra || entries.length>1))" class="image-box">
                  <GsvScreenshot :label="entries.length>1?entries[i].name+'截图':i?'补充截图':'登记截图'"
                    :file="proof[slot].file" :path="row.proofs?.[slot]" :editable="editable" :disabled="saving"
                    @change="chooseImage(slot,$event)" @checking="proof[slot].checking=$event" @readable="proof[slot].readable=$event" />
                  <small v-if="proof[slot].scanning">正在本机识别…</small>
                  <small v-else-if="proof[slot].hint">{{proof[slot].hint}}</small>
                  <div class="suggest" v-else-if="editable && proof[slot].rows.length" aria-live="polite">
                    <small>{{entries.length===1 && !i?'识别结果':'点选填入 '+entries[entries.length===1?0:i].name}}</small>
                    <button v-for="metric in proof[slot].rows" :key="metric.key" type="button" :disabled="saving"
                      :title="'点击将识别金额填入个人'+(metric.key==='gmv'?' GMV':'消耗')"
                      @click="adopt(entries.length===1?0:i,metric)">{{cardTitle(metric)}} <b :class="{spend:metric.key==='ad_spend'}">¥{{money(cents(metric.value))}}</b></button>
                    <small v-if="proof[slot].rows.length===1" class="spend">另一项请手填</small>
                  </div>
                  <small v-else-if="editable">上传罗盘截图，识别成交金额和投放消耗。提交时保存原图。</small>
                </div>
              </template>
              <button v-if="editable && !extra && entries.length===1 && !row.proofs?.screenshot_after" class="plain" @click="extra=true">＋ 补充截图</button>
            </div>
            <small v-else>原单未附截图</small>
            <small v-if="editable && slots.some(slot=>proof[slot].rows.length)" class="ocr-notice">
              {{entries.length>1?'请按主播分别核对，避免重复计入整场金额。':'请核对本班金额，已填数字可直接修改。'}}提交以下方输入框为准。
            </small>
            <div class="line headings"><span>实际主播</span><span>个人 GMV（元）</span><span>个人消耗（元）</span><span>成交投产</span></div>
            <div v-for="h in entries" :key="h.id" class="line">
              <b>{{h.name}}</b>
              <template v-if="editable">
                <input v-model.trim="h.gmv" @input="h.origin.gmv='manual'" :aria-label="h.name+' 个人 GMV'" inputmode="decimal" placeholder="填写成交额" maxlength="16" :disabled="saving">
                <input v-model.trim="h.ad_spend" @input="h.origin.ad_spend='manual'" :aria-label="h.name+' 个人消耗'" inputmode="decimal" placeholder="没有消耗填 0" maxlength="16" :disabled="saving">
              </template>
              <template v-else><b>{{money(cents(h.gmv))}}</b><b class="spend">{{money(cents(h.ad_spend))}}</b></template>
              <b class="roi">{{roi([h])}}</b>
            </div>
            <div class="line totals"><span>整场合计</span><span>{{money(sum(entries,'gmv'))}}</span><span class="spend">{{money(sum(entries,'ad_spend'))}}</span><span class="roi">{{roi(entries)}}</span></div>
          </template>
          <p v-else-if="row.manual">此班次已在实播台账登记。原有参与时段和金额请在台账核对。</p>
          <p v-else-if="!row.reason">等待当班场控或运营填写金额。</p>
          <p v-if="row.status==='PENDING' && row.submitted_by_me && data?.reviewer">你已提交此单，请其他运营核对并确认。</p>
          <a-alert v-if="entryError" type="error" :message="entryError" show-icon />
          <div class="actions" v-if="editable || row.can_review">
            <template v-if="editable">
              <small>{{row.on_behalf?'你正在代填。提交后须由其他运营确认，业绩按实际主播归属。':'确认实际主播与时间无误后提交。运营确认前不计业绩。'}}</small>
              <a-button @click="close" :disabled="saving">取消</a-button>
              <a-button type="primary" :loading="saving" :disabled="checking||unreadable" @click="save('submit')">提交运营确认</a-button>
            </template>
            <template v-else-if="!returning">
              <small>确认后生成实播和参与段，GMV 与消耗分别计入上方主播。</small>
              <a-button :disabled="saving" @click="returning=true">退回修改</a-button>
              <a-button type="primary" :disabled="!!row.reason||unreadable" :loading="saving" @click="save('confirm')">确认实播</a-button>
            </template>
            <template v-else>
              <input v-model="note" placeholder="填写退回原因" aria-label="退回原因" maxlength="500" :disabled="saving">
              <a-button :disabled="saving" @click="returning=false">取消</a-button>
              <a-button danger :disabled="!note.trim()" :loading="saving" @click="save('return')">确认退回</a-button>
            </template>
          </div>
        </div>
      </article>
    </section>
  </section>
</template>

<style scoped>
.evidence,.suggest{display:flex;align-items:center;gap:12px;flex-wrap:wrap}
.image-box{flex:1 1 320px;padding:8px 12px;border-radius:8px;background:var(--web-surface-quiet,#f8fafc);min-width:0}
.suggest button{border:1px solid var(--line);border-radius:5px;padding:4px 10px;background:var(--surface);color:var(--el-color-primary)}
.suggest button:hover{border-color:currentColor}
.suggest b{margin-left:4px}
.ocr-notice{color:var(--teal);font-size:13px}
.registrations{--navy:var(--web-navy,#1e3354);--tint:var(--web-navy-soft,#edf2f9);--teal:var(--web-teal,#006f65);--soft:var(--web-teal-soft,#e1f6f1);--gold:var(--web-ochre,#9d4b12);--plum:var(--web-violet,#6641a5);display:grid;gap:16px;min-width:0;color:var(--navy);font-variant-numeric:tabular-nums}
.query,.query label,nav,.timing,.actions{display:flex;align-items:center;gap:12px;flex-wrap:wrap}
.query,.sheet,.empty{border:1px solid var(--line);background:var(--surface);border-radius:12px;overflow:hidden}
.query{padding:16px 18px;gap:12px 22px}
.query label{gap:9px;font-weight:500}
.query a,.timing a,nav>span{margin-left:auto}
input,select{border:1px solid var(--line);border-radius:7px;padding:6px 10px;min-width:0;background:var(--surface);font:inherit;color:inherit;height:36px}
input:focus,select:focus{outline:2px solid var(--el-color-primary);outline-offset:1px}
select{width:clamp(145px,14vw,232px);font-weight:400}
button{cursor:pointer;font:inherit}
button:disabled,select:disabled,input:disabled{cursor:default;opacity:.68}
.plain{padding:3px 0;background:none;color:var(--el-color-primary);border:none}
nav{gap:8px}
nav button{border:1px solid var(--line);background:var(--surface);border-radius:8px;display:flex;gap:10px;align-items:center;padding:8px 16px;color:var(--navy);font-weight:600;min-height:42px}
nav button[aria-pressed=true]{background:var(--navy);border-color:var(--navy);color:var(--surface)}
nav strong,em,i{border-radius:6px;padding:3px 8px;display:inline-block;font-size:13px;font-weight:500;font-style:normal;line-height:1.5;overflow-wrap:anywhere}
nav strong{min-width:26px;padding:1px 7px;font-weight:600}
[data-state=OPEN] strong,em[data-state=OPEN],.important{background:var(--web-ochre-soft,#fff0de);color:var(--gold)}
[data-state=PENDING] strong,em[data-state=PENDING],i{background:var(--web-blue-soft,#edf4ff);color:var(--web-blue,#2059af)}
[data-state=CONFIRMED] strong,em[data-state=CONFIRMED]{background:var(--soft);color:var(--teal)}
em[data-state=RETURNED]{background:var(--web-rose-soft,#fdebf2);color:var(--web-rose,#a12e56)}
nav>span,small,.headings,.empty{font-size:13px;color:var(--muted)}
small{display:block;margin-top:3px}
.grid{display:grid;grid-template-columns:minmax(126px,1.1fr) minmax(144px,1.55fr) minmax(96px,1.5fr) minmax(74px,1fr) minmax(86px,1fr) 86px;align-items:center;gap:12px;padding:15px 20px;overflow-wrap:anywhere}
.amounts .grid{grid-template-columns:minmax(124px,1.1fr) minmax(136px,1.45fr) minmax(82px,1fr) minmax(68px,.88fr) minmax(92px,1fr) minmax(82px,.9fr) 78px 86px}
.grid>:last-child{text-align:center}
.labels{font-size:13px;background:var(--tint);font-weight:600;padding-block:12px}
article{border-top:1px solid var(--line)}
article.selected{box-shadow:inset 4px 0 var(--el-color-primary);background:var(--web-blue-soft,#edf4ff)}
article:not(.selected):hover{background:var(--web-surface-quiet,#f8fafc)}
.people{display:flex;gap:4px;flex-wrap:wrap}
.num{text-align:right}.spend{color:var(--gold)}.roi{color:var(--plum)}
.detail{background:var(--surface);border:1px solid var(--line);margin:0 16px 16px;padding:16px 20px;border-radius:10px;display:grid;gap:10px}
.important{padding:9px 12px;border-radius:6px;margin:0}
.line{display:grid;grid-template-columns:1.1fr 1fr 1fr .8fr;gap:20px;align-items:center;overflow-wrap:anywhere;padding:0 14px;text-align:right}
.line>*:first-child{text-align:left}
.line input{width:100%;text-align:right}
.headings{padding-top:10px;border-top:1px solid var(--line)}
.totals{color:var(--teal);background:var(--soft);padding-block:10px;font-weight:600;border-radius:6px}
.actions{justify-content:flex-end;padding-top:4px}
.actions small{margin-right:auto}
.actions input{flex:1}
.empty{padding:48px 20px;text-align:center}
@media(max-width:1200px){.grid,.amounts .grid{padding-inline:12px;gap:8px}.amounts .grid{grid-template-columns:1.4fr 1.35fr 1fr .85fr 1fr 1fr 76px 84px}}
@media(max-width:930px){.labels{display:none}.record,.amounts .record{grid-template-columns:1fr 1fr 1fr 1fr}.grid .num{text-align:left}.line{gap:8px;padding-inline:6px}.detail{padding:12px}.query a,.timing a,nav>span{margin:0}}
@media(max-width:650px){nav button{padding:7px;gap:5px}.record,.amounts .record{grid-template-columns:1fr 1fr}.line{grid-template-columns:.8fr 1fr 1fr .7fr;font-size:12px}.line input{padding-inline:2px}select,.query label{width:100%}.detail{margin:0 6px 8px}.actions input{min-width:100%}nav{gap:5px}}
</style>
