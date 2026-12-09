# 本机部署与恢复演练

Windows Server 原生部署准备见[操作手册](windows-server-native-deployment.md)。本文仍只描述本机隔离演练，不能据此认为 IIS、系统服务、正式证书或服务器恢复流程已验收。

更新：2026-11-09。用户明确“先验证本机”。本流程只使用已核实的 127.0.0.1:3307 本机 MySQL、随机库、临时账号/文件和回环端口，不安装 IIS，不操作开发库业务表，不注册系统服务。

在新电脑安装正式版本请使用[原生与 Docker 部署指南](deploy-on-another-computer.md)。本文用于隔离演练。

## 发布包

在仓库根目录运行，目标必须是一个不存在的新目录：

```powershell
& backend/.venv/Scripts/python.exe deploy/release.py --output E:\MBOSS\.cache\releases\local-rehearsal
& backend/.venv/Scripts/python.exe deploy/release.py --verify E:\MBOSS\.cache\releases\local-rehearsal
```

release.py 使用项目锁定 Node 24.22.2，先进行类型检查和生产构建。包内 backend/ 为后端代码/迁移和依赖锁，deploy/ 为维护工具，web/ 为前端公开产物，frontend/ 仅保留依赖声明与锁定证据，manifest.json 记录文件摘要。运行时、虚拟环境、node_modules、测试与本地配置不进入包。SHA-256 清单用于检测传输/修改错误，不代表发布者签名或源码安全认证。

发布后不原地修改文件；切换使用另一份完整包。包内仅 web/ 可以作为静态站点根，不能把整个发布包设为公开目录。前端入口页不缓存，带内容哈希的 assets 可长期缓存；/api/ 转发至本机 Waitress，所有用户文件仅经授权 API 下载。SPA 路由回退不能覆盖 /api/ 错误或公开任意磁盘路径。

## 本人 GSV 截图识别

提供识别的 Windows 宿主需可运行内置 Windows PowerShell 5.1，服务账号须能访问系统简体中文 OCR 语言包。发布清单包含 `backend/apps/pm/services/gsv_ocr_engine.ps1`。上传沿用 Web 服务的临时缓冲，本机识别进程通过标准输入读图。预识别产生的图片和全文不会作为业务记录保存。每个 Web 进程最多同时识别两张图，单次超时 15 秒。引擎不可用时，登记页会提示重试或手动填写。员工提交、截图留存及部门复核仍可办理。

## 一条命令验证本机

```powershell
& backend/.venv/Scripts/python.exe scripts/verify_models.py --deployment --release E:\MBOSS\.cache\releases\local-rehearsal
```

要求项目依赖、Node、MySQL 8.4.13 和本机 Edge 已准备好。脚本先核对本机 MySQL datadir，建立随机测试库并执行迁移/虚构授权夹具，然后从发布包启动 config.settings.prod 的 Waitress。当前宿主 Python 虚拟环境复用锁定安装，不复制虚拟环境；启动逐个核对锁文件版本。

测试 HTTPS 前置器仅监听回环，用一次性自签证书提供同源 web/API；它位于测试目录，不会进入发布包，也不是生产 HTTP 服务方案。临时证书不加入系统信任库：Python 探针显式信任该证书，Edge 仅在该隔离模式及回环 HTTPS 地址下忽略证书错误。不能把此开关推广到正式环境。

演练包括真实登录、Secure/HttpOnly Cookie、管理/委派/字典/审计/文件流程、静态目录拒绝、Waitress 正文限额、服务运行时拒绝备份；随后停止本次进程，生成数据库与文件快照，恢复到新的随机库/私有根，再从同一发布包启动并验证账号登录和文件下载字节。恢复账号只拥有新恢复库的权限。退出时回收临时证书/凭证、运行目录、恢复库及专用账号、原测试库及临时授权；正常使用脚本完成清理，不强制结束父进程。

## 生产入口边界

