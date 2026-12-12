<script setup lang="ts">
/** 驾驶舱按期间比较各项目，通过冻结版本回查当时的部门和等级。 */
import { computed, onMounted, onUnmounted, ref } from 'vue'
import { ApiError, errorMessage, readQuery } from '../api'
import { useLatestQuery } from '../search'
import { money } from '../financeAnalysis'
type Month = {month:string; profit:string|null; id?:number; project_name?:string; department_name?:string; grade_code?:string|null}
type Project = {project_id:number;rank:number|null;profit:string|null;months:Month[]}
type Report = {results:Project[];count:number;filter_fields:string[];pending:number;known_total:string;total_profit:string|null}
const emit=defineEmits<{original:[id:number]}>()
const now=new Intl.DateTimeFormat('sv-SE',{timeZone:'Asia/Shanghai'}).format(new Date()).slice(0,7)
const draft=ref({period_month:now,end_month:now,project_name:'',department_name:'',grade_code:''})
const query=ref({...draft.value}),fields=ref<string[]>([]),report=ref<Report>(),loading=ref(false),error=ref(''),denied=ref(false)
const page=ref(1),selected=ref<number>(),size=10
const ranking = useLatestQuery()
let sequence=0
const name=(p:Project)=>p.months[p.months.length-1].project_name || '项目 #'+p.project_id
const magnitude=computed(()=>Math.max(1,...(report.value?.results??[]).map(p=>Math.abs(Number(p.profit)))))
const monthlyMagnitude=computed(()=>Math.max(1,...(report.value?.results??[]).flatMap(p=>p.months.map(m=>Math.abs(Number(m.profit))))))
async function load(n=1){
  const seq=++sequence
  report.value=undefined;error.value='';loading.value=true;selected.value=undefined
  const params=new URLSearchParams({page:String(n),page_size:String(size)})
  for(const [key,value] of Object.entries(query.value))if(value)params.set(key,key==='grade_code'&&value==='未分级'?'__ungraded__':value)
  try {const result=await readQuery<Report>('/api/pm/month-results/ranking/?'+params,ranking.begin())
    if(seq===sequence){report.value=result;fields.value=result.filter_fields;page.value=n;denied.value=false
      if(result.count===1)selected.value=result.results[0].project_id}}
  catch(e){if(seq===sequence){denied.value=e instanceof ApiError && e.status===403;error.value=errorMessage(e)}}
  finally{if(seq===sequence)loading.value=false}
}
function submit(){query.value={...draft.value};void load()}
onMounted(()=>load());onUnmounted(()=>{sequence++})
</script>
<template>
  <section v-if="!denied" class="profit-board panel" aria-label="项目净利润排名">
    <div class="profit-title"><h2>项目净利润排名</h2><span>按已确认项目月结统计</span></div>
    <form aria-label="净利润排名筛选" @submit.prevent="submit">
      <label>起始月<input v-model="draft.period_month" type="month" required></label><label>截止月<input v-model="draft.end_month" type="month" :min="draft.period_month" required></label>
      <label v-if="fields.includes('project_name')">品牌项目<input v-model.trim="draft.project_name" maxlength="128"></label>
      <label v-if="fields.includes('department_name')">月结归属部门<input v-model.trim="draft.department_name" maxlength="128"></label>
      <label v-if="fields.includes('grade_code')">历史项目等级<input v-model.trim="draft.grade_code" list="profit-grades" maxlength="32" placeholder="等级或未分级"><datalist id="profit-grades"><option value="未分级"/></datalist></label>
      <a-button class="query-action" type="primary" html-type="submit">查询排名</a-button>
    </form>
    <p v-if="error" role="alert">{{error}} <button @click="load(page)">重试</button></p>
    <p v-else-if="loading" role="status">正在核对月结…</p>
    <template v-else-if="report">
      <p v-if="!report.count">所选范围没有可见的已确认月结。</p>
      <template v-else>
        <div class="profit-cards"><div><span>{{report.pending?'利润可核的已结月份合计':'已结月份净利润合计'}}（元）</span><strong>{{money(report.known_total)}}</strong></div>
          <div><span>项目数</span><strong>{{report.count}}</strong></div><div><span>利润待核项目</span><strong>{{report.pending}}</strong></div></div>
        <p>同额并列。按品牌查询保留其在所选期间、部门和等级中的名次。点项目可查看逐月依据。</p>
        <ol class="profit-list"><li v-for="p in report.results" :key="p.project_id">
          <button type="button" :aria-expanded="selected===p.project_id" @click="selected=selected===p.project_id?undefined:p.project_id">
            <b>{{p.rank??'—'}}</b><span>{{name(p)}}</span><span class="profit-track" aria-hidden="true"><i :class="{negative:Number(p.profit)<0}" :style="{width:Math.abs(Number(p.profit))/magnitude*100+'%'}"/></span><strong>{{p.profit===null?'待核':money(p.profit)+' 元'}}</strong>
          </button>
          <template v-if="selected===p.project_id"><div class="profit-month" v-for="m in p.months" :key="m.month"><span>{{m.month}}</span><span>{{m.department_name}}</span><span v-if="fields.includes('grade_code')">{{m.grade_code||'未分级'}}</span><span class="profit-track monthly-bar" aria-hidden="true"><i :class="{negative:Number(m.profit)<0}" :style="{width:Math.abs(Number(m.profit))/monthlyMagnitude*100+'%'}"/></span><span>{{m.profit===null?'待核':money(m.profit)+' 元'}}</span><button v-if="m.id" @click="emit('original',m.id)">查看月结原单</button></div></template>
        </li></ol>
        <a-pagination v-if="report.count>size" :current="page" :page-size="size" :total="report.count" :show-size-changer="false" @change="load"/>
      </template>
    </template>
  </section>
