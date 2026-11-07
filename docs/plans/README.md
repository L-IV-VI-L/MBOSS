# 开发计划

本目录保存已讨论的实施方向、构建步骤及其核对记录，供后续开发和验收使用。计划存在不表示对应能力已经实现，实际任务状态仍以[开发进度](../development-progress.md)为准。

## 文件与使用

- [project-status-review.md](project-status-review.md)：2026-11-07 项目现状统筹，汇总已实现、待实现、业务确认、复验结果和下一步优先级。
- [authorization-foundation.md](authorization-foundation.md)：权限基座规则与阶段计划；首版部门等数据范围，数据库 Session 已实施，统一业务策略及页面待后续。第 6 节新增按开发顺序排列的 AUTH-HR-01～17 绩效薪资接入核对清单，供开发者回填证据。
- [authorization-model-review.md](authorization-model-review.md)：上述计划与现有部门、账号、授权模型及迁移草案的字段核对，包含实际验证结果、缺口和实施前检查项。
- [platform-model-review.md](platform-model-review.md)：BASE-04 模型补强、删除影响、事务服务职责与锁定设计、隔离 MySQL 迁移和 83 项阶段验收。
- [module-catalog-implementation.md](module-catalog-implementation.md)：BASE-05 声明、同步、发布摘要、控制锁、最小审计及 125 项复验；目录链路已实现，真实入口联验待后续阶段。
- [authentication-implementation.md](authentication-implementation.md)：BASE-06 Session/CSRF、版本/改密/限流、保护账号与维护入口及完整 164 项验证；下一主任务 BASE-07。
- [authorization-implementation.md](authorization-implementation.md)：BASE-07 统一范围/字段/委派、受控写、API 与并发验收和完整 229 项验证；AUTH-HR 通用证据已回填，真实文件任务和 HR 项待接入。

权限行为以[统一权限契约 v1](../authorization-contract.md)为唯一维护入口，模型结构见[平台数据模型](../platform-data-model.md)。计划和核对记录引用这些约定，不单独改变权限语义。

业务边界讨论仍在 [system-planning/](../system-planning/README.md) 维护。新增或调整本目录的计划时同步本文件和上级文档索引，链接使用相对路径。
