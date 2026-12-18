# 项目管理数据库迁移

0034 新增场控登记单，0035 为登记版本关联两张可空的私有原图。两步都不回填排班、实播或业绩。上线前备份并复核迁移计划，业务提交后不可直接删除登记表或截图引用。

[0033](0033_week_time_templates.py) 新增按项目直播间和名称唯一的时间模板表，先增加支持自定义编码的检查约束，再移除旧约束，保留 A 至 E 班及既有历史。回退结构前须先核对已生成的自定义班次和模板，避免丢失新数据。

[0032](0032_client_delivery.py) 新增按品牌月份分版的客户月报和回执，并将客户异议作为项目异常的第三种独立来源。

[0029](0029_live_funnel_templates.py) 增补直播间曝光、观看、商品曝光、点击、生单、成交的 UV 口径，供两套漏斗选择。

[0031](0031_host_work_type_review.py) 记录参播当日试用或实习任职按项目部门核验的全职、兼职分类。更正追加版本，保留经办账号与材料索引。

[0028](0028_project_exception_flow.py) 新增品牌项目异常单和各版本办理事件，既有班次、健康灯和财务原单可直接作为业务依据。

[0027](0027_multirole_cost_group.py) 为正式人工来源增加多岗分类。旧批次可按已有版本链办理更正。

[0022](0022_duty_gsv_manager_decision.py)保存部门经理对具体实播段和读数版本的确认金额、经办人及退回原因。

[0021_live_duty_handover.py](0021_live_duty_handover.py) 为现场个人任务、交接端点、读数版本及运营与实播参与段的核准关系建表。原个人 GSV 登记和旧工资不需要补写。

[0020_personal_gsv.py](0020_personal_gsv.py) 新增个人登记版本、截图原件和归因版本关联。既有归因与工资数据不需要回填。

[0019_monthly_metric_optional_duration.py](0019_monthly_metric_optional_duration.py) 允许只收到品牌账单时将实播时长留空。

[0018_project_penalty_report.py](0018_project_penalty_report.py) 新建经理登记的项目月扣罚表。

[0017_project_sales_expense.py](0017_project_sales_expense.py) 新建按项目、业务月和版本唯一的手工费用表，保留首版项目归属、填报人、金额和依据。已有财务来源继续保留在原表。

`0016_violation_occurrence_count.py` 允许为违规事实保存人工核实的正整次数，旧版本无记录时保留空值。

`0015_project_department_transfer.py` 新增转部门记录、当前归属区间标记、结算确认部门和排班发布部门。

`0014_project_health_review.py` 新建健康灯提报记录及复核结果约束。已建项目的当前灯色与历史版本继续从项目档案读取。

存放项目管理模型的 Django 迁移，主数据、房间关系、实播和月度经营表按依赖声明执行。项目成员和实播参与引用 HR 的稳定员工主档。`0003` 建立计划班次、实播计划关联和经营来源，`0004` 建立违规及责任，`0005` 建立财务来源。`0008_project_revenue_estimate` 建立独立的项目收费分段收入预估及复核版本。

`0009_expense_allocation` 建立共享费用分摊版本及守恒约束，并为月结来源增加可空的分摊版本外键。

`0010_business_day_review` 建立品牌业务日无实播确认、撤销及实播失效证据表，并为月度经营表增加可空的无实播来源失效时刻。原业务日与月度记录无需补写。

`0011_target_breakdown_room` 为目标分解明细新增可空的 `project_room_id` 外键及 `ROOM` 范围。更新同名范围约束，原有日期及人员明细保留既有数据与范围。

`0012_live_fact_versions` 为既有实播和参与段补齐版本及前版关系，分批用原参与段主键回填稳定标识。应用迁移时暂停旧版应用的实播写入。

`0013_monthly_metric_live_fact_invalidation` 为月报增加实际采用的实播场次被确认更正的时间字段。

迁移核对遵循[本地开发说明](../../../../docs/local-development.md)。

`0030_host_external_rank` 建立外部排名版本表和来源字典类型 `host_rank_source`。正式来源由字典维护人员核实后启用，使用同一项目、来源、指标和起止日的连续版次留存原件。
