# 本地开发环境

项目目录：E:\MBOSS。当前已完成工具环境、Django 平台骨架和空开发数据库；尚未创建业务表。后端启动及测试见 backend/README.md。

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

完整后端依赖及 SHA-256 哈希见 backend/requirements.lock.txt。前端尚未创建，Vue、组件库和 Vite 的具体补丁号将在前端初始化时锁定。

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

验证结果：环境检查通过；目标 Python 3.13 下金额工具 29 项测试通过；数据库启停与连接已验证。原始建表 SQL 尚未执行，待通过 Django migration 落地。
