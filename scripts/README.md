# 开发与维护脚本

提供项目级环境准备、数据库启停、环境检查与独立测试库验证。

## 内容与使用

- dev.ps1：设置当前 PowerShell 开发环境。
- [start-acceptance-frontend.ps1](start-acceptance-frontend.ps1) 在 Windows 为 5174 单独构建带版本的静态文件，并代理到已运行的本机 8000 后端。先运行类型检查，成功后切换端口和核验文件哈希。源码继续由开发端口热更新。可用 `-NodeExe` 指定已安装的项目 Node。
- start-mysql.ps1、stop_mysql.py：本地独立 MySQL 启停。
- check_environment.py：开发环境检查。
- [verify_models.py](verify_models.py)：默认在随机独立库运行完整后端测试；`--frontend` 改为显式真实浏览器联验，要求先安装及构建前端。两者均核对本机数据目录、临时授权/建库并在结束后清理，不迁移开发库；使用前阅读脚本、[后端说明](../backend/README.md)和[前端测试说明](../frontend/tests/README.md)。

`--frontend-preview` 使用相同隔离机制打开可见 Edge 窗口并登录虚构管理员，供人工验收；关闭窗口或四小时后清理。请正常关闭浏览器，不强制结束父进程，以保证清理执行。

`--deployment --release <已验证发布目录>` 改为生产配置的本机 HTTPS/Waitress 浏览器及离线备份恢复演练，与以上模式互斥。使用前先按 [deploy/release.py](../deploy/release.py) 构建新包；操作与权限边界见[本机部署说明](../docs/local-deployment.md)。恢复仅面向本次新建、专用最小授权账号的随机库，不提供覆盖开发库或生产库开关。
