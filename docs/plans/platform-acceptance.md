# BASE-12 本机基座验收与使用说明

更新：2026-11-09。状态：文档与证据汇总子项完成，整体验收进行中。当前验收对象是 0.1.0 平台基座在既有本机环境中的隔离运行，不是正式服务器、空白操作系统重建或三个业务系统上线。

同日后续：按用户“创建初始用户别随机生成了”的要求，核对并初始化本机 mboss_dev，应用现有迁移、发布目录，隐藏交互创建持久 admin。真实 HTTP 登录、首次改密标志和退出已验证；账号数据保留，入口为 http://127.0.0.1:5174 。这不是空白依赖环境重建，也未演练对该持久账号的应急恢复。

## 1. 使用入口和证据边界

- 操作人员使用[平台指南](../platform-user-guide.md)：隔离预览、登录/改密、账号、角色授权/委派、字典审计、私有文件及维护初始化边界。
- 开发者使用[模块接入指南](../module-onboarding.md)：声明、归属、策略调用、输出/事务、UI 与准入反例；规则仍由权限/API/UI 契约维护。
- 部署验证使用[本机部署说明](../local-deployment.md)：清单包、生产 HTTPS/Waitress、停服快照与新库恢复。

本轮核对文档与现有代码、命令帮助及测试记录，未新增运行能力或迁移，不重复执行已通过的完整业务测试来增加数字。下表数量来自已完成的 BASE-11 证据，不能表述成本轮重新运行。

本轮执行了 bootstrap_admin、sync_modules、verify_models.py、release.py 的 `--help`，核对参数和实际源码；仓库 458 个 Markdown 相对链接均可解析，47 个项目维护目录均有 README.md，文档差异空白检查通过。这些是文档校验，不替代交互初始化或新环境运行验收。

## 2. 当前验收矩阵

| 检查项 | 当前结论 | 证据/入口 |
|---|---|---|
| 锁定环境与工程 | 已有本机环境下通过；不是从全新 OS 安装验证 | [开发基线](../development-baseline.md)、[本地环境](../local-development.md) |
| 17 个模型与迁移 | 隔离库列/外键核对通过；同日后续开发库已按用户要求应用现有迁移 | [平台模型](../platform-data-model.md)、test_platform_schema.py、[开发记录](../development-progress.md) |
| 认证、统一策略及当前管理服务 | 最近完整后端 339 项通过 | [BASE-11 记录](local-deployment-implementation.md)、scripts/verify_models.py |
| 超级与普通委派、字典/审计、文件页面 | 12 条真实 Edge 流程在生产配置 HTTPS 下通过 | frontend/tests/workspace.spec.ts、deployment_probe.py |
| 发布、路径、租约及恢复工具 | 11 项工具反例通过 | deploy/tests/test_tools.py |
| 数据库和私有文件一致恢复 | 新库/新文件根恢复后重新启动、真实登录和授权下载字节核对通过 | [BASE-11 记录](local-deployment-implementation.md) |
| 无 HR 依赖的权限接入示例 | 瞬时测试资源及 API 反例通过，不进入生产路由 | [RBAC 测试索引](../../backend/apps/rbac/tests/README.md) |
| 使用与接入说明 | 本轮已按实际代码核对，链接与命令帮助校验 | 本文关联的两份指南 |
| 从全新安装环境完整重建 | 未验收，不能用本机已有 .tools/.venv 代替 | 后续独立环境重建演练 |
| 真实账号初始化/恢复操作 | 本机开发库隐藏交互初始化 admin 和 HTTP 登录已通过；首次改密留给用户，独立恢复演练待完成 | [认证记录](authentication-implementation.md)、[本地操作](../local-development.md) |

## 3. 可重复验证顺序

在已按锁准备的本机仓库根目录执行。以下流程仅操作随机测试库，不能手工把测试库名改成开发库或生产库。

```powershell
Set-Location E:\MBOSS
. .\scripts\dev.ps1
python backend/manage.py check
python backend/manage.py makemigrations --check --dry-run
python backend/manage.py sync_modules
python scripts/verify_models.py
python -m unittest discover -s deploy/tests -v
```

需要验证页面或部署时，再按相应流程构建并执行，不同时开启多种 verify_models 模式：

```powershell
npm --prefix frontend run build
python scripts/verify_models.py --frontend
```

生产部署及恢复验证的完整命令在[本机部署说明](../local-deployment.md)维护。可见预览使用 --frontend-preview，关闭窗口后等待清理结束；它不是上述自动流程的新测试数量。每次结果以实际退出码和完成日志为准，不能只看到浏览器打开就判成功。

验收回填应记录代码/发布包范围、解释器和依赖锁、实际命令、通过/失败数量、关键限制、临时资源清理及目标库状态。日志和截图留在忽略目录，不包含真实凭证或未授权数据；发布摘要只证明内容完整性，不证明代码签名。

## 4. 未完成项与处理时点

| 缺口 | 处理时点与约束 |
|---|---|
| 全新独立依赖环境重建、交互维护流程完整演练 | 下一轮在隔离环境补证；不重置已有开发账号或借恢复演练覆盖其凭证 |
| 公司服务器、正式 TLS/域名、服务身份、自启、监控、容量与异地备份 | 用户要求先验证本机，服务器信息和正式安排后置；BASE-11 不标整项完成 |
| 审计/文件保留期限、物理清理、Session/限流桶清理调度 | 明确保留策略后单独实现和验证；当前不自动清理存量数据 |
| 业务导出、异步任务、业务附件归属 | 需求和调用方明确后接入，AUTH-HR-13/14 仍保留业务待验收项 |
| HR/项目/财务需求、真实归属和输出矩阵 | 按原业务未决清单确认后推进；不补写公式或默认费率 |
| UI 全量交互验收、公共包体积优化 | 按[统一 UI 规范](../ui-design-spec.md)的未完成清单推进，当前构建仍保留体积告警 |

不得把部分已交付子项合并成“BASE-01～12 全部完成”。文档整理轮次未创建账号；同日后续用户授权的本机 admin 初始化见上文。授权契约和锁定依赖未改，整体状态继续在[开发进度](../development-progress.md)维护。
