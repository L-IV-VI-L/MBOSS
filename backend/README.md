# MBOSS 后端

当前通用认证、范围/字段策略、受限委派、受控批量和最小组织后端已通过虚构资源准入，下一步接公共 API 规范与受保护管理接口，再接最小前端。开发库尚未迁移，真实账号及三个业务系统未创建或实施。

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
- apps/org/：最小部门模型与超级控制面改树服务，不维护员工任职历史。
- apps/rbac/：声明/同步、范围/字段/委派、受控批量及资源 API 基类和本人当前菜单。
- apps/infra/：目录、身份、授权/受控写及敏感访问最小审计，健康接口与数据库检查；完整审计查询/保留待实现。
- kit/：独立通用工具，目前为已交付的金额工具。

平台层不引用 HR 或项目模块。已启用 core.User、自定义身份后端、auth/contenttypes 及数据库 Session；不启用 Django Admin 或默认超级业务权限。core 应用顺序先于框架 auth，保证覆盖默认凭证命令。迁移仅在独立临时 MySQL 测试库验证，开发库落表另行安排。

DRF 仅输出 JSON，业务 API 全局默认拒绝，即使已登录或为超级账号也不会自动放行。认证自助及受保护账号 API 是契约中明确例外；存活接口继续仅返回进程状态。

## 配置与运行数据

MBOSS_RUNTIME_ROOT 在开发环境默认指向根目录 var/，可设置绝对路径覆盖；生产环境必须显式设置。uploads、exports、logs、static 都由该目录派生。

当前日志写控制台，文件日志轮转、上传/下载鉴权及前端静态产物发布将在后续任务实现。未将 uploads 自动挂到公开路由。

WSGI 和 ASGI 入口默认采用生产配置，manage.py 默认开发配置。正式部署需由 Windows 服务注入服务器自己的配置，不能复制本地凭证或直接用 runserver。

生产 HTTPS 终止方式、代理信任、HSTS 和服务自启还需在 BASE-11 确定；本骨架不代表已完成正式部署安全验收。

## 模型验证

模型说明见[平台数据模型](../docs/platform-data-model.md)，最新边界见[BASE-07 实施记录](../docs/plans/authorization-implementation.md)。scripts/verify_models.py 只为校验过的本机随机测试库临时授权、迁移、测试及清理。最新完整 229 项通过，含 14 个自有模型、认证、统一策略/API、委派及多连接改树/撤权写入保护。虚构 auth_test_record 表仅在测试库创建/清理，不进入生产迁移。脚本只读取本地忽略目录的维护凭证，不使用正式服务器凭证。

如果使用自行配置的测试库，应自行为测试账号准备独立库权限，再运行 manage.py test；不要授予生产库账号测试建库权限。

模型 clean()/full_clean() 不由普通 save()/bulk_create() 自动调用，直接 ORM 不自动取得控制锁。必须走已验证的账号、授权/委派、组织及受控写服务。User.has_perm 仍固定拒绝，业务统一调用 for_user/PolicyContext，不能改用默认 Django 权限。

## 目录声明与维护

`MBOSS_MODULE_DECLARATIONS` 默认仅声明 1 个 rbac 平台模块、1 个角色管理资源，不是三个业务系统。导入路径由代码管理，不接受请求参数，不在应用启动时写库。`python manage.py sync_modules` 默认只校验，零数据库查询已验证；维护人员核对目标及迁移后显式 --apply 才发布，本轮未在开发库执行。

发布只维护目录和审计，不赋角色或启用模块。ResourceAPIView 显式接入当前策略，列表先范围后分页/受控查询、详情按范围定位、输出走 project、批量走 update_many。Field/Scope 不能跨资源或动作借权，真实文件和任务仍需 BASE-10 联验。

## 认证与受保护账号

认证 API 与首次交互顺序见[实施记录](../docs/plans/authentication-implementation.md)：取 CSRF、登录、重新取 CSRF，再执行退出/改密或账号管理。Session 固定八小时，首次或重置后必须改密；凭证及身份变更撤销旧版本，退出只撤当前会话。

本轮未在开发库迁移、发布目录或创建真实管理员。后续初始化前先核对迁移计划及目标库，按受控流程迁移，再显式同步目录以建立控制锁；随后在支持隐藏输入的维护终端运行 `python manage.py bootstrap_admin --username <登录名>`。恢复既有超级账号需显式 `--recover`，不提升普通账号。命令不接受密码参数，不允许退化为可见输入。

账号身份/凭证控制面保持超级专用；普通角色成员/元信息通过 RBAC 受限服务，不能放开现有身份字段。本人菜单位于 `/api/rbac/menus/`，只返回有效显式导航。当前无公开注册、物理删除或真实工资接口；前端和正式部署尚未验收。
