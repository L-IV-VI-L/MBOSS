<script setup lang="ts">
import { ref } from 'vue'
import { errorMessage, request } from './api'
export type WorkReview = {participant:number; business_date:string; employment_type:string; employment_group:string;
  can_verify:boolean; revision:number; source:string|null; actor:number|null; verified_at:string|null}
const props=defineProps<{name:string;items:WorkReview[]}>()
const emit=defineEmits<{saved:[]}>()
const open=ref(false), selected=ref<WorkReview>(), group=ref(''), evidence=ref(''), busy=ref(false), error=ref('')
const groups:Record<string,string>={FULL_TIME:'全职', PART_TIME:'兼职', PENDING:'待核验'}
function choose(item:WorkReview) {
  selected.value=item;group.value=item.employment_group==='PENDING'?'':item.employment_group;evidence.value='';error.value=''
}
function show(){choose(props.items[0]);open.value=true}
async function save(){
  const item=selected.value
  if(!item?.can_verify||!group.value||!evidence.value.trim())return
  busy.value=true; error.value=''
  try {
    await request('/api/pm/host-report/participants/'+item.participant+'/verify-employment/','POST',
      {employment_group:group.value, work_type_evidence:evidence.value.trim(), expected_revision_no:item.revision},crypto.randomUUID())
    open.value=false;emit('saved')
  }catch(reason){error.value=errorMessage(reason)}finally{busy.value=false}
}
</script>
<template>
  <a-button v-if="items.length" size="small" type="link" @click="show">核验资料</a-button>
  <a-modal v-model:open="open" :title="name+' · 用工归类'" :footer="null" :closable="!busy" :mask-closable="!busy" :keyboard="!busy">
    <template v-if="selected">
      <label v-if="items.length>1">任职与参播依据<select :value="selected.participant" @change="choose(items.find(i=>i.participant===Number(($event.target as HTMLSelectElement).value))!)">
        <option v-for="item in items" :key="item.participant" :value="item.participant">{{item.business_date}} · {{item.employment_type}} · 参播 #{{item.participant}}</option>
      </select></label>
      <p>{{selected.business_date}} · {{selected.employment_type}} · {{groups[selected.employment_group]}}</p>
      <p v-if="selected.revision">第 {{selected.revision}} 版 · 经办账号 #{{selected.actor}} · {{selected.verified_at}}<br>材料依据　{{selected.source}}</p>
      <form v-if="selected.can_verify" @submit.prevent="save">
        <label>核验归类<select v-model="group" required><option value="">请选择</option><option value="FULL_TIME">全职</option><option value="PART_TIME">兼职</option></select></label>
        <label>材料索引<input v-model.trim="evidence" maxlength="255" required placeholder="劳动或实习合同、用工核验记录编号" /></label>
        <p v-if="error" role="alert">{{error}}</p>
        <a-button type="primary" html-type="submit" :loading="busy">保存核验</a-button>
      </form>
    </template>
  </a-modal>
</template>
<style scoped>
form,label{display:grid;gap:6px}form{gap:14px}input,select{font:inherit;min-height:36px;padding:4px 8px;border:1px solid var(--line);border-radius:6px}
form .ant-btn{justify-self:end}p{overflow-wrap:anywhere}
</style>
