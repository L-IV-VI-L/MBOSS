/** 本人状态只驻留内存；能力和菜单逐次向后端获取，浏览器不计算授权。 */
import { reactive } from 'vue'
import type { Identity, Menu } from '../shared/types'
import { ApiError, request } from './api'
import { temporaryFailure } from './refresh'

export const session = reactive({ user: null as Identity | null, platformControl: false, menus: [] as Menu[], resolved: false })
let revision = 0
let pending: Promise<void> | null = null

export function clearSession(): void {
  revision++
  pending = null
  session.user = null
  session.platformControl = false
  session.menus = []
  session.resolved = true
}

/** 并发读取共用一次请求；登出后迟到的结果不得重新填回身份。 */
export async function refreshSession(): Promise<void> {
  if (pending) return pending
  const expected = revision
  const previousId = session.user?.id
  let verifiedId: number | undefined
  const task = (async () => {
    try {
      const user = await request<Identity>('/api/core/auth/me/')
      verifiedId = user.id
      const [capabilities, navigation] = user.must_change_password
        ? [{ platform_control: false }, { menus: [] as Menu[] }]
        : await Promise.all([
          request<{ platform_control: boolean }>('/api/core/auth/capabilities/'),
          request<{ menus: Menu[] }>('/api/rbac/menus/'),
        ])
      if (expected !== revision) return
      session.user = user
      session.platformControl = capabilities.platform_control
      session.menus = navigation.menus
      session.resolved = true
    } catch (error) {
      if (expected === revision && (!temporaryFailure(error) || (verifiedId !== undefined && previousId !== verifiedId))) clearSession()
      if (!(error instanceof ApiError && error.status === 401)) throw error
    }
  })()
  pending = task
  try { await task } finally { if (pending === task) pending = null }
}

export async function login(username: string, password: string): Promise<void> {
  await request<Identity>('/api/core/auth/login/', 'POST', { username, password })
  clearSession()
  await refreshSession()
}

export async function logout(): Promise<void> {
  await request<void>('/api/core/auth/logout/', 'POST', {})
  clearSession()
}
