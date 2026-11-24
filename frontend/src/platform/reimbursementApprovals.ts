/** 顶栏只接收当前经办人可处理的报销单数量；审批动作和列表字段沿用原台账授权。 */
import { computed, ref } from 'vue'
import { request } from './api'
import { session } from './session'

export const reimbursementMenu = 'finance.reimbursement.menu.list'
export const approvalInbox = {path:'/finance/reimbursements', query:{pending_approval:'1'}}
export const canReadReimbursements = computed(() => !!session.user && !session.user.must_change_password
  && session.menus.some(menu => menu.code === reimbursementMenu))
export const approvalSummary = ref<{count:number} | null>(null)
let generation = 0

export function clearApprovalCount() {
  ++generation
  approvalSummary.value = null
}

export async function refreshApprovalCount() {
  const token = ++generation
  if (!canReadReimbursements.value) {
    approvalSummary.value = null
    return
  }
  try {
    const result = await request<{count:number}>('/api/finance/reimbursements/pending-approval-count/')
    if (token === generation && canReadReimbursements.value) {
      approvalSummary.value = Number.isSafeInteger(result.count) && result.count >= 0 ? result : null
    }
  } catch {
    // 会话校验沿用公共请求处理。读数失败时撤下旧提醒，保留工作台其他入口。
    if (token === generation) approvalSummary.value = null
  }
}
