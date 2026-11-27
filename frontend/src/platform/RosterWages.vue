<script setup lang="ts">
/** 工资金额只在主动打开工资标准时加载，关闭或切换任职即释放本次数据。 */
import { onMounted, onUnmounted, ref } from 'vue'
import { ApiError, errorMessage, request } from './api'

const props = defineProps<{assignment:number; employee:string; sourceId?:number; openOnMount?:boolean}>()
const emit = defineEmits<{changed:[]; closed:[]; denied:[]}>()
let changed = false
type Item = {code:string;name:string;policy:string;amount:string}
type Standard = {id:number;version:number;start:string;end:string|null;status:string;reason:string|null;items:Item[];
  draft_replaced?:boolean;corrected_from_version?:number|null;can_confirm?:boolean;can_replace?:boolean}
type Data = {count:number;results:Standard[];active?:Standard|null;as_of?:string;choices?:Omit<Item,'amount'>[];can_create?:boolean}
const visible=ref(false), busy=ref(false), saving=ref(false), error=ref(''), data=ref<Data>(), page=ref(1)
const mode=ref<'list'|'edit'|'confirm'>('list'), selected=ref<Standard>(), start=ref(''), end=ref(''), reason=ref('')
const amounts=ref<Record<string,string>>({}), key=ref('')
let generation=0
const base=()=>`/api/hr/employees/${props.assignment}/wage-standards/`
const groupName=(p:string)=>p==='PRORATE'?'按出勤折算':p==='NOT_PRORATE'?'全额计入':'折算方式待确认'
async function load(n=1) {
  const token=++generation
  data.value=undefined; selected.value=undefined; busy.value=true; error.value=''; mode.value='list'
  try {
    const query = new URLSearchParams({page_size:'5', page:String(n)})
    if (props.sourceId) query.set('source_id', String(props.sourceId))
    const response=await request<Data>(base()+'?'+query)
    if(token===generation){data.value=response;page.value=n}
  } catch(err){if(token===generation) {
    error.value=errorMessage(err)
    if(props.sourceId && err instanceof ApiError && [401,403].includes(err.status)) emit('denied')
  }}
  finally {if(token===generation) busy.value=false}
}
function open(){visible.value=true;void load()}
function close(){++generation; visible.value=false;data.value=undefined;selected.value=undefined;amounts.value={};error.value=''}
function dismiss(){
  close()
  if(changed){changed=false;emit('changed')}
}
onMounted(()=>{ if(props.sourceId || props.openOnMount) open() })
onUnmounted(close)
function edit(row?:Standard) {
  selected.value=row; start.value='';end.value='';reason.value='';key.value=crypto.randomUUID();amounts.value={};error.value=''
  if(row?.status==='DRAFT') { start.value=row.start; end.value=row.end??'' }
  // 仅在已知的相同项目上带入旧值；界面列明新版本须包含全部适用项目。
  for (const item of row?.items??[]) {
    const choice=data.value?.choices?.find(c=>c.code===item.code || c.name===item.name)
    const code=choice?.code ?? (item.code==='BASE' || item.name==='底薪'?'BASIC':undefined)
    if (code) amounts.value[code]=item.amount
  }
  mode.value='edit'
}
async function save() {
  if(saving.value) return
  saving.value=true;error.value=''
  try {
    if(mode.value==='confirm') await request(base()+selected.value!.id+'/confirm/','POST',{})
    else {
      const tuple=Object.entries(amounts.value).filter(([,amount])=>amount!=='' && amount!=null)
      if (!start.value || !tuple.length || (end.value && end.value<=start.value) || (selected.value && !reason.value.trim())) {
        error.value='请填写生效日和至少一项金额。截止日须晚于生效日，换版须填写原因。';return
      }
      const invalid=tuple.find(([,amount])=>!/^\d{1,16}(?:\.\d{1,2})?$/.test(amount))
      if(invalid){
        const label=data.value?.choices?.find(c=>c.code===invalid[0])?.name
        error.value=(label??'金额')+'须填写非负金额，整数最多 16 位，小数最多两位。';return
      }
      await request(base(),'POST',{start:start.value,end:end.value||null,amounts:Object.fromEntries(tuple),
        predecessor:selected.value?.id??null,...(selected.value?{predecessor_status:selected.value.status}:{}),
        reason:reason.value.trim()||null},key.value)
    }
    changed=true;amounts.value={};await load()
  } catch(err){
    if(err instanceof ApiError && [401,403].includes(err.status)){data.value=undefined; selected.value=undefined;amounts.value={};mode.value='list'}
    error.value=err instanceof ApiError && err.status===400 ? '请核对金额和生效日期。若前版已更新，请返回版本列表重新选择。' : errorMessage(err)
  } finally {saving.value=false}
}
</script>
<template>
  <a-button v-if="!sourceId && !openOnMount" @click="open">查看工资标准</a-button>
  <a-modal :open="visible" :title="employee+' · 工资标准'" :width="690" :closable="!saving" :keyboard="!saving"
    :mask-closable="false" destroy-on-close @cancel="dismiss" :after-close="()=>emit('closed')">
    <a-alert v-if="error" :message="error" type="error" show-icon role="alert" />
    <p v-if="busy" role="status">正在读取工资标准…</p>
    <template v-if="data && mode==='list'">
      <template v-if="!sourceId"><h3>有效工资标准 · {{ data.as_of }}</h3>
      <template v-if="data.active"><p>版本 {{ data.active.version }} · {{ data.active.start }} 起</p>
        <dl class="items"><template v-for="i in data.active.items" :key="i.code">
          <dt>{{ i.name }} · {{ groupName(i.policy) }}</dt><dd>{{ i.amount }} 元</dd></template></dl></template>
      <p v-else>该日暂无可查看的有效工资标准。</p>
      <h3>登记记录</h3></template>
      <p v-if="!data.count">{{sourceId?'当前无可查看的原单版本。':'暂无登记记录。'}}</p>
      <div v-for="r in data.results" :key="r.id" class="version">
        <details :open="!!sourceId"><summary>版本 {{ r.version }} · {{ r.draft_replaced?'已更正的草稿':r.status==='CONFIRMED'?'已确认':r.status==='DRAFT'?'草稿':r.status }} · {{ r.start }} 起</summary>
          <p v-if="r.corrected_from_version">更正自草稿版本 {{ r.corrected_from_version }}</p>
          <p v-if="r.end">登记截止日（不含） {{ r.end }}</p><p v-if="r.reason">换版原因 · {{ r.reason }}</p>
          <dl class="items"><template v-for="i in r.items" :key="i.code"><dt>{{ i.name }} · {{ groupName(i.policy) }}</dt><dd>{{ i.amount }} 元</dd></template></dl>
        </details>
        <a-button v-if="r.can_confirm" type="link" @click="selected=r;mode='confirm';error=''">确认标准</a-button>
        <a-button v-if="!sourceId && r.can_replace" type="link" @click="edit(r)">{{ r.status==='DRAFT'?'更正草稿':'从此版调整' }}</a-button>
      </div>
      <a-pagination v-if="data.count>5" :total="data.count" :page-size="5" :current="page" :show-size-changer="false" @change="load" />
    </template>
    <template v-if="data && mode==='edit'">
      <p>{{ selected?'调整版本 '+selected.version+'，请核对新版本的全部适用项目。':'填写本次任用的工资标准，保存后需确认。' }}</p>
      <div class="grid" @input="error=''"><label>生效日<input v-model="start" type="date" /></label>
        <label>截止日（不含，可留空）<input v-model="end" type="date" /></label></div>
      <section v-for="p in ['PRORATE','NOT_PRORATE']" :key="p"><h3>{{ groupName(p) }}（元）</h3>
        <div class="grid pay-items" @input="error=''"><label v-for="choice in data.choices?.filter(c=>c.policy===p)" :key="choice.code">{{ choice.name }}
          <input :value="amounts[choice.code]" type="text" inputmode="decimal" placeholder="未设置"
            @input="amounts[choice.code]=($event.target as HTMLInputElement).value.trim()" /></label></div></section>
      <label v-if="selected" @input="error=''">换版原因<a-input v-model:value="reason" maxlength="4000" /></label>
    </template>
    <template v-if="mode==='confirm' && selected"><h3>确认版本 {{ selected.version }}</h3>
      <p>生效日 {{ selected.start }} · {{ selected.end?'截止日（不含） '+selected.end:'长期有效' }}</p>
      <dl class="items"><template v-for="i in selected.items" :key="i.code"><dt>{{ i.name }} · {{ groupName(i.policy) }}</dt><dd>{{ i.amount }} 元</dd></template></dl>
    </template>
    <template #footer>
      <a-button v-if="mode==='list'" @click="dismiss">关闭</a-button>
      <a-button v-else :disabled="saving" @click="amounts={};load(page)">返回</a-button>
      <a-button v-if="!sourceId && data?.can_create && mode==='list'" type="primary" @click="edit()">登记工资标准</a-button>
      <a-button v-if="mode!=='list'" type="primary" :loading="saving" @click="save">{{ mode==='edit'?'保存草稿':'确认采用' }}</a-button>
    </template>
  </a-modal>
</template>
<style scoped>
h3{margin:16px 0 8px}.grid{display:grid;grid-template-columns:repeat(auto-fit,minmax(150px,1fr));gap:12px}
.pay-items{grid-template-columns:repeat(3,minmax(0,1fr))}
@media(max-width:600px){.pay-items{grid-template-columns:repeat(2,minmax(0,1fr))}}
label{display:grid;gap:4px;margin:4px 0}input{font:inherit;min-width:0;padding:7px 10px;border:1px solid var(--line);border-radius:6px}
.items{display:grid;grid-template-columns:1fr auto;gap:6px 16px}.items dd{margin:0;text-align:right;font-variant-numeric:tabular-nums}
.version{padding:8px 0;border-bottom:1px solid var(--line)}summary{cursor:pointer}
</style>
