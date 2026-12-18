<script setup lang="ts">
import { computed, onMounted, onUnmounted, ref } from 'vue'
import { message } from 'ant-design-vue'
import { ApiError, errorMessage, request } from './api'
import { businessToday, offsetDay } from './shiftDates'
import { dayLabel, md, occupiedTimes, readAll, segmentTimes, shiftsPath, slotTime, suggestSegment, weekDay,
  type Slot, type Template } from './scheduleBoard'

const props = defineProps<{ room:number; label:string; days:string[]; day?:string; validFrom?:string; validTo?:string;
  manual:boolean; occupied:Slot[] }>()
const emit = defineEmits<{ close:[]; applied:[firstDay:string] }>()
const selected = ref<number>(), templates = ref<Template[]>([]), creating = ref(false)
const occupied = computed(()=>props.manual && props.day ? occupiedTimes(props.day,props.occupied) : [])
const existing = computed(()=>occupied.value.filter(t=>t.from<1440))
const name = ref(''), segments = ref([suggestSegment(occupied.value,[])])
const title = computed(()=>props.manual?'添加时间段':creating.value?'新建时间模板':'套用时间模板')
const chosen = ref<string[]>(props.day ? [props.day] : [])
const nextWeek = ref(false)
const shownDays = computed(()=>nextWeek.value ? props.days.map(d=>offsetDay(d,7)) : props.days)
const path = shiftsPath+'time-templates/', abort = new AbortController()
const loading = ref(false), saving = ref(false), error = ref('')
const template = computed(()=>templates.value.find(t=>t.id===selected.value))
const sorted = computed(()=>[...segments.value].sort((a,b)=>a.start.localeCompare(b.start)))
const invalid = computed(()=>{
  if (!props.manual && !name.value.trim()) return '请填写模板名称'
  if (!segments.value.length || segments.value.some(s=>!s.start || !s.end || s.start===s.end)) return '请填写不相同的起止时间'
  if (sorted.value.some((s,i,all)=>i && (all[i-1].start>all[i-1].end || all[i-1].end>s.start))) return '时间段有重叠，请调整后保存'
  // 当前周内的冲突立即提示，跨周和不可见房间的冲突仍由后端在提交时检查。
  if(props.manual) {
    for(const [i,segment] of segments.value.entries()){
      const {from,to}=segmentTimes(segment)
      const clash=occupied.value.find(t=>from<t.to && t.from<to)
      if(clash) return '第 '+(i+1)+' 段与已有排期 '+md(clash.row.business_date)+' '+slotTime(clash.row)+' 重叠'
    }
  }
  return ''
})
const available = (d:string)=> d>=businessToday() && (!props.validFrom || d>=props.validFrom) && (!props.validTo || d<props.validTo)
const conflicts = computed(()=>{
  const list = template.value?.segments
  if (!list?.length) return false
  const last=list[list.length-1]
  return last.end<last.start && last.end>list[0].start && chosen.value.some(d=>chosen.value.includes(offsetDay(d,1)))
})
function choose(workdays:boolean) {
  chosen.value=shownDays.value.filter(d=>available(d) && (!workdays || weekDay(d)<5))
}
async function load(id?:number) {
  loading.value=true; error.value=''
  try {
    templates.value=await readAll<Template>(path+'?project_room_id='+props.room,abort.signal)
    selected.value=id ?? templates.value[0]?.id
    creating.value=!templates.value.length
  } catch(e) {if(!abort.signal.aborted) error.value=errorMessage(e)}
  finally {loading.value=false}
}
function add() {
  if(props.manual){
    segments.value.push(suggestSegment(occupied.value,segments.value))
    return
  }
  const start=segments.value.at(-1)?.end || '09:00'
  const end=String((Number(start.slice(0,2))+3)%24).padStart(2,'0')+start.slice(2)
  segments.value.push({start,end})
}
async function submit() {
  if(saving.value || loading.value) return
  saving.value=true; error.value=''
  try {
    if(props.manual) {
      if(!props.day || invalid.value) return
      const result=await request<{created:number;skipped:number}>(shiftsPath+'time-slots/','POST',{
        project_room_id:props.room,business_date:props.day,segments:sorted.value,
      },crypto.randomUUID())
      message.success('已添加 '+result.created+' 个时段'+(result.skipped?'，保留 '+result.skipped+' 个已有时段':''))
      emit('applied',props.day)
    } else if(creating.value) {
      if(invalid.value) {error.value=invalid.value;return}
      const item=await request<{id:number}>(path,'POST',{project_room_id:props.room,name:name.value.trim(),segments:sorted.value},crypto.randomUUID())
      message.success('模板已保存，请勾选要套用的日期')
      name.value=''; segments.value=[{start:'09:00',end:'12:00'}]
      await load(item.id)
    } else if (template.value && chosen.value.length && !conflicts.value) {
      const result=await request<{created:number;skipped:number}>(path+'apply/','POST',{
        project_room_id:props.room,template_id:template.value.id,dates:chosen.value,
      },crypto.randomUUID())
      message.success('新增 '+result.created+' 个空时段'+(result.skipped?'，保留 '+result.skipped+' 个已有时段':''))
      emit('applied',[...chosen.value].sort()[0])
    }
  } catch(e) {
    error.value=e instanceof ApiError && e.status===409 ? (creating.value?'已有同名模板，请换个名称':'存在时间冲突，本次未新增时段，请核对已有排期')
      : errorMessage(e,'请检查房间有效日期、项目期限和时间段。')
  } finally {saving.value=false}
}
onMounted(()=>{if(!props.manual) load()})
onUnmounted(()=>abort.abort())
</script>

