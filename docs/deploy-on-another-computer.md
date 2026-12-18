# 在另一台电脑安装 MBOSS

> **已有系统升级**请先读[排班与场次登记升级指南](scheduling-upgrade.md)。该指南列出备份验收、迁移顺序、前后端切换和识别依赖，避免在已有账套执行首次建库流程。

两种方式使用同一版本的前端、数据库迁移和权限目录。只在新电脑选择其中一种。以下命令在 PowerShell 执行，首次安装从仓库根目录开始。已有业务数据的迁移见文末。5174 是开发端口，新安装的示例入口是 **https://localhost:8443**。

| 使用场景 | 准备 |
| --- | --- |
| Windows 电脑原生运行，需要场次登记或个人 GSV 截图识别 | 64 位 Python 3.13、MySQL 8.4、Caddy 2。识别截图需要 Windows PowerShell 5.1 和简体中文 OCR。直接接收发布包时目标机无需 Node。已有 IIS 的服务器也可用 [Windows Server 手册](windows-server-native-deployment.md)。 |
| Windows Docker Desktop（Linux 容器）或 Linux Docker Engine | Docker Compose v2.20+ 或当前 Compose 插件、能拉取镜像和依赖。首次生成配置的命令使用 Python 3，也提供纯 Docker 命令。Linux 容器无法调用 Windows OCR。场次登记可手填金额并保存原图。 |

