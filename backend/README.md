# MBOSS 后端

当前通用认证、范围/字段策略、受限委派、受控批量和最小组织后端已通过虚构资源准入。人力资源、项目和财务已接入正式工作台，隔离业务预览继续用于验收。本机开发库和初始账号状态见[本地开发说明](../docs/local-development.md)。

响应、错误、分页和路由见[API 规范](../docs/api-conventions.md)；最新字典/审计验收见[BASE-09 实施记录](../docs/plans/dictionary-audit-implementation.md)。BASE-02/03 已完成，BASE-08 超级和普通委派页面已交付，完整业务导航随模块继续接入。

角色权限和模块接入遵守[权限契约 v1](../docs/authorization-contract.md)。通用服务与测试资源通过不替代真实业务、文件、任务的逐项准入；不能把模型校验当成后端授权。

## 启动与验证

从项目根目录启用开发工具并启动本机数据库后：

```powershell
cd E:\MBOSS
. .\scripts\dev.ps1
.\scripts\start-mysql.ps1
cd backend
python manage.py check
python manage.py check_database
python manage.py sync_modules
python ..\scripts\verify_models.py
python manage.py runserver 127.0.0.1:8000
```

浏览器访问 http://127.0.0.1:8000/api/infra/health/ ，返回 {"status":"ok"}。这是进程存活检查，不代表数据库或业务就绪；数据库通过 check_database 单独检查。

## 目录与边界

- config/settings/base.py：公共配置、MySQL 驱动参数、运行目录及可信模块声明路径。
- config/settings/dev.py：自动读取项目根目录 .env，进程环境变量优先。
- config/settings/prod.py：仅从服务进程环境读取配置，强制 DEBUG=False，要求明确主机、强密钥和绝对运行目录。
- config/urls.py：仅挂载各平台模块路由。
- apps/core/：Session、CSRF、认证版本、共享限流、本人改密及受保护账号控制面和维护命令。
- [apps/org/](apps/org/README.md)：最小部门模型、超级控制面 API 和改树服务，不维护员工任职历史。
- apps/rbac/：声明/同步、范围/字段/委派、受控批量及资源 API 基类和本人当前菜单。
- [apps/infra/](apps/infra/README.md) 提供公共 API 错误处理与分页、安全审计、字典、受控私有文件、健康检查和数据库检查。归档清理与后台任务按后续需求接入。
- [apps/finance/](apps/finance/README.md) 维护正式应收、截至日账龄及核销流水，财务预览使用已有到账和退款反馈。
- kit/：独立通用工具，目前为已交付的金额工具。

平台层不引用 HR 或项目模块。已启用 core.User、自定义身份后端、auth/contenttypes 及数据库 Session；不启用 Django Admin 或默认超级业务权限。core 应用顺序先于框架 auth，保证覆盖默认凭证命令。迁移测试使用独立临时 MySQL 库。

DRF 仅输出 JSON，业务 API 全局默认拒绝，即使已登录或为超级账号也不会自动放行。认证自助及受保护账号 API 是契约中明确例外；存活接口继续仅返回进程状态。

## 配置与运行数据

MBOSS_RUNTIME_ROOT 在开发环境默认指向根目录 var/，可设置绝对路径覆盖；生产环境必须显式设置。uploads、exports、logs、static 都由该目录派生。

开发日志写控制台；生产日志使用单进程有界文件轮转并省略任意消息/堆栈，安全审计仍在数据库。前端静态产物独立进入发布包 web/；私有文件存储于 uploads/private-files，不挂到公开路由，逻辑撤销不物理删除文件。

WSGI 和 ASGI 入口默认采用生产配置，manage.py 默认开发配置。正式部署需由 Windows 服务注入服务器自己的配置，不能复制本地凭证或直接用 runserver。

生产入口为发布包 deploy/serve.py，只监听回环、固定 HTTPS 上游语义并清除代理头；前置入口必须终止 HTTPS 并保留 Host。HSTS 当前仅 1 小时、不含子域/preload。已有[本机隔离部署流程](../docs/local-deployment.md)，正式 HTTPS 入口、服务身份/自启和服务器仍待验收。

## 模型验证

模型说明见[平台数据模型](../docs/platform-data-model.md)，统一授权边界见[BASE-07 实施记录](../docs/plans/authorization-implementation.md)。scripts/verify_models.py 只为核实过的本机随机测试库临时授权、迁移、测试及清理。最新完整 339 项通过，含 17 个自有模型结构、认证、统一策略/API、字典/审计、私有文件、生产配置/日志和多连接保护；加 --frontend 运行开发模式浏览器联验，--deployment --release 则验证生产发布包、HTTPS 和隔离恢复。虚构测试表不进入生产迁移，脚本只读取本地忽略目录维护凭证，不使用正式服务器凭证。

如果使用自行配置的测试库，应自行为测试账号准备独立库权限，再运行 manage.py test；不要授予生产库账号测试建库权限。

模型 clean()/full_clean() 不由普通 save()/bulk_create() 自动调用，直接 ORM 不自动取得控制锁。必须走已验证的账号、授权/委派、组织及受控写服务。User.has_perm 仍固定拒绝，业务统一调用 for_user/PolicyContext，不能改用默认 Django 权限。

## 目录声明与维护

`MBOSS_MODULE_DECLARATIONS` 默认声明 rbac、infra 共 2 个平台模块、5 个资源，不是三个业务系统。导入路径由代码管理，不接受请求参数，不在应用启动时写库。`python manage.py sync_modules` 默认只校验；维护人员核对目标及迁移后显式 --apply 才发布，新增模块关闭且无授权。

发布只维护目录和审计，不赋角色或启用模块。ResourceAPIView 显式接入当前策略，列表先范围后分页/受控查询、详情按范围定位、输出走 project、批量走 update_many。Field/Scope 不能跨资源或动作借权；独立私有文件已接入，真实业务导出和任务仍待需求及联验。

## 认证与受保护账号

认证 API 与首次交互顺序见[实施记录](../docs/plans/authentication-implementation.md)：取 CSRF、登录、重新取 CSRF，再执行退出/改密或账号管理。Session 固定八小时，首次或重置后必须改密；凭证及身份变更撤销旧版本，退出只撤当前会话。

初始化新环境前先核对迁移计划和目标库。应用迁移后显式同步目录以建立控制锁，再在支持隐藏输入的维护终端运行 `python manage.py bootstrap_admin --username <登录名>`。恢复既有超级账号需显式 `--recover`，不提升普通账号。命令不接受密码参数，不允许退化为可见输入。

账号身份/凭证控制面保持超级专用；普通角色成员/元信息通过 RBAC 受限服务，不能放开现有身份字段。本人菜单位于 `/api/rbac/menus/`，只返回有效显式导航。当前无公开注册、物理删除或真实工资接口。整体任务和验收状态见[开发进度](../docs/development-progress.md)。