<template>
  <a-modal open :title="title" :width="manual?604:694" :mask-closable="false" :closable="!saving"
    :keyboard="!saving" :footer="null" @cancel="emit('close')">
    <div class="template-body">
      <div v-if="manual && day" class="direct-info">
        <strong>{{day}}　{{dayLabel(day)}}</strong><span>{{label}}</span>
        <div v-if="existing.length" class="muted">已有时段　{{existing.map(t=>(t.from<0?'前日 ':'')+slotTime(t.row)).join('、')}}</div>
      </div>
      <div v-else class="muted">{{label}} · 模板只保存时段，主播和场控在排期表中安排</div>
      <a-alert v-if="error" type="error" :message="error" show-icon role="alert"/>
      <a-spin v-if="loading"/>
      <template v-else-if="manual || creating">
        <label v-if="!manual" class="formline">模板名称 <a-input v-model:value="name" placeholder="例如 工作日早晚班" :maxlength="64" :disabled="saving"/></label>
        <strong>时间段 · {{segments.length}} 段</strong>
        <div class="segments" @input="error=''">
          <div v-for="(s,i) in segments" :key="i" class="times">
            <span>{{String(i+1).padStart(2,'0')}}</span>
            <input v-model="s.start" type="time" :aria-label="'开始时间'+(i+1)" :disabled="saving">
            至
            <input v-model="s.end" type="time" :aria-label="'结束时间'+(i+1)" :disabled="saving">
            <b>{{s.end && s.end<s.start?'次日':''}}</b>
            <a-button type="link" danger :disabled="saving || segments.length===1" @click="segments.splice(i,1)">移除</a-button>
          </div>
        </div>
        <a-button block type="dashed" :disabled="saving" @click="add">{{manual?'＋ 再加一段':'＋ 添加时间段'}}</a-button>
        <div v-if="manual && invalid" class="warn" role="alert">{{invalid}}</div>
        <div class="muted">结束早于开始时自动计入次日。{{manual?'添加后在周排期表安排主播和场控。':'保存时按开始时间排序。'}}</div>
      </template>
      <template v-else>
        <div class="formline">
          <a-select v-model:value="selected" aria-label="选择时间模板" :disabled="saving" :options="templates.map(t=>({value:t.id,label:t.name}))" @change="error=''"/>
          <a-button :disabled="saving" @click="creating=true;error=''">＋ 新建时间模板</a-button>
        </div>
        <section v-if="template" class="preview"><strong>时段预览 · {{template.segments.length}} 段</strong>
          <div><span v-for="s in template.segments" :key="s.start">{{s.start}} – {{s.end<s.start?'次日 ':''}}{{s.end}}</span></div>
        </section>
        <div class="formline"><strong>套用日期</strong><span class="expand"/>
          <a-button size="small" :disabled="saving" @click="nextWeek=!nextWeek;chosen=[]">{{nextWeek?'返回当前周':'切到下一周'}}</a-button>
          <a-button size="small" :disabled="saving" @click="choose(true)">周一至周五</a-button>
          <a-button size="small" :disabled="saving" @click="choose(false)">整周</a-button>
          <a-button type="link" size="small" :disabled="saving" @click="chosen=[]">清空</a-button>
        </div>
        <div class="pick-days">
          <label v-for="d in shownDays" :key="d" :class="{selected:chosen.includes(d),blocked:!available(d)}">
            <input v-model="chosen" type="checkbox" :value="d" :disabled="saving || !available(d)">{{dayLabel(d)}}<b>{{md(d)}}</b>
          </label>
        </div>
        <small v-if="shownDays.some(d=>!available(d))" class="muted">已过去或不在直播间有效期内的日期不可选，可切到下一周安排完整工作日。</small>
        <div v-if="conflicts" class="warn">跨夜时段与次日早班重叠，请调整选择。</div>
        <div v-else class="muted">已选 {{chosen.length}} 天，共 {{chosen.length*(template?.segments.length || 0)}} 段。相同时间保留原安排，部分重叠时整批取消。</div>
      </template>
      <footer>
        <a-button :disabled="saving" @click="creating && templates.length ? (creating=false,error='') : emit('close')">{{creating && templates.length?'返回模板':'取消'}}</a-button>
        <a-button type="primary" :loading="saving" :disabled="loading || (manual ? !!invalid : !creating && (!chosen.length || !template || conflicts))"
          @click="submit">{{manual?'确认添加':creating?'保存模板':'确认套用'}}</a-button>
      </footer>
    </div>
  </a-modal>
