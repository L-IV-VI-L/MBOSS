<script setup lang="ts">
/** 公司通用规则逐版发布，列出改动内容和依据，已登记的原单保留原版本。 */
import {ref} from 'vue'
import {message} from 'ant-design-vue'
import {request,errorMessage} from './api'

interface Rule {revision_no:number;window_days:number;repeat_count:number;major_stop_minutes:number;
  long_stop_days:number;boundary_level:string;change_reason:string}
const url='/api/pm/violations/rules/', visible=ref(false), working=ref(false), error=ref('')
const versions=ref<Rule[]>([]), editable=ref(false), draft=ref<Rule>(), editing=ref(false)
async function load() {
  const data=await request<{versions:Rule[];can_publish:boolean}>(url)
  versions.value=data.versions;editable.value=data.can_publish
}
async function open() {
  visible.value=true;working.value=true;error.value='';versions.value=[];editing.value=false;editable.value=false
  try{await load()} catch(e){error.value=errorMessage(e)}finally{working.value=false}
}
function edit() {draft.value={...versions.value[0],change_reason:''};editing.value=true;error.value=''}
async function save(){
  const rule=draft.value
  if(working.value||!rule)return
  if(rule.major_stop_minutes>=rule.long_stop_days*1440){error.value='长期停播分界须晚于五级起点。';return}
  working.value=true;error.value=''
  try{
    const {revision_no,...values}=rule
    await request(url,'POST',{base_revision:revision_no,...values})
    await load();editing.value=false;message.success('新规则已发布')
  }catch(e){error.value=errorMessage(e)+' 请重开规则核对当前版本。'}finally{working.value=false}
}
</script>
<template>
  <a-button @click="open">分级规则</a-button>
  <a-modal v-model:open="visible" title="违规分级规则" width="min(560px, 96vw)" :footer="null" :closable="!working" :keyboard="!working" :mask-closable="!working">
    <p v-if="working && !versions.length" role="status">正在读取规则…</p>
    <form v-if="editing && draft" class="rules-form" @submit.prevent="save">
      <p>基于 V{{draft.revision_no}} 发布，适用于之后登记的各项目班次。</p>
      <div><label>累计自然日数<input v-model.number="draft.window_days" type="number" min="1" max="3660" required></label>
        <label>重复违规起算次数<input v-model.number="draft.repeat_count" type="number" min="2" max="65535" required></label></div>
      <div><label>五级停播起点（分钟）<input v-model.number="draft.major_stop_minutes" type="number" min="1" max="5270400" required></label>
        <label>长期停播分界（天）<input v-model.number="draft.long_stop_days" type="number" min="1" max="3660" required></label></div>
      <label>恰好达到分界时<select v-model="draft.boundary_level"><option value="5">五级</option><option value="6">六级</option></select></label>
      <label>变更说明<input v-model.trim="draft.change_reason" maxlength="255" required></label>
      <a-space><a-button @click="editing=false" :disabled="working">返回</a-button><a-button type="primary" html-type="submit" :loading="working">发布新版本</a-button></a-space>
    </form>
    <template v-else-if="versions.length">
      <section v-for="(rule,index) in versions" :key="rule.revision_no" class="rule-version">
        <h3>V{{rule.revision_no}} {{index===0?'当前规则':'历史规则'}}</h3>
        <p>警告按同人同考核点跨项目累计 {{rule.window_days}} 个自然日，达到 {{rule.repeat_count}} 次按二级。</p>
        <p>停播满 {{rule.major_stop_minutes}} 分钟起评五级，恰好 {{rule.long_stop_days}} 天按 {{rule.boundary_level}} 级，超过按六级。</p>
        <small>{{rule.change_reason}}</small>
      </section>
      <a-button v-if="editable" @click="edit">修改分级规则</a-button>
    </template>
    <p v-if="error" role="alert" class="error">{{error}}</p>
  </a-modal>
</template>
<style scoped>
.rule-version{margin-bottom:14px}.rule-version h3,.rule-version p{margin:0 0 4px}.rule-version small{color:#596579}
.rules-form,.rules-form label{display:grid;gap:6px}.rules-form{gap:12px}.rules-form>div{display:grid;grid-template-columns:1fr 1fr;gap:12px}
.rules-form :is(input,select){width:100%;min-width:0;border:1px solid #cbd2dc;border-radius:6px;padding:6px 9px;font:inherit;background:white}
.error{color:#a32325}@media(max-width:440px){.rules-form>div{grid-template-columns:1fr}}
</style>
