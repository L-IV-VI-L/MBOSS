/** 员工登录名和花名册采用相同的 11 位中国大陆手机号码格式。 */
export function isMainlandMobile(value: string) {
  return value.length === 11 && /^1[3-9][0-9]{9}$/.test(value)
}
