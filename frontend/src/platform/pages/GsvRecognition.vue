<script setup lang="ts">
/** 每张当前截图独立识别。候选值仅在员工核对后带入指定的读数格。 */
import { onBeforeUnmount, onMounted, ref, watch } from 'vue'
import { ApiError, recognizeSelfGsv } from '../api'
import { displayYuan, microYuan, type ReadingTarget, type RecognitionContext } from './selfGsv'
const props=defineProps<{ source:RecognitionContext; file:File|null; disabled:boolean }>()
const emit=defineEmits<{ fill:[target:ReadingTarget,amount:string]; unavailable:[status:403|409] }>()
const state=ref<'idle'|'loading'|'ready'|'error'>('idle')
const candidates=ref<string[]>([]), selected=ref(''), failure=ref(''), notice=ref('')
const replaceTarget=ref<ReadingTarget|null>(null)
const targetLabel={ before:'上播前', after:'下播时' }
let active=true
onBeforeUnmount(()=>{active=false})
// 凭证更换时外层按图片 key 重建。已有图片只在员工需要时识别，避免打开待补记录就重复取数。
onMounted(()=>{if(props.file) void recognize()})
watch(()=>[selected.value,props.source.before,props.source.after],()=>{replaceTarget.value=null},{flush:'sync'})
watch(selected,()=>{notice.value=''})
async function recognize() {
  if(props.disabled || state.value==='loading') return
  state.value='loading'
  selected.value=''; candidates.value=[]; failure.value=''; notice.value=''; replaceTarget.value=null
  try {
    const {candidates:amounts}=await recognizeSelfGsv(props.source.participant,props.source.revision,props.source.slot,props.file)
    if(!active) return
    candidates.value=amounts.filter(amount=>typeof amount==='string' && microYuan(amount)!==null)
    if(candidates.value.length===1) selected.value=candidates.value[0]
    state.value='ready'
  } catch(reason) {
    if(!active) return
    const status=reason instanceof ApiError ? reason.status : 0
    if(status===409 || status===403) {
      // 保存权和识别权来自同一参与段。版本或权限变更后让登记页重新读取。
      emit('unavailable',status)
      state.value='idle'
      return
    }
    if(status===401) failure.value='当前会话已结束，请重新登录。'
    else if(status===413 || status===400) failure.value='截图未通过识别校验，请换图或手动填写读数。'
    else if(status===429) failure.value='识别请求较多，可稍后重试或手动填写读数。'
    else failure.value='暂时无法识别，可重试或手动填写读数。'
    state.value='error'
  }
}
function choose(target:ReadingTarget) {
  if(props.disabled || !selected.value) return
  const previous=props.source[target]
  if(previous && microYuan(previous)!==microYuan(selected.value) && replaceTarget.value!==target) {
    replaceTarget.value=target
    notice.value=''
    return
  }
  // 原输入发生变化时需重新核对替换，避免覆盖员工刚修改的值。
  replaceTarget.value=null
  emit('fill',target,selected.value)
  notice.value='已填入'+targetLabel[target]+'读数'
}
</script>
<template>
  <section class="recognition" aria-label="截图 GSV 识别">
    <div v-if="state==='ready'&&candidates.length" class="result">
      <div class="amounts">
        <span class="caption">{{candidates.length===1?'识别金额':'选择截图中对应的 GSV'}}</span>
        <strong v-if="candidates.length===1">{{displayYuan(selected)}} 元</strong>
        <select v-else v-model="selected" :disabled="disabled" aria-label="候选 GSV 金额">
          <option value="" disabled>请选择金额（{{candidates.length}} 项）</option>
          <option v-for="amount in candidates" :key="amount" :value="amount">{{displayYuan(amount)}} 元</option>
        </select>
      </div>
      <div v-if="replaceTarget" class="replace" role="group" aria-label="核对替换读数">
        <span>{{targetLabel[replaceTarget]}}已填 {{source[replaceTarget]}} 元，替换为 {{displayYuan(selected)}} 元？</span>
        <div class="buttons">
          <a-button size="small" :disabled="disabled" @click="replaceTarget=null">保留原值</a-button>
          <a-button size="small" type="primary" :disabled="disabled" @click="choose(replaceTarget)">确认替换</a-button>
        </div>
      </div>
      <div v-else class="buttons">
        <a-button size="small" :disabled="disabled||!selected" @click="choose('before')">填入上播前</a-button>
        <a-button size="small" :disabled="disabled||!selected" @click="choose('after')">填入下播时</a-button>
      </div>
      <small v-if="notice" role="status">{{notice}}</small>
    </div>
    <template v-else>
      <span v-if="state==='loading'" role="status">正在识别 GSV…</span>
      <span v-if="state==='error'" role="status">{{failure}}</span>
      <span v-if="state==='ready'" role="status">未识别到明确的 GSV 金额，请手动填写。</span>
      <a-button v-if="state==='idle'||state==='error'" size="small" type="link" :disabled="disabled" @click="recognize">
        {{state==='error'?'重试识别':'识别 GSV'}}
      </a-button>
    </template>
  </section>
</template>
<style scoped>
.recognition{display:flex;align-items:baseline;gap:4px 8px;flex-wrap:wrap;margin-top:10px;padding-top:8px;border-top:1px solid var(--line);color:var(--muted);font-size:.88rem}
.result,.replace{display:grid;gap:8px;min-width:0}.amounts,.buttons{display:flex;align-items:center;gap:8px;flex-wrap:wrap}
.amounts strong{color:var(--ink);font-size:1rem;font-variant-numeric:tabular-nums;overflow-wrap:anywhere}
select{max-width:100%;font:inherit;color:var(--ink);background:var(--surface);border:1px solid var(--line);border-radius:6px;padding:4px 6px}
.recognition>.ant-btn-link{padding-inline:0}.replace span{color:var(--ink);overflow-wrap:anywhere}
@media(max-width:640px){.buttons button,.recognition>.ant-btn-link,select{min-height:32px}}
</style>
