# MBOSS

企业业务支撑平台。当前先建设平台基座；人力资源及项目相关业务待数据来源和核算规则明确后接入。

当前项目版本：`0.1.0`（开发基线，尚未实现业务功能）。

当前范围、任务状态和后续安排统一维护在 [开发进度追踪](docs/development-progress.md)。

早期[项目统筹评估](docs/plans/project-status-review.md)保留阶段背景，最新交付及下一步以开发进度和实施记录为准。

## 目录

- backend/：Django 平台、目录服务、Session 认证与受保护账号、健康检查、金额工具及锁定依赖。
- frontend/：前端独立工程目录，Vue 工程待初始化。
- scripts/：项目级开发会话、数据库启停及环境检查。
- deploy/：服务器部署配置与脚本目录，当前为约定说明。
- docs/：需求、设计、版本基线与开发说明；handoff/ 为交接材料归档。
- var/：本地上传、导出、日志、数据库及备份，不提交 Git。
- .tools/、.cache/：本地工具程序与缓存，不提交 Git。
- .env.example：无凭证配置模板；实际 .env 不提交 Git。

完整归属见 [项目目录约定](docs/project-layout.md)，日常命令见 [本地开发说明](docs/local-development.md)，技术版本见 [开发基线](docs/development-baseline.md)。

开发约定见 [AGENTS.md](AGENTS.md)：项目维护的每个目录提供中文 README.md；手写代码在关键行和逻辑块补充中文注释，说明用途、业务规则与边界条件，代码调整时同步维护说明。

所有模块及后续系统遵守[权限契约 v1](docs/authorization-contract.md)。通用授权和虚构资源准入已通过，真实模块仍须逐项验收；场景背景见[角色权限规划](docs/role-permission-design.md)。

## 金额工具验证

在项目 Python 环境中执行：

```powershell
cd E:\MBOSS\backend
.\.venv\Scripts\python.exe -B -m unittest kit.test_money -v
```

通用认证、统一范围/字段/委派与受控写后端已通过虚构资源准入，完整隔离 MySQL 测试 229 项通过；AUTH-HR 通用证据已回填，真实文件任务及 HR 矩阵保留对应阶段。开发库未迁移、真实账号和三个业务系统未创建。下一步接公共 API/管理接口及最小前端；见[后端说明](backend/README.md)和[BASE-07 实施记录](docs/plans/authorization-implementation.md)。

本地开发目录为 E:\MBOSS，远程仓库为 https://github.com/L-IV-VI-L/MBOSS 。
