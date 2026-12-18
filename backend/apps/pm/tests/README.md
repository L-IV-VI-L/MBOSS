# 项目管理测试

[场次登记回归](test_shift_registration.py) 使用独立账号验证场控填报、运营代填与独立核准、跨部门及只读拒绝、双主播、跨班实播、核准回滚、临时换人、原图权限及退回重填。[经营截图回归](test_operating_ocr.py) 用合成词框验证两项罗盘金额、相邻栏目隔离及复读消歧。仅在隔离测试库运行。

[test_week_schedule.py](test_week_schedule.py) 使用正式登录与授权验证多日套用、独立换角色、空时段、双主播、跨日、并发版本、回滚、发布名单和按页查询次数。与排班服务、任职复核和发布测试一起运行。

撤销发布用例覆盖同批其他班次不变、人员保留、重发与旧版本冲突、历史快照标记、旧批次通知失效、收回权限、历史审批、回改期限和实播保护。

[test_shift_staffing_api.py](test_shift_staffing_api.py) 验证排班任职复核、摘要防过期、跨部门与字段权限、发布候选及取消例外。
[test_shift_repeat.py](test_shift_repeat.py) 验证复用日期预览、跨夜班次、权限、幂等重试及批量冲突回滚。

[客户交付测试](test_client_deliveries.py) 覆盖独立交付版本、异议与确认回执隔离、来源撤权、对客字段白名单、过期版本和重试。

[截图预览](test_operating_ocr.py) 覆盖标签、缺值及原图单位；[场次漏斗](test_session_funnel.py) 核对来源确认和同模板汇总。[项目进度与利润](test_progress_and_profit.py) 覆盖有效目标、上期对标、历史部门与等级、并列排名及字段权限。

[项目异常流程测试](test_project_exceptions.py) 验证角色、真实原单、办理状态、退回重办、重复请求及执行人离任后的权限。

[截图识别测试](test_self_gsv_ocr.py) 验证金额标签、空间位置、单位、本人权限、撤权和识别中的留存版本更换。[识别器测试](test_gsv_ocr_engine.py) 核对本机 OCR 调用和故障处理。

[个人 GSV 验证](test_self_gsv.py) 以真实账号检查截图、按月汇总、部门复核、撤权、版本冲突和薪资来源更正。

[test_brand_statements.py](test_brand_statements.py) 验证品牌月报换版、跨月收单、重复提交、字段权限及原实播来源失效。

[test_revenue_board.py](test_revenue_board.py) 核对收入跨页汇总、空月与零额、历史项目字段、更正及来源权限。

[test_operating_scope.py](test_operating_scope.py) 覆盖主播报告及参与段权限交集、重叠与更正、按员工分页、历史项目名称及主播账号解绑。小时均成交用例覆盖跨页并列、零 GMV、缺依据、失效来源、精确秒数和受限账号；试用、实习用例核对材料、版本和归类筛选。

[test_project_penalties.py](test_project_penalties.py) 验算 7,000 元结款预估及零扣罚、旧财务原单、并发更正和历史部门限制。

[test_labor_basis.py](test_labor_basis.py) 与 [labor_basis_data.py](labor_basis_data.py) 分别验证项目数、时长、原单金额及跨资源字段授权。

[test_metric_board.py](test_metric_board.py) 与 [metric_board_data.py](metric_board_data.py) 使用两部门 22 份月报，核对跨页汇总、版本、失效来源和多角色字段范围。

[test_monthly_refund_query.py](test_monthly_refund_query.py) 用真实岗位账号查询项目月报，核对可见确认版本、零分母、失效来源和比例字段的授权。

[test_violation_workbench.py](test_violation_workbench.py) 回查次数、人工等级、实际处理及来源授权；场控跨班范围另在经营权限用例回归。

[test_live_workbench.py](test_live_workbench.py) 另验累计区间的两端原数、重试、回跳、字段裁剪及更正版本。

[test_shift_operating.py](test_shift_operating.py) 验证五班及全天数值、累计差额、区间缺口、跨班重复和字段可见范围。

[test_operating_scope.py](test_operating_scope.py) 对照两位场控的三个班次、主播个人归因及上下级部门，检查列表、详情、换班、解绑和字段隔离。

[test_management_team.py](test_management_team.py) 验证同一经理分管两个项目、负责人和经理分别换任、历史及权限。浏览器使用同一组 [项目人员样例](management_team_data.py)。

`test_department_transfers.py` 验证提报与复核权限、追溯日期、未来日期及原单归属，`department_transfer_data.py` 为三个普通岗位生成隔离测试数据。

`test_health_review.py` 覆盖负责人、复核人、在职期限、重复提交、驳回后重新提报、历史版本和既有排班。`health_review_data.py` 为 MySQL 与 Edge 测试建立独立的项目成员账号。

[test_workbench_business.py](test_workbench_business.py) 从普通账号办理单主播及双主播排班、选择场控、验证份额、幂等和班次详情。

排班发布还核对不同基线重试、改班后原快照、跨部门及班次修订字段撤权。

[test_workbench_changes.py](test_workbench_changes.py) 验证收入约定在历史日期、跨月、同日更正、并发版本和受限账号下的行为。

[test_sales_expenses.py](test_sales_expenses.py) 核对更正、幂等、并行办理的财务草稿、历史月结、字段权限和填报的原部门归属。

`test_project_lifecycle.py` 和 `test_workbench_changes.py` 核对有效自然日分解、尾差、确认后更正、来源采用及字段权限。

- `test_schema.py` 检查隔离 MySQL 库迁移后的项目表、列、外键和约束，并验证项目接口在权限统一接入前未挂载。
- `test_projects.py` 检查建档、重试防重、事务回滚及并发取号。
- `test_operations.py` 检查人员角色、实播参与及月度经营来源版本。
- `test_business_days.py` 检查跨日实播冲突、无实播确认和撤销历史、零值月度汇总完整性及来源失效后的月报重查。
- `test_scheduling.py`、`test_metrics.py` 检查跨日班次、发布快照、经营区间及个人 GSV 来源。
- `test_violations.py`、`test_finance_inputs.py` 检查违规事实、责任、财务来源和更正版本。
- [test_violation_grading.py](test_violation_grading.py) 检查跨项目累计、跨午夜、独立复核、配置与历史版本。浏览器用 [violation_grading_data.py](violation_grading_data.py) 模拟一人在两个项目上班。
- `test_business_workflow.py` 使用合成数据联验 PM 建档与 HR 方案确认。
- `test_business_preview.py` 核对隔离预览的随机库、回环、CSRF 和请求边界。
- `business_browser.py` 由 `--business-browser` 或 `--business-preview` 显式启动，使用测试 URL 配置连接已构建的业务页面和实际服务。
- 从仓库根目录运行 `python scripts/verify_models.py` 执行隔离验证。
- [外部排名回归](test_external_host_ranks.py) 覆盖整榜预检、原件与重复确认、版本竞争、并列名次、成员截止日、项目范围及下载撤权。
- [多岗人工测试](test_multirole_shares.py) 核对两岗余额、已计薪提成、实播权重、权限、原单更正及尾差，与浏览器的[隔离样例](multirole_data.py)配套。
- `test_live_duty.py` 用已发布排班核对一场直播的个人归属、共用交接截图、更正后双方重新核对、跨午夜及临时顶班。主播待播用例核对首页数量、跨月预览、两端读数、场控与指定班次隔离。`test_duty_ocr.py` 固定罗盘两栏指标名和金额不完整时的识别行为。
