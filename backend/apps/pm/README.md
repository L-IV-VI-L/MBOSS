# 项目管理

## 场次登记

已发布的主播和场控班次直接进入 [场次登记](duty_api.py)。下播后，当班场控或有对应权限的运营核对实播时间、逐人录入 GMV 和消耗，最多随单保存两张原图。运营代填保留当班人员，另记实际提交账号。提交人和当班场控均不能退回或核准。另一名有权限的运营核准后才生成正式场次、参与段、经营区间和个人归因，个人 GSV 仍待独立核定。历史跨班记录按实际人员与时段去重。

罗盘直播大屏取「直播间成交金额」和「投放消耗（店铺绑定）」。请先核对直播间累计值与个人时段，尤其是多人轮播。主图仅自动补齐单主播的空白金额。多人或补充图须按人点选。所有金额都可手动调整，最终保存输入框中的数值和原图。识别需 Windows 简体中文 OCR，缺少该能力时仍可手填、留存和核准。

周排期“换人”使用独立复核。通过后以申请人的现行权限单独发布这一班并保留旧快照。换主播后同一场控须重核金额、截图并重提，换场控后由接替人重新填写。已实播的业绩按原台账更正。

## 周排期和检索

工作台沿用 `pm.shift`、项目部门和直播间成员权限。[周排期接口](week_schedule_api.py) 在 `/api/pm/shifts/` 下提供以下操作。

| 路径 | 读取与写入 |
| --- | --- |
| `calendar/` | 按项目直播间、首末业务日分页，最多 31 天。合并装载人员、任职、可选名单及发布版本。 |
| `time-templates/` | 按房间读取和新建命名时间模板。每个时段只保存开始和结束钟点。 |
| `time-slots/` | 提交 `project_room_id`、`business_date` 和 `segments`，可给当天或未来某天直接添加一个或多个时段。无需模板，结束早于开始时跨至次日。 |
| `time-templates/apply/` | 选定模板和日期后整批生成独立草稿。同一时段保留原安排，重叠或日期无效时整批回滚。 |
| `crew/` | 逐项提交班次编号、基线版本及修改的角色。省略的角色不变，主播空数组或场控空值表示明确清空。 |
| `<班次编号>/withdraw-publication/` | POST 传入 `project_room_id`、`release_id`、`base_revision_no` 和 `change_reason`。仅撤销选中时段的发布，返回 `pending` 表明是否待审。 |

周排期只向有班次取消权和原批次重发权的用户返回符合条件的 `withdrawal`。直接撤销为 `DIRECT`，需要历史审核为 `REVIEW`。办理时再次核对权限、版本、当前发布和执行状态。审核通过或直接撤销后，班次恢复为草稿，发布详情在原快照旁标记「该版已撤销」。

周月视图和台账共用现有班次、参与人、修订与发布表。班次发布使用原发布接口。界面核对当前已发布版本的主播后提供分人复制文案，未调用公众号发送接口。

项目列表用单次读取快照复用授权来源，逐行校验项目范围、成员字段及脱敏规则。查询结果和授权不会跨请求缓存。

[项目月结工作区接口](month_workspace.py) 按结算月列出当前岗位可见的品牌项目、核对版和确认结果。经办人与只读岗位分别从月结核对、月结结果进入，项目编号和名称按字段权限返回。选定项目后，工作区读取该版本的核对项、来源和结果，试算与确认沿用原有月结接口。

[客户交付接口](client_delivery_api.py) 将确认月结生成按版保存的对客月报，下载使用对客字段白名单。每份回执绑定具体版本，客户异议与待分派异常在同一事务中登记。

[经营异常](exception_api.py) 按品牌项目与经营月登记日报、健康灯或客户月报回执异常，分派给在岗项目成员，反馈后由部门经理复盘。

[直播业绩登记与交接](duty_api.py) 支持本人在场时留存支付指标读数、共用交接原图及独立运营核准。[交接模型](duty_models.py) 按班次、成员和实际业务时刻记录版本。支付口径待核期间，工资继续只采用原有已确认的绩效来源。

[个人 GSV 登记](self_gsv_api.py) 允许本人按实际参与段保存上播和下播读数、留存与查阅截图，部门经办核对后生成经营归因版本。账号绑定、项目历史部门和动作权限由[资源声明](self_gsv_declaration.py)限定。

[品牌账单接口](brand_statement_api.py) 按归属月查询、登记和更正项目的最终 GSV，核对当前经理及历史字段权限。

[场次指标接口](funnel_api.py) 按实播权限登记、查看、确认和更正来源，另行核对全局口径维护权限。

[收入看板接口](revenue_board_api.py) 在获准的结算范围内查询收入、月均及原单。[看板声明](revenue_board_declaration.py) 沿用确认时部门。

[主播数据查询接口](host_report_api.py) 按开播业务日查询实播时长，按确认的个人 GMV 和完整参播时段计算小时均成交排名。[用工核验](host_work_type.py) 处理试用、实习主播的用工材料与版本。[报表权限声明](host_report_declaration.py) 定义独立菜单、本人和历史项目部门范围。

[project_penalty_api.py](project_penalty_api.py) 提供项目详情里的月度扣罚登记及扣罚前后结款预估。

[labor_api.py](labor_api.py) 投影已确认人工分摊的人员分类、项目、计量依据及来源版本。

