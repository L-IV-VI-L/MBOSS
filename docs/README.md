# 专题文档索引

项目全貌和开发约定从仓库根目录的 [README.md](../README.md) 与 [AGENTS.md](../AGENTS.md) 了解。这里按主题索引 MBOSS 的现行规范、业务规划、实施证据和历史资料。

已有账套请先看[排班与场次登记升级指南](scheduling-upgrade.md)，按部署方式核对备份、迁移、切换、截图识别与回退。首次安装请看[在其他电脑原生或 Docker 部署](deploy-on-another-computer.md)。

## 开发前读什么

12 月 8 日的[两个月验收账本](plans/two-month-cost-acceptance.md)从 HR 建档、出勤和工资一直核到项目月结、公司经营月报与成本分析看板。多岗人工分摊及两个票款看板另有[办理口径](plans/multi-role-and-finance-boards.md)与[离线样例](p1-preview/README.md)。

12 月 7 日的工作台改版、岗位验收与 SQL 对照见[工作台验收记录](plans/workbench-ui-role-performance.md)。可离线打开[交互样例](workbench-preview/README.md)。

12 月 4 日新增的经营、项目及工资口径和每批验收样例见[经营月结与工资实施计划](plans/monthly-business-rules.md)。

1. **定位功能。** 首次接手先读[项目首页](../README.md)和[仓库开发约定](../AGENTS.md)。每次按原图编号找到对应系统条目，读功能要求和验收条件，再查最近一次开发及发布记录。[人力资源 HR-01～26](requirements-progress/人力资源/README.md) · [项目管理 PM-01～33](requirements-progress/项目管理/README.md) · [财务管理 FIN-01～21](requirements-progress/财务管理/README.md) · [开发进度](development-progress.md)
2. **确认业务规则。** 在本机 `C:\Users\lenovo\Desktop\MBOSS原始资料` 按系统打开原图，核对参与人、操作顺序、输入与结果。用户后来明确修订的部分，以最新确认的口径为准。跨系统功能还要确认谁录入、谁引用、谁确认。[业务决策](system-planning/03-待确认事项与决策记录.md) · [数据归属](system-planning/01-系统边界与数据归属.md) · [跨系统业务联系](system-planning/02-跨系统业务联系.md)
3. **核实现状。** 对照当前代码、正式接口和工作台页面。阶段计划、隔离预览和 5184 验收记录各有日期与环境。按功能核实最新证据，再决定本轮补哪一步。[原图逐项核对](plans/three-system-functional-gap-review.md) · [本地运行说明](local-development.md)

例如，绩效方案按已确认的 C-26 开发。HR 独立建方案，项目关联供备选，全员操作给当前成员逐人绑定，个人改选只影响本人。由此可以直接写出验收场景：先给两人选 A，再给其中一人改选 B，刷新后两人的选择分别为 A 和 B。工资取数另行确认。[业务决策记录](system-planning/03-待确认事项与决策记录.md)

原图以本机资料目录中的 `人力资源`、`项目管理系统`、`财务系统` 三个子目录区分。飞书打卡、公众号等对接按外部依赖登记，可独立办理的本地步骤单独验收。业务口径待确认时，在系统条目写明受影响的计算或操作。[三系统需求总览](requirements-progress/总览.md)

