/** 同源请求边界：CSRF 仅保存在内存，错误不回显服务原文，写入失败不自动重放。 */
import type { Page } from '../shared/types'

const notices: Record<string, string> = {
  invalid_request: '内容未通过校验，请检查必填项、关联关系和输入格式。',
  authentication_required: '登录已失效，请重新登录。',
  access_denied: '当前操作不可用。权限可能已变更，请刷新后重试。',
  not_found: '请求的页面或分页不存在，请刷新列表。',
  rate_limited: '操作过于频繁，请稍后再试。',
  request_too_large: '文件超过 10 MiB 限制，请选择较小文件。',
  unsupported_media_type: '不支持此上传格式，请重新选择文件。',
  service_unavailable: '服务暂不可用，请稍后重试。',
}

export class ApiError extends Error {
  /** 只保存固定错误码和状态，避免把请求正文或凭证放入日志。 */
  constructor(public status: number, public code: string, public retryAfter: number | null = null) {
    super(notices[code] || '请求未完成，请稍后重试。')
  }
}

/** 仅允许同源 /api/ URL，分页中的地址也不得向其他来源携带 Cookie。 */
function apiPath(path: string): string {
  const url = new URL(path, window.location.origin)
  if (url.origin !== window.location.origin || !url.pathname.startsWith('/api/')) throw new Error('无效的接口地址。')
  return url.pathname + url.search
}

/** JSON 与文件共用身份失效、CSRF 和固定错误处理，不缓存授权结果。 */
async function send(path: string, method: string, body?: BodyInit, binary = false, idempotencyKey?: string, signal?: AbortSignal): Promise<Response> {
  const headers: Record<string, string> = { Accept: binary ? '*/*' : 'application/json' }
  if (!['GET', 'HEAD'].includes(method)) {
    // 每次写入重新获取 token，覆盖登录轮换及多标签页切换，不重放失败写请求。
    const csrf = signal
      ? await readQuery<{ csrf_token: string }>('/api/core/auth/csrf/', signal)
      : await request<{ csrf_token: string }>('/api/core/auth/csrf/')
    headers['X-CSRFToken'] = csrf.csrf_token
    if (idempotencyKey) headers['Idempotency-Key'] = idempotencyKey
    // 含截图的表单交给浏览器生成 multipart 边界，使读数与文件在同一次写入中提交。
    if (!(body instanceof FormData)) headers['Content-Type'] = binary ? 'application/octet-stream' : 'application/json'
  }
  if (body instanceof File) headers['X-File-Name'] = encodeURIComponent(body.name)
  let response: Response
  try {
    response = await fetch(apiPath(path), {
      method, headers, credentials: 'same-origin', cache: 'no-store',
      body, signal: signal ?? AbortSignal.timeout(binary ? 60000 : 20000),
    })
  } catch {
    throw new ApiError(0, 'service_unavailable')
  }
  if (!response.ok) {
    const payload = await response.json().catch(() => ({}))
    const code = typeof payload.code === 'string' && payload.code in notices ? payload.code : 'request_failed'
    if (response.status === 401 && !path.includes('/auth/login/')) window.dispatchEvent(new Event('mboss:unauthorized'))
    if (response.status === 403) window.dispatchEvent(new Event('mboss:forbidden'))
    const retryAfter = Number(response.headers.get('Retry-After')) || null
    throw new ApiError(response.status, code, retryAfter)
  }
  return response
}

/** 204 表单只消费当前资源下合法的详情位置，缺少读权时服务端可省略 Location。 */
export async function createWithId(path:'/api/pm/projects/' | '/api/hr/performance-schemes/', data:unknown, key:string) {
  const response = await send(path, 'POST', JSON.stringify(data), false, key)
  const location = response.headers.get('Location') ?? ''
  if (!location.startsWith(path)) return undefined
  const match = /^([1-9]\d*)\/$/.exec(location.slice(path.length))
  return match && Number.isSafeInteger(Number(match[1])) ? Number(match[1]) : undefined
}

export function createProject(data:unknown, key:string) {
  return createWithId('/api/pm/projects/', data, key)
}

export async function request<T>(path: string, method = 'GET', data?: unknown, idempotencyKey?: string): Promise<T> {
  const response = await send(path, method, data === undefined ? undefined : JSON.stringify(data), false, idempotencyKey)
  if (response.status === 204) return undefined as T
  return response.json() as Promise<T>
}

/** 可取消的分页读取。仅账号和成员检索使用 POST，避免把姓名等查询条件写进网址。 */
export async function readQuery<T>(path: string, signal: AbortSignal, search?: { query: string; page?: number }): Promise<T> {
  signal.throwIfAborted()
  const controller = new AbortController()
  const abort = () => controller.abort()
  signal.addEventListener('abort', abort, { once: true })
  const timer = window.setTimeout(abort, 20000)
  try {
    const response = search
      ? await send(path, 'POST', JSON.stringify(search), false, undefined, controller.signal)
      : await send(path, 'GET', undefined, false, undefined, controller.signal)
    return await response.json() as T
  } finally {
    window.clearTimeout(timer)
    signal.removeEventListener('abort', abort)
  }
}

