# 分环境设置

base.py 保存公共设置；dev.py 加载本地开发配置；prod.py 执行生产配置校验。

## 内容与使用

- __init__.py：Python 包标记。
- base.py 的 `MBOSS_MODULE_DECLARATIONS`：可信 ModuleSpec 导入路径 tuple，声明 rbac 角色/成员管理与 infra 字典/审计资源，未注册三个业务系统。路径由项目代码维护，不接受请求参数，应用启动不自动写库；目录命令默认只校验，新增模块默认关闭且无授权。
- base.py：启用数据库 Session、固定八小时、HttpOnly/SameSite、CSRF、密码校验和自定义身份后端；业务接口默认拒绝。core 排在框架 auth 前以覆盖默认凭证命令，不能随意调整顺序。写服务自管 durable 事务，不启用 ATOMIC_REQUESTS。
- prod.py：Cookie 强制 Secure、SSL redirect、1 小时 HSTS；不启用子域和 preload，不信任代理头。生产入口 deploy/serve.py 只接受回环 HTTPS 前置服务，准备独立运行根后启动；日志采用单进程有界轮转，正式代理/服务身份及单点登录仍单独验收。
- base.py：最外层 APIResponseMiddleware 将 API 错误统一为安全 JSON，包含 CSRF 和开发调试路由失败；DRF 使用公共异常处理和分页配置。业务 APIView 仍须显式调用分页并先完成授权，设置分页类不自动完成权限检查。

manage.py 默认使用开发设置，WSGI/ASGI 默认使用生产设置。修改配置时同时考虑环境隔离及凭证保护。

base.py 的 MBOSS_PRIVATE_FILE_ROOT 固定在 MEDIA_ROOT/private-files，MBOSS_FILE_MAX_BYTES 为 10 MiB，MBOSS_FILE_TTL_SECONDS 为 7 天；它们是当前文件契约的一部分，不能仅改配置绕过接口及测试约定。文件根必须位于 MBOSS_RUNTIME_ROOT 内且不经过链接，部署账号须独占写权限；目录不对外静态映射。infra 声明已包含独立 file 资源。
