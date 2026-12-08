<script setup lang="ts">
/** 每次切换项目或月份重新拉取可用原单，禁止把上一个项目的来源带入登记。 */
import { computed, onBeforeUnmount, ref, watch } from 'vue'
import { message } from 'ant-design-vue'
import { errorMessage, request } from '../api'
import { exceptionApi, sourceTypes, type Options, type Project, type Saved, type Source, type SourceType } from '../projectExceptions'

const props=defineProps<{initial:{project?:number;month:string;sourceType?:SourceType;sourceId?:number};projects:Project[]}>()
const emit=defineEmits<{cancel:[];saved:[id:number,project:number,month:string]}>()
const project=ref(props.initial.project),month=ref(props.initial.month),source=ref(''),sources=ref<Source[]>([])
const title=ref(''),description=ref(''),busy=ref(false),saving=ref(false),error=ref(''),loadError=ref(''),sourceNotice=ref('')
let token=0,first=true,bodyKey='',key='',active=true
const selected=computed(()=>sources.value.find(row=>source.value===row.type+'-'+row.id))
async function read(){
  const id=++token
  source.value='';sources.value=[];sourceNotice.value='';loadError.value='';busy.value=false
  if(!project.value || !month.value) return
  busy.value=true
  try{
    const query=new URLSearchParams({project_id:String(project.value),month:month.value})
    const data=await request<Options>(exceptionApi+'options/?'+query)
    if(id!==token)return
    sources.value=data.sources
    if(first && props.initial.sourceType && props.initial.sourceId){
      const value=props.initial.sourceType+'-'+props.initial.sourceId
      if(sources.value.some(row=>row.type+'-'+row.id===value))source.value=value
      else sourceNotice.value='原单已变更或当前无权使用，请重新选择来源。'
    }
    first=false
  }catch(cause){if(id===token)loadError.value=errorMessage(cause)}
  finally{if(id===token)busy.value=false}
}
watch([project,month],read,{immediate:true})
async function save(){
  if(saving.value || busy.value || !selected.value || !project.value || !month.value || !title.value.trim() || !description.value.trim())return
  const payload={project_id:project.value,month:month.value,source_type:selected.value.type,source_id:selected.value.id,title:title.value.trim(),description:description.value.trim()}
  const fingerprint=JSON.stringify(payload)
  if(fingerprint!==bodyKey){key=crypto.randomUUID();bodyKey=fingerprint}
  saving.value=true;error.value=''
  try{
    const saved=await request<Saved>(exceptionApi,'POST',payload,key)
    if(!active)return
    message.success('已登记项目异常');emit('saved',saved.id,payload.project_id,payload.month)
  }catch(cause){if(active)error.value=errorMessage(cause)}
  finally{if(active)saving.value=false}
}
onBeforeUnmount(()=>{active=false;++token})
</script>
<template>
  <a-modal open title="登记项目异常" :width="620" :mask-closable="false" :closable="!saving" :keyboard="!saving" @cancel="emit('cancel')">
    <form id="exception-create" class="exception-form" @submit.prevent="save">
      <label>品牌项目（必填）<select v-model="project" required aria-label="登记品牌项目" :disabled="saving">
        <option :value="undefined" disabled>选择品牌项目</option><option v-for="p in projects" :key="p.id" :value="p.id">{{p.name}}</option>
      </select></label>
      <label>业务月份（必填）<input v-model="month" type="month" required aria-label="登记业务月份" :disabled="saving"></label>
      <label>发现来源（必填）<select v-model="source" required aria-label="发现来源" :disabled="saving || busy || !sources.length">
        <option value="" disabled>选择班次经营日报或健康灯记录</option>
        <option v-for="row in sources" :key="row.type+'-'+row.id" :value="row.type+'-'+row.id">{{sourceTypes[row.type]}} · {{row.label}}</option>
      </select></label>
      <span v-if="busy" role="status">正在读取来源…</span>
      <a-alert v-else-if="loadError" type="error" role="alert" :message="loadError"><template #action><a-button @click="read">重试</a-button></template></a-alert>
      <p v-else-if="sourceNotice || (project && month && !sources.length)" role="status">{{sourceNotice || '该项目本月没有可用原单，请核对月份及班次或健康灯记录。'}}</p>
      <label>异常事项（必填）<input v-model.trim="title" required maxlength="120" aria-label="异常事项" :disabled="saving"></label>
      <label>异常说明（必填）<textarea v-model.trim="description" rows="3" required maxlength="2000" aria-label="异常说明" :disabled="saving" placeholder="说明发生了什么，以及与目标或通常表现的差异"></textarea></label>
      <a-alert v-if="error" type="error" show-icon role="alert" :message="error"/>
    </form>
    <template #footer><a-button :disabled="saving" @click="emit('cancel')">取消</a-button>
      <a-button type="primary" html-type="submit" form="exception-create" :loading="saving" :disabled="busy || !sources.length">保存异常</a-button></template>
  </a-modal>
</template>
<style src="./exception-form.css"></style>
