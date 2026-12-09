/// <reference lib="es2023.intl" />
/** 只用于界面展示。直接格式化十进制字符串，避免金额经 Number 转换后丢失精度。 */
const options = { minimumFractionDigits: 2, maximumFractionDigits: 2 }
const plain = new Intl.NumberFormat('en-US', { ...options, useGrouping: false })
const grouped = new Intl.NumberFormat('en-US', { ...options, useGrouping: true })
const decimal = /^[+-]?(?:\d+(?:\.\d*)?|\.\d+)(?:e[+-]?\d+)?$/i

export function formatDecimal(value: unknown, { grouping = false, empty = '—' } = {}): string {
  if (value == null || value === '') return empty
  const raw = String(value)
  if (!decimal.test(raw)) return raw
  const result = (grouping ? grouped : plain).format(raw as `${number}`)
  return result === '-0.00' ? '0.00' : result
}