</template>
<style scoped>
.profit-board{margin-bottom:var(--space-5);padding:var(--space-5);min-width:0}.profit-title,.profit-board form,.profit-month{display:flex;flex-wrap:wrap;align-items:center;gap:var(--space-3)}
.profit-title h2{margin:0;font-size:var(--el-font-size-large)}.profit-title span,.profit-board p,.profit-cards span{color:var(--muted);font-size:var(--el-font-size-small)}
.profit-board form{align-items:end;margin:var(--space-4) 0}.profit-board label{display:grid;gap:var(--space-1);font-size:var(--el-font-size-small)}.profit-board input{width:10rem;max-width:100%;border:1px solid var(--line);border-radius:var(--radius-md);padding:var(--space-2);background:var(--surface);color:var(--ink)}
.profit-cards{display:grid;grid-template-columns:repeat(auto-fit,minmax(9rem,1fr));gap:var(--space-2)}.profit-cards div{display:grid;gap:var(--space-2);padding:var(--space-3);background:var(--canvas);border-radius:var(--radius-md)}.profit-cards strong{font-size:var(--el-font-size-extra-large)}
.profit-list{list-style:none;padding:0}.profit-list li>button{display:grid;grid-template-columns:2rem minmax(6rem,1fr) minmax(1rem,2fr) minmax(5rem,auto);width:100%;gap:var(--space-2);align-items:center;padding:var(--space-2);text-align:left;border:0;border-bottom:1px solid var(--line);background:var(--surface);color:inherit;cursor:pointer}
.profit-track i{display:block;background:var(--chart-1);height:var(--space-2);border-radius:var(--radius-sm)}.profit-track i.negative{background:var(--tone-red)}.profit-list strong{text-align:right;font-variant-numeric:tabular-nums}.profit-month{padding:var(--space-2);background:var(--canvas);font-size:var(--el-font-size-small)}.profit-month button{color:var(--primary);border:0;background:none;cursor:pointer}
.profit-track i.negative{background:var(--el-color-danger)}.profit-track i:not(.negative){background:var(--primary)}.monthly-bar{width:5rem;max-width:18%}
</style>
