<script setup lang="ts">
/** 服务端从成员解析角色范围，修改规则或样例后须重新试算。 */
import { computed, ref, watch } from 'vue'
import { message } from 'ant-design-vue'
import { errorMessage, request } from './api'
const props = defineProps<{ memberId:number; role:string; person:string; scope:string; canEnd:boolean }>()
const emit = defineEmits<{close:[];saved:[]}>()
const host = props.role==='HOST', assessed = ['MANAGER','OPERATOR'].includes(props.role)
const management = ['MANAGER','GENERAL_MANAGER','DEPUTY_GENERAL_MANAGER'].includes(props.role)
const name = ref(''), start = ref(''), end = ref(''), method = ref(host ? 'HOST_TIERS' : '')
const basis = ref('project_gsv'), amount = ref(''), rate = ref(''), withBase = ref(false)
const baseGsv=ref(''), baseRate=ref(''), roiBasis=ref(''), tierMode=ref('')
const tiers = (count:number)=>Array.from({length:count},(_,index)=>({from:index ? '' : '0',rate:''}))
const commission=ref(tiers(4)), roiBands=ref(tiers(3))
const selected=ref<string[]>([]), coefficients=ref<Record<string,string>>({}), combine=ref('')
const metrics:Record<string,string>={gsv:'GSV',settlement:'结款',roi:'ROI'}
const labels:Record<string,string>={project_gsv:'项目 GSV（元）',project_gmv:'项目 GMV（元）',personal_gsv:'个人 GSV（元）',
 personal_gmv:'个人 GMV（元）',project_settlement:'项目已确认结款（元）',target_gsv:'项目 GSV 目标（元）',
 target_settlement:'项目结款目标（元）',target_roi:'项目 ROI 目标',personal_ad_spend:'个人消耗（元）',project_ad_spend:'项目消耗（元）'}
