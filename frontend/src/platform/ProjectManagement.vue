<script setup lang="ts">
/** 按项目和业务日呈现分管关系，负责人换任直接采用该日的项目名单。 */
import { computed, onBeforeUnmount, onMounted, ref } from 'vue'
import { message } from 'ant-design-vue'
import { allPages, errorMessage, request } from './api'

const props=defineProps<{projectId:number;canAssign:boolean;canSelectPerson:boolean}>()
const emit=defineEmits<{changed:[]}>()
type Person={employee_id:number;name?:string}
type Brand={id:number;name?:string;project_code?:string;lead?:Person|null}
type Panel={project:Brand;manager:Person|null;manager_member_id:number|null;actions:string[];today:string;can_manage:boolean;effective_on:string;results:Brand[];count:number}
const data=ref<Panel>(), working=ref(false), loading=ref(false), error=ref(''), date=ref(''), page=ref(1)
const mode=ref<'create'|'replace'>(), employee=ref<number>(), start=ref(''), reason=ref(''), formError=ref('')
const choosing=ref(false), options=ref<{value:number;label:string}[]>([])
let readToken=0, formToken=0, active=true, base:number|null=null
const today=ref('')
const canChange=computed(()=>props.canSelectPerson && data.value?.can_manage && data.value.effective_on===today.value)
const allowed=computed(()=>!!employee.value && !!start.value && (mode.value==='create'||!!reason.value.trim()) && !working.value && !choosing.value)
function name(person:Person|null){return person?.name ?? (person?'员工 #'+person.employee_id:'未设置')}
function cancel(){++formToken;mode.value=undefined;options.value=[];employee.value=undefined;reason.value='';formError.value='';choosing.value=false}
async function read(target=1, effective=date.value){
  const revision=++readToken
  loading.value=true;error.value=''
  try{
    const query=new URLSearchParams({page:String(target),page_size:'10'})
    if(effective) query.set('effective_on',effective)
    const result=await request<Panel>('/api/pm/projects/'+props.projectId+'/management/?'+query)
    if(revision!==readToken)return
    today.value=result.today
    date.value=result.effective_on;data.value=result;page.value=target
    if(mode.value && (base!==result.manager_member_id || result.effective_on!==today.value ||
      (mode.value==='replace'&&!result.actions.includes('replace')))) cancel()
  }catch(err){if(readToken===revision){data.value=undefined;cancel();error.value=errorMessage(err)}}
  finally{if(readToken===revision)loading.value=false}
}
async function open(next:'create'|'replace'){
  cancel();mode.value=next;start.value=data.value?.effective_on??'';base=data.value?.manager_member_id??null
  const token=formToken
  choosing.value=true
  try{
    const rows=await allPages<{employee_id:number;full_name?:string;employee_no?:string}>('/api/hr/employees/')
    if(token===formToken) options.value=rows.filter(p=>Number.isSafeInteger(p.employee_id) && p.employee_id!==data.value?.manager?.employee_id)
      .map(p=>({value:p.employee_id,label:[p.full_name,p.employee_no,'#'+p.employee_id].filter(Boolean).join(' · ')}))
  }catch(err){if(token===formToken)formError.value=errorMessage(err)}
  finally{if(token===formToken)choosing.value=false}
}
async function save(){
  if(!mode.value||!allowed.value)return
  const replacing=mode.value==='replace'
  const path=replacing?'/api/pm/members/'+base+'/replace/':'/api/pm/members/'
  const body=replacing?{role_code:'PROJECT_MANAGER',employee_id:employee.value,effective_on:start.value,change_reason:reason.value.trim()}
    :{project_id:props.projectId,employee_id:employee.value,role_code:'PROJECT_MANAGER',valid_from:start.value}
  working.value=true;formError.value=''
  try{
    await request(path,'POST',body)
    if(!active)return
    message.success('已保存项目经理任期');cancel();emit('changed')
  }catch(err){if(active)formError.value=errorMessage(err)}
  finally{working.value=false}
}
function focus(){if(!working.value)void read(page.value)}
onMounted(()=>{void read();window.addEventListener('focus',focus)})
onBeforeUnmount(()=>{active=false;++formToken;++readToken;window.removeEventListener('focus',focus)})
</script>
<template>
  <section class="project-management" aria-label="项目管理关系">
    <header><h3>项目管理关系</h3>
      <a-button v-if="data && canChange && !data.manager && canAssign" @click="open('create')">设置项目经理</a-button>
      <a-button v-if="canChange && data?.actions.includes('replace')" @click="open('replace')">更换项目经理</a-button>
    </header>
    <div class="as-of"><label for="manager-as-of">查看日期</label>
      <a-input id="manager-as-of" v-model:value="date" type="date" @press-enter="read(1)" />
      <a-button class="query-action" :loading="loading" @click="read(1)">查询</a-button><a-button @click="read(1,'')">今天</a-button>
    </div>
    <p v-if="loading && !data" role="status">正在读取管理关系…</p>
    <a-alert v-if="error" type="error" role="alert" :message="error" />
    <template v-if="data">
      <dl><div><dt>项目经理</dt><dd>{{name(data.manager)}}</dd></div>
        <div v-if="'lead' in data.project"><dt>本项目负责人（PM）</dt><dd>{{name(data.project.lead??null)}}</dd></div></dl>
      <details v-if="data.manager && data.count"><summary>该经理分管的项目（{{data.count}}）</summary>
        <ul><li v-for="p in data.results" :key="p.id">{{p.name ?? p.project_code ?? '项目 #'+p.id}}
          <span v-if="'lead' in p"> · 负责人（PM）{{name(p.lead??null)}}</span></li></ul>
        <a-pagination v-if="data.count>10" :total="data.count" :current="page" :page-size="10" size="small" :show-size-changer="false" @change="read($event)" />
      </details>
    </template>
    <a-modal :open="!!mode" :title="mode==='replace'?'更换项目经理':'设置项目经理'" ok-text="保存任期" cancel-text="取消"
      :ok-button-props="{disabled:!allowed}" :confirm-loading="working" :keyboard="!working" :closable="!working"
      :cancel-button-props="{disabled:working}" :mask-closable="false" @ok="save" @cancel="cancel">
      <a-alert v-if="formError" role="alert" type="error" :message="formError"/>
      <a-form layout="vertical" @submit.prevent="save">
        <a-form-item html-for="managed-by" label="项目经理" required><a-select id="managed-by" v-model:value="employee" :disabled="working||choosing" :loading="choosing"
          :options="options" show-search option-filter-prop="label" placeholder="选择员工"/></a-form-item>
        <a-form-item html-for="manager-from" label="任期生效日" required><a-input id="manager-from" v-model:value="start" type="date" :disabled="working"/></a-form-item>
        <a-form-item v-if="mode==='replace'" html-for="manager-reason" label="更换原因" required><a-textarea id="manager-reason" v-model:value="reason" :maxlength="4000" :rows="2" :disabled="working"/></a-form-item>
      </a-form>
    </a-modal>
  </section>
</template>
<style scoped>
.project-management{border-bottom:1px solid var(--line);padding-bottom:16px;margin-bottom:16px;overflow-wrap:anywhere}
.project-management header,.as-of,.project-management dl{display:flex;align-items:center;flex-wrap:wrap;gap:10px}
.project-management header{justify-content:space-between}.project-management h3,.project-management dd{margin:0}
.as-of{margin:12px 0}.as-of input{width:10rem}.project-management dl{gap:32px;margin:12px 0}
.project-management dt{color:var(--muted);font-size:13px}.project-management summary{cursor:pointer}.project-management li{padding-block:4px}
</style>
