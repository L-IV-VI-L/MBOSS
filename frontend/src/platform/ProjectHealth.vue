<script setup lang="ts">
import { computed, onBeforeUnmount, onMounted, ref } from 'vue'
import { message } from 'ant-design-vue'
import { ApiError, errorMessage, request } from './api'
import { display, healthColors } from './businessResources'
import HealthLight from './HealthLight.vue'
import { exceptionMenu, exceptionMonth, sourceRoute } from './projectExceptions'
import { session } from './session'
import { useRoute } from 'vue-router'

const props = defineProps<{projectId:number; standalone?:boolean}>()
const emit = defineEmits<{current:[project:Record<string,unknown>]}>()
type Action = 'propose_health'|'approve_health'|'reject_health'
type Item = {health_request_id:number; health_review_status:string; proposed_health_code?:string;
  health_reason?:string; health_review_note?:string; health_proposed_at?:string; health_reviewed_at?:string|null}
type Panel = {count:number; results:Item[]; pending:Item|null; actions:Action[];
  project:{health_code?:string|null; expected_revision_no?:number}}
const path = '/api/pm/projects/'+props.projectId+'/health/'
const size = 5, page = ref(1), data = ref<Panel>()
const query=useRoute().query
const original = ref(Number(query.view_project)===props.projectId && /^[1-9]\d*$/.test(String(query.health_request ?? '')) ? Number(query.health_request) : undefined)
const error = ref(''), formError = ref(''), loading = ref(false), saving = ref(false), denied = ref(false)
const action = ref<Action>(), color = ref<string>(), note = ref(''), revision = ref<number>(), requestId = ref<number>()
const labels = {propose_health:'提报健康灯',approve_health:'通过提报',reject_health:'驳回提报'}
const states: Record<string,string> = {PENDING:'待复核',APPROVED:'已通过',REJECTED:'已驳回'}
const available = computed(()=>data.value?.actions ?? [])
const canSave = computed(()=>!loading.value && !saving.value && !!action.value && available.value.includes(action.value)
  && (action.value==='approve_health' || !!note.value.trim()) && (action.value!=='propose_health' || !!color.value))
