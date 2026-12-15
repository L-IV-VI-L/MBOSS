# Windows Server 原生部署操作手册

更新：2026-12-09。部署根目录按 `E:\MBOSS` 编写，适用于 Windows Server 上的非容器部署。本文按当前仓库的发布包和生产启动器整理，供实施和验收使用。

> **状态：部署手册草案，尚未完成正式服务器验收。** 仓库已有生产发布包、Waitress 启动预检和本机 Windows 隔离演练；本项目尚未在 Windows Server 上验证 IIS/ARR、Windows 服务自启、正式证书、服务器 ACL、异机备份和生产恢复。不要把下面的准备步骤当成已上线或已验收。

Windows 本机的 Caddy 原生安装已实际验证新库初始化、可信 HTTPS 登录、首次改密和服务重启。跨机步骤与 Linux 容器验收见[双部署指南](deploy-on-another-computer.md)。

本机隔离演练步骤见[本机部署与恢复演练](local-deployment.md)；开发机的 Python、Node 与锁文件基线见[本地开发说明](local-development.md)和[开发基线](development-baseline.md)。

## 1. 运行结构

```mermaid
flowchart LR
  U[员工浏览器] -->|HTTPS 443| IIS[IIS 静态站点与 TLS]
  IIS -->|web/ 静态文件| U
  IIS -->|仅 /api/ 代理| W[Waitress 127.0.0.1:8001]
  W --> DB[(MySQL 8.4.x 私网或本机)]
  W --> RT[E:\\MBOSS\\shared\\runtime]
```

建议服务器目录：

```text
E:\MBOSS\
├─ releases\<版本或提交号>\       # 完整发布包，只读，不放运行数据
└─ shared\
   ├─ venvs\<版本或提交号>\        # 与发布版本对应的 Python 环境
   └─ runtime\                     # MBOSS_RUNTIME_ROOT，服务可写
      ├─ logs\
      ├─ tmp\
      ├─ uploads\private-files\
      └─ exports\
```

Waitress 只监听 `127.0.0.1:8001`，不直接供局域网或公网访问。员工只访问 IIS 的 HTTPS 域名。MySQL 使用本机或受控私网地址，不对公网开放。IIS 托管发布包内的 `web\`，并将 `/api/` 请求转发给 Waitress。

`MBOSS_RUNTIME_ROOT` 必须指向 `E:\MBOSS\shared\runtime` 这样的独立绝对路径，不能与发布目录重叠，也不能经过符号链接或目录联接。不要把本机 `var\mysql`、`var\`、`.env` 或本地管理员凭证复制到服务器。

## 2. 已知基线和上线前确认

| 项目 | 当前依据 | 服务器上线前要做的事 |
| --- | --- | --- |
| Windows Server | 仓库只记录 Windows 本机演练；服务器版本尚未认证 | 明确版本、版本类型、补丁、桌面体验和服务账户策略，再做独立验收 |
| Python | 64 位 Python 3.13.x；启动器检查 3.13 系列 | 服务器安装受控的 3.13.x，并按发布锁安装依赖 |
| MySQL | 开发基线为 8.4.x；本机隔离演练使用 8.4.13 | 确认目标版本、字符集、网络策略、账号权限、备份方式 |
| 前端构建 | Node 24.22.2 / npm 11.19.1；仅构建机需要 Node | 构建机按锁安装依赖。生产服务器不需要 Node 或 `node_modules` |
| Web 入口 | Waitress 固定 HTTPS 语义，只监听回环 | 选 IIS+ARR/URL Rewrite 或经批准的同类入口，验证 TLS、Host 保留和 `/api/` 转发 |
| 进程托管 | `deploy/serve.py` 不注册 Windows 服务 | 选定能安全注入环境变量、自动启动、停止和异常恢复的服务托管方式 |
| 文件和数据库备份 | 本机快照演练已通过；正式服务器恢复未验收 | 先定义数据库与私有文件的成对备份、异机加密保管、保留周期和恢复演练 |
| 截图 OCR | 使用 Windows 本机简体中文 OCR | 确认所选 Windows Server 可用中文 OCR，并确认服务账户可访问语言资源 |

在 Windows 电脑使用 Caddy 原生运行或改用 Linux 容器，请参阅[双部署安装指南](deploy-on-another-computer.md)。仓库提供 Dockerfile、Compose 和 HTTPS 入口。

## 3. 构建和传送发布包

发布包必须从可信 Windows 构建机上的仓库根目录生成。当前 `deploy/release.py` 使用 PATH 中的 Node 24.22.2，优先选择仓库内固定位置的 Node：`<仓库>\.tools\node-v24.22.2-win-x64\node.exe`，并要求已按锁准备 `frontend\node_modules`。这一步不在生产服务器上做。

构建机按[本地开发说明](local-development.md)安装工具，并在 `frontend\` 执行 `npm ci` 准备锁定依赖。发布脚本会运行 Vue 类型检查和 Vite 生产构建，再打包。

以下示例假设构建机仓库在 `E:\MBOSS`；`$Package` 必须是一个尚不存在的目录：

```powershell
$Repo = 'E:\MBOSS'
$Commit = (git -C $Repo rev-parse --short HEAD).Trim()
$BuildId = "$(Get-Date -Format 'yyyyMMdd-HHmmss')-$Commit"
$Package = "E:\MBOSS\.cache\releases\$BuildId"

