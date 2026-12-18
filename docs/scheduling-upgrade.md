# 排班与场次登记升级指南

供维护已有 MBOSS 账套的部署人员使用。适用于周排期、场次登记和罗盘截图识别版本，项目管理迁移截至 `0035`。仅拉取代码或重启服务不会执行迁移。生产启动预检发现未应用的迁移会停止启动。

| 当前情况 | 从哪里开始 |
| --- | --- |
| 已有业务数据，本机更新或迁往另一台服务器 | 按下方顺序操作，只选与现网相符的一列命令。 |
| 首次安装空库 | 按[首次安装指南](deploy-on-another-computer.md)建库和配置管理员，再做本文的上线验收。 |
| 已经执行过本版迁移 | 核对迁移状态，跳过已完成的步骤，重点验证前后端版本和截图识别。 |

## 1. 准备新版本

记录当前与目标提交、原服务启动方式、实际数据库主机和库名、运行目录、维护人和回退版本。确认目标环境后逐条操作。任一命令失败就停止，保存错误和已完成步骤。

- **Windows 原生**。在构建机按[发布包构建与校验](windows-server-native-deployment.md)生成完整发布包。在目标机分别建立新版本目录和独立的 Python 3.13 虚拟环境，校验清单并按 `backend/requirements.lock.txt` 安装依赖。保留旧包、旧环境和原生产配置。
- **Docker Compose**。在原项目目录使用目标版本源码，保留原 Compose 项目名、环境文件、镜像版本记录和数据卷。先核对现有数据库和卷归属。用原配置执行 `docker compose --env-file .env.docker.local config --quiet` 和 `docker compose --env-file .env.docker.local build web api`。使用自定义配置路径或项目名时，所有命令都要沿用实际值。

## 2. 停写、备份和恢复验证

- [ ] 先关闭业务入口，停止后台、定时任务及其他写入者，确认写入已停止。Windows 停止原 Waitress 服务，Docker 执行 `docker compose --env-file .env.docker.local stop api web`。数据库保持运行。不要删除卷。
- [ ] 用已验证的备份流程保存同一时点的 **MySQL 全库逻辑备份和 runtime 私有文件**。包含所有现存原图及附件。场次原图存入数据库，导出须保留二进制内容。不能只复制应用目录或上传目录。
- [ ] 分开保管原生产配置、应用密钥、历代工资加密密钥、身份查重密钥和证书。使用自签入口时保留对应 CA 数据。记录备份位置、时间和校验结果，凭证与原图不得提交到仓库。
- [ ] 在隔离库和独立目录验证恢复。比对原账套的人员、项目、排班、历史实播、金额及已有附件，确认旧数据能读取。备份缺失、恢复验证失败或连错数据库时，停止升级。

换机时先把同一备份恢复至目标环境，装配配套密钥，复核目标库和文件目录，保持旧实例停写。仓库的 [snapshot.py](../deploy/snapshot.py) 恢复入口仅用于新建的隔离演练库，不能覆盖正式库。另见[备份与恢复边界](local-deployment.md)。

## 3. 只读预检及迁移核对

Windows 以下示例适用于使用包外配置文件的部署。把路径换成现场实际值，在同一个 PowerShell 窗口执行。若服务使用受保护的进程环境，按 [Windows Server 手册](windows-server-native-deployment.md)加载原生产变量和生产设置后调用新包的 `backend/manage.py`。

```powershell
$Release = 'C:\MBOSS\releases\新版本'
$Py = 'C:\MBOSS\shared\venvs\新版本\Scripts\python.exe'
$Config = 'C:\MBOSS\shared\.env.native.local'
$Run = @('-B', "$Release\deploy\native.py", '--config', $Config)
& $Py -B "$Release\deploy\release.py" --verify $Release
```

Docker 示例使用原项目根目录和运行中的原数据库。每行只执行本次部署方式对应的命令。

| 顺序 | Windows 原生 | Docker Compose |
| --- | --- | --- |
| 检查生产配置 | `& $Py @Run manage check --deploy` | `docker compose --env-file .env.docker.local run --rm --no-deps manage check --deploy` |
| 查看已应用迁移 | `& $Py @Run manage showmigrations pm` | `docker compose --env-file .env.docker.local run --rm --no-deps manage showmigrations pm` |
| 预览完整迁移计划 | `& $Py @Run manage migrate --plan` | `docker compose --env-file .env.docker.local run --rm --no-deps manage migrate --plan` |

核对[迁移记录](../backend/apps/pm/migrations/README.md)。从项目管理 `0032` 升级时应包含下列三项。旧版本可能还有前置迁移，已应用项不会再次列入计划。出现预期外的变更时，先核对目标版本与库名。