const config=computed(()=>{
 const cfg:Record<string,unknown>={method:method.value}
 if(host) Object.assign(cfg,{with_base:withBase.value,tier_mode:tierMode.value,commission:commission.value,roi_bands:roiBands.value},
   withBase.value ? {base_gsv:baseGsv.value,base_rate:baseRate.value} : {})
 else if(method.value==='FIXED') cfg.amount=amount.value
 else if(['GSV','SETTLEMENT'].includes(method.value)) Object.assign(cfg,{basis:method.value==='SETTLEMENT' ? 'project_settlement' : basis.value,rate:rate.value})
 if(assessed){cfg.factors=Object.fromEntries(selected.value.map(k=>[k,coefficients.value[k] ?? '']))
   if(selected.value.length) cfg.combine=selected.value.length===1 ? 'MUL' : combine.value}
 if(host || selected.value.includes('roi')) cfg.roi_basis=roiBasis.value
 return cfg
})
const stage=ref(1), inputs=ref<string[]>([]), sample=ref<Record<string,string>>({}), expected=ref('')
const result=ref(''), failure=ref(''), busy=ref(false)
watch(sample,()=>{result.value='';failure.value=''}, {deep:true,flush:'sync'})
async function run(task:'prepare'|'trial'|'publish'){
 if(busy.value) return
 failure.value=''
 if(!name.value.trim() || !start.value || (end.value && end.value<=start.value)){failure.value='请填写名称和有效日期，截止日须晚于生效日。'; return}
 if(task==='publish' && (!result.value || !expected.value.trim())){failure.value='请先试算并填写核对金额。';return}
 const data={member_id:props.memberId,scheme:config.value}
 busy.value=true
 try{
   if(task==='publish'){
     await request('/api/hr/project-plans/','POST',{...data,plan_name:name.value,valid_from:start.value,...(end.value ? {valid_to:end.value} : {}),
       sample:sample.value,expected:expected.value})
     message.success('已确认并绑定角色绩效方案');emit('saved')
   }else{
     const res=await request<{inputs:string[];amount?:string}>('/api/hr/project-plans/trial/','POST',task==='prepare' ? data : {...data,sample:sample.value})
     if(task==='prepare'){inputs.value=res.inputs; sample.value=Object.fromEntries(res.inputs.map(k=>[k,sample.value[k] ?? '']));stage.value=2}
     else result.value=res.amount ?? ''
   }
 }catch(e){failure.value=errorMessage(e)}finally{busy.value=false}
}
</script>
<template>
<a-modal open title="创建绩效方案" :width="650" :closable="!busy" :keyboard="!busy" :mask-closable="false" @cancel="emit('close')">
 <p>{{ person }} · {{ scope }}</p>
 <a-alert v-if="failure" type="error" show-icon role="alert" :message="failure" />
 <fieldset :disabled="busy" class="scheme">
  <template v-if="stage===1">
   <h3 class="wide">方案信息</h3>
   <label>方案名称<input v-model="name" maxlength="128" /></label>
   <label>生效日期<input v-model="start" type="date" /></label>
   <label v-if="canEnd">截止日期（不含当日）<input v-model="end" type="date" /></label>
   <h3 class="wide">计薪规则</h3>
   <label v-if="!host">绩效方式<select v-model="method"><option value="">请选择</option><option value="GSV">按 GSV</option><option value="SETTLEMENT">按结款</option><option value="CUSTOM">按人效（预留自定义）</option><option value="FIXED">按固定金额</option></select></label>
   <p v-if="method==='CUSTOM'" class="wide">人效指标和公式待定义，可先排班，再回到此处补配。</p>
   <label v-if="method==='FIXED'">固定绩效（元）<input v-model="amount" inputmode="decimal" /></label>
   <label v-if="method==='GSV'">计提指标<select v-model="basis"><option value="project_gsv">项目 GSV</option><option v-if="!management" value="personal_gsv">个人 GSV</option></select></label>
   <label v-if="['GSV','SETTLEMENT'].includes(method)">佣金比例（0.05 表示 5%）<input v-model="rate" inputmode="decimal" /></label>
   <template v-if="host">
    <label class="check wide"><input v-model="withBase" type="checkbox" />设基础 GSV</label>
    <label v-if="withBase">基础 GSV 上限（元）<input v-model="baseGsv" inputmode="decimal" /></label><label v-if="withBase">基础部分佣金比例<input v-model="baseRate" inputmode="decimal" /></label>
    <label>佣金计算方式<select v-model="tierMode"><option value="">请选择</option><option value="WHOLE">全额选档</option><option value="PROGRESSIVE">超额累进</option></select></label>
    <h4 class="wide">佣金档位</h4><p class="wide">佣金档按{{ withBase ? '超出基础上限的个人 GSV' : '个人 GSV' }}计提。达到档位起点即进入该档，最后一档无上限。</p>
    <template v-for="(row,index) in commission" :key="'c'+index"><label>佣金第 {{ index+1 }} 档起点（元）<input v-model="row.from" :readonly="index===0" inputmode="decimal" /></label><label>第 {{ index+1 }} 档佣金比例<input v-model="row.rate" inputmode="decimal" /></label></template>
    <h4 class="wide">ROI 档位</h4><p class="wide">按个人 ROI 选中一档，将该系数乘以佣金总额。</p>
    <template v-for="(row,index) in roiBands" :key="'r'+index"><label>ROI 第 {{ index+1 }} 档起点<input v-model="row.from" :readonly="index===0" inputmode="decimal" /></label><label>第 {{ index+1 }} 档系数<input v-model="row.rate" inputmode="decimal" /></label></template>
   </template>
   <template v-if="assessed && method && method!=='CUSTOM'">
    <h4 class="wide">考核完成率</h4>
    <template v-for="(text,k) in metrics" :key="k"><label class="check"><input v-model="selected" type="checkbox" :value="k" />{{ text }} 完成率</label><label v-if="selected.includes(k)">{{ text }} 完成率系数<input v-model="coefficients[k]" inputmode="decimal" /></label></template>
    <label v-if="selected.length>1">系数组合方式<select v-model="combine"><option value="">请选择</option><option value="ADD">加权相加</option><option value="MUL">连乘</option><option value="MIN">取最低</option><option value="MAX">取最高</option></select></label>
   </template>
   <label v-if="host || selected.includes('roi')">ROI 定义<select v-model="roiBasis"><option value="">请选择</option><option value="gsv">GSV ÷ 消耗</option><option value="gmv">GMV ÷ 消耗</option></select></label>
  </template>
  <template v-else>
   <h4 class="wide">用样例验证「{{ name }}」</h4>
   <label v-for="k in inputs" :key="k">{{ labels[k] ?? k }}<input v-model="sample[k]" inputmode="decimal" /></label>
   <label>预期绩效（元）<input v-model="expected" inputmode="decimal" /></label>
   <p v-if="result" class="wide" role="status">试算绩效 <strong>{{ result }} 元</strong></p>
  </template>
 </fieldset>
 <template #footer>
  <a-button :disabled="busy" @click="emit('close')">取消</a-button>
  <a-button v-if="stage===2" :disabled="busy" @click="stage=1; result=''; failure=''">返回配置</a-button>
  <a-button v-if="stage===2" :loading="busy" @click="run('trial')">计算样例</a-button>
  <a-button v-if="stage===2" type="primary" :disabled="!result || !expected" :loading="busy" @click="run('publish')">确认并绑定</a-button>
  <a-button v-else type="primary" :disabled="!method || method==='CUSTOM'" :loading="busy" @click="run('prepare')">填写试算样例</a-button>
 </template>
</a-modal>
</template>
<style scoped>
.scheme{border:0;padding:0;display:grid;grid-template-columns:repeat(2,minmax(0,1fr));gap:12px 16px}
.scheme label{display:grid;gap:4px}.scheme input:not([type=checkbox]),.scheme select{border:1px solid #a6b2c3;background:var(--surface);border-radius:8px;padding:6px 10px;min-height:36px;min-width:0;width:100%;font:inherit}
.scheme .check{display:flex;align-items:center;gap:8px}.wide{grid-column:1/-1;margin:0}
.scheme h3,.scheme h4 {font-size:15px;border-bottom:1px solid var(--line);padding:8px 0}
@media(max-width:500px){.scheme{grid-template-columns:1fr}}
</style>
