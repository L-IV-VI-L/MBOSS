<script setup lang="ts">
/** 管理员选择登录名后提交员工绑定；原关联取打开表单时的服务端值。 */
import { computed, onMounted, onUnmounted, ref } from 'vue'
import { errorMessage, request } from './api'

type Account = {id:number; username:string; display_name:string; is_active?:boolean}
type Choices = {current:Account|null; results:Account[]; count:number}
const props = defineProps<{assignment:number; employee:string; mode:'bind_account'|'unbind_account'}>()
const emit = defineEmits<{close:[]; saved:[]}>()
const binding = props.mode==='bind_account'
const endpoint = '/api/hr/employees/'+props.assignment+'/'+props.mode+'/'
const current = ref<Account|null>(null), choices = ref<Account[]>([]), selected = ref<number>()
const text = ref(''), query = ref(''), page = ref(1), count = ref(0)
const ready = ref(false), loading = ref(false), saving = ref(false), error = ref('')
const canSave = computed(()=>ready.value && !loading.value && !saving.value && (binding ? !!selected.value && text.value.trim()===query.value : !!current.value))
let generation = 0
function label(account:Account) {
  return account.username+(account.display_name ? ' · '+account.display_name : '')
}
async function search(value:string, number=1) {
  const token = ++generation
  loading.value=true; ready.value=false; error.value=''; selected.value=undefined; choices.value=[]
  query.value=value.trim(); page.value=number; count.value=0
  try {
    const params = new URLSearchParams({page:String(number)})
    if(query.value) params.set('q',query.value)
    const data = await request<Choices>(endpoint+'options/?'+params)
    if(token!==generation) return
    current.value=data.current; choices.value=data.results; count.value=data.count; ready.value=true
  } catch (reason) {
    if(token===generation) { current.value=null; error.value=errorMessage(reason) }
  } finally { if(token===generation) loading.value=false }
}
async function save() {
  if(!canSave.value) return
  saving.value=true; error.value=''
  try {
    const data:Record<string,number> = {}
    if(current.value) data.expected_account_id=current.value.id
    if(binding && selected.value) data.account_id=selected.value
    await request(endpoint,'POST',data)
    emit('saved')
  } catch (reason) {
    // 并发改绑或账号状态变化后重新核对，不重送旧关联。
    ready.value=false; selected.value=undefined; choices.value=[]; error.value=errorMessage(reason)
  } finally { saving.value=false }
}
onMounted(()=>search(''))
onUnmounted(()=>{ ++generation })
</script>
<template>
  <a-modal open :title="binding ? '绑定登录账号' : '解除账号绑定'" :width="520" :mask-closable="false"
    :keyboard="!saving" :closable="!saving" :cancel-button-props="{disabled:saving}" cancel-text="取消"
    :ok-text="binding ? '确认绑定' : '确认解除'" :ok-button-props="{disabled:!canSave,danger:!binding}"
    :confirm-loading="saving" @ok="save" @cancel="emit('close')">
    <p>员工：{{employee}}</p>
    <p v-if="ready">当前绑定：{{current ? label(current) : '未绑定'}}<span v-if="current?.is_active===false">（已停用）</span></p>
    <p v-if="current && ready">{{binding ? '改绑后，原账号将失去这名员工的本人工资记录。' : '解除后，该账号将失去这名员工的本人工资记录。'}}</p>
    <form v-if="binding" role="search" aria-label="查找登录账号" @submit.prevent="search(text)">
      <label for="roster-account-search">登录名或显示名称</label>
      <div class="search-row"><a-input id="roster-account-search" v-model:value="text" :maxlength="64"
        :disabled="saving" @update:value="selected=undefined" />
        <a-button html-type="submit" :disabled="loading || saving || !text.trim()">查找</a-button></div>
    </form>
    <p v-if="loading" role="status">正在核对账号…</p>
    <a-alert v-if="error" type="error" :message="error" show-icon role="alert" />
    <a-button v-if="error" :disabled="saving || loading" @click="search(binding ? text : '')">重新核对</a-button>
    <fieldset v-if="ready && choices.length" :disabled="saving || text.trim()!==query">
      <legend>选择要绑定的账号</legend>
      <label v-for="account in choices" :key="account.id" class="option">
        <input v-model="selected" type="radio" name="binding-account" :value="account.id" />
        <span>{{label(account)}}</span>
      </label>
    </fieldset>
    <p v-else-if="ready && query" role="status">没有匹配的可绑定账号。</p>
    <a-pagination v-if="ready && count>20" simple :current="page" :total="count" :page-size="20" :show-size-changer="false"
      :disabled="saving || text.trim()!==query" @change="(number:number)=>search(query,number)" />
  </a-modal>
</template>
<style scoped>
form{margin:16px 0}.search-row,.option{display:flex;align-items:center;gap:8px}.search-row{margin-top:4px}
fieldset{border:0;margin:12px 0;padding:0}legend{font-weight:600}.option{min-height:36px;overflow-wrap:anywhere;cursor:pointer}
@media(max-width:600px){.option{min-height:44px}}
</style>
