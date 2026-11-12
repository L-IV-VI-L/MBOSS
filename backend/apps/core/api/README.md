# 认证与账号控制面

- serializers.py：输入白名单和最小身份输出，拒绝未知字段，不返回密码、哈希或认证版本。
- views.py：CSRF、登录、退出、本人身份及改密，已改密超级账号的账户控制面；调用 services 完成事务与保护检查。
- urls.py：只挂载明确的认证与账号入口，无公开注册或物理删除。
- GET auth/capabilities/：返回本人当前 platform_control 布尔值供前端显示控制面入口，未完成改密时为 false，不提供业务或角色快照。

账号列表复用基础设施公共分页，错误响应统一为 code/detail；成功身份响应保持兼容。分页上限和兼容性说明见[API 规范](../../../../docs/api-conventions.md)。

认证例外和信任边界见[权限契约](../../../../docs/authorization-contract.md)及[实施记录](../../../../docs/plans/authentication-implementation.md)。业务 API 须显式接入统一策略，不能把登录当作业务授权。所有不安全方法都需要 CSRF；本身份控制面保持超级账号专用，普通角色成员/元信息只能走 RBAC 受限服务，不能放开身份/凭证字段。