& "$Repo\backend\.venv\Scripts\python.exe" "$Repo\deploy\release.py" --output $Package
& "$Repo\backend\.venv\Scripts\python.exe" "$Repo\deploy\release.py" --verify $Package
```

记录 Git 提交号、构建时间和 `manifest.json`。SHA-256 清单用于发现传送或文件被改动，不是代码签名。通过经过批准的文件传输方式将包复制到服务器的 `E:\MBOSS\releases\<版本或提交号>`，在服务器再次运行发布清单校验。发布目录一经部署不原地修改；升级时另建新版本目录。

发布包包含 `backend\`、`deploy\`、锁文件和 `web\` 前端产物；不包含虚拟环境、依赖安装目录、测试、运行时配置、日志、密钥或上传文件。前端站点根目录只设为版本目录下的 `web\`，不能公开整个发布包。

## 4. 服务器目录、账号和网络

1. 由服务器管理员创建 `E:\MBOSS\releases`、`E:\MBOSS\shared\venvs` 和 `E:\MBOSS\shared\runtime`。确保目录不经过 junction 或 symlink。
2. 为应用建立低权限 Windows 服务身份。该身份只需读取当前发布目录和对应虚拟环境；只对 `shared\runtime` 下的运行目录有写权限。发布账号、备份账号和服务账号分开管理。正式 ACL 需由服务器管理员核验。
3. 为应用建立专用 MySQL 数据库和应用账号，不使用 MySQL 管理员账号，不复用 `mboss_dev`。迁移维护使用单独授权的维护身份；上线前由 DBA 按实际命令核定最小权限。数据库仅允许应用主机或受控维护网段连接。
4. 防火墙只开放批准的 HTTPS 入口和管理通道；Waitress `8001` 仅回环可达，MySQL 端口不对公网开放。
5. 确定正式域名、HTTPS 证书续期负责人、IIS 站点身份、日志留存和监控告警。不要使用本机演练的自签证书或关闭浏览器证书检查。

Microsoft 文档给出的 IIS 安装入口是 `Install-WindowsFeature -Name Web-Server -IncludeManagementTools`；ARR 反向代理需要 IIS URL Rewrite 与 ARR 配套配置。安装前先确认目标 Server 版本、组件来源和安全更新策略，再按微软的 [IIS 安装说明](https://learn.microsoft.com/en-us/windows-server/networking/core-network-guide/cncg/server-certs/install-the-web-server-web1)、[ARR 安装说明](https://learn.microsoft.com/en-us/iis/extensions/installing-application-request-routing-arr/install-application-request-routing) 和 [ARR 反向代理配置说明](https://learn.microsoft.com/en-us/iis/extensions/url-rewrite-module/reverse-proxy-with-url-rewrite-v2-and-application-request-routing)实施。仓库没有已验收的 IIS 配置文件。

## 5. Python 环境和生产配置

每个发布版本使用独立虚拟环境，避免依赖升级覆盖当前运行版本。以 Python 3.13 为例，先为服务器准备受控 Python 和安装工具，再按当前包内锁文件安装：

```powershell
$Release = 'E:\MBOSS\releases\<版本或提交号>'
$Venv = 'E:\MBOSS\shared\venvs\<版本或提交号>'

