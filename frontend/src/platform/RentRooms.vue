<script setup lang="ts">
import { computed } from 'vue'
import { cents, money } from '../shared/money'

interface Room {
  number:string
  use:'PROJECT'|'VACANT'|'PENDING'
  project_id?:number
  project_name?:string
  amount?:string
}
const props=withDefaults(defineProps<{
  modelValue?:Room[]; projects?:{value:number;label:string}[]; total?:string; readonly?:boolean; disabled?:boolean
}>(),{modelValue:()=>[],projects:()=>[],total:''})
const emit=defineEmits<{'update:modelValue':[Room[]]}>()
const blank=():Room=>({number:'',use:'PROJECT'})
const preview=computed(()=>{
  const total=cents(String(props.total)), count=BigInt(props.modelValue.length)
  const absolute=total===undefined ? 0n : total<0n ? -total : total
  return props.modelValue.map((room,index)=>{
    if (props.readonly) return room.amount===undefined ? undefined : cents(room.amount)
    if (total===undefined || !count) return undefined
    const part=absolute/count + (BigInt(index)<absolute%count ? 1n : 0n)
    return total<0n ? -part : part
  })
})
function owner(room:Room) {
  if (room.use==='VACANT') return '空置'
  if (room.use==='PENDING') return '项目待确认'
  return room.project_name || props.projects.find(p=>p.value===room.project_id)?.label || '待选项目'
}
const totals=computed(()=>{
  const groups=new Map<string,{label:string;amount:bigint}>()
  props.modelValue.forEach((r,index)=>{
    const part=preview.value[index]
    if (part===undefined) return
    const key=r.use==='PROJECT' ? String(r.project_id ?? '') : r.use
    const group=groups.get(key) ?? {label:owner(r),amount:0n}
    group.amount+=part
    groups.set(key,group)
  })
  return Array.from(groups.values())
})
function update(index:number,room:Room) {
  emit('update:modelValue',props.modelValue.map((old,i)=>i===index ? room : old))
}
function choose(index:number,room:Room,value:string) {
  if (value==='VACANT' || value==='PENDING') update(index,{number:room.number,use:value})
  else update(index,{number:room.number,use:'PROJECT',project_id:value ? Number(value) : undefined})
}
</script>

<template>
  <section class="rent-rooms" aria-label="房号分摊明细">
    <header><h4>房号分摊</h4><span>共 {{ modelValue.length }} 间</span></header>
    <p v-if="!readonly">把当月实际租用的房间各填一次。空置及项目待确认的房间也参与均摊，余分按登记顺序分配。</p>
    <div v-for="(room,index) in modelValue" :key="index" class="rent-room" :class="{stored:readonly}" role="group" :aria-label="'第 '+(index+1)+' 间房'">
      <template v-if="readonly"><strong>{{room.number}}</strong><span>{{owner(room)}}</span></template>
      <template v-else>
        <label>房号<input :value="room.number" maxlength="64" :disabled="disabled" @input="update(index,{...room,number:($event.target as HTMLInputElement).value})"></label>
        <label>承担项目<select :value="room.use==='PROJECT' ? String(room.project_id ?? '') : room.use" :disabled="disabled"
          @change="choose(index,room,($event.target as HTMLSelectElement).value)">
          <option value="">选择项目或房间状态</option><option value="VACANT">空置</option><option value="PENDING">项目待确认</option>
          <option v-for="p in projects" :key="p.value" :value="String(p.value)">{{p.label}}</option>
        </select></label>
      </template>
      <span class="room-value">{{preview[index]===undefined ? '待填金额' : money(preview[index]!)+' 元'}}</span>
      <a-button v-if="!readonly" type="link" :disabled="disabled" :aria-label="'移除第 '+(index+1)+' 间房'" @click="emit('update:modelValue',modelValue.filter((_,i)=>i!==index))">移除</a-button>
    </div>
    <a-button v-if="!readonly" :disabled="disabled" @click="emit('update:modelValue',[...modelValue,blank()])">添加房号</a-button>
    <dl v-if="totals.length" aria-label="按承担方合计"><div v-for="(g,i) in totals" :key="i"><dt>{{g.label}}</dt><dd>{{money(g.amount)}} 元</dd></div></dl>
  </section>
</template>

<style scoped>
.rent-rooms{grid-column:1/-1;min-width:0}.rent-rooms header,.rent-rooms dl div{display:flex;align-items:baseline;justify-content:space-between;gap:12px}
.rent-rooms h4,.rent-rooms dd{margin:0}.rent-rooms p,.rent-rooms header span{color:var(--muted);margin:4px 0 10px}
.rent-room{display:grid;grid-template-columns:minmax(64px,1fr) minmax(0,2fr) auto auto;gap:8px;align-items:end;border-top:1px solid var(--line);padding:9px 0}
.rent-room.stored{grid-template-columns:minmax(0,1fr) minmax(0,2fr) auto;align-items:baseline;overflow-wrap:anywhere}
.rent-room label{display:grid;gap:4px;min-width:0}.rent-room input,.rent-room select{width:100%;min-width:0;min-height:36px;background:var(--surface);border:1px solid var(--line);border-radius:6px;color:inherit;padding:4px 7px;font:inherit}
.room-value,.rent-rooms dd{font-variant-numeric:tabular-nums;white-space:nowrap}.room-value{align-self:center}.rent-rooms dl{display:grid;gap:4px;margin:12px 0 0;padding:10px;background:var(--canvas);border-radius:6px}
@media(max-width:600px){.rent-room:not(.stored){grid-template-columns:minmax(0,1fr) minmax(0,2fr)}.rent-room input,.rent-room select{min-height:44px}.rent-room button{justify-self:end}.rent-room.stored{grid-template-columns:1fr 1fr}.stored .room-value{grid-column:2;text-align:right}}
</style>
