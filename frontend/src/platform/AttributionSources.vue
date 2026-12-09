<script setup lang="ts">
/** 只在同场同人的有效参与时间内选择归因区间。原单业务规则仍由后端写入时校验。 */
import {computed,ref,watch} from 'vue'
import {allPages,errorMessage,request} from './api'
import {formatDecimal} from '../shared/decimal'
import {formatDateTime} from '../shared/dateTime'
import {businessOption,intervalText,locationText,personText,timeRange} from './objectIdentity'
type Row=Record<string,any>
const props=defineProps<{original?:Row; disabled:boolean}>()
const participant=defineModel<number>('participant'), metric=defineModel<number>('metric')
const day=ref(props.original?.object_context?.business_date??formatDateTime(new Date()).slice(0,10))
const brand=ref<number|''>(''), session=ref<number|undefined>(props.original?.object_context?.session_id), sessions=ref<Row[]>([]), people=ref<Row[]>([]), metrics=ref<Row[]>([])
const busy=ref(true), error=ref('')
const activePerson=computed(()=>people.value.find(r=>r.id===(props.original?.participant_id??participant.value)))
const sessionRows=computed(()=>sessions.value.filter(r=>typeof r.id==='number' && (!brand.value || r.object_context?.project_key===brand.value)))
const brands=computed(()=>{
  const projects=new Map<number,Row>()
  for(const r of sessions.value){const c=r.object_context;if(typeof c?.project_key==='number' && c.project_name) projects.set(c.project_key,c)}
  return [...projects.values()].map(c=>({id:c.project_key,name:[...projects.values()].some(p=>p.project_key!==c.project_key && p.project_name===c.project_name) && c.project_code?c.project_name+' · '+c.project_code:c.project_name}))
})
const segments=computed(()=>people.value.filter(r=>typeof session.value==='number' && typeof r.id==='number' && r.session_id===session.value && r.status_code==='CONFIRMED' && r.left_at && typeof r.member_id==='number'))
const intervals=computed(()=>{
  const p=activePerson.value
  return !p ? [] : metrics.value.filter(r=>r.session_id===p.session_id && r.status_code==='CONFIRMED' &&
    Date.parse(p.joined_at)<=Date.parse(r.interval_start_at) && Date.parse(p.left_at)>=Date.parse(r.interval_end_at))
})
function clearSession(){session.value=undefined;participant.value=undefined;metric.value=undefined}
let generation=0
async function options(type:string, query:URLSearchParams) {
  const path='/api/pm/'+type+'/attribution-options/'
  query.set('page_size','100')
  return allPages<Row>(path,await request(path+'?'+query))
}
async function read(){
  const token=++generation
  busy.value=true;error.value='';people.value=[];metrics.value=[]
  try{
    if(!session.value){
      sessions.value=[]
      if(!day.value)return
      const list=await options('live-sessions',new URLSearchParams({day:day.value}))
      if(token===generation)sessions.value=list
    }else{
      const query={session:String(session.value)}
      const parameters=new URLSearchParams(query)
      if(typeof props.original?.id==='number')parameters.set('original',String(props.original.id))
      const [p,m]=await Promise.all([options('participants',new URLSearchParams(query)),options('live-intervals',parameters)])
      if(token===generation){people.value=p;metrics.value=m}
    }
  }catch(e){if(token===generation)error.value=errorMessage(e)}finally{if(token===generation)busy.value=false}
}
watch([day,session],read,{immediate:true})
</script>
<template>
  <fieldset class="source-picker" :disabled="busy || disabled"><legend>业绩归属</legend>
    <p v-if="busy" role="status">正在读取可见实播场次…</p>
    <p v-if="error" role="alert">{{error}} <button type="button" @click="read">重试</button></p>
    <template v-if="original">
      <p>{{personText(original,true) || '人员信息受限'}} · {{locationText(original,true) || '场次归属待核'}}</p>
      <p v-if="original.object_context?.session_start_at">原实播场次 {{timeRange(original.object_context.session_start_at,original.object_context.session_end_at)}}</p>
      <p>原经营区间 {{intervalText(original) || '信息受限'}}</p>
      <p>原记录 <span v-for="(caption,k) in {personal_gmv:'GMV',personal_gsv:'GSV',personal_ad_spend:'投放消耗'}" :key="k"><template v-if="Object.hasOwn(original,k)">{{caption}} {{formatDecimal(original[k])}}　</template></span></p>
    </template>
    <template v-else>
      <label>业务日期<input type="date" v-model="day" @change="brand='';clearSession()"></label>
      <label>品牌项目<select aria-label="品牌项目" v-model="brand" @change="clearSession"><option value="">全部可见项目</option><option v-for="p in brands" :key="p.id" :value="p.id">{{p.name}}</option></select></label>
      <label>实播场次<select aria-label="实播场次" v-model="session" required @change="participant=undefined;metric=undefined"><option :value="undefined">选择场次</option><option v-for="r in sessionRows" :value="r.id" :key="r.id">{{businessOption('/pm/live-sessions',r)}}</option></select></label>
      <label>实播参与段<select aria-label="实播参与段" id="business-participant_id" v-model="participant" required @change="metric=undefined"><option :value="undefined">选择实际参与人</option><option v-for="r in segments" :value="r.id" :key="r.id">{{businessOption('/pm/participants',r)}}</option></select></label>
    </template>
    <label>场次经营区间<select aria-label="场次经营区间" id="business-session_metric_id" v-model="metric" required><option :value="undefined">选择经营区间</option><option v-for="r in intervals" :key="r.id" :value="r.id">{{businessOption('/pm/live-intervals',r)}}</option></select></label>
    <p v-if="activePerson && !intervals.length && !busy">该参与段内没有可见且已确认的完整经营区间。</p>
  </fieldset>
</template>
<style scoped>
.source-picker{display:grid;grid-template-columns:repeat(auto-fit,minmax(min(100%,15rem),1fr));gap:var(--space-3);border:1px solid var(--line);border-radius:var(--radius-lg);padding:var(--space-4);margin:0 0 var(--space-4);min-width:0}
.source-picker legend{padding-inline:var(--space-2)}.source-picker label{display:grid;gap:var(--space-1);min-width:0}.source-picker input,.source-picker select{width:100%;min-width:0;min-height:36px;border:1px solid var(--line);border-radius:var(--radius-md);background:var(--surface);padding-inline:var(--space-2)}.source-picker p{margin:0;grid-column:1/-1}
</style>