工具下载可从官方入口进入。[Python for Windows](https://www.python.org/downloads/windows/) · [MySQL Community Server](https://dev.mysql.com/downloads/mysql/) · [Caddy](https://caddyserver.com/download) · [Docker 安装](https://docs.docker.com/get-started/get-docker/)

## 一、Docker Compose

1. 在受信任电脑检出 GitHub main 或选定提交。先运行 `docker info` 和 `docker compose version`，确认引擎就绪。在仅管理员可读写的目录生成配置。以下使用仓库中已被 Git 忽略的 `.env.docker.local`，它含数据库密码和加密密钥。用已有配置升级时直接跳过生成。

```powershell
py -3 deploy/configure.py docker --file .env.docker.local --host localhost
# 如果没有 Python，用下面一条替代上一条
# docker run --rm --mount "type=bind,src=$((Get-Location).Path),dst=/work" -w /work python:3.13-slim-bookworm python deploy/configure.py docker --file .env.docker.local --host localhost
$dc = @('compose', '--env-file', '.env.docker.local')
docker @dc config --quiet
docker @dc build web api
docker @dc up -d --wait db
```

2. 以下命令用于**首次安装空库**，已有账套按第三节的升级步骤办理。每条命令成功后再执行下一条。`manage` 复用刚构建的后端镜像。管理员密码在终端隐藏输入，首次网页登录会要求改密。

```powershell
docker @dc run --rm manage check --deploy
docker @dc run --rm manage migrate --plan
docker @dc run --rm manage migrate --noinput
docker @dc run --rm manage sync_modules
docker @dc run --rm manage sync_modules --apply
docker @dc run --rm manage publish_workbench --apply --enable
docker @dc run --rm manage sync_job_roles
docker @dc run --rm manage sync_job_roles --apply
docker @dc run --rm manage sync_job_roles
docker @dc run --rm manage bootstrap_admin --username admin
docker @dc up -d --wait web api
docker @dc ps
```

3. 将此实例的**公开根证书**复制到管理员控制的目录，核对指纹后导入访问端受信任根。打开 https://localhost:8443 并登录。项目默认只对本机发布 8443。需要其他电脑访问时，配置文件的 `MBOSS_HOST` 改为客户端能解析的域名，增加 `MBOSS_BIND=<本机局域网IP>`，通过防火墙放行指定网段。重新运行 `docker @dc up -d --wait web api` 并让访问端信任同一证书。正式域名也可由运维接入公司证书。

```powershell
docker @dc cp web:/data/caddy/pki/authorities/local/root.crt .cache-mboss-root.crt
certutil -hashfile .cache-mboss-root.crt SHA256
# 确认此证书来自自己的实例后，在访问端导入当前用户证书库
certutil -user -addstore Root .cache-mboss-root.crt
curl.exe --fail https://localhost:8443/api/infra/health/
```

4. 日常停止用 `docker @dc stop`，重新打开用 `docker @dc up -d --wait`。固定仓库目录、Compose 项目名（默认 `mboss`）和配置文件。数据库在 `database` 卷，私有上传在 `runtime` 卷，站点证书和 CA 在 `caddy_data` 卷。删除卷会丢失数据。排查先看 `docker @dc ps` 和 `docker @dc logs --tail 60 api db web`。本机 MySQL 无需启动，容器数据库和 Waitress 均未向宿主机映射端口。

## 二、Windows 原生

1. 从源码准备发布包时，在**构建机**将 Node 24.22.2 和 npm 11.19.1 放入 PATH，安装 64 位 Python 3.13。运行下面命令，将生成的**整个**版本目录复制到目标机，例如 `C:\MBOSS\releases\v1`。已有完整包可从第 2 步开始。

```powershell
Push-Location frontend
npm ci
Pop-Location
py -3.13 -B deploy/release.py --output C:\MBOSS-build\v1
py -3.13 -B deploy/release.py --verify C:\MBOSS-build\v1
```

2. 在目标机安装 Python 3.13、MySQL 8.4 和 Caddy 2。在 NTFS 上创建 `C:\MBOSS\shared` 并限制为维护人员和服务身份可访问，服务身份只需读取配置、发布包和环境，可写 runtime。下文示例数据库、用户名均为 `mboss`。由 DBA 在**目标 MySQL** 执行以下 SQL，保存返回的一次性随机密码供第 3 步输入。该账号的权限限于本应用库。远程数据库由 DBA 按应用主机地址授权。

```sql
CREATE DATABASE mboss CHARACTER SET utf8mb4;
CREATE USER 'mboss'@'127.0.0.1' IDENTIFIED BY RANDOM PASSWORD;
GRANT ALL ON mboss.* TO 'mboss'@'127.0.0.1';
```

3. 准备包外的配置和 Python 环境。把 `$Release` 换成实际目录。以下初始化命令用于**首次安装空库**。已有账套沿用原配置及配套密钥，按第三节的升级步骤办理。新配置生成器会拒绝覆盖文件。

```powershell
$Release = 'C:\MBOSS\releases\v1'
$Shared = 'C:\MBOSS\shared'
New-Item -ItemType Directory -Force $Shared | Out-Null
py -3.13 -B "$Release\deploy\release.py" --verify $Release
py -3.13 -m venv "$Shared\venv-v1"
$Py = "$Shared\venv-v1\Scripts\python.exe"
& $Py -m pip install --only-binary=:all: --require-hashes -r "$Release\backend\requirements.lock.txt"
$Config = "$Shared\.env.native.local"
& $Py -B "$Release\deploy\configure.py" native --file $Config --runtime "$Shared\runtime" --host localhost
$Run = @('-B', "$Release\deploy\native.py", '--config', $Config)
& $Py @Run manage check --deploy
& $Py @Run manage migrate --plan
& $Py @Run manage migrate --noinput
& $Py @Run manage sync_modules
& $Py @Run manage sync_modules --apply
& $Py @Run manage publish_workbench --apply --enable
& $Py @Run manage sync_job_roles
& $Py @Run manage sync_job_roles --apply
& $Py @Run manage sync_job_roles
& $Py @Run manage bootstrap_admin --username admin
& $Py @Run serve --check
& $Py @Run serve
```

   首次安装[内置岗位](plans/account-role-presets.md)时，三条 `sync_job_roles` 命令依次预检、补缺和复查。Windows 与容器都应逐条确认成功。新库复查应显示「待新增 0，已一致 12，分配账号 0」。

4. 保持上个终端运行，在**第二个终端**启动 Caddy。示例使用本机私有 CA；选择公司证书的域名按公司流程配置信任。Caddy 站点目录必须只指向 `web`。

```powershell
$Release = 'C:\MBOSS\releases\v1'
$env:MBOSS_HOST = 'localhost'
$env:MBOSS_TLS_PORT = '8443'
$env:MBOSS_LISTEN = '127.0.0.1'
$env:MBOSS_WEB_ROOT = "$Release\web".Replace('\','/')
caddy validate --config "$Release\deploy\Caddyfile" --adapter caddyfile
caddy run --config "$Release\deploy\Caddyfile" --adapter caddyfile
```

默认以当前 Windows 用户运行时，公开根证书位于 `$env:APPDATA\Caddy\pki\authorities\local\root.crt`。仅导入自己实例的公开根，服务账户运行时用该账户的数据目录。浏览器打开 https://localhost:8443 并登录。需长期运行时，将上面两个前台命令分别交给 Windows 服务托管器，并配置相同环境、服务账户、自动启动及失败重启。数据库使用其自身 Windows 服务。IIS、正式证书和开机验收见 [Windows Server 原生部署](windows-server-native-deployment.md)。

### Windows 无人值守启动（可选）

已有 IIS 的主机只需托管后端。采用 Caddy 的主机需分别托管后端和前置入口。以下为 WinSW 2.x 的配置示例，路径与「Windows 原生」示例一致。先通过前台验收，再安装服务。

1. 将经校验的 WinSW x64 程序放进包外的受限目录，例如 `C:\MBOSS\services`，各复制一份为 `MbossApi.exe` 和 `MbossWeb.exe`。由管理员在同一目录建立同名 XML。服务身份需对程序、发布包及 Python 环境有读取和执行权限；对宿主日志、各自的运行目录有写权限。下面后端示例使用 Windows 内置 LocalService，数据库连接身份仍为应用专用账号。
2. `MbossApi.xml` 示例。请先创建并授权 `C:\MBOSS\shared\service-logs`，并允许服务身份读取受保护配置。

```xml
<service>
  <id>MbossApi</id><name>MBOSS API</name>
  <executable>C:\MBOSS\shared\venv-v1\Scripts\python.exe</executable>
  <arguments>-B "C:\MBOSS\releases\v1\deploy\native.py" --config "C:\MBOSS\shared\.env.native.local" serve</arguments>
  <serviceaccount><domain>NT AUTHORITY</domain><user>LocalService</user></serviceaccount>
  <startmode>Automatic</startmode><onfailure action="restart" delay="15 sec"/>
  <logpath>C:\MBOSS\shared\service-logs</logpath><log mode="roll"/>
</service>
```

3. `MbossWeb.xml` 可沿用相同结构，将 id 和 name 分别改为 `MbossWeb` 和 `MBOSS HTTPS`，executable 指向已安装的 `caddy.exe` 绝对路径，arguments 设为 `run --config "C:\MBOSS\releases\v1\deploy\Caddyfile" --adapter caddyfile`。在 service 节点内加入以下环境设置。Caddy 在该 APPDATA 目录下持久化证书；首次切换服务身份，核验并导入新服务实际使用的公开根证书。

```xml
<env name="MBOSS_HOST" value="localhost"/>
<env name="MBOSS_WEB_ROOT" value="C:/MBOSS/releases/v1/web"/>
<env name="MBOSS_TLS_PORT" value="8443"/>
<env name="MBOSS_LISTEN" value="127.0.0.1"/>
<env name="APPDATA" value="C:\MBOSS\shared\caddy-data"/>
```

4. 停止两个前台进程。管理员在服务目录执行 `.\MbossApi.exe install`、`.\MbossWeb.exe install`、`.\MbossApi.exe start`、`.\MbossWeb.exe start`。核对 `Get-Service MbossApi,MbossWeb`，重启目标电脑后再从浏览器登录。升级时停服务，在 XML 内同时切换发布目录和对应虚拟环境。目标服务器的账户 ACL、公司证书和开机自启需现场核验。[WinSW 配置说明](https://github.com/winsw/winsw/blob/v2.12.0/doc/xmlConfigFile.md)

## 三、验收、升级与搬迁

- `check --deploy` 可能提示 HSTS 子域和 preload（W005、W021）。示例域名保留这两项由正式域名负责人决定。其他警告需逐项核对。
- 打开首页和一个站内深链接，刷新后应仍显示页面。访问 `/api/infra/health/` 应返回 JSON。登录后完成首次改密，在「平台设置 → 角色与权限」核对中文系统、功能、操作和字段，用一个业务账号确认其数据范围。
- 使用助手的本地手册随包提供。业务账号由管理员在角色中明确开通。外部模型默认关闭。如获准使用，可在受保护配置中设置 `MBOSS_ASSISTANT_DEEPSEEK=1` 和服务端 `DEEPSEEK_API_KEY`，手册 AI 还需 `MBOSS_ASSISTANT_MANUAL_AI=1` 及角色授权。更改后重启原生进程或重新创建 API 容器。
- 在新库登记一笔验收记录，重启后核对记录和附件。日常健康检查仅验证进程，登录和权限才会检验数据库与会话。
- 升级前停应用及其他写入者，备份 MySQL 逻辑数据、同一时点的 runtime 私有文件、原配置及历代加密密钥。Docker 自签入口还需单独保管 CA 卷。保护备份与密钥并在隔离机器恢复核对。
- **已有账套升级**时，让新版本沿用原配置。使用上文对应的 `manage` 入口依次执行 `check --deploy`、`migrate --plan`，审阅后执行 `migrate --noinput`、`sync_modules`、`sync_modules --apply`，确认成功后再启动前后端。保留现有模块开关和管理员，跳过 `publish_workbench --apply --enable` 和 `bootstrap_admin`。
- **已安装 12 个内置角色**时，跳过三条 `sync_job_roles` 命令。目录同步会刷新已发布的超级管理员工作台，保留原岗位和成员授权。旧版人力资源、财务全功能角色可能缺少本版新增的撤销权限，不要自动扩大员工权限。仅在需要补装缺失角色时预检，遇到同名或定义不一致就停止补装并人工核对，不要删除重建。新授权应由管理员逐项核准。
- 新电脑接手已有账套时，用同一份备份恢复数据库和文件，再装配旧密钥。原生和 Docker 可共用逻辑备份格式，数据库连接地址和运行目录按目标方式设置。初始化新库不会复制 5174 的员工、客户、凭证或账号。正式恢复和回退要按数据库迁移的兼容性决定，详见[运维检查清单](windows-server-native-deployment.md#9-发布升级与回退)。

## 本版实测范围

| 环境 | 验收结果 |
| --- | --- |
| Windows 本机原生、全新 Python 3.13 虚拟环境、隔离 MySQL 8.4.13、Caddy 2.11.9 | 从空库迁移、发布权限目录、初始化管理员、受信任 HTTPS 登录、首次改密及重启 Waitress 后用新密码登录均通过。 |
| 独立 Ubuntu 24.04、Linux 容器 | 从仓库构建镜像、初始化全新 MySQL 卷、通过 HTTPS 首次登录改密、停止并重新启动数据库和应用后用新密码登录均通过。[验收日志](https://github.com/L-IV-VI-L/MBOSS/actions/runs/48268099173) |
| 目标电脑 | 现场核验正式证书、服务账号和 ACL、开机自启、备份恢复。已有数据迁移需另行核对账套和附件。 |
