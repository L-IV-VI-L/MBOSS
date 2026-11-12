/** 绩效方案确认的同房间角色汇总规则。 */
export interface RoleMergePolicy {
  policy_code: string
  policy_revision: number
  project_room_id: number
  mode: 'ADD' | 'MUTEX'
  role_codes: string[]
}

export interface RoleMergeRequest extends RoleMergePolicy {
  business_period_start: string
  business_period_end: string
  basis: string
}

export interface RoleMergeRun extends RoleMergeRequest {
  group_key: string
  candidates: { id: number; role_code: string; label: string; amount: string; selected: boolean }[]
  adopted_amount: string
}

export const roleMergeModes = { ADD: '叠加', MUTEX: '按优先顺序互斥' } as const
export const roleMergeLabels: Record<string, string> = { HOST: '主播', CONTROL: '场控', CONTENT: '内容', OPERATOR: '运营', PM: 'PM' }

export function roleMergeKey(policy: RoleMergePolicy) {
  return `${policy.project_room_id}:${policy.policy_code}:${policy.policy_revision}`
}
