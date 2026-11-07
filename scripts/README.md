# 开发与维护脚本

提供项目级环境准备、数据库启停、环境检查与独立测试库验证。

## 内容与使用

- dev.ps1：设置当前 PowerShell 开发环境。
- start-mysql.ps1、stop_mysql.py：本地独立 MySQL 启停。
- check_environment.py：开发环境检查。
- verify_models.py：在独立临时数据库验证模型，涉及临时建库及清理；使用前阅读脚本和后端说明。
