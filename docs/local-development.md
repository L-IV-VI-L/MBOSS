# 本地开发环境

## 5174 直播交接验收

本机从 [5174 工作台](http://127.0.0.1:5174/) 进入演练；前端通过同源代理访问本机 8000，数据库使用本机 3307 的 `mboss_dev`。本轮采用 `codex/live-duty-handover`，另一个演练端口 5184 独立运行。模拟手机使用桌面 Edge 的 390 × 844 触屏视口。物理手机验收另行安排。

升级前停止该实例的前后端，备份开发数据库、上传树和文件摘要，核验表清单后再执行正向迁移。2026-12-04 升级旧基线前的快照含 101 张表和 2 个历史私有上传文件。独立演练项目使用普通员工和运营账号，测试账号资料仅保存在本机当前 Windows 用户可读目录。

项目目录：E:\MBOSS。2026-11-09 按用户要求初始化本机开发库，应用平台迁移、发布权限目录，并通过受控命令创建持久超级账号 admin。首次登录必须改密。项目与 HR 阶段交付和迁移状态见[实施归档](plans/pm-hr-implementation.md)。后端启动及测试见 backend/README.md。

## 启用三系统经办入口

2026-11-24，本机 5174 工作台所用的 `mboss_dev` 已应用 8 项积累的迁移（`fin.0003` 至 `fin.0008`、`hr.0012` 至 `hr.0013`）。复查待迁移数为 0，工作台已同步 37 个资源。迁移前已验证数据库及 2 个既有上传文件的备份。升级后原 74 张业务和身份表的行数与升级前一致，新增 5 张业务表。Edge 匿名访问 5174 的财务和 HR 入口均进入登录页，代理健康检查返回 HTTP 200，未登录请求受保护的业务接口返回 HTTP 401。FIN-06 核销预览沿用现有数据表。[本轮经办与验收](plans/stability-and-next-iteration.md#fin06-allocation-preview)

其他实例升级时，先备份并核验目标库，检查 `migrate --plan` 后应用迁移，再校验、发布工作台目录并部署同版前端。普通业务账号按岗位配置菜单、动作、数据范围和字段。已有员工的账号绑定由管理员核对后维护。

2026-12-03，5184 演练工作台已切换至含截图识别的 `be2f672`。发布前用归档内的 Windows 中文 OCR 核对六张模拟图，检查演练库无待执行迁移。上线后逐个校验 56 个静态文件，并在 Edge 复验个人登记、窄屏复核和匿名识别请求的登录保护。`demo_operator` 在检查的 11 月、12 月均无可登记的本人参与段。试用识别时，请用有登记权限、已绑定主播或场控员工且当月有本人参与段的账号。[本人 GSV](http://127.0.0.1:5184/pm/self-gsv) · [截图识别验收](plans/stability-and-next-iteration.md#self-gsv-ocr)

2026-12-03，5184 演练工作台更新至 `89c595d`。切换前已校验演练库及私有文件备份，应用 `pm.0020_personal_gsv` 和 `hr.0023_performance_input_participant`，发布工作台目录。逐一检查了 56 个静态资源。原业务数据、账号和普通角色授权已核对。演练账号在桌面、手机宽度均可打开本人登记、复核，并在绩效方案试算 0.5 小时 × 80 元 = 40.00 元。[本人 GSV](http://127.0.0.1:5184/pm/self-gsv) · [绩效方案](http://127.0.0.1:5184/hr/performance-schemes)

2026-12-03，5184 演练工作台使用 `E:/MBOSS/.cache/manual-browser-20261120/releases/a66d932`。前端从该目录的 `frontend` 提供页面，后端从 `server-source/backend` 启动并监听本机 8014，沿用 3307 的演练库。切换时确认无待执行迁移，校验了 54 个静态文件，并用登记账号在桌面和 390px 窄屏复验了绩效方案试算。[绩效方案](http://127.0.0.1:5184/hr/performance-schemes) · [服务健康](http://127.0.0.1:5184/api/infra/health/) · [本版发布验收](plans/stability-and-next-iteration.md#project-role-commission)

2026-11-24，5184 演练工作台固定使用 `E:/MBOSS/.cache/manual-browser-20261120/releases/ab73fed/frontend`，专用后端监听 8014。通过受控目录发布同步角色计薪与月度初审权限，沿用原会话、账号和业务库。逐文件验证 37 个构建产物，已用原账号重新打开建档与角色计薪入口。[项目档案](http://127.0.0.1:5184/pm/projects) · [项目流程验收](plans/stability-and-next-iteration.md#project-pay-flow-1124)

## 已安装版本

| 组件 | 版本 |
|---|---|
| Python | 3.13.14（项目内 uv 管理的独立运行时） |
| Node.js / npm | 24.22.2 / 11.19.1（官方便携包） |
| MySQL | 8.4.13（官方 ZIP 独立实例） |
| Django | 5.2.19 |
| Django REST Framework | 3.16.1 |
| PyMySQL | 1.1.3（含 rsa 认证依赖） |
| Waitress | 3.0.2 |
| APScheduler | 3.11.3 |
| openpyxl | 3.1.5 |
| python-dotenv | 1.2.4 |

完整后端依赖及 SHA-256 哈希见 backend/requirements.lock.txt。前端已初始化，精确版本及完整依赖树见 frontend/package.json 和 frontend/package-lock.json；日常使用 npm ci，版本及验证见[前端实施记录](plans/frontend-foundation-implementation.md)。

前端启动：启用项目 Node 环境后在 frontend 执行 npm ci、npm run dev，默认访问 http://127.0.0.1:5173 。开发代理连接本机 8000 端口 Django，后端另行启动。本次 5173 已被占用，持久账号入口使用 http://127.0.0.1:5174 ，通过命令行显式选择端口，不修改 Vite 默认值。admin 使用首次改密后的密码持续登录，重启不重置密码或数据。隔离浏览器联验仍使用随机测试库，不替换该账号，详见[前端说明](../frontend/README.md)。

当前持久环境分别在两个 PowerShell 会话启动，不重复执行初始化命令：

```powershell
Set-Location E:\MBOSS
& .\backend\.venv\Scripts\python.exe -B backend/manage.py runserver 127.0.0.1:8000 --noreload --settings config.settings.dev
```

```powershell
Set-Location E:\MBOSS\frontend
$env:MBOSS_API_TARGET = 'http://127.0.0.1:8000'
& ..\.tools\node-v24.22.2-win-x64\node.exe node_modules/vite/bin/vite.js --host 127.0.0.1 --port 5174 --strictPort
```

这两条命令直接使用锁定工具，不依赖 PowerShell 脚本执行策略。浏览器访问上述 5174 地址；关闭页面不会删除账号或数据。工作台目录可在仓库根目录执行 `backend\.venv\Scripts\python.exe backend/manage.py publish_workbench --settings config.settings.dev` 校验，加上 `--apply --enable` 发布并启用三个业务模块及审计。已有超级账号自动获得已发布业务菜单、动作和字段，账号口令继续有效。普通账号在平台设置里分配角色，具体步骤见[使用指南](platform-user-guide.md)。

验证生产配置时使用[本机部署流程](local-deployment.md)：先构建独立清单包，再执行 --deployment --release 模式。它使用回环 HTTPS、真实 Waitress、随机库/临时文件和新库恢复，不复用开发账号或初始化开发库，也不把开发 runserver 当成生产服务。

### 内置岗位

已选定开发库且模块目录已经发布时，在仓库根目录运行 `backend\.venv\Scripts\python.exe backend/manage.py sync_job_roles --settings config.settings.dev` 预检。需要实际安装时再加 `--apply`，完成后重新预检。命令只新增缺少的角色及授权定义和审计，不添加账号或测试数据。正式环境按[部署说明](plans/account-role-presets.md)加载生产配置。

## 每次开发

在 PowerShell 中执行（第一条脚本须保留开头的点和空格，以启用当前会话的项目工具）：

```powershell
cd E:\MBOSS
. .\scripts\dev.ps1
.\scripts\start-mysql.ps1
python .\scripts\check_environment.py
cd backend
python -B -m unittest kit.test_money -v
```

数据库刚启动时需要稍等几秒再检查。当前独立实例并非 Windows 服务，不随电脑重启自动启动。

停止开发数据库：

```powershell
cd E:\MBOSS
.\backend\.venv\Scripts\python.exe .\scripts\stop_mysql.py
```

## 数据库与本地凭证

工资、绩效结果和个人成本的金额与敏感快照采用认证加密。运行环境配置 `MBOSS_PAYROLL_ACTIVE_KEY` 作为当前密钥版本，`MBOSS_PAYROLL_KEYS` 为版本名到标准 Base64 编码的 32 字节密钥的 JSON 映射。读取旧记录需要保留对应版本密钥。缺失、失效或不匹配的密钥会拒绝读写。隔离测试脚本为每个随机库生成临时密钥。

员工联系方式和证件号码沿用上述版本化加密配置。证件查重另用 `MBOSS_HR_IDENTITY_LOOKUP_KEY`，使用标准 Base64 编码的独立 32 字节密钥。同一个库需保留稳定的查重密钥。变更该密钥需与既有摘要重建和查重校验一起进行。隔离测试为每个随机库生成独立密钥。

开发实例只监听 127.0.0.1:3307，数据库 mboss_dev，应用账号只拥有该库权限。现有 MySQL80 服务仍在 3306，未升级或修改。

应用凭证和随机密钥在根目录 .env，独立实例管理员凭证在 var/mysql/admin.json，二者均被 Git 忽略。配置模板 .env.example 不含实际凭证。不要向聊天或 Git 提交这些文件内容。

数据目录为 var/mysql/data；不要删除 var，否则会丢失本地开发数据库和上传文件。.tools 只存工具运行时，删除后需重新安装工具。正式部署应使用独立配置和正式数据库，不复制本地开发数据目录。

## 重新建立 Python 环境

本项目使用 uv 安装独立 Python，不依赖机器上失效的 D:\python.exe；不修改系统 Python 注册表及全局 Node 版本。

```powershell
cd E:\MBOSS
uv python install 3.13.14 --install-dir .tools/python --no-bin --no-registry
uv venv backend/.venv --python .tools/python/cpython-3.13.14-windows-x86_64-none/python.exe
uv pip sync backend/requirements.lock.txt --python backend/.venv/Scripts/python.exe --require-hashes --no-cache --link-mode copy
```

锁定文件针对当前 Windows/Python 3.13 环境；部署服务器的操作系统版本仍须核对。

更新依赖是单独的维护动作：修改 requirements.txt 后重新生成锁、验证并提交。日常安装使用锁定文件，不自动解析新版本。

## 安装来源与验证

- Python：uv 官方维护的 python-build-standalone 分发，经 uv 下载。
- Node：https://nodejs.org/dist/v24.22.2/ ，安装包 SHA-256 与官方 SHASUMS256.txt 比对通过。
- MySQL：https://dev.mysql.com/downloads/mysql/8.4.html?os=3 ，ZIP 包与官网 MD5 值比对通过。
- 后端依赖：安装时强制验证锁定文件中的 SHA-256。

早期环境验证：环境检查、目标 Python 3.13 下金额工具 29 项测试、数据库启停与连接已通过。2026-11-09 后续按用户要求通过 Django migration 初始化本机开发库，未执行归档建表 SQL；受控 admin 初始化、真实 HTTP 登录、强制改密标志与退出已核对。


本机 5174 助手的专用密钥文件为 `%LOCALAPPDATA%/MBOSS/5174-assistant.env`，只填 `DEEPSEEK_API_KEY=`。本机服务以 `MBOSS_ASSISTANT_LOCAL_KEY_FILE` 指定该文件，运行时读取；留空时本地手册仍可用。生产只向后端注入服务端环境变量，不采用此本机路径。
