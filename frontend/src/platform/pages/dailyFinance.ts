/** 日常办理页面共享列表翻页和提交反馈，提交时使用各页面明确的原单与动作。 */
import { onBeforeUnmount,ref,shallowRef } from 'vue'
import { ApiError, errorMessage, request } from '../api'
import { formatDateTime } from '../../shared/dateTime'
import { formatDecimal } from '../../shared/decimal'
export const today=()=>formatDateTime(new Date()).slice(0,10)
export const amount=(v:unknown)=>formatDecimal(v,{grouping:true})
export {formatDateTime}
export const stateName:Record<string,string>={REQUESTED:'待财务开票',ISSUED:'待交付',RETURNED:'已退回',DELIVERED:'已交付'}
export function useQueue<T>(path:string,params:()=>Record<string,string>,reset:()=>void){
  const rows=shallowRef<T[]>([]),meta=ref<Record<string,any>>({}),page=ref(1),count=ref(0),busy=ref(false),loading=ref(false),error=ref(''),notice=ref('')
  let seq=0
  onBeforeUnmount(()=>{seq++})
  function fail(e:unknown){
    error.value=errorMessage(e)
    if(e instanceof ApiError && [401,403].includes(e.status)){rows.value=[];meta.value={};reset()}
  }
  async function load(n=1){
    const id=++seq;loading.value=true;error.value=''
    try{const query=new URLSearchParams({...params(),page:String(n),page_size:'25'})
      const data=await request<{results:T[];count:number;[key:string]:any}>(path+'?'+query)
      if(id===seq){rows.value=data.results;count.value=data.count;page.value=n;meta.value=data}
    }catch(e){if(seq===id)fail(e)}finally{if(seq===id)loading.value=false}
  }
  async function save(url:string,data:unknown,success:string){
    if(busy.value)return
    busy.value=true;error.value='';notice.value=''
    try{await request(url,'POST',data); reset();notice.value=success;await load(1)}
    catch(e){fail(e)}finally{busy.value=false}
  }
  return {rows,meta,page,count,busy,loading,error,notice,fail,load,save}
}
