/** 方案库与项目选择器用同一套佣金规则说明，比例按服务端原精度展示。 */
export type SchemePosition={id:number;name:string;department_name?:string;code?:string;is_active?:boolean}
export type Scheme={id:number;plan_name:string;basis:string;rule?:{kind:string;rates?:string[];rate?:string;position_id?:number}|string;position?:SchemePosition;manual_adjustment?:boolean}
export const bases:Record<string,string>={GSV:'GSV',NET_SETTLEMENT:'净结款',NET_PROFIT:'净利润'}
export const kinds:Record<string,string>={RANK:'同项目主播 GSV 排名',EQUAL:'平分佣金',POSITION:'按岗位自定义佣金'}
export function positionLabel(position:SchemePosition) {
  return ['#'+position.id, position.department_name, position.name, position.code].filter(Boolean).join(' · ')
}
export function ruleText(row:Scheme){
  const r=row.rule
  if(!r || typeof r==='string')return r || '—'
  if(r.kind==='RANK')return (r.rates??[]).map((p,i)=>'第 '+(i+1)+' 名 '+p+'%').join('，')
  if(r.kind==='POSITION') {
    const label=row.position ? positionLabel(row.position) : '岗位信息不可见'
    return label+(row.position?.is_active===false ? '（已停用）' : '')+' · '+r.rate+'%'
  }
  return '全员平分 · '+r.rate+'%'
}
