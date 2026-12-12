/** 方案库与项目选择器共用规则说明，悬停可核对配置的完整精度。 */
import { ApiError, errorMessage } from './api'
import { formatDecimal } from '../shared/decimal'
import type { CommissionConfiguration, Expression } from './customCommission'
export type SchemePosition={id:number;name:string;department_name?:string;code?:string;is_active?:boolean}
export type SchemeBand={upper:string|null;percent:string;inclusive?:boolean}
export type SchemeRule={kind:string;configuration?:CommissionConfiguration;role?:string;sample_inputs?:Record<string,string>;rates?:string[];rate?:string;position_id?:number;amount?:string;bands?:SchemeBand[]}
export function maintenanceError(error:unknown) {
  return error instanceof ApiError && error.status===409
    ? '方案已被修改或关联，请刷新后再操作。已关联的方案可复制为新方案。'
    : errorMessage(error)
}
export type Scheme={id:number;revision?:number;can_modify?:boolean;plan_name:string;basis:string;rule?:SchemeRule|string;calculation?:Expression;position?:SchemePosition;manual_adjustment?:boolean}
export const moneyBases:Record<string,string>={GSV:'GSV',NET_SETTLEMENT:'净结款',NET_PROFIT:'净利润'}
export const bases:Record<string,string>={...moneyBases,FORMULA:'组合指标',FIXED_AMOUNT:'约定金额',LIVE_HOURS:'本人实播时长'}
export const kinds:Record<string,string>={FORMULA:'项目角色规则',RANK:'同项目主播 GSV 排名',EQUAL:'平分佣金',POSITION:'按岗位自定义佣金',PERCENT_OF:'固定比例提成',FIXED:'固定奖金',HOURLY:'实播时薪',WHOLE:'全额选档',PROGRESSIVE:'超额累进'}
export function positionLabel(position:SchemePosition) {
  return ['#'+position.id, position.department_name, position.name, position.code].filter(Boolean).join(' · ')
}
export function ruleText(row:Scheme, exact=false){
  const r=row.rule
  if(!r || typeof r==='string')return r || '—'
  const percent=(value?:string)=>value == null ? '—' : value === '***' ? value : (exact || /\.\d{2}\d*[1-9]/.test(value) ? value : formatDecimal(value))+'%'
  if(r.kind==='FORMULA'){
    const gate=r.configuration?.gsv_gate
    return gate ? '个人 GSV '+(gate.operator==='GT'?'>':'≥')+' '+formatDecimal(gate.amount,{grouping:true})+' 元才计提' : '可复制到品牌项目并按角色发布'
  }
  if(r.kind==='FIXED' || r.kind==='HOURLY')return formatDecimal(r.amount)+(r.kind==='HOURLY'?' 元/小时':' 元/人')
  if(r.kind==='PERCENT_OF')return '计提基数 × '+percent(r.rate)
  if(r.kind==='WHOLE' || r.kind==='PROGRESSIVE') {
    return (r.bands??[]).map((b,i)=>b.upper===null ? '其余部分 '+percent(b.percent) :
      '第 '+(i+1)+' 档'+(r.kind==='PROGRESSIVE'?'累计至':b.inclusive?' ≤ ':' < ')+formatDecimal(b.upper)+' 元 · '+percent(b.percent)).join('，')
  }
  if(r.kind==='RANK')return (r.rates??[]).map((p,i)=>'第 '+(i+1)+' 名 '+percent(p)).join('，')
  if(r.kind==='POSITION') {
    const label=row.position ? positionLabel(row.position) : '岗位信息不可见'
    return label+(row.position?.is_active===false ? '（已停用）' : '')+' · '+percent(r.rate)
  }
  return '全员平分 · '+percent(r.rate)
}