首次入职批量导入按 C-29 核对花名册、受限资料和任用取号。预检、提交与台账查回的证据在[HR-02 验收记录](plans/stability-and-next-iteration.md#hr-roster-import)。

个人工资标准按 C-30 核对系统需求、工资规则、任用有效期及薪资权限。登记和换版调用同一套版本服务。三项工资的折算与六类全额补贴用同一名员工的工资试算验收。[工资规则](system-planning/05-薪资核算规则.md) · [HR-16 验收记录](plans/stability-and-next-iteration.md#hr-wage-entry)

批量薪保录入按原图 2.3、工资标准 C-30、实际账单 C-31 和薪资权限契约开发。先核对两种模板的字段，再验空值、分项合计、任职范围、重复上传和确认后取数。[工作台验收](plans/stability-and-next-iteration.md#hr-payroll-workbook)

逐人办理社保时，同步核对 C-31、账单月份的部门权限、并行更正和确认后取数。手工与 Excel 应能继续更正对方登记的版本。[单人社保验收](plans/stability-and-next-iteration.md#hr-social-entry)

工资查询展示社保来源时按工资记录的实发外键核对历史账单。验证同月多任用、后续账单更正、旧合计单及来源权限收回。[HR-22 账单验收](plans/stability-and-next-iteration.md#hr-payroll-social-source)

## 后端和前端分别依据什么

| 工作 | 开发时要落实的规则 | 阅读入口 |
| --- | --- | --- |
| 后端模型与业务服务 | 按系统字典核对字段、类型、稳定编号、数据来源和历史关系，再核对实际模型与迁移。API 负责校验、调用服务和返回结果。业务规则放在模块的 `services/`。金额使用 `Decimal` 和公共金额工具。 | [开发基线](development-baseline.md) · [HR 字典](system-planning/10-HR数据库详细字段字典.md) · [项目字典](system-planning/11-项目管理数据库详细字段字典.md) · [财务表与字段](system-planning/16-财务数据库表与字段设计.md) |
| 后端接口与权限 | 按既有约定定义参数、分页、响应和错误。先限定可访问的对象，再筛选和分页。新增筛选要核对字段明文权。读、写、导出分别鉴权。涉及金额确认、重复提交或并发更新时，按业务规则验证事务和重试结果。 | [API 规范](api-conventions.md) · [统一权限契约](authorization-contract.md) · [模块接入指南](module-onboarding.md) |
| 员工登录与账号管理（HR-24） | 新员工手机号与旧登录名共用 `core.User.username`。开户、改号及改密沿用平台受保护服务，先核对 C-39 与现有账号兼容性。 | [开户验收](plans/stability-and-next-iteration.md#hr-phone-login) · [账号操作](platform-user-guide.md) · [账号服务](../backend/apps/core/services/accounts.py) |
| 前端 UI 与交互 | **统一 UI 设计规范是视觉与交互规则的唯一维护入口。** 沿用 Vue 3、Ant Design Vue 4、共享主题与组件。系统首页按经办任务直接展示功能分组，侧栏沿用同一分组。列表突出常用操作，表单和详情按经办任务分区。覆盖加载、空结果、错误、保存中、成功和撤权状态。 | [UI 规范第 5～9 节](ui-design-spec.md) · [正式前端结构](../frontend/src/platform/README.md) |
| 前后端联验 | 使用正式 API，按钮和字段跟随后端返回的授权。用实际角色从正常菜单办理、保存、刷新回读，再测越权和失败分支。有金额或归属关系时回查原单。UI 按规范检查键盘焦点、窄屏及 200% 缩放。 | [模块准入](module-onboarding.md) · [浏览器测试说明](../frontend/tests/README.md) · [操作指南](platform-user-guide.md) |

### 人力资源和项目管理常见改动

| 要改的功能 | 先核对什么 | 在哪里验证 |
| --- | --- | --- |
| 花名册新增或调整字段（HR-01、HR-04） | 从 HR 字典确认字段属于员工、一次任用还是一段任职。核对建档和补录接口是否都接受该字段，再核对表单、详情、可见权限与筛选权限。年龄和性别优先由有效居民身份证派生，否则读取 HR 有材料依据的核验记录。[HR 字典](system-planning/10-HR数据库详细字段字典.md) · [建档接口](api-conventions.md#花名册入职与补录) · [花名册查询](api-conventions.md#花名册查询与项目经历) | 从「人员花名册」建档、重新打开、补改，用受限账号复查能够看见和筛选的字段。[花名册浏览器用例](../frontend/tests/roster-profile.spec.ts) |
| 撤销误建入职（HR-03） | 按 C-33 核对首次任用、后续人事办理和三系统引用。同步核对新接入的人员引用、原工号占用和 Excel 原行重送。[权限契约](authorization-contract.md) · [撤销接口](api-conventions.md#撤销误建入职) | 测普通账号、错误密码、审计写入失败回滚，以及报销和撤销并发提交。[后端用例](../backend/apps/hr/tests/test_withdraw_hire.py) · [浏览器用例](../frontend/tests/roster-withdraw.spec.ts) |
| HR 建方案，项目选择方案（HR-14、PM-03） | 按 C-26 区分方案、项目备选和个人绑定。项目内个人改选后按该人的绑定回读。工资采用条件另行确认。[业务决策](system-planning/03-待确认事项与决策记录.md) · [方案与绑定接口](../backend/apps/hr/commission_scheme_api.py) | 从 HR 创建方案，到项目详情绑定人员并改选一人，刷新并核对其他成员。[项目人员浏览器用例](../frontend/tests/project-team.spec.ts) |
| 排班发布（PM-23、PM-24） | 按品牌所属部门与已选班次的修订检查发布基线。重发保存当时班次快照。[发布接口](api-conventions.md#项目排班发布) | 从项目排班选择一至七天，核对过期修订、待审改班、原版和新版时间。[发布验收](plans/stability-and-next-iteration.md#pm-schedule-release) |
| 历史工资查询（HR-22） | 先读工资所属月、计薪部门和金额来源，再确认哪些条件取工资快照，哪些需要当次任职的读取权。[工资查询接口](api-conventions.md#已确认工资查询和详情) · [工资数据模型](../backend/apps/hr/payroll_models.py) | 从「工资结果」查询月份区间并打开单笔工资，逐项核对月标准、分段应发、实扣社保、税额和实发。用调岗与跨部门样本查历史归属。[薪资构成验收](plans/stability-and-next-iteration.md#hr-payroll-wage-source) · [接口用例](../backend/apps/hr/tests/test_workbench_payroll.py) · [三系统浏览器用例](../frontend/tests/payroll-processing.spec.ts) |
| 员工本人工资（HR-26） | 从花名册账号选择、工资资源本人归属和字段授权读取。[绑定接口](../backend/apps/hr/account_binding_api.py) | 同部门两名员工分别查询、改绑与解除后在原会话刷新。[浏览器用例](../frontend/tests/payroll-self.spec.ts) |

项目月度目标 PM-12 的办理入口、字段与日期边界已按 C-28 落地。维护时对照月度目标版本和分解明细，同时验证财务采用的是该月最新确认版。[目标接口](api-conventions.md#项目月度目标与每日分解) · [项目月度目标验收](plans/stability-and-next-iteration.md#pm-calendar-budget)

[下载三系统离线操作手册](MBOSS-三系统操作手册.html)后用浏览器打开，在「项目管理 → 经营数据与业绩 → 项目月度目标」查看填报示例、每日分解和更正步骤。在线办理说明见[平台操作手册](platform-user-guide.md#填报确认和更正项目月度目标)。

维护 PM-14 时先核对原图的税率选项、项目条款有效期和月度财务输入版本，再用历史日期和跨月预计日期回查。[接口约定](api-conventions.md#项目收入约定) · [项目验收](plans/stability-and-next-iteration.md#pm-income-plan)

## 完成后维护什么

| 发生什么变化 | 更新位置 | 记录内容 |
| --- | --- | --- |
| 交付一项功能 | 对应系统的需求条目、[开发进度](development-progress.md)、[迭代验收记录](plans/stability-and-next-iteration.md) | 系统条目写办理入口、满足的图示条件及缺口。进度写本轮交付和下一步。验收记录写环境、角色、操作样本、预期与实测结果及提交。发布到 5184 后另记版本与在线复验。 |
| 验收结论或统计变化 | [原图逐项核对](plans/three-system-functional-gap-review.md)、[三系统总览](requirements-progress/总览.md) | 按本次日期和环境补充证据，保留历史盘点日期。需求状态变化时同步统计。 |
| 业务口径、数据归属或字段变化 | [决策记录](system-planning/03-待确认事项与决策记录.md)、受影响的系统条目、归属说明及对应字典 | 口径变更写确认日期和适用范围。字段变更写来源、存储或计算方式。待确认项写明会影响哪个结果。 |
| 接口或权限语义变化 | [API 规范](api-conventions.md)、[权限契约](authorization-contract.md) | 接口变更写请求、响应和兼容行为。权限语义调整先更新契约、影响说明及验证用例。 |
| 操作步骤或公共 UI 规则变化 | [工作台操作指南](platform-user-guide.md)，公共规则变更另更新 [UI 规范](ui-design-spec.md) | 操作指南写用户从哪里进入、怎样办理和核对。公共规则与共享实现同步维护。 |
| 目录职责、运行或部署方式变化 | 受影响目录及上级 README、[本地开发说明](local-development.md)或[部署与恢复说明](local-deployment.md) | 更新实际路径、命令、适用环境和恢复方式。 |

## 现行规范与状态

- [开发进度](development-progress.md)维护当前范围、任务状态、验收结果和下一步。
- [三系统功能需求与开发进展](requirements-progress/README.md)按系统列出 80 项原图需求、实现形式、当前进度和验收要点，另附[项目进展总览](requirements-progress/总览.md)。
- [本地开发说明](local-development.md)维护本机环境、运行入口、开发库和初始账号状态。
- [开发基线](development-baseline.md)和[项目目录约定](project-layout.md)分别说明技术版本和目录归属。
- [统一权限契约 v1](authorization-contract.md)、[API 规范](api-conventions.md)和[统一 UI 设计规范 v1](ui-design-spec.md)分别维护权限、接口和界面规则。
- [平台数据模型](platform-data-model.md)说明现行平台模型、关系和约束。
- [平台使用指南](platform-user-guide.md)和[模块接入指南](module-onboarding.md)分别面向管理员和模块开发者。
- [电脑端内置岗位和开户授权](plans/account-role-presets.md)说明选岗、专项分工、云端预检及安装后复查。
- [本机部署与恢复](local-deployment.md)提供发布、启动预检、备份和恢复操作。
- [Windows Server 原生部署操作手册](windows-server-native-deployment.md)按 `E:\MBOSS` 整理原生部署步骤；IIS、服务托管与正式备份恢复仍待服务器验收。

## 业务规划与评审

- [三系统业务规划](system-planning/README.md)索引项目管理、HR 与财务的边界、数据流、薪资资料和评审稿。
- [决策记录](system-planning/03-待确认事项与决策记录.md)维护已确认业务结论和 Q 类待确认事项。[薪资核算规则](system-planning/05-薪资核算规则.md)维护工资资料和 PAY 类待确认事项。
- [跨系统问题清单](system-planning/08-系统模块与业务数据流问题清单.md)汇总各模块的待答复事项。新版项目导图从业务规划索引进入。[数据库详细设计](system-planning/09-项目管理与人力资源数据库建表方案.md)提供功能与来源追踪，[HR 字段字典](system-planning/10-HR数据库详细字段字典.md)与[项目字段字典](system-planning/11-项目管理数据库详细字段字典.md)维护完整拟定字段。

## 实施与验收记录

- [开发计划与阶段证据](plans/README.md)收录基座计划、实施记录与验收证据。
- [项目管理与 HR 实施归档](plans/pm-hr-implementation.md)记录业务模块阶段交付及联验。
- [数据字典与数据库设计复评](plans/data-dictionary-design-review.md)记录原始需求覆盖、物理字典差异、工资及成本反例和修复验收建议。
- [三系统线路图与实现修订建议](plans/three-system-flow-alignment.md)记录线路图与网页版、字段字典、第 33、34 阶段复验和财务一期的修订建议。
- [三系统原图需求与 5184 工作台实现差距核对](plans/three-system-functional-gap-review.md)按 20 个模块列出原图与现行工作台的 76 项差异、业务口径和验收方法。
- [统一工作台和权限接入计划](plans/unified-platform-onboarding.md)记录待执行的统一登录、三系统正式入口和超管业务权限。
- [财务数据库表与字段设计](system-planning/16-财务数据库表与字段设计.md)维护财务实表、候选业务单据、字段、版本和跨模块归集。
- [平台基座验收清单](plans/platform-acceptance.md)区分已有证据、复验步骤和未完成项。

## 历史与原始资料

- [历史交接资料](handoff/README.md)保留早期需求、业务、数据库和架构设计，供追溯。
- [早期角色权限设计](role-permission-design.md)记录场景与设计背景。现行规则从统一权限契约进入。
- [出勤表来源备注](attendance-source-note.md)记录原始样表位置和整理状态。[工资资料来源](system-planning/05-薪资核算规则.md)记录工资原件与嵌入表格。


## 使用助手

[助手模块](../backend/apps/assistant/README.md) 说明接入、手册版本、权限与验收边界。
