# MBOSS 后端

当前为 BASE-01 平台工程骨架，不包含 HR、项目业务、账号模型或数据库迁移。

## 启动与验证

从项目根目录启用开发工具并启动本机数据库后：

```powershell
cd E:\MBOSS
. .\scripts\dev.ps1
.\scripts\start-mysql.ps1
cd backend
python manage.py check
python manage.py check_database
python manage.py test kit apps.core.tests apps.infra.tests
python manage.py runserver 127.0.0.1:8000
```

浏览器访问 http://127.0.0.1:8000/api/infra/health/ ，返回 {"status":"ok"}。这是进程存活检查，不代表数据库或业务就绪；数据库通过 check_database 单独检查。

## 目录与边界

- config/settings/base.py：公共配置、MySQL 驱动参数和运行目录。
- config/settings/dev.py：自动读取项目根目录 .env，进程环境变量优先。
- config/settings/prod.py：仅从服务进程环境读取配置，强制 DEBUG=False，要求明确主机、强密钥和绝对运行目录。
- config/urls.py：仅挂载各平台模块路由。
- apps/core/：账号与认证，当前包含配置隔离测试，认证功能后续实现。
- apps/org/：组织公共能力，当前为空服务入口。
- apps/rbac/：角色权限与模块接入，当前为空服务入口。
- apps/infra/：基础设施、最小健康接口及只读数据库检查命令。
- kit/：独立通用工具，目前为已交付的金额工具。

平台层不引用 HR 或项目模块。用户模型需在 BASE-04 首次迁移前确定，当前未启用 django.contrib.auth、admin 或 sessions，未创建默认用户表；请勿提前执行 migrate 来绕过模型设计。

DRF 当前默认拒绝未认证访问，认证后端尚未启用；存活接口使用独立的只读 Django 视图，不代表其他 API 开放。

## 配置与运行数据

MBOSS_RUNTIME_ROOT 在开发环境默认指向根目录 var/，可设置绝对路径覆盖；生产环境必须显式设置。uploads、exports、logs、static 都由该目录派生。

当前日志写控制台，文件日志轮转、上传/下载鉴权及前端静态产物发布将在后续任务实现。未将 uploads 自动挂到公开路由。

WSGI 和 ASGI 入口默认采用生产配置，manage.py 默认开发配置。正式部署需由 Windows 服务注入服务器自己的配置，不能复制本地凭证或直接用 runserver。

生产 HTTPS 终止方式、代理信任、HSTS 和服务自启还需在 BASE-11 确定；本骨架不代表已完成正式部署安全验收。
