# 分环境设置

base.py 保存公共设置；dev.py 加载本地开发配置；prod.py 执行生产配置校验。

## 内容与使用

- __init__.py：Python 包标记。
- base.py 的 `MBOSS_MODULE_DECLARATIONS`：可信 ModuleSpec 导入路径 tuple，默认仅声明 rbac 平台模块的角色管理资源，未注册三个业务系统。路径由项目代码维护，不接受请求参数，应用启动不自动写库；目录命令默认只校验。
- base.py：启用数据库 Session、固定八小时、HttpOnly/SameSite、CSRF、密码校验和自定义身份后端；业务接口默认拒绝。core 排在框架 auth 前以覆盖默认凭证命令，不能随意调整顺序。写服务自管 durable 事务，不启用 ATOMIC_REQUESTS。
- prod.py：Cookie 强制 Secure，部署须提供 HTTPS；代理信任和单点登录仍单独设计。

manage.py 默认使用开发设置，WSGI/ASGI 默认使用生产设置。修改配置时同时考虑环境隔离及凭证保护。