生产入口为包内 deploy/serve.py，--check 只做配置/迁移检查并准备 logs、tmp、uploads/private-files、exports 目录，不迁移数据库、不同步权限目录或创建账号。真实服务使用相同检查并持有 service.lock；操作系统释放进程句柄时释放租约，不按文件是否存在猜服务存活。单运行目录只允许一个进程；同一进程内使用 4 个线程。

凭证由受保护的服务进程环境提供：DJANGO_SECRET_KEY、DJANGO_ALLOWED_HOSTS、DB_NAME、DB_USER、DB_PASSWORD、DB_HOST、DB_PORT、MBOSS_RUNTIME_ROOT。生产不会读取仓库 .env；运行根必须是独立绝对路径，不能与发布目录重叠，不能经过符号链接或目录联接。不要把真实值写进命令历史、示例文档、清单或 Git。

Waitress 固定 127.0.0.1、10 MiB 正文、16 KiB 请求头、32 个连接、60 秒通道超时，临时缓冲归入运行根 tmp。固定 url_scheme=https，清除 Forwarded/X-Forwarded-*，不使用任意客户端代理头建立信任。**前置入口必须只把 HTTPS 请求转发到该端口并保留 Host；HTTP 应在前置入口重定向，不能直通这个固定 HTTPS 语义的进程。** 回环接口和运行目录依赖受信本机账号边界；域名、防火墙、ACL 和外部代理另行验收。参数依据 [Waitress 3.0.2 官方说明](https://docs.pylonsproject.org/projects/waitress/en/stable/arguments.html)。

生产强制 Secure Cookie、SSL redirect、nosniff 和 1 小时 HSTS。子域策略和 preload 尚未确认，因此保留 security.W005/W021 提示，不开启全局忽略；其他部署检查警告/错误阻止启动。迁移状态须干净。检查依据 [Django 5.2 部署清单](https://docs.djangoproject.com/en/5.2/howto/deployment/checklist/)，不能把本机探针通过当成正式域名证书或 IIS 验收。

## 日志与维护

生产 application.log 每份 5 MiB，保留 5 份轮转副本，限定单服务进程。运维日志只输出时间、级别、记录器名和异常类型，不输出请求内容、任意消息参数或异常堆栈；可定位故障类别，但不能据此还原业务内容。安全审计仍在数据库，不因日志轮转被删除。

备份必须关闭所有业务进程和维护写入者，再取得与服务相同的运行租约。只关前端或停止接收新连接不足以保证备份一致。mysqldump 使用 --single-transaction、--no-tablespaces、--set-gtid-purged=OFF，不生成 CREATE DATABASE/USE，也不生成 DROP TABLE；同时复制全部现存私有文件，包括逻辑撤销和过期文件。选项依据 [MySQL 8.4 单库 SQL 备份说明](https://dev.mysql.com/doc/refman/8.4/en/mysqldump-sql-format.html)和 [mysqldump 参数](https://dev.mysql.com/doc/refman/8.4/en/mysqldump.html)。

快照不含服务器密钥、环境配置、日志、临时缓冲和尚未使用的 exports；这些需分别制定保管策略。当前仅支持平台的普通表及私有文件；后续引入视图、存储程序、任务结果或其他上传类型时，必须同步扩展并复验备份范围。快照内 SQL 和摘要均来自可信本机导出，不接收上传的任意 SQL；摘要不能防止恶意者同时改写 SQL 和清单。

恢复演练从空库和新目录开始，验证文件与数据库的存储键、大小、摘要对应及真实授权下载；生产密钥由受保护配置保持一致。脚本没有覆盖生产/开发库的开关。正式恢复、发布回退与迁移回退必须先评估 schema 兼容性，不能只切旧代码或反向迁移后继续使用新数据。

## 当前未验收

公司服务器环境、IIS/ARR 或其他正式 TLS 入口、域名证书、服务身份 ACL、Windows 服务安装/自启、跨机器或异地备份、加密保管、自动调度、容量/并发压测、正式恢复 RPO/RTO、审计与文件物理清理。开发库保持未初始化状态；本轮无需这些信息即可完成本机隔离验证。
