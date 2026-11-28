/** 报销单显示与提交按同一份整分合计核对，金额范围对应 DECIMAL(18,2)。 */
import { cents as parseCents } from '../shared/money'

export const maxCents = 999999999999999999n
export type ReimbursementSummary = {amount:bigint|null; issue:string}

export function cents(value:unknown):bigint|null {
  if (typeof value !== 'string') return null
  // 服务端允许正号及前导零。用有效整数位判断长度，始终保留最后两位分值。
  const decimal = value.trim().replace(/^\+(?=\d)/, '').replace(/^(-?)0+(?=\d)/, '$1')
  return parseCents(decimal) ?? null
}

const moneyFormatter = new Intl.NumberFormat('zh-CN')
export function formatCents(value: bigint | null, grouping = true) {
  if (value == null) return '—'
  const magnitude = value < 0n ? -value : value
  const integer = grouping ? moneyFormatter.format(magnitude / 100n) : String(magnitude / 100n)
  return `${value < 0n ? '-' : ''}${integer}.${String(magnitude % 100n).padStart(2, '0')}`
}

/** 只从整分合计派生中文金额，不记录额外的审核金额。 */
export function uppercaseMoney(value: bigint | null) {
  if (value == null || value < 0n || value > maxCents) return '—'
  const digits = '零壹贰叁肆伍陆柒捌玖'
  const places = ['仟', '佰', '拾', '']
  const groups = ['', '万', '亿', '万亿']
  const integer = String(value / 100n)
  const chunks = integer.padStart(Math.ceil(integer.length / 4) * 4, '0').match(/\d{4}/g) ?? []
  let yuan = ''
  let zeroBetweenGroups = false
  for (const [index, chunk] of chunks.entries()) {
    if (chunk === '0000') {
      zeroBetweenGroups = yuan !== ''
      continue
    }
    if (yuan && (zeroBetweenGroups || chunk.startsWith('0'))) yuan += '零'
    let section = ''
    let zeroWithinGroup = false
    for (const [place, digit] of [...chunk].entries()) {
      if (digit === '0') {
        zeroWithinGroup = section !== ''
        continue
      }
      if (zeroWithinGroup) section += '零'
      section += digits[Number(digit)] + places[place]
      zeroWithinGroup = false
    }
    yuan += section + groups[chunks.length - index - 1]
    zeroBetweenGroups = false
  }
  const jiao = Number(value / 10n % 10n)
  const fen = Number(value % 10n)
  const fraction = (jiao ? `${digits[jiao]}角` : fen ? '零' : '') + (fen ? `${digits[fen]}分` : '')
  return `${yuan || '零'}元${fraction || '整'}`
}

export function reimbursementTotal(lines:readonly {amount?:unknown}[]):ReimbursementSummary {
  if (!lines.length) return {amount:null, issue:'请填写费用明细。'}
  let total = 0n
  for (const [index, line] of lines.entries()) {
    const text = line.amount
    if (text == null || (typeof text === 'string' && !text.trim())) {
      return {amount:null, issue:`请填写第 ${index + 1} 行的报销金额。`}
    }
    const value = cents(text)
    if (value == null || value <= 0n) {
      return {amount:null, issue:`第 ${index + 1} 行金额须大于零，最多 16 位整数、2 位小数。`}
    }
    total += value
  }
  if (total > maxCents) return {amount:null, issue:'整单合计超过 9,999,999,999,999,999.99 元，请核对明细金额。'}
  return {amount:total, issue:''}
}
