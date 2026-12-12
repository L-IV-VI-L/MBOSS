<script setup lang="ts">
/** 两个方案入口使用同一批服务端模板；名称与样例都与正式编辑器一致。 */
import { computed,ref } from 'vue'
import type { CooperationTemplate } from './customCommission'
defineEmits<{choose:[code:string]}>()
const props=defineProps<{templates:CooperationTemplate[];disabled?:boolean}>()
const more=ref(false)
const primary=['ranked-gsv','gsv-threshold','substitute-hours','salary-manager']
const categories=[
  {name:'个人业绩与排名',codes:['ranked-gsv','gsv-threshold','personal-gsv','whole-gsv','tiered-gsv','roi-band','personal-share']},
  {name:'团队分配',codes:['team-equal','team-hours']},
  {name:'工时与固定奖金',codes:['participation-hours','substitute-hours','host-and-substitute','fixed-content']},
]
const groups=computed(()=>{
  if(!more.value)return [{name:'',items:primary.flatMap(code=>props.templates.filter(t=>t.code===code))}]
  const listed=new Set(categories.flatMap(c=>c.codes))
  return [...categories.map(c=>({name:c.name,items:c.codes.flatMap(code=>props.templates.filter(t=>t.code===code))})),
    {name:'品牌结款与成本',items:props.templates.filter(t=>!listed.has(t.code))}].filter(g=>g.items.length)
})
</script>
<template>
<section v-if="templates.length" class="mode-picker" aria-label="选择绩效模式">
  <header><h2>选择绩效模式</h2><button v-if="templates.length>4" type="button" class="more" :aria-expanded="more" @click="more=!more">{{more?'收起模式':'查看全部模式（'+templates.length+'）'}}</button></header>
  <div v-for="g in groups" :key="g.name" class="mode-group"><h3 v-if="g.name">{{g.name}}</h3><div class="mode-grid"><button v-for="t in g.items" :key="t.code" type="button" :disabled="disabled" @click="$emit('choose',t.code)">
    <strong>{{t.name}}</strong><span>{{t.description}}</span>
  </button></div></div>
</section>
</template>
<style scoped>
.mode-picker{padding:var(--space-5);color:var(--ink);background:var(--surface);border:1px solid var(--line);border-radius:var(--radius-md);margin-bottom:var(--space-4)}
header{display:flex;align-items:center;justify-content:space-between;gap:var(--space-3);margin-bottom:var(--space-3)}
.mode-group h3{font-size:var(--el-font-size-small);font-weight:500;color:var(--muted);margin:var(--space-4) 0 var(--space-2)}
h2{font-size:var(--el-font-size-medium);margin:0}
button{font:inherit;cursor:pointer}.more{border:0;background:transparent;color:var(--primary)}
.mode-grid{display:grid;grid-template-columns:repeat(auto-fit,minmax(min(100%,200px),1fr));gap:var(--space-3)}
.mode-grid button{display:flex;flex-direction:column;gap:var(--space-2);text-align:left;background:var(--surface);border:1px solid var(--line);border-radius:var(--radius-sm);padding:var(--space-3) var(--space-4);color:var(--ink)}
.mode-grid button:is(:hover,:focus-visible){border-color:var(--primary);background:var(--el-color-primary-light-9)}
.mode-grid span{color:var(--muted);font-size:var(--el-font-size-small);line-height:1.5}.mode-grid strong{font-weight:500}.mode-grid button:disabled{opacity:.6;cursor:default}
@media(max-width:540px){.mode-grid{grid-template-columns:1fr 1fr}.mode-picker{padding:var(--space-3)}.mode-grid button{padding:var(--space-3)}}
</style>
