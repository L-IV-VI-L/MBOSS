# 专题文档索引

项目全貌和开发约定从仓库根目录的 [README.md](../README.md) 与 [AGENTS.md](../AGENTS.md) 了解。这里按主题索引 MBOSS 的现行规范、业务规划、实施证据和历史资料。

## 现行规范与状态

- [开发进度](development-progress.md)维护当前范围、任务状态、验收结果和下一步。
- [本地开发说明](local-development.md)维护本机环境、运行入口、开发库和初始账号状态。
- [开发基线](development-baseline.md)和[项目目录约定](project-layout.md)分别说明技术版本和目录归属。
- [统一权限契约 v1](authorization-contract.md)、[API 规范](api-conventions.md)和[统一 UI 设计规范 v1](ui-design-spec.md)分别维护权限、接口和界面规则。
- [平台数据模型](platform-data-model.md)说明现行平台模型、关系和约束。
- [平台使用指南](platform-user-guide.md)和[模块接入指南](module-onboarding.md)分别面向管理员和模块开发者。
- [本机部署与恢复](local-deployment.md)提供发布、启动预检、备份和恢复操作。

## 业务规划与评审

- [三系统业务规划](system-planning/README.md)索引项目管理、HR 与财务的边界、数据流、薪资资料和评审稿。
- [决策记录](system-planning/03-待确认事项与决策记录.md)维护已确认业务结论和 Q 类待确认事项。[薪资核算规则](system-planning/05-薪资核算规则.md)维护工资资料和 PAY 类待确认事项。
- [跨系统问题清单](system-planning/08-系统模块与业务数据流问题清单.md)汇总各模块的待答复事项。新版项目导图从业务规划索引进入。[数据库详细设计](system-planning/09-项目管理与人力资源数据库建表方案.md)提供功能与来源追踪，[HR 字段字典](system-planning/10-HR数据库详细字段字典.md)与[项目字段字典](system-planning/11-项目管理数据库详细字段字典.md)维护完整拟定字段。

## 实施与验收记录

- [开发计划与阶段证据](plans/README.md)收录基座计划、实施记录与验收证据。
- [项目管理与 HR 实施归档](plans/pm-hr-implementation.md)记录业务模块阶段交付及联验。
- [平台基座验收清单](plans/platform-acceptance.md)区分已有证据、复验步骤和未完成项。

## 历史与原始资料

- [历史交接资料](handoff/README.md)保留早期需求、业务、数据库和架构设计，供追溯。
- [早期角色权限设计](role-permission-design.md)记录场景与设计背景。现行规则从统一权限契约进入。
- [出勤表来源备注](attendance-source-note.md)记录原始样表位置和整理状态。[工资资料来源](system-planning/05-薪资核算规则.md)记录工资原件与嵌入表格。