py -3.13 -m venv $Venv
& "$Venv\Scripts\python.exe" -m pip install --require-hashes --no-input -r "$Release\backend\requirements.lock.txt"
```

正式安装前须确认服务器上所有锁定依赖均能从批准的软件源取得适用于 Windows x64 / Python 3.13 的 wheel。依赖安装失败时停止发布，不临时升级或改写锁文件。Python 补丁版本和依赖安装工具的企业基线也要记录。

生产进程从受保护的进程环境读取配置，不读仓库 `.env`。至少配置：

- `DJANGO_SECRET_KEY`：长度至少 50 的强随机值。
- `DJANGO_ALLOWED_HOSTS`：正式域名的明确列表，不可用 `*`。
- `DB_NAME`、`DB_USER`、`DB_PASSWORD`、`DB_HOST`、`DB_PORT`：正式专用数据库连接。
- `MBOSS_RUNTIME_ROOT`：例如 `E:\MBOSS\shared\runtime`。
- `MBOSS_PAYROLL_ACTIVE_KEY`、`MBOSS_PAYROLL_KEYS`：工资等加密数据的活动版本和版本密钥映射。
- `MBOSS_HR_IDENTITY_LOOKUP_KEY`：身份证件查重使用的独立密钥。

密钥在首次写入相关数据前配置，并纳入受限、加密、异机备份。恢复旧数据时必须保留对应版本密钥；换 key 需要单独迁移计划。不要把真实值写入 `.env`、命令行参数、PowerShell 历史、服务安装脚本、部署包或 Git。可使用包内 `deploy/configure.py` 和 `deploy/native.py --config` 显式载入受保护配置。部署时落实目录 ACL，见[跨机安装指引](deploy-on-another-computer.md)。

## 6. 首次初始化正式数据库

以下命令只允许在确认过的目标数据库执行。先确认当前构建号、主机、数据库名和环境变量，再做写入操作。管理终端须通过已批准的受保护配置方式取得 `DB_*`、`DJANGO_SECRET_KEY`、运行目录及加密密钥等变量；仅设置 `DJANGO_SETTINGS_MODULE` 不足以连接数据库。`manage.py` 命令必须显式使用生产设置：

```powershell
$Release = 'E:\MBOSS\releases\<版本或提交号>'
$Python = 'E:\MBOSS\shared\venvs\<版本或提交号>\Scripts\python.exe'
$env:DJANGO_SETTINGS_MODULE = 'config.settings.prod'