/** 原始 File 由浏览器设置 Content-Length，不编码为 base64 或 multipart。 */
export async function uploadFile(file: File): Promise<void> {
  await send('/api/infra/files/', 'POST', file, true)
}

export function invoiceFile(path:string, file?:File):Promise<Response> {
  return send(path,file ? 'POST' : 'GET',file,true)
}

export async function uploadHostRanks<T>(step:'preview'|'confirm', form:FormData):Promise<T> {
  const response=await send('/api/pm/host-external-ranks/'+step+'/', 'POST', form, true)
  return response.json()
}

/** 财报文件与版本元数据一次提交，重试同一文件沿用原提交凭据。 */
export async function uploadFinancialStatement(data:FormData,key:string):Promise<void> {
  await send('/api/finance/financial-statements/','POST',data,true,key)
}

export function financialStatementFile(id:number):Promise<Response> {
  return send('/api/finance/financial-statements/'+id+'/file/','GET',undefined,true)
}

export async function saveSelfGsv(participant:number, form:FormData): Promise<void> {
  await send('/api/pm/self-gsv/'+participant+'/', 'POST', form, true)
}

/** 接交班上传原图后可试读两项支付金额，保存动作仍需本人明确核对。 */
export async function dutyUpload<T>(action:'recognize'|'readings'|'registrations', form:FormData): Promise<T> {
  const reply=await send('/api/pm/self-gsv/duty/'+action+'/', 'POST', form, true)
  return reply.status===204 ? undefined as T : reply.json()
}

/** 截图只发往当前场次的业务识别入口，已确认的经营原单由原表单写入。 */
export async function previewMetricScreenshot(path:string,file:File) {
  const form=new FormData()
  form.set('screenshot',file)
  const reply=await send(path,'POST',form,true)
  return reply.json() as Promise<{filename:string;sha256:string;rows:ScreenMetric[]}>
}
export type ScreenMetric={key:string;label:string;raw:string|null;unit:string;value:string|null}

/** 仅识别本人在该参与段选择的图片。已留存图片由服务端按登记版本定位。 */
export async function recognizeSelfGsv(participant:number, revision:number, slot:'screenshot'|'screenshot_after', file:File|null): Promise<{candidates:string[]}> {
  const form=new FormData()
  if (file) {
    form.set('screenshot',file)
  } else {
    form.set('slot',slot)
    form.set('expected_revision',String(revision))
  }
  const response=await send('/api/pm/self-gsv/'+participant+'/recognize/','POST',form,true)
  return response.json()
}

export async function selfGsvScreenshot(path:string): Promise<Blob> {
  const response=await send(path,'GET',undefined,true)
  return response.blob()
}

/** 下载名称取自 download 动作的响应，不能用 view 返回的文件名补全。 */
export async function downloadFile(id: number): Promise<void> {
  await downloadAttachment(`/api/infra/files/${id}/download/`, `file-${id}.bin`)
}

/** 将已确认的同源下载响应交给浏览器。 */
export async function downloadAttachment(path: string, fallbackName: string, expectedType?: string): Promise<void> {
  const response = await send(path, 'GET', undefined, true)
  const mediaType = response.headers.get('Content-Type')?.split(';', 1)[0]?.trim().toLowerCase()
  if (expectedType && mediaType !== expectedType) throw new ApiError(response.status, 'request_failed')
  const disposition = response.headers.get('Content-Disposition') ?? ''
  const encoded = /filename\*=utf-8''([^;]+)/i.exec(disposition)?.[1]
  const plain = /filename="([^"]+)"/i.exec(disposition)?.[1]
  let name = fallbackName
  try { name = encoded ? decodeURIComponent(encoded) : plain || name } catch { /* 畸形响应使用中性名称。 */ }
  let blob: Blob
  try { blob = await response.blob() } catch { throw new ApiError(0, 'service_unavailable') }
  const url = URL.createObjectURL(blob), anchor = document.createElement('a')
  anchor.href = url; anchor.download = name; anchor.hidden = true
  document.body.append(anchor); anchor.click(); anchor.remove()
  // 等浏览器接管下载后释放临时对象，不建立持久链接。
  window.setTimeout(() => URL.revokeObjectURL(url), 1000)
}

/** 合并当前账号获准读取的分页。调用方已读取首页能力时，沿该响应继续，避免重复读取首页。 */
export async function allPages<T>(path: string, first?: Page<T>, signal?: AbortSignal): Promise<T[]> {
  let next: string | null = first ? first.next : path + '?page_size=100'
  const rows: T[] = first ? [...first.results] : []
  const seen = new Set<string>()
  while (next) {
    if (seen.has(next) || seen.size >= 100) throw new Error('选择项过多，请缩小管理范围。')
    seen.add(next)
    const page: Page<T> = signal ? await readQuery<Page<T>>(next, signal) : await request<Page<T>>(next)
    rows.push(...page.results)
    next = page.next
  }
  return rows
}

export function errorMessage(error: unknown, invalidRequestHint?:string): string {
  // 表单可按操作给出固定的校验指引，不回显服务原文，也不覆盖权限、登录和网络提示。
  if (error instanceof ApiError && error.code==='invalid_request' && invalidRequestHint) return invalidRequestHint
  return error instanceof ApiError ? error.message : '操作未完成，请检查输入并重试。'
}
