# MBOSS 后端

当前包含 BASE-01 工程骨架及 BASE-04 平台模型与初始迁移草案；不包含 HR 或项目业务。开发库尚未应用迁移。

## 启动与验证

从项目根目录启用开发工具并启动本机数据库后：

```powershell
cd E:\MBOSS
. .\scripts\dev.ps1
.\scripts\start-mysql.ps1
cd backend
python manage.py check
python manage.py check_database
python ..\scripts\verify_models.py
python manage.py runserver 127.0.0.1:8000
```

浏览器访问 http://127.0.0.1:8000/api/infra/health/ ，返回 {"status":"ok"}。这是进程存活检查，不代表数据库或业务就绪；数据库通过 check_database 单独检查。

## 目录与边界

- config/settings/base.py：公共配置、MySQL 驱动参数和运行目录。
- config/settings/dev.py：自动读取项目根目录 .env，进程环境变量优先。
- config/settings/prod.py：仅从服务进程环境读取配置，强制 DEBUG=False，要求明确主机、强密钥和绝对运行目录。
- config/urls.py：仅挂载各平台模块路由。
- apps/core/：账号与认证，当前包含配置隔离测试，认证功能后续实现。
- apps/org/：组织公共能力，已有模型草案，服务入口待实现。
- apps/rbac/：角色权限与模块接入，已有模型草案，服务入口待实现。
- apps/infra/：基础设施、最小健康接口及只读数据库检查命令。
- kit/：独立通用工具，目前为已交付的金额工具。

平台层不引用 HR 或项目模块。已配置自定义 AUTH_USER_MODEL=core.User，并启用 Django auth/contenttypes 的框架模型；未启用 Admin、Session 或认证后端。迁移草案仅在独立临时 MySQL 测试库验证；开发库不执行 migrate，待模型方案定稿后再落库。

DRF 当前默认拒绝未认证访问，认证后端尚未启用；存活接口使用独立的只读 Django 视图，不代表其他 API 开放。

## 配置与运行数据

MBOSS_RUNTIME_ROOT 在开发环境默认指向根目录 var/，可设置绝对路径覆盖；生产环境必须显式设置。uploads、exports、logs、static 都由该目录派生。

当前日志写控制台，文件日志轮转、上传/下载鉴权及前端静态产物发布将在后续任务实现。未将 uploads 自动挂到公开路由。

WSGI 和 ASGI 入口默认采用生产配置，manage.py 默认开发配置。正式部署需由 Windows 服务注入服务器自己的配置，不能复制本地凭证或直接用 runserver。

生产 HTTPS 终止方式、代理信任、HSTS 和服务自启还需在 BASE-11 确定；本骨架不代表已完成正式部署安全验收。

## 模型验证

模型说明与 ER 图见 ../docs/platform-data-model.md。scripts/verify_models.py 仅用于当前本机独立开发实例：校验数据目录，临时授予随机测试库权限，运行迁移和 58 项测试，然后清理临时库及授权。它读取忽略目录 var/mysql/admin.json 中的本地管理凭证，不使用正式服务器凭证。

如果使用自行配置的测试库，应自行为测试账号准备独立库权限，再运行 manage.py test；不要授予生产库账号测试建库权限。

模型 clean()/full_clean() 不会由普通 save()/bulk_create() 自动调用，跨表约束、受保护角色检查和最后一个超级管理员保护必须由后续事务服务统一执行。User.has_perm 当前固定拒绝，不能视为已经实现 RBAC。
