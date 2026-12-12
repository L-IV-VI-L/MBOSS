<script setup lang="ts">
/** 预览真实来源，确认后返回可在工资核算采用的绩效结果编号。 */
import { computed, ref, watch } from 'vue'
import { allPages, ApiError, errorMessage, request } from './api'
import type { Page } from '../shared/types'
const props=defineProps<{ projectId:number; memberId:number; planId?:number; initialMonth?:string; ruleId?:number; name:string; fields:string[]; usesSettlement:boolean; settlementFields?:string[] }>()
const emit=defineEmits<{close:[]}>()
const month=ref(props.initialMonth ?? ''), settlement=ref<number>(), note=ref(''), reason=ref(''), busy=ref(false), failure=ref('')
type Preview={amount:string;version:string;needs_reason:boolean;performance_item_id:number|null;evidence:{
 work_sources?:Record<string,{total?:string;employee_ids?:number[];duration_seconds?:number}>;distribution?:string;recipient_count?:number;pool_amount?:string;rank_start?:number;tie_count?:number;weight_seconds?:number;total_seconds?:number;distribution_basis?:{id:number;kind:string;revision:number}[];employment_id:number;plan_version_id:number;attributions:number[];live_participant_ids?:number[];metric_id:number|null;target_id:number|null;settlement_id:number|null;inputs:Record<string,string>}}
const preview=ref<Preview>()
const inputLabels:Record<string,string>={rank:'起始名次',personal_settlement:'个人已归属结款',project_gsv:'项目 GSV',personal_gsv:'个人 GSV',project_gmv:'项目 GMV',personal_gmv:'个人 GMV',
 personal_regular_seconds:'本人正常参播时长',personal_substitute_seconds:'本人实际顶班时长',project_base_salary:'当月项目人员底薪',project_salary_multiple:'结款与底薪倍数',personal_live_seconds:'本人实播时长',personal_month_roi:'个人月度 ROI',project_ad_spend:'项目消耗',personal_ad_spend:'个人消耗',project_settlement:'确认结款',project_net_settlement:'原单确认净结款',target_roi:'目标 ROI',target_gsv:'目标 GSV',target_settlement:'目标结款'}
function duration(seconds:string){
 const n=Number(seconds)
 return [Math.floor(n/3600)+' 小时', Math.floor(n%3600/60)+' 分', n%60+' 秒'].join(' ')
}
type Row=Record<string,any>
// 自定义方案随项目角色和月份匹配，读取当月配置后再决定是否要求结款原单。
type MonthOptions={last_salary_selection?:number[]|null;uses_salary?:boolean;salary_options?:{id:number;name:string;roles:string[]}[];needs_settlement:boolean;settlement_fields?:string[];fields:string[];distribution:string;basis_kinds?:string[]}
const customSalary=ref(false), selectedEmployees=ref<number[]>([])
const roleNames:Record<string,string>={HOST:"主播",CONTROL:"场控",OPERATOR:"运营",MANAGER:"部门经理",CONTENT:"内容",PM:"项目经理"}
const customInfo=ref<MonthOptions>(), resolving=ref(false)
const needsSettlement=computed(()=>props.planId ? props.usesSettlement : !!customInfo.value?.needs_settlement)
const amountFields=computed(()=>(props.planId ? props.settlementFields : customInfo.value?.settlement_fields) ?? ['settlement_amount'])
const allowedFields=computed(()=>props.planId ? props.fields : customInfo.value?.fields??[])
const customEndpoint='/api/hr/custom-commission/month-review/'
watch(month,async(value,_,cleanup)=>{
 let current=true
 cleanup(()=>{current=false})
 customSalary.value=false;selectedEmployees.value=[];customInfo.value=undefined;resolving.value=false
 if(props.planId || !value)return
 resolving.value=true
 try {
   const query=new URLSearchParams({member_id:String(props.memberId),period_month:value})
   if(props.ruleId) query.set('expected_rule_id',String(props.ruleId))
   const info=await request<MonthOptions>(customEndpoint+'?'+query)
   if(current){
     customInfo.value=info
     customSalary.value=!!info.last_salary_selection
     selectedEmployees.value=info.last_salary_selection??(info.salary_options??[]).filter(p=>p.roles.some(r=>["HOST","CONTROL","OPERATOR"].includes(r))).map(p=>p.id)
   }
 }catch(err){if(current)failure.value=err instanceof ApiError && err.status===400?'该月份缺少可用的已发布角色方案或业绩来源。':errorMessage(err)}
 finally{if(current)resolving.value=false}
},{immediate:true})
const settlements=ref<{value:number;label:string}[]>([]), loadingSources=ref(false)
watch([month,needsSettlement],async([value,required],_,cleanup)=>{
 let current=true
 cleanup(()=>{current=false})
 settlements.value=[]; settlement.value=undefined;loadingSources.value=false
 if(!required || !value) return
 loadingSources.value=true
 try{
   const api='/api/finance/income/'
   const first=await request<Page<Row>>(api+'?current=1&page_size=100')
   const rows=await allPages<Row>(api,first)
   if(current) settlements.value=rows.filter(r=>r.project_id===props.projectId && r.business_period_month?.slice(0,7)===value &&
     r.status_code==='CONFIRMED' && amountFields.value.every(f=>r[f]!=null && r[f]!=='***')).map(r=>({value:r.id,
     label:[r.settlement_no ?? '#'+r.id,...amountFields.value.map(f=>(f==='net_settlement_amount'?'原单净额 ':'结款 ')+r[f]+' 元')].join(' · ')}))
 }catch(error){if(current)failure.value=errorMessage(error)}
 finally{if(current)loadingSources.value=false}
})
const canConfirm=computed(()=>preview.value && !preview.value.performance_item_id &&
 (!preview.value.needs_reason || (allowedFields.value.includes('reason') && !!reason.value.trim())))
