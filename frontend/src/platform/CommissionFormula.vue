<script setup lang="ts">
/** 分档动作可继续引用累进算式，界面始终编辑同一份草稿。 */
import { computed } from 'vue'
import { emptyEditor, methods, type Editor, type Method } from './customCommission'
const props=withDefaults(defineProps<{editor:Editor; inputs:{key:string;label:string}[]; depth?:number}>(),{depth:0})
const complex=new Set<Method>(['ADD','SUB','MUL','DIV','CONDITIONAL'])
const options=computed(()=>Object.entries(methods).filter(([k])=>k===props.editor.type || props.depth<5 || !complex.has(k as Method)))
const chooseInput=computed(()=>props.inputs.length!==1 || props.inputs[0]?.key!==props.editor.input)
function change(value:Method) {
  const e=props.editor
  // 不同量纲的公式单独记住所用指标，切回时薪不沿用 GSV。
  e.selectedInputs??={}
  e.selectedInputs[e.type]=e.input
  const previous=e.selectedInputs[value]??e.input
  e.input=props.inputs.some(v=>v.key===previous)?previous:''
  e.type=value
  if(value==='CONDITIONAL' && !e.branches.length) e.branches.push({upper:'',inclusive:false,editor:emptyEditor(e.input)})
  if(['ADD','SUB','MUL','DIV'].includes(value)) {
    e.left??=emptyEditor(e.input)
    e.right??=emptyEditor(e.input)
  }
}
function addBand(){props.editor.bands.splice(-1,0,{upper:'',percent:''})}
function addBranch(){props.editor.branches.splice(-1,0,{upper:'',inclusive:false,editor:emptyEditor(props.editor.input)})}
</script>
<template>
<div class="formula">
<label>计算方式<select aria-label="计算方式" :value="editor.type" @change="change(($event.target as HTMLSelectElement).value as Method)"><option v-for="[k,v] in options" :key="k" :value="k">{{ v }}</option></select></label>
<label v-if="chooseInput && ['INPUT','HOURLY','CONDITIONAL','PERCENT_OF','PROGRESSIVE'].includes(editor.type)">{{ editor.type==='CONDITIONAL'?'选档指标':'计提指标' }}<select v-model="editor.input" :aria-label="editor.type==='CONDITIONAL'?'选档指标':'计提指标'"><option value="" disabled>选择指标</option><option v-for="v in inputs" :key="v.key" :value="v.key">{{ v.label }}</option></select></label>
<label v-if="editor.type==='FIXED'">固定金额（元）<input v-model="editor.amount" inputmode="decimal"></label>
<label v-if="editor.type==='HOURLY'">时薪（元/小时）<input v-model="editor.hourly_rate" inputmode="decimal"></label>
<label v-if="editor.type==='PERCENT_OF'">提成比例（%）<input v-model="editor.percent" inputmode="decimal"></label>
<label v-if="editor.type==='RATIO'">比例（%）<input v-model="editor.ratio" inputmode="decimal"></label>
<template v-if="editor.type==='PROGRESSIVE'">
 <fieldset v-for="(band,i) in editor.bands" :key="i"><legend>第 {{ i+1 }} 段</legend>
 <label v-if="i<editor.bands.length-1">累计上限<input v-model="band.upper" inputmode="decimal"></label><span v-else>余下全部</span>
 <label>本段比例（%）<input v-model="band.percent" inputmode="decimal"></label>
 <a-button v-if="i<editor.bands.length-1" @click="editor.bands.splice(i,1)">移除本段</a-button></fieldset>
 <a-button :disabled="editor.bands.length>=8" @click="addBand">增加分段</a-button>
</template>
<template v-if="editor.type==='CONDITIONAL'">
 <fieldset v-for="(branch,i) in editor.branches" :key="i"><legend>第 {{ i+1 }} 档</legend>
 <template v-if="i<editor.branches.length-1"><label>本档上限<input v-model="branch.upper" inputmode="decimal"></label>
 <label class="check"><input v-model="branch.inclusive" type="checkbox">等于上限时计入本档</label>
 <small v-if="branch.upper">等于 {{branch.upper}} 时进入{{branch.inclusive?'本档（≤）':'下一档（≥）'}}。</small></template>
 <span v-else>其余情况</span>
 <CommissionFormula :editor="branch.editor" :inputs="inputs" :depth="depth+1"/>
 <a-button v-if="i<editor.branches.length-1" @click="editor.branches.splice(i,1)">移除此档</a-button></fieldset>
 <a-button :disabled="editor.branches.length>=8" @click="addBranch">增加条件档位</a-button>
</template>
<template v-if="['ADD','SUB','MUL','DIV'].includes(editor.type) && editor.left && editor.right">
 <fieldset><legend>左侧算式</legend><CommissionFormula :editor="editor.left" :inputs="inputs" :depth="depth+1"/></fieldset>
 <fieldset><legend>右侧算式</legend><CommissionFormula :editor="editor.right" :inputs="inputs" :depth="depth+1"/></fieldset>
</template>
</div></template>
