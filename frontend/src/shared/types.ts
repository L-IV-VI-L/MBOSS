/** 与后端公开协议一致的类型；不描述密码哈希、认证版本或业务敏感模型。 */
export interface Identity { id: number; username: string; display_name: string; must_change_password: boolean }
export interface Account extends Identity { is_active: boolean; is_superuser: boolean; department_id: number | null; login_kind: 'NAMED' | 'MOBILE' }
export interface Page<T> { count: number; next: string | null; previous: string | null; results: T[] }
export interface Menu { code: string; name: string; path: string; parent: string | null; sort_order: number }
export interface Role { id: number; code: string; name: string; description: string; is_active: boolean; is_builtin: boolean; is_protected: boolean; managed?: boolean }
export interface Department { id: number; code: string; name: string; parent_id: number | null; is_active: boolean; sort_order: number }
export interface Module { code: string; name: string; enabled: boolean }
export interface Permission { code: string; resource: string; resource_name: string; module: string; module_name: string; kind: 'ACTION' | 'FIELD' | 'MENU'; key: string; name: string; is_sensitive: boolean; path: string; parent_id: number | null; sort_order: number; allowed_scopes?: string[]; allows_write: boolean; has_masker: boolean }
export interface FieldRule { code: string; read_state: 'HIDDEN' | 'MASKED' | 'PLAIN'; can_write: boolean }
export interface GrantRule { action: string; scope: string; departments: number[]; fields: FieldRule[] }
export interface Authorizations { menus: string[]; grants: GrantRule[] }
export interface Delegation { manager_role_id: number; target_role_id: number; can_assign: boolean; can_edit: boolean }
/** 受限读取的字段可被后端省略；不能把缺字段当成空值或默认启用。 */
export interface DelegatedRole { id: number; name?: string; description?: string; is_active?: boolean; editable_fields: string[]; can_assign: boolean; can_view_members: boolean }
export interface DelegatedMember { id: number; username?: string; display_name?: string; is_active?: boolean }
/** 字典可见字段由后端裁剪，缺失不表示默认值；能力只是交互提示。 */
export interface DictionaryRecord {
  id: number
  dictionary_id?: number
  code?: string
  name?: string
  description?: string
  sort_order?: number
  is_active?: boolean
  editable_fields: string[]
}

/** 审计不包含原始详情、关联账号或请求标识。 */
export interface AuditRecord {
  id: number
  created_at: string
  action?: string
  resource_code?: string
  target_id?: string
  actor_label?: string
}
/** 元信息字段可能被裁剪，内容权限与页面读取分开判定。 */
export interface PrivateFileRecord {
  id: number
  created_at: string
  filename?: string
  size_bytes?: number
  media_type?: string
  expires_at?: string
  can_download: boolean
  can_revoke: boolean
}
