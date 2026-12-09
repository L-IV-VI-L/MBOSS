/** 方案库与项目选择器共用规则说明，悬停可核对配置的完整精度。 */
import { formatDecimal } from '../shared/decimal'
export type SchemePosition={id:number;name:string;department_name?:string;code?:string;is_active?:boolean}
export type Scheme={id:number;plan_name:string;basis:string;rule?:{kind:string;rates?:string[];rate?:string;position_id?:number}|string;position?:SchemePosition;manual_adjustment?:boolean}
export const bases:Record<string,string>={GSV:'GSV',NET_SETTLEMENT:'净结款',NET_PROFIT:'净利润'}
export const kinds:Record<string,string>={RANK:'同项目主播 GSV 排名',EQUAL:'平分佣金',POSITION:'按岗位自定义佣金'}
export function positionLabel(position:SchemePosition) {
  return ['#'+position.id, position.department_name, position.name, position.code].filter(Boolean).join(' · ')
}
export function ruleText(row:Scheme, exact=false){
  const r=row.rule
  if(!r || typeof r==='string')return r || '—'
  const percent=(value?:string)=>value == null ? '—' : value === '***' ? value : (exact ? value : formatDecimal(value))+'%'
  if(r.kind==='RANK')return (r.rates??[]).map((p,i)=>'第 '+(i+1)+' 名 '+percent(p)).join('，')
  if(r.kind==='POSITION') {
    const label=row.position ? positionLabel(row.position) : '岗位信息不可见'
    return label+(row.position?.is_active===false ? '（已停用）' : '')+' · '+percent(r.rate)
  }
  return '全员平分 · '+percent(r.rate)
}