& $Python "$Release\backend\manage.py" check --deploy
& $Python "$Release\backend\manage.py" migrate --plan
```

确认目标是新的正式空库、`check --deploy` 无阻断问题、迁移计划与本次发布相符后，才执行迁移：

```powershell
& $Python "$Release\backend\manage.py" migrate --noinput
& $Python "$Release\backend\manage.py" sync_modules
& $Python "$Release\backend\manage.py" sync_modules --apply
& $Python "$Release\backend\manage.py" publish_workbench --apply --enable
& $Python "$Release\backend\manage.py" sync_job_roles
& $Python "$Release\backend\manage.py" sync_job_roles --apply
& $Python "$Release\backend\manage.py" sync_job_roles
```

`sync_modules` 首次只验证声明，带 `--apply` 才写入权限目录。`publish_workbench --apply --enable` 会发布工作台受保护角色并显式启用业务模块与审计模块。它们不会代替数据库迁移。

逐条检查返回值，任一命令出错就停止。新库首次安装[十二个内置角色](plans/account-role-presets.md)时，三条 `sync_job_roles` 命令依次预检、补缺和复查。复查应显示「待新增 0，已一致 12，分配账号 0」。账号与员工绑定单独办理。已有账套升级按第 9 节执行。

在支持隐藏输入的受信维护终端中创建首次超级账号：

```powershell
& $Python "$Release\backend\manage.py" bootstrap_admin --username <登录名>
```

命令会交互输入两次密码，不接受密码参数。首次登录必须修改密码。随后由管理员建立实际员工账号、角色、模块和数据范围。不要运行普通 `createsuperuser`，也不要直接修改账号或 RBAC 数据表。

日常启动不会迁移数据库、同步权限目录或创建账号。后续升级须先备份并复核 `migrate --plan`，再由维护流程执行迁移。

## 7. 启动 Waitress 并配置 IIS

### Waitress

先由服务身份的受保护配置提供生产环境变量，再执行无监听预检：

```powershell
$Release = 'E:\MBOSS\releases\<版本或提交号>'
$Python = 'E:\MBOSS\shared\venvs\<版本或提交号>\Scripts\python.exe'
& $Python "$Release\deploy\serve.py" --check --port 8001
```

预检核对发布清单、Python/依赖版本、生产设置和迁移状态，并准备运行目录。预检通过后，由选定的 Windows 服务托管器执行同一 Python 与发布包的 `deploy\serve.py --port 8001`。托管器负责启动、自启、停止、故障恢复和安全注入配置；`serve.py` 本身不注册 Windows 服务。服务身份必须能读取所选版本并写入运行目录。一次只启动一个使用该运行目录的进程。

Waitress 限制请求体 10 MiB、请求头 16 KiB、连接数 32、通道超时 60 秒。运行日志位于 runtime `logs\`。部署托管器后需实测 Windows 重启、自启、手动停止、异常退出恢复和日志轮转；本机演练不能替代这些验收。

### IIS / TLS 前置入口

1. IIS HTTPS 站点绑定正式域名和有效证书；HTTP 入口只重定向到 HTTPS。
2. 站点物理路径指向当前版本的 `E:\MBOSS\releases\<版本或提交号>\web`。仅提供该静态目录，不启用目录浏览；前端刷新路由回退到 `index.html`。
3. 配置精确 `/api/` 反向代理到 `http://127.0.0.1:8001`。API 规则优先于前端路由回退；后端 API 的 404/错误不得返回前端 `index.html`。
4. 转发时保留外部 Host，只有 IIS 能访问回环端口。此启动器固定按 HTTPS 解释请求并清除代理头；不要让应用信任来自客户端的 `Forwarded` 或 `X-Forwarded-*` 值。
5. IIS 请求限制不得低于应用 10 MiB 上限和 multipart 头部开销；应用上限仍为 10 MiB。启用 TLS 后检查 Secure Cookie、CSRF、登录、上传和授权下载。

IIS+ARR 的规则、Host 转发设置、HTTPS 绑定和路由回退尚未在本项目完成端到端验收。完成后记录 IIS/URL Rewrite/ARR 版本和实际站点配置，并在外部测试机检查 HTTP 重定向、证书链、API 路由和错误页。

## 8. 首次上线验收清单