[live_share_api.py](live_share_api.py) 按人员成本及全部目的项目的授权提供主播分摊预览、人工待分摊和版本确认。
[count_share_api.py](count_share_api.py) 预览和确认岗位人工的项目范围，部门选择和项目写入分别鉴权。

[shift_filters.py](shift_filters.py) 处理排班列表筛选，复用班次详情的计划成员和历史任职校验。

[violation_api.py](violation_api.py) 按原实播与排班交叉授权查看原单。[violation_workflow.py](violation_workflow.py) 提供按业务日选参与段、登记、更正、独立复核及公司规则发布。已有只读权限和新增办理权限独立配置。

[operating_scope.py](operating_scope.py) 为排班、实播及个人业绩原单声明只读本人关系。实播详情与列表共用授权和字段投影。

[project_management_api.py](project_management_api.py) 在项目人员详情按日期列出分管经理及其各项目的负责人，并按来源权限裁剪行和姓名。

`department_transfer_api.py` 与 `transfer_declaration.py` 管理项目转部门的入口、行与字段权限。`transfer_models.py` 保留审批记录，`historical_ownership.py` 统一原单的部门归属，`transfer_middleware.py` 在正式业务请求前应用到期记录。

`project_health_api.py` 承接项目档案中的健康灯提报与复核，在当前账号实际关联的项目角色范围内办理。

[month_metric_filters.py](month_metric_filters.py) 限定月报可筛选的历史名称与业务月份。列表的归属、金额投影和待复核状态沿用 `MonthlyMetrics`，图表使用同一批结果。
同一次月报查询按同一数据库快照读取列表、原单版本和两项总额，期间确认的新版在下次查询生效。

[income_plan_api.py](income_plan_api.py) 按业务日期读取项目结款条件、开票税率和预计回款日。预估金额还核验上月 GSV 来源的可见范围。

[project_sales_api.py](project_sales_api.py) 提供项目详情的销售费用月度查询、分页历史和部门经理登记接口。

`budget_declaration.py`、`budget_api.py` 声明项目月度目标权限并接入有效自然日分解、确认、更正与逐日回读。

`project_team_api.py` 提供项目详情并分别投影人员、初始目标、收费条款和适用方案。正式建档需负责人和 1–5 名主播；实际房间角色和项目管理岗位可后配，绩效可在排班后补齐。

[shift_candidates.py](shift_candidates.py) 按完整计划时段解析主播、第二名主播及场控，并按同一房间角色与 HR 任职复核写入及详情。
[shift_staffing_api.py](shift_staffing_api.py) 对排班和发布候选按页提示任职变化，按编辑权和两版任职的字段及部门权限预览、确认。
[shift_repeat_api.py](shift_repeat_api.py) 预览日期可用性，按原班次版本核验并批量生成独立草稿，沿用正式建班冲突检查。

[shift_location_api.py](shift_location_api.py) 在排班创建范围内分页提供可选项目和该项目的直播间关联，房间名称沿用字典授权。

[schedule_release_api.py](schedule_release_api.py) 处理候选、发布和重新发布。计划人员按班次和任职授权投影，历史名单取发布快照，并复核当时所属部门。

[shift_review.py](shift_review.py) 为通过、驳回改班申请提供原计划与拟改计划的对照。两份快照按各自版本及当前班次的授权返回。

正式实播、参与段、场次经营区间及个人归因通过 `live_workbench.py` 办理。使用 `live_declaration.py` 的项目部门和字段授权，复用原有实播、指标确认与更正版本服务。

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

统一工作台通过正式接口办理客户和项目建档、直播间及成员维护、排班、直播间日时点经营读数登记和确认。月度经营指标与项目月结按所属月项目版本的部门筛选，每个项目月取最近一次确认版。来源变更时标注待复核并停用受影响金额。经营读数和月结金额服从各字段配置的明文、掩码和隐藏规则。

labor_api.py 发布按完整确认实播时长形成的人工分摊，按目标项目部门逐行授权并显示工资与单位社保的来源版本。

[multirole_share_api.py](multirole_share_api.py) 办理同人月多岗人工的依据、试算、确认和历史核对。当前成本、提成、去向项目以及更正前的项目范围分别授权。

[close_api.py](close_api.py) 按该月有效项目部门提供月结核对单及确认动作。经办人按来源行核对费用用途，确认后可查冻结的管理费用分类及原单。

[外部排名接口](external_rank_api.py) 支持项目岗位按完整期间查看获准的来源榜单。经办人预检并确认 CSV 或 XLSX 后，正式版本保存来源名称、指标、期间、员工编号、原名次和文件。更正保留历版，可分别授权查看与下载。

[capture_preview_api.py](capture_preview_api.py) 在已确认场次内，按当前岗位可写字段返回区间或漏斗截图候选值。[funnel_api.py](funnel_api.py) 管理逐场来源及月度同口径汇总，两个 UV 模板和分母定义见[场次及跨场操作说明](../../../docs/plans/stability-and-next-iteration.md#pm-screenshot-uv)。

[目标进度接口](board_progress_api.py) 对项目月的实际结款、最终 GSV 和有效月度目标分别核验授权，并提供同项目上一等长期间对标。[净利润排名](profit_ranking.py) 按月结冻结版本的项目、部门、等级筛选，以已结月份求和和排名。
