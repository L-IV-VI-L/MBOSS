# 项目目录与文件归属

MBOSS 使用一个 Git 仓库，前后端为两个独立工程。目录结构是开发和部署时的共同约定。

```text
MBOSS/
├── backend/          后端代码、应用迁移、后端测试及依赖锁
├── frontend/         前端代码、静态资源、依赖锁与构建配置
├── scripts/          项目级开发与维护脚本
├── deploy/           服务器配置模板和部署脚本
├── docs/             需求、设计和开发文档
├── var/              本机运行数据，整体不提交 Git
│   ├── uploads/      用户上传文件和导入原文件
│   ├── exports/      临时导出文件
│   ├── logs/         应用日志
│   ├── mysql/        独立开发 MySQL 的配置、凭证、数据及日志
│   └── backups/      本地备份
├── .tools/           独立 Python、Node、MySQL 程序，整体不提交 Git
├── .cache/           工具和依赖缓存，不提交 Git
├── .env              后端及本地运维配置，不提交 Git
└── .env.example      无凭证配置模板
```

frontend/ 已有完整工程与隔离浏览器验证；deploy/ 已有发布清单、生产进程、运行租约和离线快照工具，本机验证见[部署演练说明](local-deployment.md)，正式服务器尚未部署。

## 文件归属

| 文件类别 | 位置 |
|---|---|
| Django 配置、业务服务、API、迁移、后端测试 | backend/ |
| Vue 页面、组件、前端接口封装、前端测试 | frontend/ |
| 前端图标、样式及页面图片 | frontend/src/assets/ |
| 无需打包处理的公开静态文件 | frontend/public/ |
| 前端编译产物 | frontend/dist/，不提交 Git |
| 用户上传合同、导入 Excel 原文件 | var/uploads/ |
| 临时导出 Excel | var/exports/ |
| 应用运行日志 | var/logs/ |
| 本地数据库文件和管理配置 | var/mysql/ |
| 数据库备份 | var/backups/ |

后端虚拟环境留在 backend/.venv；前端 node_modules 留在 frontend/。各自维护依赖，前端不引用后端源码文件。

不要把用户上传内容放入前端 public/，也不要把前端构建产物或数据库备份混入业务源码。

根目录 .env 只能由后端及维护脚本读取；前端仅接收允许公开的配置，不能继承数据库密码及服务端密钥。

正式服务器的运行数据应与代码发布目录分离，例如 E:\MBOSS-data。Django 存储配置和受控私有文件接口已实现；生产入口拒绝数据根与发布目录重叠。发布包、临时构建和本机演练输出位于忽略的 .cache/，不逐目录维护 README；真实数据仍只放受限运行根。

## 本轮迁移

独立 MySQL 运行状态从 .tools/mysql/ 迁移至 var/mysql/；MySQL 程序仍在 .tools/mysql-8.4.13-winx64/。

迁移采用正常停库、完整备份、逐文件哈希核对后移动。迁移前备份位于本机 var/backups/mysql-before-layout-*，不提交 Git。确认无需回退后，可单独安排清理备份。
