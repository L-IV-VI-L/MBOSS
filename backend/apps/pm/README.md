# 项目管理

本应用维护客户、品牌项目、直播间及人员参与等业务资料。正式字段依据见[项目管理字段字典](../../../docs/system-planning/11-项目管理数据库详细字段字典.md)。

- `models.py` 保存客户和月度编号、品牌项目及属性版本、收费条款、直播间和项目关系、项目成员、月度目标、实播时段与参与事实、月度经营版本。
- `schedule_models.py` 管理排班、发布快照和通知记录。`metrics_models.py` 保存读数、经营区间和归因来源。`violations_models.py` 保存违规事实和责任，`finance_input_models.py` 保存财务来源版本。
- `project_lifecycle_models.py` 保存月度目标拆分。`allocation_models.py` 和 `month_result_models.py` 保存人工成本分摊和经营结果的确认版本及来源。
- `business_day_models.py` 保存全品牌业务日的无实播确认、撤销及触发失效的场次证据。
- [migrations/](migrations/README.md) 保存 Django 迁移。
- [services/](services/README.md) 实现客户与品牌建档、首月目标、人员角色、实播和月度经营版本的事务写入。项目层成员的直播间关联留空，该范围由业务事务防重。
- [tests/](tests/README.md) 验证迁移和建档事务，并与 HR 联验。

实播可关联同一直播间的发布班次，也可单独记录。个人 GSV 采用同参与段、同覆盖区间的已确认来源。项目月结引用确认的收入、费用和人工分摊，并保留版本以供看板和复核查询。业务资源按统一权限计划接入。 [实施归档](../../../docs/plans/pm-hr-implementation.md)

标准经营读数 CSV 支持从已确认场次和参与段批量登记草稿。排班通知按发布版本保存意图和实际回执。两者的使用入口均在业务预览。
