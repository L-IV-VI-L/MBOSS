# 开发计划

本目录保存已讨论的实施方向、构建步骤及其核对记录，供后续开发和验收使用。计划存在不表示对应能力已经实现，实际任务状态仍以[开发进度](../development-progress.md)为准。UI 记录只保存实施证据，统一规则见[UI 设计规范](../ui-design-spec.md)。

## 文件与使用

- [电脑 Web 端内置岗位与开户授权](account-role-presets.md)列出六个常用岗位、三个专项角色、三个系统全功能角色、分配步骤、云端预检和隔离验收用例。

- [桌面 Web 逐页设计与复核](web-ui-main.md)列出各入口的任务、控件、视觉重点及浏览器验证结果。

- [财务首页和项目异常的整月验收](agency-month-workflow.md)列明三项金额的原单、异常岗位流转、退回补证及月结预期。

- [双项目跨两个月的三系统验收账本](two-month-cost-acceptance.md)按岗位列出建档、排班、上传出勤、工资、票款、项目月结与公司出表的输入和预期金额，也是 FIN-19 的对账样本。

- [多岗人工、收入与开票、回款分析](multi-role-and-finance-boards.md)记录三项 P1 的分摊口径、财务取数与岗位验收。

- [工作台、岗位权限与查询性能验收](workbench-ui-role-performance.md)记录三系统入口、账号批量分配、浏览器复核与 MySQL 实测。

- [经营月结、项目人工与工资规则实施计划](monthly-business-rules.md)列出 12 月 4 日的 23 项业务决定、各岗位办理入口及可复算的验收数据。

- [下一轮开发计划与稳定性验证](stability-and-next-iteration.md)记录 11 月 21 日的全量回归、预览导航断点、同月金额对账样本及下一轮验收条件。

- [项目管理与 HR 实施归档](pm-hr-implementation.md)：按业务开发文档记录每批模型、功能、验证和待确认事项。

- [数据字典与数据库设计复评](data-dictionary-design-review.md)记录原始需求覆盖、物理字典差异、工资及成本反例和修复验收建议。

- [三系统线路图与实现修订建议](three-system-flow-alignment.md)记录线路图与网页版、字段字典、第 33、34 阶段复验和财务一期的修订建议。

- [三系统原图需求与 5184 工作台实现差距核对](three-system-functional-gap-review.md)保留 2026-11-21 的逐项证据、9 条跨系统衔接及待确认口径。

- [三系统首轮开发与验收交接](three-system-first-round-handoff.md)汇总经办入口、待定财务口径及同项目同月的复验样本。

- [统一工作台和权限接入计划](unified-platform-onboarding.md)记录统一登录、按系统授角色、四层权限和超管自动全权，待财务数据库设计评审后执行。

- [platform-acceptance.md](platform-acceptance.md)：BASE-12 使用与模块接入说明、现有本机验收证据、复验顺序及独立环境重建等未完成项。

- [dictionary-audit-implementation.md](dictionary-audit-implementation.md)：BASE-09 字典模型、显式权限接入、只读审计查询、界面及隔离验收。

- [delegated-management-implementation.md](delegated-management-implementation.md)：BASE-08 普通委派读取契约、页面与反例验证，完整 285 项后端和 9 条浏览器流程通过。

- [ui-redesign.md](ui-redesign.md)：设计技能安装、浅色后台 UI 调整、版本约束及隔离浏览器预览。
- [private-files-implementation.md](private-files-implementation.md)：BASE-10 私有文件、上传限制、逐次下载授权及逻辑撤销的实施与验证边界；业务导出/任务后续接入。
- [local-deployment-implementation.md](local-deployment-implementation.md)：BASE-11 本机发布包、生产 HTTPS、日志轮转和离线数据库/文件恢复演练；不代表正式服务器已部署。

- [frontend-foundation-implementation.md](frontend-foundation-implementation.md)：BASE-02 精确依赖锁、BASE-03 前端联验及 BASE-08 最小超级管理页面的阶段证据，普通委派后续交付另见上文。

- [api-management-implementation.md](api-management-implementation.md)：2026-11-09 BASE-03 后端公共规范、受保护管理 API 及当时完整 261 项验证；同日后续前端联验见 frontend-foundation-implementation.md。

- [project-status-review.md](project-status-review.md)：2026-11-07 项目现状统筹，汇总已实现、待实现、业务确认、复验结果和下一步优先级。
- [权限基座计划](authorization-foundation.md)记录设计、建设顺序和准入要求。第 6 节维护 AUTH-HR-01～17 的核对与证据。
- [authorization-model-review.md](authorization-model-review.md)：上述计划与现有部门、账号、授权模型及迁移草案的字段核对，包含实际验证结果、缺口和实施前检查项。
- [platform-model-review.md](platform-model-review.md)：BASE-04 模型补强、删除影响、事务服务职责与锁定设计、隔离 MySQL 迁移和 83 项阶段验收。
- [BASE-05 模块目录实施记录](module-catalog-implementation.md)保留声明、同步、控制锁与首次隔离验证证据。
- [BASE-06 认证实施记录](authentication-implementation.md)保留 Session、CSRF、凭证限流、保护账号和维护入口的阶段验收证据。
- [BASE-07 统一授权实施记录](authorization-implementation.md)保留范围、字段、委派、受控写、API 和并发验收的阶段证据。AUTH-HR 逐项状态见权限基座计划。

权限行为以[统一权限契约 v1](../authorization-contract.md)为唯一维护入口，模型结构见[平台数据模型](../platform-data-model.md)。计划和核对记录引用这些约定，不单独改变权限语义。

业务边界讨论仍在 [system-planning/](../system-planning/README.md) 维护。新增或调整本目录的计划时同步本文件和上级文档索引，链接使用相对路径。
