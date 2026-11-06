# MBOSS

企业业务支撑平台。当前先建设平台基座；人力资源及项目相关业务待数据来源和核算规则明确后接入。

当前项目版本：`0.1.0`（开发基线，尚未实现业务功能）。

当前范围、任务状态和后续安排统一维护在 [开发进度追踪](docs/development-progress.md)。

## 目录

- backend/：Django 平台骨架、配置、健康检查、金额工具及锁定依赖。
- frontend/：前端独立工程目录，Vue 工程待初始化。
- scripts/：项目级开发会话、数据库启停及环境检查。
- deploy/：服务器部署配置与脚本目录，当前为约定说明。
- docs/：需求、设计、版本基线与开发说明；handoff/ 为交接材料归档。
- var/：本地上传、导出、日志、数据库及备份，不提交 Git。
- .tools/、.cache/：本地工具程序与缓存，不提交 Git。
- .env.example：无凭证配置模板；实际 .env 不提交 Git。

完整归属见 [项目目录约定](docs/project-layout.md)，日常命令见 [本地开发说明](docs/local-development.md)，技术版本见 [开发基线](docs/development-baseline.md)。

角色权限关系、场景与基座实现建议见 [角色权限规划](docs/role-permission-design.md)。

## 金额工具验证

在项目 Python 环境中执行：

```powershell
cd E:\MBOSS\backend
.\.venv\Scripts\python.exe -B -m unittest kit.test_money -v
```

Django 平台骨架已完成，启动与验证见 [后端说明](backend/README.md)。已生成平台模型与初始迁移草案，并在独立测试库验证；开发库尚未落表，认证权限引擎和前端待实现。模型说明见 [平台数据模型](docs/platform-data-model.md)。

本地开发目录为 E:\MBOSS，远程仓库为 https://github.com/L-IV-VI-L/MBOSS 。
