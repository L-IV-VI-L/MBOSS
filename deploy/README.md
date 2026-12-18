# MBOSS 部署目录

此目录维护发布、生产进程和离线维护工具。Docker Compose 已在[全新 Linux 主机](https://github.com/L-IV-VI-L/MBOSS/actions/runs/48268099173)通过完整安装、首次登录改密和重启验证。Windows Server 的 IIS 和系统服务自启仍需在目标机验收。

已有系统请按[排班与场次登记升级指南](../docs/scheduling-upgrade.md)核对停写备份、迁移、切换与回退。发布包内的 `docs/scheduling-upgrade.md` 可离线查看。首次安装见[双部署操作指南](../docs/deploy-on-another-computer.md)，涵盖配置生成器 configure.py、原生启动入口 native.py、Caddyfile 和仓库根目录的 Compose 服务。

## 内容与使用

- [release.py](release.py)：用项目 Node 构建前端，按白名单复制后端/部署源码、锁文件与 web 静态产物，生成 SHA-256 清单；拒绝覆盖已有包，不打包 .env、虚拟环境、测试、日志、密钥或上传数据。
- [serve.py](serve.py)：检查 Python 系列、后端锁定版本、生产配置和迁移状态；取得运行租约后仅监听 127.0.0.1。固定 HTTPS 上游语义，清除所有代理头，不自行提供 TLS 或前端静态服务。
- [runtime.py](runtime.py)：绝对路径/链接检查及服务、备份之间的操作系统互斥锁；不能代替系统 ACL。
- [snapshot.py](snapshot.py)：服务停止后一起导出单库逻辑快照和私有文件，清单校验；恢复函数只允许新建的 mboss_restore_test_* 空库与新目录，不能覆盖开发/生产库。
- [tests/](tests/README.md)：工具安全边界反例；真实 HTTPS 和 MySQL 恢复演练由仓库测试夹具完成。

本机操作入口与边界见[部署演练说明](../docs/local-deployment.md)。Windows Server 原生部署步骤见[操作手册](../docs/windows-server-native-deployment.md)；其中正式服务器的 HTTPS 终止、服务账号 ACL、Windows 服务自启及备份保管策略仍需另行确认验收。此目录不放真实环境文件或证书。

使用助手随包携带其唯一运行手册 `backend/apps/assistant/manual.md`；构建与验证均拒绝只带问答服务而遗漏手册。正式服务器只向后端服务进程注入环境配置，勿复制本机专用密钥文件。

截图识别使用 Windows 本机简体中文 OCR。发布工具仅收录其固定运行脚本，并为脚本建立与代码相同的文件摘要。[本机要求](../docs/local-deployment.md#本人-gsv-截图识别)

部署约定：

- 前端在 frontend/ 中构建，产物位于 frontend/dist/。
- 后端及迁移在 backend/ 中维护。
- 部署脚本负责将前端产物放入发布包指定位置，不手动复制进后端源码目录。
- 正式服务器运行数据使用独立目录（例如 E:\MBOSS-data），通过环境配置指定。
- 上传、导出、日志、数据库数据和备份不随代码发布包替换。
- 本地 var/mysql 的配置与管理员凭证仅用于本机开发，不复制到正式环境。
- 正式密码和密钥保留在服务器环境配置，不写入本目录或 Git。