- [ ] 发布包在构建机生成、两端摘要校验一致，版本目录只读。
- [ ] `serve.py --check --port 8001` 通过；数据库迁移无未应用项。
- [ ] 服务账户读写 ACL 符合上文；`8001` 只在回环可用，数据库不对公网开放。
- [ ] Windows 重启后服务自动启动；停止、恢复、日志和环境变量注入均已演练。
- [ ] 正式域名 HTTPS 证书有效；HTTP 跳转 HTTPS；页面静态资源、登录、CSRF 和会话正常。
- [ ] `/api/` 被转发到 Waitress；API 不可用时显示 API 错误，不错误回退为 SPA 页面。
- [ ] 使用普通员工、业务管理员账号检查菜单、数据范围、关键业务读写和越权拒绝。
- [ ] 截图上传、权限控制的文件下载和 10 MiB 边界通过；中文 OCR 以服务身份核验，否则确认手工填写可用。
- [ ] `/api/infra/health/` 仅代表进程存活；另用登录和数据库读写确认业务链路。该接口本身不检查数据库。
- [ ] 完成一次数据库与 `uploads\private-files` 成对备份，并在隔离环境恢复、登录和校验文件。另验证密钥恢复。
- [ ] 明确监控、告警、备份加密异地保管、保留周期、RPO/RTO 和恢复责任人。

在这些步骤有记录前，状态仍是“服务器部署待验收”，不能标记为生产就绪。

## 9. 发布升级与回退

1. 新版本部署到新的 `releases\<版本号>` 和 `shared\venvs\<版本号>`，校验清单和锁文件。加载原生产配置，用新包执行 `check --deploy`。
2. 维护窗口停止 Waitress 和其他写入者，按正式备份流程对数据库、私有文件及所需密钥做同一时间点的备份。
3. 用新包的 `manage.py` 执行 `migrate --plan`，核对计划和备份后依次执行 `migrate --noinput`、`sync_modules`、`sync_modules --apply`。逐条检查返回值。保留原模块开关和管理员，跳过首次初始化的 `publish_workbench --apply --enable` 及 `bootstrap_admin`。
4. 已安装 12 个内置角色时跳过三条 `sync_job_roles` 命令。目录同步会刷新已发布的超级管理员工作台，保留原岗位和成员授权。旧版人力资源、财务全功能角色可能缺少本版新增的撤销权限，不要自动扩大员工权限。仅在需要补装缺失角色时预检，遇到同名或定义不一致就停止补装并人工核对，不要删除重建。新授权应由管理员逐项核准。
5. 迁移完成后执行第 7 节的 `serve.py --check`。通过后按验证过的 IIS 切换步骤，将静态目录和 Waitress 服务版本切到新包，执行第 8 节冒烟检查并留存记录。
6. 若回退只涉及代码且数据库结构向后兼容，可切回旧包。若迁移改变了数据结构或写入新数据，须在评估后恢复同一时间点的数据库、私有文件和加密密钥。本版财务迁移 `0021_void_drafts_and_unclaimed` 允许撤销后重新登记同一账户的同号流水。一旦发生重录，旧唯一键无法保留这两笔记录，回退前须核对升级后的增量。

仓库 `deploy/snapshot.py` 的恢复入口只允许恢复到新的隔离测试库和新目录，不能用于覆盖生产库。正式恢复工具、定时备份和恢复演练目前未验收；上线前必须由运维制定并验证正式方案。

## 10. 尚待确定的服务器决策

| 决策 | 当前状态 |
| --- | --- |
| Windows Server 版本、补丁和 OCR 中文资源 | 未确认，未在服务器验证 |
| IIS+ARR/URL Rewrite 或其他 HTTPS 前置入口 | 本文列出 IIS 方案；实际组件安装和代理配置未验收 |
| Windows 服务托管器与受保护的环境变量注入 | 仓库没有服务注册器；需指定并演练 |
| 正式域名、证书续期和 HSTS 子域策略 | 未配置；子域和 preload 尚未确认 |
| MySQL 主机位置、端口访问策略和最小授权 | 需 DBA 按服务器拓扑确定 |
| 备份、异机加密保管、恢复工具、RPO/RTO | 未定，正式恢复未验收 |
| 服务器容量、并发、日志监控和告警 | 未压测、未验收 |

完成后将操作日志、服务器版本、组件版本、验收账号角色、备份恢复记录和失败项补入本文，再将“部署手册草案”状态改为对应的验收状态。