let sequence = 0, disposed = false
let lastBody = '', key = ''
function cancel() {
  action.value=undefined; color.value=undefined; note.value=''; formError.value=''; lastBody=''; key=''
}
function start(next:Action) {
  cancel(); revision.value=data.value?.project.expected_revision_no; requestId.value=data.value?.pending?.health_request_id
  action.value=next
}
async function refresh(next = page.value) {
  const token=++sequence
  loading.value=true; error.value=''
  try {
    const parameters=new URLSearchParams({page:String(next),page_size:String(size)})
    if(original.value)parameters.set('health_request_id',String(original.value))
    const panel=await request<Panel>(path+'?'+parameters)
    if (token!==sequence) return
    data.value=panel; page.value=next; denied.value=false; emit('current',panel.project)
    if(action.value && (!panel.actions.includes(action.value) || (action.value==='propose_health'
      ? panel.project.expected_revision_no!==revision.value : panel.pending?.health_request_id!==requestId.value))) cancel()
  } catch (err) {
    if (token!==sequence) return
    data.value=undefined; cancel(); error.value=errorMessage(err)
    denied.value=err instanceof ApiError && err.status===403
    if(denied.value) emit('current',{})
  } finally { if(token===sequence) loading.value=false }
}
async function save() {
  const next=action.value
  if (!next || !canSave.value) return
  const body=next==='propose_health' ? {expected_revision_no:revision.value,proposed_health_code:color.value,health_reason:note.value.trim()}
    : next==='reject_health' ? {health_request_id:requestId.value,health_review_note:note.value.trim()} : {health_request_id:requestId.value}
  if(next==='propose_health' && JSON.stringify(body)!==lastBody){lastBody=JSON.stringify(body);key=crypto.randomUUID()}
  saving.value=true; formError.value=''
  try {
    await request(path+next+'/','POST',body,next==='propose_health'?key:undefined)
    if(disposed) return
    message.success(next==='propose_health'?'已提交，等待本项目部门经理复核':next==='approve_health'?'已通过，健康灯已生效':'已驳回提报')
    cancel(); await refresh(1)
  } catch(err) {
    if(disposed) return
    formError.value=errorMessage(err)
    if(err instanceof ApiError && [400,403,409].includes(err.status)) await refresh()
  } finally {saving.value=false}
}
function onFocus(){if(!saving.value) void refresh()}
onMounted(()=>{void refresh(); window.addEventListener('focus',onFocus)})
onBeforeUnmount(()=>{disposed=true; ++sequence; window.removeEventListener('focus',onFocus)})
</script>
<template>
  <a-alert v-if="denied && standalone" type="info" show-icon message="当前账号无权查看提报记录或办理健康灯。" />
  <section v-else-if="!denied" class="health-panel" :class="{standalone}" aria-label="项目健康灯">
    <div v-if="standalone && data && 'health_code' in data.project" class="health-current">
      <span>当前健康灯</span><HealthLight :value="data.project.health_code" />
    </div>
    <div class="health-heading"><h3>健康灯提报与复核</h3>
      <a-button v-if="available.includes('propose_health')" type="primary" @click="start('propose_health')">提报健康灯</a-button>
    </div>
    <p v-if="loading && !data" role="status">正在读取健康灯…</p>
    <a-alert v-if="error" type="error" :message="error" role="alert"><template #action><a-button @click="refresh()">重试</a-button></template></a-alert>
    <template v-if="data">
      <p class="health-help">项目负责人提报灯色和原因，部门经理复核后生效。提报人不能自审。</p>
      <a-alert v-if="!available.length" type="info" show-icon :message="data.pending
        ? '已有提报待复核。当前账号仅可查看，请由有权限的部门经理复核。'
        : '当前账号仅可查看。项目进行中时，具备提报权限的项目负责人可以标记健康灯。'" />
      <div v-if="data.pending" class="pending">
        <strong>待复核</strong> <HealthLight v-if="'proposed_health_code' in data.pending" :value="data.pending.proposed_health_code" />
        <p v-if="data.pending.health_reason">{{data.pending.health_reason}}</p>
        <a-space wrap>
          <a-button v-if="available.includes('approve_health')" type="primary" @click="start('approve_health')">通过提报</a-button>
          <a-button v-if="available.includes('reject_health')" @click="start('reject_health')">驳回提报</a-button>
        </a-space>
      </div>
      <h4>{{original?'健康灯来源记录 #'+original:'提报记录'}}</h4>
      <a-button v-if="original" type="link" @click="original=undefined;refresh(1)">查看全部提报</a-button>
      <p v-if="!data.count">暂无提报记录。</p>
      <ul v-else><li v-for="row in data.results" :key="row.health_request_id">
        <strong>{{states[row.health_review_status]}}</strong><span v-if="'proposed_health_code' in row"> · {{display('proposed_health_code',row.proposed_health_code)}}</span>
        <div v-if="row.health_reason">提报原因 · {{row.health_reason}}</div>
        <div v-if="row.health_review_note">驳回原因 · {{row.health_review_note}}</div>
        <small v-if="row.health_proposed_at">提报于 {{display('health_proposed_at',row.health_proposed_at)}}</small>
        <small v-if="row.health_reviewed_at">复核于 {{display('health_reviewed_at',row.health_reviewed_at)}}</small>
        <router-link v-if="row.health_proposed_at && session.menus.some(item=>item.code===exceptionMenu)"
          :to="sourceRoute(projectId,exceptionMonth(row.health_proposed_at),'HEALTH',row.health_request_id)">跟进项目异常</router-link>
      </li></ul>
      <a-pagination v-if="data.count>size" :current="page" :page-size="size" :total="data.count" :show-size-changer="false" size="small" @change="refresh" />
    </template>
    <a-modal :open="!!action" :title="action ? labels[action] : ''" :ok-text="action==='propose_health'?'提交提报':'确认'+(action==='approve_health'?'通过':'驳回')" cancel-text="取消"
      :confirm-loading="saving" :closable="!saving" :keyboard="!saving" :mask-closable="false"
      :ok-button-props="{disabled:!canSave}" :cancel-button-props="{disabled:saving}" @ok="save" @cancel="cancel">
      <a-alert v-if="formError" type="error" role="alert" :message="formError" />
      <a-form v-if="action" layout="vertical" @submit.prevent="save">
        <a-form-item v-if="action==='propose_health'" label="拟定灯色" required>
          <a-radio-group v-model:value="color" aria-label="拟定灯色" :disabled="saving">
            <a-radio v-for="(label,code) in healthColors" :key="code" :value="code" :disabled="code===data?.project.health_code">{{label}}</a-radio>
          </a-radio-group>
        </a-form-item>
        <p v-else>拟定灯色 · {{display('proposed_health_code',data?.pending?.proposed_health_code)}}<br>提报原因 · {{data?.pending?.health_reason}}</p>
        <a-form-item v-if="action!=='approve_health'" :label="action==='propose_health'?'提报原因':'驳回原因'" required>
          <a-textarea v-model:value="note" :aria-label="action==='propose_health'?'提报原因':'驳回原因'" :maxlength="4000" :rows="3" :disabled="saving" />
        </a-form-item>
      </a-form>
    </a-modal>
  </section>
</template>
<style scoped>
.health-panel{margin-block-start:22px;border-block-start:1px solid var(--line);padding-block-start:16px;overflow-wrap:anywhere}
.health-panel.standalone{margin:0;border:0;padding:0}
.health-current{display:flex;align-items:center;gap:12px;flex-wrap:wrap;padding:14px 16px;margin-bottom:20px;border-radius:var(--radius-md);background:var(--el-fill-color-light)}
.health-current>span:first-child,.health-help{color:var(--muted)}
.health-help{margin:8px 0 14px;line-height:1.7}
.health-heading{display:flex;align-items:center;justify-content:space-between;gap:12px;flex-wrap:wrap}
.health-panel h3,.health-panel h4{margin:0}
.health-panel h4{margin-block:14px 6px}
.pending,.health-panel li{padding-block:8px}
.health-panel ul{list-style:none;padding:0;margin:0}
.health-panel li+li{border-top:1px solid var(--line)}
.health-panel small{display:inline-block;margin-inline-end:12px}
.pending p,.health-panel li div{white-space:pre-wrap}
</style>
