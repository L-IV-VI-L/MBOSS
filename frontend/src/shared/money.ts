/** 分摊金额以整数分运算，兼容数据库 18 位、两位小数的十进制金额。 */
export function cents(value: string) {
  const match = /^(-?)(\d{1,16})(?:\.(\d{1,2}))?$/.exec(value.trim())
  if (!match) return undefined
  const units = BigInt(match[2]!) * 100n + BigInt((match[3] ?? '').padEnd(2, '0'))
  return match[1] ? -units : units
}

export function money(units: bigint) {
  const absolute = units < 0n ? -units : units
  return `${units < 0n ? '-' : ''}${absolute / 100n}.${String(absolute % 100n).padStart(2, '0')}`
}