| 迁移文件 | 数据变化 | 核对重点 |
| --- | --- | --- |
| [0033_week_time_templates](../backend/apps/pm/migrations/0033_week_time_templates.py) | 新增直播间时间模板，调整班次编码约束以支持自定义时段 | 核对原 A 至 E 班和发布记录，回退前保全新模板及自定义班次。 |
| [0034_shift_registration](../backend/apps/pm/migrations/0034_shift_registration.py) | 新增场次登记单 | 发布排班可以显示待办，迁移不会自动生成实播或业绩。 |
| [0035_registration_evidence](../backend/apps/pm/migrations/0035_registration_evidence.py) | 为登记版本添加两张可选原图的引用 | 已有单据可以没有图片，无需补造凭证。 |

## 4. 执行升级并切换服务

**确认备份可恢复、配置检查无阻断问题、计划与目标相符后**，再逐行执行。权限目录预览有异常时先停止，保留原有角色和成员授权。

| 顺序 | Windows 原生 | Docker Compose |
| --- | --- | --- |
| 应用待执行迁移 | `& $Py @Run manage migrate --noinput` | `docker compose --env-file .env.docker.local run --rm --no-deps manage migrate --noinput` |
| 确认无未执行迁移 | `& $Py @Run manage migrate --check` | `docker compose --env-file .env.docker.local run --rm --no-deps manage migrate --check` |
| 预览权限目录变更 | `& $Py @Run manage sync_modules` | `docker compose --env-file .env.docker.local run --rm --no-deps manage sync_modules` |
| 应用已核对的目录 | `& $Py @Run manage sync_modules --apply` | `docker compose --env-file .env.docker.local run --rm --no-deps manage sync_modules --apply` |

复查 `showmigrations pm`，确认三项均标记为 `[X]`。已有账套保留管理员和模块开关，跳过 `bootstrap_admin` 和 `publish_workbench --apply --enable`。内置岗位已齐全时跳过岗位安装。需要补装时先预检，禁止直接删除重建角色。

- **Windows 原生**。执行 `& $Py @Run serve --check`。通过后将原服务指向新的 Python 环境及发布包，将 IIS 或 Caddy 静态根目录切换至同一版本的 `web` 目录。启动后台和 Web 服务，保持维护入口，先验收再开放。
- **Docker Compose**。执行 `docker compose --env-file .env.docker.local up -d --wait web api`，再用 `docker compose --env-file .env.docker.local ps` 核对服务状态。确认仍使用原数据库和原运行卷。

## 5. 检查罗盘截图识别

自动识别依赖**后台运行环境**。Windows 原生后台需要内置 Windows PowerShell 5.1、简体中文 OCR 语言包，以及可访问这些资源的后台服务账号。场控、主播和运营的客户端无需安装。检查发布包中存在[识别脚本](../backend/apps/pm/services/gsv_ocr_engine.ps1)。

用后台服务身份在 Windows PowerShell 5.1 执行以下只读检查。

```powershell
Add-Type -AssemblyName System.Runtime.WindowsRuntime
$Engine = [Windows.Media.Ocr.OcrEngine, Windows.Foundation, ContentType=WindowsRuntime]
$Language = [Windows.Globalization.Language, Windows.Globalization, ContentType=WindowsRuntime]
$null -ne $Engine::TryCreateFromLanguage($Language::new('zh-Hans-CN'))
```

返回 `True` 说明该账号能加载识别引擎，仍需用业务页面实测。返回 `False` 或报错时，请运维核对系统语言组件、服务身份及脚本执行环境。当前 Linux 容器无法调用 Windows OCR，包括 Windows 宿主机上的 Linux 容器。此时仍可手填金额、上传原图和核准。若上线要求自动识别，按 Windows 原生路径完成验收。

## 6. 上线验收与回退

- [ ] 检查 `/api/infra/health/`、登录和深链接刷新。用实际岗位核对可见项目和权限，复查历史数据与附件。
- [ ] 在隔离验收账套用测试人员发布班次，核对待登记场次。由当班场控或有权限的运营填写。避免往正式业绩中写入测试金额。
- [ ] 核对「直播间成交金额」对应个人 GMV，「投放消耗（店铺绑定）」对应个人消耗。排除含异常交易、用户支付和曲线浮层。单主播主图可补齐空白项，多主播按人点选，须先核对个人时段。
- [ ] 手动修改金额提交，确认提交人不能自审。换另一名有权限的运营核对原图并确认，检查实播、实际主播归属和最终金额。记录上线版本、迁移结果、验收人及异常，再恢复写入。

**异常回退**。保持停写，记录失败步骤并复查实际迁移状态。未核清前不要反复执行失败的迁移、伪造应用状态或删表。数据库与旧版兼容且无新数据风险时，成套切回旧前后端与运行环境。结构不兼容或已有新增班次、登记、截图及业绩时，先保全增量，由运维按经过验证的方案恢复同一时点的数据库、私有文件、配置和配套密钥。复查余额、单据、原图与授权后再开放服务。

本指南描述升级流程。每台目标服务器的恢复能力、服务身份和识别结果均须在现场验证。
