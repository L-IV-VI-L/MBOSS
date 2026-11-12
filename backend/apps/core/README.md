# 账号与身份

自定义账号、数据库 Session、认证版本、登录限流及受保护账号控制面；不维护员工花名册或替代业务授权。

## 内容与使用

- models.py：User 与新增 LoginBucket；后者只存 HMAC 标识和窗口计数，不存原始登录输入。
- authentication.py：只验证身份的后端及 Session/CSRF 认证器，不使用默认超级业务权限。
- middleware.py：当前账号版本与八小时绝对期限检查。
- permissions.py：未接入业务 API 默认拒绝，受保护控制面要求已改密超级身份。
- apps.py：Django 应用配置。
- migrations/：数据库结构迁移。
- [services/](services/README.md)：会话、凭证和保护账号事务服务，先取得统一控制锁再重查身份。
- [api/](api/README.md)：明确的认证例外及受保护身份控制面，无公开注册。
- [management/](management/README.md)：可信主机进程初始化/恢复，覆盖框架默认凭证命令。
- tests/：本应用测试。

身份决策见[BASE-06 实施记录](../../../docs/plans/authentication-implementation.md)，统一策略与委派的验收证据见[BASE-07](../../../docs/plans/authorization-implementation.md)。本机开发库及初始账号状态见[本地开发说明](../../../docs/local-development.md)。本身份控制面限超级身份使用，新业务接口必须显式接入平台策略。
