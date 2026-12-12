<script setup lang="ts">
/** 以服务端命中的档位和实际分额展示计算过程，保留原始十进制精度。 */
import {computed} from 'vue'
import type {CommissionConfiguration, CommissionTrial, Expression, TrialRecipient, Source} from './customCommission'

const props=defineProps<{
  trial:CommissionTrial
  config:CommissionConfiguration
  samples:Record<string,string>
  recipients:TrialRecipient[]
  sources:Source[]
}>()
const pool=computed(()=>props.config.distribution.mode!=='INDEPENDENT')
const ranked=computed(()=>props.config.inputs.some(v=>v.source==='RANK') || !!props.config.distribution.rank)
const bands=computed(()=>props.trial.details.flatMap(d=>d.bands ?? []))
function bandName(code?:string) {
  const match=code?.match(/^band(\d+)$/)
  return match ? '第 '+match[1]+' 档' : ''
}
const matched=computed(()=>bandName(props.trial.details[0]?.rule))
function grouped(value:string) {
  const [whole,fraction]=String(value).split('.')
  return whole.replace(/\B(?=(\d{3})+(?!\d))/g,',')+(fraction!==undefined?'.'+fraction:'')
}
function percent(rate:string) {
  const [whole,part='']=rate.split('.')
  const integer=(whole+part.padEnd(2,'0').slice(0,2)).replace(/^0+(?=\d)/,'')
  const fraction=part.slice(2).replace(/0+$/,'')
  return integer+(fraction?'.'+fraction:'')+'%'
}
function bandAmount(value:string) {
  // 分段小计可能有厘或更小的有效位，小计只在合计后统一落分。
  return grouped(value.replace(/(\.\d{2}\d*?)0+$/,'$1'))
}
function expression(e:Expression):string {
  const sample=e.input?props.samples[e.input]:''
  const code=props.config.inputs.find(input=>input.key===e.input)?.source
  const unit=props.sources.find(source=>source.code===code)?.unit
  switch (e.type) {
    case 'PERCENT_OF': return grouped(sample || '0')+' 元 × '+e.percent+'%'
    case 'FIXED': return '固定金额 '+grouped(e.amount || '0')+' 元'
    case 'HOURLY': return grouped(sample || '0')+' 小时 × '+e.hourly_rate+' 元/小时'
    case 'RATIO': return (e.percent || '0')+'%'
    case 'INPUT': return grouped(sample || '0')+(unit==='CNY'?' 元':unit==='RATIO'?'（比例值）':'')
    case 'CONDITIONAL': {
      const match=props.trial.details[0]?.rule?.match(/^band(\d+)$/)
      const branch=match && e===props.config.calculation ? e.branches?.[Number(match[1])-1] : undefined
      return branch?expression(branch.calculation):'按命中档位计算'
    }
    case 'PROGRESSIVE': return '各段小计之和'
    default: {
      const op={ADD:'+',SUB:'−',MUL:'×',DIV:'÷'}[e.type]
      const operand=(child:Expression)=>{
        const value=expression(child)
        return ['ADD','SUB','MUL','DIV','PERCENT_OF','HOURLY','CONDITIONAL'].includes(child.type)?'（'+value+'）':value
      }
      return e.left && e.right?operand(e.left)+' '+op+' '+operand(e.right):''
    }
  }
}
const equation=computed(()=>props.trial.details[0]?.rule==='below_gsv_gate' ? '个人 GSV 未达到领取门槛，本次计提 0.00 元' : expression(props.config.calculation)+' = '+grouped(props.trial.amount)+' 元')
const showShares=computed(()=>pool.value || ranked.value || props.trial.shares.length>1)
const equalAllocation=computed(()=>{
  if (props.config.distribution.mode!=='EQUAL' || !props.trial.shares.length) return ''
  const sorted=props.trial.shares.map(s=>s.amount).sort((a,b)=>{
    const lhs=BigInt(a.replace('.','')),rhs=BigInt(b.replace('.',''))
    return lhs===rhs?0:lhs<rhs?-1:1
  })
  const low=sorted[0],high=sorted[sorted.length-1]
  if (low===high) return '每人 '+grouped(low)+' 元，无尾差。'
  const extra=sorted.filter(a=>a===high).length
  return '每人 '+grouped(low)+' 元起，尾差按人员编号分配，'+extra+' 人各多得 0.01 元。'
})
</script>
<template>
<section class="trial-result" aria-label="试算结果" aria-live="polite">
  <span class="result-label">{{ pool?'方案池金额':(ranked?'当前样例金额':'个人预计金额') }}</span>
  <div class="amount">{{ grouped(trial.amount) }} <small>元</small></div>
  <p class="equation">{{ equation }}</p>
  <template v-if="showShares">
    <dl><dt>{{config.gsv_gate?'参与试算人数':'符合资格人数'}}</dt><dd>{{ trial.recipient_count }} 人</dd><dt>合计发放</dt><dd>{{ grouped(trial.total) }} 元</dd></dl>
    <p v-if="equalAllocation" class="split-note">{{ equalAllocation }}</p>
    <p v-if="config.distribution.mode==='WEIGHTED'" class="split-note">按符合资格人员的权重分配到分，尾差优先补给余数较大的人员。</p>
  </template>
  <details v-if="showShares || matched || bands.length" open>
    <summary>计算明细</summary>
    <p v-if="matched">命中{{ matched }}</p>
    <ul v-if="bands.length"><li v-for="(b,i) in bands" :key="i">第 {{ b.position || i+1 }} 段 · {{ grouped(b.base) }} 元 × {{ percent(b.rate) }} = {{ bandAmount(b.amount) }} 元</li></ul>
    <ul v-if="showShares"><li v-for="p in trial.shares" :key="p.id">
      <span>样例人员 #{{ p.id }}<template v-if="ranked"> · 名次 {{ recipients.find(r=>r.id===p.id)?.rank }}</template><template v-if="config.distribution.mode==='WEIGHTED'"> · 权重 {{ recipients.find(r=>r.id===p.id)?.weight }}</template><template v-if="p.details?.[0] && bandName(p.details[0].rule)"> · {{ bandName(p.details[0].rule) }}</template></span>
      <b>{{ grouped(p.amount) }} 元</b>
    </li></ul>
  </details>
</section>
</template>
<style scoped>
.trial-result{padding:16px 18px;border:1px solid #cbdaf6;border-radius:8px;background:var(--primary-soft);color:var(--ink);overflow-wrap:anywhere}
.result-label{font-size:13px;color:var(--muted)}
.amount{color:var(--primary);font-size:clamp(26px,3vw,34px);font-weight:650;line-height:1.3;font-variant-numeric:tabular-nums}
.amount small{font-size:15px;font-weight:500}.equation{margin:5px 0 0;font-variant-numeric:tabular-nums}
dl{display:grid;grid-template-columns:1fr auto;gap:4px 12px;border-top:1px solid #cbdaf6;margin:12px 0 0;padding-top:10px}dt{color:var(--muted)}dd{margin:0;text-align:right;font-weight:600}
.split-note,details p{margin:8px 0 0}.trial-result details{border-top:1px solid #cbdaf6;margin-top:12px;padding-top:9px}.trial-result summary{cursor:pointer}
ul{list-style:none;margin:8px 0 0;padding:0}li{display:flex;justify-content:space-between;gap:8px;padding:4px 0}b{font-weight:550;text-align:right}
</style>