watch([month,settlement,note,customSalary,selectedEmployees],()=>{preview.value=undefined;reason.value='';failure.value=''})
async function act(confirm:boolean){
 if(busy.value || !month.value) return
 failure.value='';busy.value=true
 const path=props.planId?'/api/hr/project-plans/'+props.planId+'/month-review/':customEndpoint
 const data={...(customInfo.value?.uses_salary && customSalary.value ? {salary_employee_ids:selectedEmployees.value}:{}),member_id:props.memberId,period_month:month.value,...(props.ruleId ? {expected_rule_id:props.ruleId} : {}),...(needsSettlement.value ? {settlement_feedback_id:settlement.value,coverage_note:note.value} : {})}
 try{
   if(confirm && canConfirm.value) await request(path,'POST',{...data,version:preview.value!.version,...(reason.value ? {reason:reason.value} : {})})
   preview.value=await request<Preview>(path,'POST',data)
 }catch(error){preview.value=undefined;failure.value=errorMessage(error)}
 finally{busy.value=false}
}
</script>
<template>
<a-modal open title="核对月度角色绩效" :closable="!busy" :keyboard="!busy" :mask-closable="false" @cancel="emit('close')">
 <p>{{ name }}</p>
 <a-alert v-if="failure" type="error" show-icon role="alert" :message="failure" />
 <a-form layout="vertical"><a-form-item label="业务月" html-for="role-pay-month"><a-input id="role-pay-month" v-model:value="month" type="month" :disabled="busy || !!initialMonth" /></a-form-item>
 <p v-if="resolving" role="status">正在读取当月适用方案…</p>
 <a-alert v-if="customInfo?.distribution==='EQUAL'" type="info" message="将为本项目本角色的全部合格人员等额分配。核对无误后，一次确认全池分额。" />
 <p v-if="customInfo?.basis_kinds?.length">先在项目档案的「月度业绩归属」确认本月人员及原单，再核对本次绩效。</p>
 <template v-if="needsSettlement"><a-form-item label="本项目当月确认结款" html-for="role-settlement"><a-select id="role-settlement" v-model:value="settlement" :options="settlements" show-search option-filter-prop="label" :loading="loadingSources" :disabled="busy || !month" placeholder="选择结算单号及金额" /></a-form-item>
 <a-form-item label="整月结款覆盖依据" html-for="role-coverage"><a-textarea id="role-coverage" v-model:value="note" :maxlength="2000" :disabled="busy" /></a-form-item></template>
 <a-form-item v-if="customInfo?.uses_salary" label="本月底薪名单">
  <p>默认纳入本品牌运营、场控、主播；同人兼岗只计一份基本工资。</p>
  <a-checkbox v-if="allowedFields.includes('salary_employee_ids')" v-model:checked="customSalary" :disabled="busy">自选当月项目人员</a-checkbox>
  <a-select v-if="customSalary" v-model:value="selectedEmployees" mode="multiple" option-filter-prop="label" :disabled="busy" placeholder="选择项目人员"
    :options="customInfo.salary_options?.map(p=>({value:p.id,label:p.name+' · '+p.roles.map(r=>roleNames[r]??r).join('、')}))" />
 </a-form-item>
 <template v-if="preview">
  <p role="status">当月绩效 <strong>{{ preview.amount }} 元</strong> · 方案版本 #{{ preview.evidence.plan_version_id }}</p>
  <p v-if="preview.evidence.pool_amount">共享池 {{ preview.evidence.pool_amount }} 元 · 领取人数 {{ preview.evidence.recipient_count }} 人</p>
  <p v-if="preview.evidence.distribution==='WEIGHTED'">本人 {{duration(String(preview.evidence.weight_seconds))}} / 全组 {{duration(String(preview.evidence.total_seconds))}}</p>
  <p v-if="preview.evidence.rank_start">第 {{preview.evidence.rank_start}} 名，同名次 {{preview.evidence.tie_count}} 人</p>
  <p v-for="b in preview.evidence.distribution_basis" :key="b.id">项目归属单 #{{b.id}} · 第 {{b.revision}} 版</p>
  <p v-for="(v,k) in preview.evidence.inputs" :key="k">{{ inputLabels[k] ?? k }}　{{ ['personal_live_seconds','personal_substitute_seconds','personal_regular_seconds'].includes(k)?duration(v):k==='project_salary_multiple'?Number(v).toLocaleString('zh-CN',{minimumFractionDigits:2,maximumFractionDigits:2})+' 倍':v }}</p>
  <template v-for="(source,key) in preview.evidence.work_sources" :key="key">
   <p v-if="source.total && (key==='project_base_salary' || !preview.evidence.work_sources?.project_base_salary)">底薪合计 {{source.total}} 元 · {{source.employee_ids?.length}} 人
    <span v-if="customInfo?.salary_options?.length">（{{customInfo.salary_options.filter(p=>source.employee_ids?.includes(p.id)).map(p=>p.name).join('、')}}）</span></p>
  </template>
  <p v-if="preview.evidence.live_participant_ids?.length">已确认实播参与段 #{{ preview.evidence.live_participant_ids.join('、') }}</p>
  <p>任用 #{{ preview.evidence.employment_id }}<span v-if="preview.evidence.metric_id"> · 月报 #{{ preview.evidence.metric_id }}</span><span v-if="preview.evidence.target_id"> · 目标 #{{ preview.evidence.target_id }}</span><span v-if="preview.evidence.settlement_id"> · 结款 #{{ preview.evidence.settlement_id }}</span><span v-if="preview.evidence.attributions.length"> · 归因 #{{ preview.evidence.attributions.join('、') }}</span></p>
  <p v-if="preview.performance_item_id">已确认，工资核算可采用绩效结果 #{{ preview.performance_item_id }}。</p>
  <a-form-item v-if="preview.needs_reason && allowedFields.includes('reason')" label="更正依据" html-for="pay-correction"><a-input id="pay-correction" v-model:value="reason" :maxlength="500" :disabled="busy" /></a-form-item>
 </template></a-form>
 <template #footer><a-button :disabled="busy" @click="emit('close')">关闭</a-button>
 <a-button :loading="busy" :disabled="!month || resolving || (customSalary && !selectedEmployees.length) || (!planId && !customInfo) || (needsSettlement && (!settlement || !note.trim()))" @click="act(false)">核对当月来源</a-button>
 <a-button type="primary" :disabled="!canConfirm" :loading="busy" @click="act(true)">确认月度绩效</a-button></template>
</a-modal></template>
