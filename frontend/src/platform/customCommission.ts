/** 编辑时各计提方式分别保存参数；提交试算时只编译当前选中的分支。 */
export const methods = { PERCENT_OF:'全额乘比例', FIXED:'固定金额', HOURLY:'按小时', PROGRESSIVE:'分段累进', CONDITIONAL:'按条件选档', ADD:'相加', SUB:'相减', MUL:'相乘', DIV:'相除', INPUT:'取输入值', RATIO:'固定比例' }
export type Method = keyof typeof methods
export type Input = {key:string;source:string;minimum?:string}
export type Source = {code:string;label:string;unit:string;available:boolean;precision?:number}
export type CommissionMode = '' | 'INDEPENDENT' | 'EQUAL' | 'WEIGHTED'
export type TrialRecipient = {id:number; rank:number|null; weight:string}
export type SourceHistory = Record<string, Record<string, {sample?:string; minimum?:string}>>
export interface CommissionConfiguration {
  gsv_gate?: {operator:"GT"|"GTE";amount:string}
  inputs: Input[]
  distribution: {mode: CommissionMode; rank?:number}
  calculation: Expression
  editor_state?: {formula:Editor; recipients?:TrialRecipient[]; legacy?:string; inputHistory?:SourceHistory; inputScopes?:Record<string,SourceScope>}
}
export type SourceScope = 'PERSONAL'|'PROJECT'|'OTHER'|''
export interface CooperationTemplate {
  code:string; name:string; description:string; role:string
  configuration:CommissionConfiguration; sample_inputs:Record<string,string>
}
export interface CommissionRuleRow {
  id:number
  name:string
  project_id:number
  role_code:string
  effective_month:string
  revision:number
  status:string
  configuration:CommissionConfiguration
  sample_inputs:Record<string,string>
}
export interface TrialDetail {
  rule?:string
  bands?:{position:number; base:string; rate:string; amount:string}[]
}
export interface CommissionTrial {
  amount:string
  total:string
  recipient_count:number
  shares:{id:number; amount:string; details?:TrialDetail[]}[]
  details:TrialDetail[]
}
export type Expression = {type:Method;input?:string;amount?:string;percent?:string;hourly_rate?:string;bands?:{upper:string|null;percent:string}[];branches?:{upper:string|null;inclusive:boolean;calculation:Expression}[];left?:Expression;right?:Expression}
export interface Editor {
  type:Method; input:string; selectedInputs?:Partial<Record<Method,string>>; percent:string; amount:string; hourly_rate:string; ratio:string
  bands:{upper:string;percent:string}[]; branches:{upper:string;inclusive:boolean;editor:Editor}[]
  left:Editor|null; right:Editor|null
}
export function emptyEditor(input='base'):Editor {
  return {type:'PERCENT_OF' as Method, input, percent:'', amount:'', hourly_rate:'', ratio:'',
    bands:[{upper:'',percent:''}], branches:[] as {upper:string;inclusive:boolean;editor:Editor}[],
    left:null as Editor|null, right:null as Editor|null}
}
/** 已发布的算式也能复制为新草稿，包括没有附带界面状态的历史版本。 */
export function editExpression(exp:Expression):Editor {
  const e=emptyEditor(exp.input)
  Object.assign(e,{type:exp.type,amount:exp.amount??'',hourly_rate:exp.hourly_rate??''})
  if(exp.type==='RATIO') e.ratio=exp.percent??''
  else e.percent=exp.percent??''
  if(exp.bands) e.bands=exp.bands.map(b=>({...b,upper:b.upper??''}))
  if(exp.branches) e.branches=exp.branches.map(b=>({upper:b.upper??'',inclusive:b.inclusive,editor:editExpression(b.calculation)}))
  if(exp.left) e.left=editExpression(exp.left)
  if(exp.right) e.right=editExpression(exp.right)
  return e
}

/** 来源变化时保留正在使用的变量绑定，并清除未显示公式中指向旧来源的引用。 */
export function forgetInput(editor:Editor, key:string, visible:boolean) {
  const usesInput=['INPUT','HOURLY','CONDITIONAL','PERCENT_OF','PROGRESSIVE'].includes(editor.type)
  if((!visible || !usesInput) && editor.input===key)editor.input=''
  if(editor.selectedInputs){
    for(const mode of Object.keys(editor.selectedInputs) as Method[]){
      if(editor.selectedInputs[mode]===key)editor.selectedInputs[mode]=''
    }
  }
  for(const branch of editor.branches)forgetInput(branch.editor,key,visible && editor.type==='CONDITIONAL')
  const operandsVisible=visible && ['ADD','SUB','MUL','DIV'].includes(editor.type)
  if(editor.left)forgetInput(editor.left,key,operandsVisible)
  if(editor.right)forgetInput(editor.right,key,operandsVisible)
}

/** 外部维护的草稿以业务算式为准，界面缓存只用于恢复未选中模式的录入值。 */
export function readEditor(calculation:Expression|undefined,cached?:Editor):Editor {
  const active=calculation?.type ? editExpression(calculation) : emptyEditor()
  // 早期草稿可能只记录生效算式；不完整的编辑缓存不能用于切换方式或清理变量。
  function complete(value:Editor):boolean {
    return !!value && Array.isArray(value.bands) && Array.isArray(value.branches)
      && value.branches.every(branch=>branch && complete(branch.editor))
      && (!value.left || complete(value.left)) && (!value.right || complete(value.right))
  }
  if(cached && complete(cached)) {
    try {
      if(JSON.stringify(compile(cached))===JSON.stringify(compile(active)))return cached
    }catch { /* 旧的界面缓存结构损坏时，回到正式表达式。 */ }
  }
  return active
}
/** 按每档实际名次带入比例。超出旧方案名次的计算方式由经办人在草稿中补全。 */
export function rankEditor(rates:string[], offset=0):Editor {
  const selected=emptyEditor('rank')
  selected.type='CONDITIONAL'
  selected.branches=rates.slice(0,7).map((percent,index)=>({
    upper:String(offset+index+1),inclusive:true,editor:{...emptyEditor('base'),percent},
  }))
  const rest=rates.length>7?rankEditor(rates.slice(7),offset+7):{...emptyEditor(),type:'FIXED' as Method}
  selected.branches.push({upper:'',inclusive:false,editor:rest})
  return selected
}
export function compile(e:Editor):Expression {
  const type=e.type
  switch(type){
    case 'FIXED': return {type,amount:e.amount}
    case 'INPUT': return {type,input:e.input}
    case 'PERCENT_OF': return {type,input:e.input,percent:e.percent}
    case 'RATIO': return {type,percent:e.ratio}
    case 'HOURLY': return {type,input:e.input,hourly_rate:e.hourly_rate}
    case 'PROGRESSIVE': return {type,input:e.input,bands:e.bands.map((b,i)=>({upper:i===e.bands.length-1?null:b.upper,percent:b.percent}))}
    case 'CONDITIONAL': return {type,input:e.input,branches:e.branches.map((b,i)=>({upper:i===e.branches.length-1?null:b.upper,inclusive:b.inclusive,calculation:compile(b.editor)}))}
    default: return {type,left:compile(e.left??emptyEditor(e.input)),right:compile(e.right??emptyEditor(e.input))}
  }
}
