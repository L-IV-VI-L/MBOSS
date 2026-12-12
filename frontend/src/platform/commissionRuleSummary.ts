/** 首页与编辑页从同一份规则描述计提基数、计算方式和分配，金额由服务端试算。 */
import type { Expression, Input, Source } from './customCommission'

type SummaryConfig = {
  gsv_gate?:{operator:string;amount:string}
  inputs?: Input[]
  calculation?: Expression
  distribution?: {mode?: string; rank?: number}
}

/** 用业务指标解释当前生效的算式；编辑比例时也能直接核对扣减和完成率的顺序。 */
export function calculationSummary(calculation: Expression | undefined, inputs: Input[], sources: Source[]): string {
  function label(key?: string) {
    const match = inputs.find(input => input?.key === key)
    return sources.find(source => source.code === match?.source)?.label ?? '待选指标'
  }
  function describe(expr: Expression | undefined, level = 0): string {
    if (!expr || level > 5) return '待完善算式'
    const source = label(expr.input)
    switch (expr.type) {
      case 'PERCENT_OF': return `${source} × ${expr.percent || '待填'}%`
      case 'HOURLY': return `${source} × ${expr.hourly_rate || '待填'} 元/小时`
      case 'FIXED': return `固定 ${expr.amount || '待填'} 元`
      case 'INPUT': return source
      case 'RATIO': return `${expr.percent || '待填'}%`
      case 'PROGRESSIVE': return `${source}分段累进（${expr.bands?.length ?? 0} 段）`
      case 'CONDITIONAL': return `按${source}选档（${expr.branches?.length ?? 0} 档）`
      case 'ADD': case 'SUB': case 'MUL': case 'DIV': {
        const sign = {ADD: '+', SUB: '−', MUL: '×', DIV: '÷'}[expr.type]
        const clause = `${describe(expr.left,level+1)} ${sign} ${describe(expr.right,level+1)}`
        return level ? `（${clause}）` : clause
      }
      default: return '计算方式待选'
    }
  }
  return describe(calculation)
}

export function ruleSummary(config: SummaryConfig | undefined, sources: Source[]): string {
  if (!config) return '规则待完善'
  const inputs = Array.isArray(config.inputs) ? config.inputs : []
  const parts = [calculationSummary(config.calculation, inputs, sources)]
  if(config.gsv_gate)parts.unshift('个人 GSV '+(config.gsv_gate.operator==='GT'?'>':'≥')+' '+config.gsv_gate.amount+' 元')
  const modes: Record<string,string> = {INDEPENDENT:'按人独立计提', EQUAL:'共享池等额分配', WEIGHTED:'共享池按权重分配'}
  parts.push(modes[config.distribution?.mode ?? ''] ?? '分配方式待选')
  for (const input of inputs) {
    if (input?.minimum) parts.push(`${sources.find(source => source.code === input.source)?.label ?? '待选指标'} ≥ ${input.minimum}`)
  }
  if (config.distribution?.rank) parts.push(`第 ${config.distribution.rank} 名领取`)
  return parts.join(' · ')
}
