<script setup lang="ts">
/** 按员工和账单月查看社保来源。确认前核对真实账单分项、个人合计和单位合计。 */
import { ref, onMounted, onUnmounted } from 'vue'
import { ApiError, request, errorMessage } from './api'
import SocialBillEntry from './SocialBillEntry.vue'

const props=defineProps<{assignment:number;employee:string;lastDay?:string;sourceId?:number;sourceMonth?:string;openOnMount?:boolean}>()
const emit=defineEmits<{closed:[]; denied:[]}>()
type Bill={id:number;version:number;status:string;reason:string|null;reference:string|null;contribution_base:string|null;
  personal:string|null;employer:string|null;can_confirm:boolean;can_replace:boolean;effective:boolean;
  items:{insurance:string;payer:string;insurance_code:string;payer_code:string;amount:string}[]}
type History={count:number;results:Bill[];can_create:boolean}
const visible=ref(false), busy=ref(false), error=ref(''), month=ref(''), result=ref<History>()
const editing=ref(false), saving=ref(false), notice=ref('')
const selected=ref<Bill>(), page=ref(1)
let generation=0
const base=()=>'/api/hr/employees/'+props.assignment+'/social-bills/'
function close(){++generation;visible.value=false;editing.value=false;saving.value=false;result.value=undefined;selected.value=undefined;error.value='';notice.value='';busy.value=false}
function edit(bill?:Bill){selected.value=bill;editing.value=true;notice.value='';error.value=''}
function denied(message:string){editing.value=false;result.value=undefined;selected.value=undefined;error.value=message}
async function saved(){await load();if(result.value)notice.value='草稿已保存，可核对并确认。'}
onMounted(()=>{ if(props.sourceId || props.openOnMount) open() })
onUnmounted(close)
async function load(n=1) {
  const token=++generation
  result.value=undefined;selected.value=undefined;editing.value=false;notice.value='';error.value='';page.value=n
  if(!month.value){busy.value=false;return}
  busy.value=true
  try{
    const query = new URLSearchParams({month:month.value, page_size:'5', page:String(n)})
    if (props.sourceId) query.set('source_id', String(props.sourceId))
    const data=await request<History>(base()+'?'+query)
    if(token===generation) result.value=data
  }catch(err){if(token===generation){
    error.value=errorMessage(err)
    if(props.sourceId && err instanceof ApiError && [401,403].includes(err.status)) emit('denied')
  }}
  finally{if(token===generation)busy.value=false}
}
function open(){
  const parts=new Intl.DateTimeFormat('sv-SE',{timeZone:'Asia/Shanghai',year:'numeric',month:'2-digit'}).format(new Date())
  const lastMonth=props.lastDay?.slice(0,7)
  month.value=props.sourceMonth ?? (lastMonth && /^\d{4}-\d{2}$/.test(lastMonth) && lastMonth<parts ? lastMonth : parts)
  visible.value=true;void load()
}
async function confirm(){
  if(!selected.value||busy.value)return
  busy.value=true;error.value=''
  try{await request(base()+selected.value.id+'/confirm/','POST',{});await load(page.value)}
  catch(err){result.value=undefined;selected.value=undefined;error.value=errorMessage(err)}
  finally{busy.value=false}
}
const money=(amount:string|null)=>amount===null?'未登记':amount+' 元'
</script>
<template>
  <a-button v-if="!sourceId && !openOnMount" @click="open">查看社保账单</a-button>
  <a-modal :open="visible" :title="employee+' · 社保账单'" :width="660" :mask-closable="false"
    :closable="!busy && !saving" :keyboard="!busy && !saving" destroy-on-close @cancel="close" :after-close="()=>emit('closed')">
    <label>账单所属月 <input type="month" v-model="month" :disabled="!!sourceId || busy || editing || !!selected" @change="load()" /></label>
    <p v-if="busy" role="status">正在处理…</p>
    <a-alert v-if="error" type="error" show-icon :message="error" role="alert"/>
    <SocialBillEntry v-if="editing" :url="base()" :month="month" :prior="selected" @saving="saving=$event"
      @saved="saved" @cancel="load()" @denied="denied"/>
    <template v-else>
    <p v-if="notice" role="status">{{notice}}</p>
    <p v-if="result && !result.count">{{sourceId?'当前无可查看的原单版本。':'该月没有已登记的账单。'}}</p>
    <a-button v-if="!sourceId && result?.can_create" type="primary" @click="edit()">登记社保账单</a-button>
    <article v-for="bill in selected?[selected]:(result?.results??[])" :key="bill.id">
      <h3>版本 {{bill.version}} · {{bill.status==='CONFIRMED'?'已确认':bill.status==='DRAFT'?'草稿':'待补全'}}</h3>
      <p v-if="bill.effective" class="effective">当前有效账单</p>
      <dl><dt>账单依据</dt><dd>{{bill.reference??'未登记'}}</dd><dt>缴费基数</dt><dd>{{money(bill.contribution_base)}}</dd>
        <dt>个人合计</dt><dd>{{money(bill.personal)}}</dd><dt>单位合计</dt><dd>{{money(bill.employer)}}</dd>
        <template v-if="bill.reason"><dt>更正原因</dt><dd>{{bill.reason}}</dd></template></dl>
      <details :open="!!selected || !!sourceId" v-if="bill.items.length"><summary>查看账单分项</summary>
        <dl><template v-for="item in bill.items" :key="item.payer+item.insurance">
          <dt>{{item.payer}} · {{item.insurance}}</dt><dd>{{money(item.amount)}}</dd></template></dl></details>
      <a-space v-if="!selected" wrap>
        <a-button v-if="bill.can_confirm" @click="selected=bill;notice=''">核对并确认</a-button>
        <a-button v-if="!sourceId && bill.can_replace" @click="edit(bill)">更正账单</a-button>
      </a-space>
    </article>
    <a-pagination v-if="result && result.count>5 && !selected" :current="page" :total="result.count" :page-size="5" :show-size-changer="false" @change="load"/>
    </template>
    <template #footer>
      <a-button v-if="!editing" :disabled="busy" @click="selected ? selected=undefined : close()">{{selected?'返回':'关闭'}}</a-button>
      <a-button v-if="selected && !editing" type="primary" :loading="busy" @click="confirm">确认账单</a-button>
    </template>
  </a-modal>
</template>
<style scoped>
article{margin:14px 0;padding:12px 0;border-top:1px solid var(--line)}h3{margin:0}
dl{display:grid;grid-template-columns:auto 1fr;gap:5px 16px}dd{margin:0;overflow-wrap:anywhere;font-variant-numeric:tabular-nums}
summary{cursor:pointer;margin-bottom:8px}.effective{color:var(--success);margin:4px 0}
</style>