</template>

<style scoped>
.template-body{display:grid;gap:15px;margin-top:18px}
.direct-info{display:flex;align-items:center;gap:8px 16px;flex-wrap:wrap;background:#f1f6fc;color:#3c5775;border-radius:10px;padding:13px 15px;overflow-wrap:anywhere}
.direct-info strong{color:#2057af;font-size:15px}
.direct-info .muted{flex-basis:100%;max-height:78px;overflow:auto}
.formline,.times,footer{display:flex;align-items:center;gap:12px}
.formline :is(.ant-select,.ant-input),.expand{flex:1;min-width:0}
.muted,.times{font-size:13px;color:#62718a}
.segments,.preview{max-height:34vh;overflow:auto}
.times{display:grid;grid-template-columns:24px 1fr 20px 1fr 34px 60px;background:#f6f8fb;padding:8px 14px;border-radius:9px;margin-bottom:5px}
.times b,.warn{color:#9b5707}
.times input{border:1px solid #cbd6e3;border-radius:7px;min-width:0;background:#fff;padding:5px 8px;color:#142640}
.preview{background:#f3f7fc;padding:13px;border-radius:10px}
.preview div{display:flex;gap:8px;flex-wrap:wrap;margin-top:8px}
.preview span{padding:5px 10px;font-weight:600;color:#2659ae;border-radius:6px;background:white;border:1px solid #dce5f3}
.pick-days{display:grid;grid-template-columns:repeat(7,1fr);gap:7px}
.pick-days label{display:grid;grid-template-columns:auto 1fr;align-items:center;gap:5px 3px;padding:10px 6px;border-radius:9px;cursor:pointer;border:1px solid #d9e1ec;text-align:center}
.pick-days input{accent-color:#235ed7}
.pick-days b{grid-column:1/-1}
.pick-days .selected{color:#2358bf;background:#eff5ff;border-color:#4181e4}
.pick-days .blocked{background:#f6f7f9;color:#99a4b6;cursor:not-allowed}
footer{justify-content:flex-end;padding-top:14px;border-top:1px solid #e3e9f1}
</style>
