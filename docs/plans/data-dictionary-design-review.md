# MBOSS 数据字典与数据库设计复评

评估日期为 2026 年 11 月 16 日。评估对象为正式仓库的项目管理、HR 数据字典及对应模型、迁移和业务服务，财务按原始脑图与当前交接范围评估。三名复核者独立执行相同任务，主审合并取证并验证主要反例。本文中的建议待实施，验证结果见第 6 节。

## 1. 评估依据与范围

本轮重新读取《工资计算方式.docx》正文及四个文本表格，检查三份嵌入工作簿的字段、公式结构。读取本会话财务脑图，并对照早期 HR 需求、业务说明、旧建表资料和后续 C-16～C-22 决策。原工资文件直接可读，项目导图与薪资参考工作簿本轮通过正式整理文档复核，未重新取得对应原件。旧驾驶舱采用已有取证文档，本轮未重新抓取历史站点。旧考勤样表沿用既有仅保存状态。

原始要求包括工资组成、出勤折算、三类合作提成、招聘里程碑、专项奖励、人工调整，以及项目经营与财务收入、开票、回款、报销和成本。旧材料中出勤不参与工资、内置个税和单人单项目单规则等内容已由后续确认修订。具体个人 GSV、个人结款率、完成率和成本归属等未决口径继续按原问题处理。 [工资资料与来源](../system-planning/05-薪资核算规则.md) · [早期需求](../handoff/docs/01-需求分析文档.md) · [早期业务说明](../handoff/docs/02-业务逻辑说明.md) · [项目导图整理](../system-planning/07-项目管理系统需求与HR衔接梳理.md) · [决策记录](../system-planning/03-待确认事项与决策记录.md) · [参考规则](../system-planning/13-绩效方案自定义规则设计.md) · [旧驾驶舱取证](../system-planning/12-旧数据驾驶舱业务口径核对.md)

实现核对覆盖全部 HR、PM 模型的物理字段、显式约束、显式索引与迁移终态。重点追踪人员、出勤、绩效、工资、社保、付款、成本分摊和月结的正常服务入口及现有测试。公共平台按相关外键、加密、文件和权限契约核对。验证使用合成资料和独立内存库，现有 MySQL 数据库实际结构、迁移应用记录、存量数据质量和并发性能仍待专项验证。

## 2. 四个维度的判断

| 维度 | 评估 | 依据与主要缺口 |
| --- | --- | --- |
| 合理性 | 主干结构与已确认业务相符，适合继续迭代 | 稳定员工身份、任用、任职分离，品牌与直播间分离，计划与实播分离，输入、方案和结果分别版本化。需要补强跨版本业务身份与消费规则 |
| 完整性 | HR、项目主链覆盖较充分，三系统完整业务仍有缺项 | 财务权威单据、核销、报销审批、财报文件待设计。字典物理映射、人员成本纳入范围、跨期归属与证据保留仍待补齐 |
| 健壮性 | 已有事务、来源幂等、冻结与加密保护，四项反例需要优先修复 | 两项工资重复计入、一项费用重复归集、一项上游更正未传递到新成本消费，均在内存库通过现有服务复现；最终复核另发现个人社保重复累计历史实发版本，误阻止合法补差 |
| 可维护性 | 表归属清楚，文档与版本查询语义存在漂移 | 字典包含不同阶段的候选和实际结构。“最新草稿”“最新确认”“最新已冻结消费”在不同服务中存在不一致实现 |

已有设计应继续采用，包括按任用保存历史工号、保护历史外键、来源稳定键与修订链、Decimal 金额、缺失与确认零区分、税额绑定应发指纹、个人社保与单位社保分离、工资和成本认证加密。跨行约束已由多处事务及稳定父行锁处理。其效果应结合服务和数据库约束共同评估。 [设计总览](../system-planning/09-项目管理与人力资源数据库建表方案.md) · [人员服务](../../backend/apps/hr/services/employment.py) · [工资服务](../../backend/apps/hr/services/payroll.py) · [金额加密](../../backend/apps/hr/services/payroll_crypto.py)

### 原始需求到数据对象的覆盖

| 原始业务要求 | 主要承载对象 | 评估 |
| --- | --- | --- |
| 花名册、入离职与再入职 | employee、employment、assignment、position | 稳定身份与工号周期合理，岗位字典需补全 |
| 工资组成与出勤折算 | wage_standard/item、attendance_month/evidence、payroll_record/line | 有来源与分段结构，自定义计薪规则继续按 PAY-01/02 确认 |
| 直播间角色及管理岗提成 | member_plan、performance_plan/version/component/rule、performance_input/source | 有范围、规则与来源版本，管理覆盖和个人 GSV 口径需逐方案确认 |
| 招聘与非项目专项 | special_event、performance_item、payroll_adjustment | 有招聘任用与里程碑、个人受益任用，累计或增量奖励及专项分配口径仍待确认 |
| 个税、社保、实发与付款 | tax_input、social_input/item、payroll_record、payment_feedback | 税额与应发绑定，付款接口字典及多交易设计需补 |
| 品牌、直播间与有效参与 | project/version、project_room、project_member | 能保存品牌和房间层级及期间，符合后续 C-21/22 |
| 排班、替班与实播 | shift/participant/change、schedule_release/item/notification、live_session/participant | 计划与事实及修订可表达，外部通知与审批规则按阶段验收 |
| 截图、累计读数、区间与归因 | metric_capture/value、session_metric、performance_attribution | 有来源和区间版本，高阶指标定义及权威归因按 PM-09 核对 |
| 月目标及预算分解 | monthly_target、target_breakdown | 有目标版本及分解粒度，具体权重与 ROI 使用规则需与方案对应 |
| 预估、确认收入及收付款反馈 | project_terms、project_revenue_estimate、settlement_feedback | 能区分预估与外部事实，完整应收及核销待财务设计 |
| 人工成本、共享费用及利润 | employee_month_cost/line、labor_allocation、expense_allocation、month_result/source | 有来源与守恒设计，P1-03/04 和 P2-01/02 影响准确性及完整性 |
| 报销审批、财报上传及驾驶舱 | 当前主要是交接输入和经营结果 | 财务单据、审批轨迹、文件版本及看板口径仍需完整设计 |


## 3. 需优先修复的四项问题

下列 P1 表示可能使已确认工资或经营结果金额错误，建议在正式业务使用前修复并完成 MySQL 验证。金额均为本轮合成场景。

### P1-01 出勤换版后可跨批次重复计算完整工资

同一任用在同一业务期间采用出勤 V1，确认应发 5000 元、实发 4500 元并登记付款成功。随后将出勤从 20 单位更正为 21 单位，确认 V2。新建不同编号的常规批次，采用 V2 后能够再次确认应发 5250 元。

工资确认的跨批次查询按具体 `attendance_month_id` 判断占用，出勤换版产生新 ID 后检查失效。批次与任用的唯一键只能保护单批次。已付款批次的更正限制作用于显式引用前批次的入口。证据位于工资服务第 186、211、717、809～816 行和工资模型第 80 行附近。 [工资服务](../../backend/apps/hr/services/payroll.py) · [工资模型](../../backend/apps/hr/payroll_models.py) · [出勤修订](../../backend/apps/hr/services/attendance.py)

建议以任用、计薪业务区间及工资来源的稳定身份检查已有完整计薪。明确同批次换版与独立补差的采用规则，在锁内复核。若需新增消费身份列，应同时设计历史回填和冲突核对。

验收应覆盖已付款后出勤换版、新编号同期间批次、相同出勤重复、合法不重叠期间、同月再入职，以及只计差额的补差批次。

### P1-02 补差批次的更正草稿使已冻结补差失去防重保护

手工历史补差 100 元进入 S1 批并确认应发。此时另建 T1 批重复采用会被拒绝。仅为 S1 建立一个更正草稿 S2，T1 随后便能再次采用同一调整并确认应发 100 元，S2 尚未形成替代的冻结工资。

普通工资采用查询以 `batch__successor__isnull=True` 判断原批次是否有效。创建后继草稿即移除了旧批次的消费占用。角色组服务已经采用“存在后续已冻结版本才替代”的查询。证据位于工资服务第 586～622 行、确认复验第 809～825 行，以及角色组服务第 113～130 行。 [普通工资采用](../../backend/apps/hr/services/payroll.py) · [角色组采用](../../backend/apps/hr/services/payroll_role_groups.py) · [现有补差测试](../../backend/apps/hr/tests/test_payroll.py)

最终复核还复现了结构化绩效补差的错误基线：原绩效 1.00 元更正至 2.50 元，S1 确认应发、实发补差 1.50 元但未封账。绩效再更正至 3.00 元时，系统先正确标记等待既有补差处理；仅创建无工资记录的 S2 后继草稿后，S1 已采用调整变成待处理，允许替代并在另一 T 批再次确认应发、实发 2.00 元。两批补差合计 3.50 元，而总差额仅 2.00 元。本反例未执行实际付款。`payroll_corrections.py` 第 100～124 行的采用查询及第 148～178 行的替代保护同受影响。 [结构化绩效补差](../../backend/apps/hr/services/payroll_corrections.py)

建议按任用和批号统一已冻结消费的有效版本判定，同时修复普通采用、结构化补差基线及待处理调整替代保护，并核对历史补差列表。角色组已有的后续有效冻结判定可复用，但其完整查询限定同月且仅含绩效行，不能直接替代普通调整查询；跨月修订的同一调整事项仍须防重。

验收应覆盖后继草稿、后继冻结、后继作废、同批部分任用冻结、跨月修订和重送；加入已确认实发但未封账的结构化补差，仅创建后继草稿后继续更正的场景，确认旧消费不消失、已采用调整不会被当作待处理替代。

### P1-03 同一费用通过不同入口和科目重复计入月结

相同来源系统、单据号、来源版本和行号的 100 元费用，分别登记到月度财务输入的 `base_cost` 与直接费用输入。月结将前者归入主营成本，后者归入管理费用，可以同时确认两项各 100 元。

当前 `_cost_origin` 将成本类别纳入身份，直接费用仅阻止同源同类别重复。共享费用已按不含类别的来源身份检查。确认阶段的费用消费核对仅统计费用输入表。合成场景最终确认主营成本 100、管理费用 100，另加人工成本 5650，总成本 5850。证据位于月结服务第 164、226～259 行及费用分摊服务第 259～285 行。 [月结来源](../../backend/apps/pm/services/month_results.py) · [费用消费检查](../../backend/apps/pm/services/expense_allocation.py)

建议明确原始费用事实的统一身份，将用途分类与原始金额消费分别校验。汇总与明细必须能对应原始子项。合法跨科目分额应保留子项、分配金额和总额守恒。

验收覆盖同源同类、同源跨类、月度输入与直接费用并用、直接与共享并用、更正版本以及合法拆分。

### P1-04 上游社保更正后旧人员成本仍进入新分摊和月结

确认应发 5000 元、单位社保 650 元后形成已确认成本 C1，共 5650 元。将单位社保更正为 750 元并确认后，C1 仍可用于新建并确认的人工分摊及项目月结，月结来源复核返回空问题集。

成本交接只检查成本本身已确认。项目侧主要检查是否已有新的成本版本。社保已更正而成本尚未重新生成时，依赖链没有把该来源标为待复核。证据位于人员成本服务第 100～109、272～303 行和人工分摊服务第 69、508 行附近。 [人员成本服务](../../backend/apps/hr/services/employee_costs.py) · [项目分摊服务](../../backend/apps/pm/services/allocations.py) · [月结来源复核](../../backend/apps/pm/services/month_results.py)

建议在新消费和待复核查询中沿成本明细核对采用的工资、社保版本。历史读取继续定位原始采用版本，对新分摊及新月结明确提示上游更正，并由新成本版本完成衔接。

验收覆盖上游确认更正、仅存在更正草稿、无关人员更正、旧版本历史回放，以及新成本生成前后的下游状态。

## 4. 完整性与存储设计需要补充的事项

| 编号 | 事实与影响 | 建议及验收 |
| --- | --- | --- |
| P2-01 人员成本覆盖范围 | 同任用同月已有常规应发 5000 和冻结补差 100，选常规工资及单位社保 650 可确认成本 5650，选两批可确认 5750。当前仅检查任用是否被覆盖 | 按 HR-15 确定补差、非项目奖励等是否纳入，记录应纳入批次、实际采用和排除依据。对漏选及后续新增工资给出完整性提示，验收同月多批与跨月补差 |
| P2-02 跨期成本字段语义 | 字典将成本明细 `business_period_month` 定义为原业务月，实现对工资来源取 `batch.period_month`。原始月份可沿调整回溯，但直接列可能表达补发月 | 明确业务月、工资核算月、成本归属月及付款日。若一张补差工资含多个原月，按来源明细保存或明确读取规则。验收十月差额十一月核算及多原月合并 |
| P2-03 个人专项金额加密覆盖 | `hr_special_event.manual_amount` 为明文 Decimal，`beneficiary_employment_id` 可定位个人。绩效服务直接将该金额作为个人专项计薪输入 | 补敏感字段分类与源数据存储评审，对个人报酬来源采用既有认证密文封装，分别说明企业奖励池数据。验收旧数据迁移、明文残留、重送和历史回放 |
| P2-04 付款接口与未来流水 | 当前 HR 付款回执使用 RECEIVED、SUBMITTED、PAID、FAILED，成功金额须等于该版实发。字典仍写 SUCCEEDED、CANCELLED、PAYMENT、REVERSAL 及 `paid_at` | 先回填现行接口、`occurred_at`、修订链及密文。FIN-04 确认分批付款、失败补付和退回后，评审支付交易及与工资的分配关系。验收一工资多交易和重送 |
| P2-05 业务证据保留 | D09 已记录长期附件待办。私有文件默认七天期限，过期下载受限。保护外键保障引用存在，历史下载还依赖文件生命周期 | 确定业务证据类型、保留期、归档与历史下载授权，再落实文件关联。验收超过默认期限的工资、截图及财务凭据 |
| P2-06 财务完整单据 | 脑图中的开票修改窗口、部分回款、报销审批、科目归集、驾驶舱和财报上传尚需权威单据设计 | 按 FIN-01～04、D12 确定发票、结算、应收、到账、退款及核销关系，报销行与审批记录、科目映射和财报版本。用跨月两次到账、退款和报销入成本进行端到端对账 |
| P2-07 个人社保占用的实发版本 | 同批号旧、新版实发各记录个人社保 500 元，新版未封账时占用被累计为 1000 元，合法补差 100 元、本次社保 0 元仍被拒绝；连续三版时最新封账后仍可残留重复占用 | 按员工、社保月、任用和批号选择最新有效已确认实发，草稿或仅应发冻结不释放旧实发占用。验收多级修订、部分任用确认、作废及零社保补差 |

依据见人员成本核算、个人专项来源、付款模型与服务、文件服务和当前问题清单。 [成本核算](../../backend/apps/hr/services/employee_costs.py) · [个人专项模型](../../backend/apps/hr/special_event_models.py) · [专项计算](../../backend/apps/hr/services/performance_results.py) · [付款模型](../../backend/apps/hr/payroll_models.py) · [付款服务](../../backend/apps/hr/services/payroll.py) · [文件期限配置](../../backend/config/settings/base.py) · [文件下载](../../backend/apps/infra/services/private_files.py) · [HR-15 与 FIN 问题](../system-planning/08-系统模块与业务数据流问题清单.md) · [D09、D12](../system-planning/09-项目管理与人力资源数据库建表方案.md)

### P2-07 个人社保占用复现与边界

`_social_allocation_context` 按“直接后继批次已经封账”排除旧记录。同一任用同批号 V1、V2 均确认实发各扣个人社保 500 元，V2 尚未封账时，另一补差应发 100 元、本次社保明确为 0，已用社保被计算为 1000 元，实发确认被拒绝。仅封账 V2、金额及来源均不变后，占用恢复 500 元，相同补差可确认实发 100 元。进一步按正常服务形成 V1→V2→V3，V2 未封账而 V3 已封账时，占用仍为 1000 元，合法补差持续被拒绝。 [社保占用及实发确认](../../backend/apps/hr/services/payroll.py)

该问题属于合法业务被误阻止，未证明错付。应发来源消费按有效冻结应发判断，个人社保已扣占用按有效已确认实发判断，封账及实际付款独立记录。新版本仅有草稿或应发冻结时，应保留前版实发占用。

## 5. 数据字典和迁移核对结果

本轮以 Markdown 字段行、Django 实际模型元数据及 `MigrationLoader(None)` 重建的迁移终态分别计数。显式约束和显式索引按名称比较，排除列表顺序差异。迁移终点为 HR `0011_roster_import_source` 和 PM `0013_monthly_metric_live_fact_invalidation`。

| 检查项 | 本轮结果 |
| --- | --- |
| 两份字典实际章节及字段行 | 69 张表，1387 个字段定义 |
| HR、PM 实际模型 | 69 张表，1389 个物理列 |
| 字典与模型的同名表 | 68 张，其中 42 张列名集合相同，26 张有差异 |
| 字典独有 | `hr_employee_account`，明确属于预留 |
| 模型独有 | `hr_position`，需要补字典章节 |
| 模型与最终迁移 | 字段定义、显式约束和显式索引相符 |
| 汇总统计漂移 | 总览仍为 65 表、1305 字段。字典页首标称 631＋748＝1379，与实际字段行 1387 不符 |

42 张列名一致只代表列集合对应，仍需核对长度、可空、状态和业务约束。工号字典为 VARCHAR(32)，模型为 128。人员成本币种字典为 VARCHAR(32)，模型为 3。方案绑定的实际唯一键含修订号，字典遗漏其修订字段与方案版本。付款状态、确认条件及密文载荷需要同步到可供调用方使用的契约。 [HR 字典](../system-planning/10-HR数据库详细字段字典.md) · [项目字典](../system-planning/11-项目管理数据库详细字段字典.md) · [HR 模型](../../backend/apps/hr/models.py) · [HR 迁移](../../backend/apps/hr/migrations/README.md) · [项目迁移](../../backend/apps/pm/migrations/README.md)

建议逐表记录业务粒度、实现状态、物理列、领域金额或派生值的承载位置、读取服务、约束及实施迁移。密文载荷同时记录键、含义和版本。版本规则需明确草稿、已确认来源和已冻结消费各自的选择条件，并与相关测试对应。后续字段变更同步生成统计和字段差异检查，业务含义与来源仍由人工审核。

### 26 张同名表的列集合差异

下表为本轮全量比对结果。金额字段转入密文载荷属于存储映射变化，需补充字典说明。额外的更正、来源和业务字段按实际含义补齐。

| 表 | 字典列中模型未同名承载 | 模型新增而字典未列 |
| --- | --- | --- |
| `hr_assignment` | — | `position_id` |
| `hr_employee_month_cost` | `cost_amount` | `amount_ciphertext`、`correction_reason`、`key_version` |
| `hr_employee_month_cost_line` | `amount`、`source_reference` | `amount_ciphertext`、`employment_id`、`key_version` |
| `hr_member_plan` | — | `plan_version_id`、`revision_no`、`supersedes_id`、`trial_snapshot` |
| `hr_payment_feedback` | `amount`、`failure_reason`、`feedback_type_code`、`paid_at`、`payment_reference` | `amount_ciphertext`、`confirmed_at`、`confirmed_by_id`、`correction_reason`、`key_version`、`occurred_at`、`remark`、`revision_no`、`status_code`、`supersedes_id`、`void_reason` |
| `hr_payroll_adjustment` | `adjustment_basis_snapshot`、`adjustment_rate`、`amount`、`application_level_code`、`base_amount`、`direction_code`、`employee_id`、`target_performance_item_id` | `amount_ciphertext`、`key_version`、`special_event_id` |
| `hr_payroll_line` | `amount`、`assignment_id`、`calculation_snapshot`、`consumption_key`、`credited_units`、`direction_code`、`item_code`、`item_name_snapshot`、`line_group_code`、`required_units`、`segment_end`、`segment_start`、`social_input_id`、`standard_amount`、`tax_input_id`、`unrounded_amount`、`wage_standard_item_id` | `amount_ciphertext`、`key_version`、`line_code`、`source_snapshot`、`wage_standard_id` |
| `hr_performance_input` | `settlement_feedback_id`、`special_event_id` | `incomplete_reason`、`request_snapshot` |
| `hr_performance_item` | `applied_completion_rate`、`applied_rate`、`base_amount`、`calculation_snapshot`、`deduction_amount`、`gross_amount`、`manual_adjustment_amount`、`net_amount`、`rank_no` | `amount_ciphertext`、`correction_reason`、`key_version`、`performance_input_id` |
| `hr_performance_item_component` | `amount`、`input_values_snapshot`、`parameter_snapshot`、`result_value`、`rule_evaluation_snapshot`、`unrounded_value` | `amount_ciphertext`、`key_version` |
| `hr_performance_item_source` | `used_amount`、`used_base_value` | — |
| `hr_social_input_item` | `amount`、`base_amount`、`rate` | `amounts_ciphertext`、`encryption_key_version` |
| `hr_special_event` | — | `beneficiary_employment_id` |
| `pm_code_sequence` | `created_by_id`、`updated_by_id` | `remark` |
| `pm_expense_input` | — | `correction_reason`、`source_fingerprint` |
| `pm_labor_allocation` | `allocated_amount`、`source_role_amount`、`unrounded_amount` | `amount_ciphertext`、`key_version`、`remark` |
| `pm_labor_allocation_source` | `allocated_amount`、`source_amount`、`unallocated_amount` | `amount_ciphertext`、`key_version`、`remark` |
| `pm_metric_capture_value` | — | `remark` |
| `pm_metric_definition` | — | `remark` |
| `pm_monthly_finance_input` | — | `correction_reason`、`source_fingerprint` |
| `pm_performance_attribution` | — | `attributed_gsv`、`correction_reason`、`gsv_source_capture_id` |
| `pm_project_version` | — | `remark` |
| `pm_session_metric` | — | `correction_reason`、`gsv` |
| `pm_settlement_feedback` | — | `correction_reason`、`source_fingerprint` |
| `pm_violation` | — | `correction_reason`、`revision_no`、`source_fingerprint`、`supersedes_id`、`violation_key` |
| `pm_violation_party` | — | `correction_reason` |

其他同名列的可空性差异涉及 `hr_payroll_adjustment.employment_id/reason`、`hr_performance_item.employment_id`、`hr_tax_input.correction_reason/key_version`，应随字段约束同步复核。该统计反映仓库定义，实际部署库仍需另行只读核验。

## 6. 验证记录与修复顺序

主审使用项目现有 Python 环境，显式配置 SQLite `:memory:`，按当前模型建立临时表，复用现有合成测试夹具，通过正常服务完成试算、确认、财务回执、成本和月结操作。内存库只在该进程存续，未读取数据库连接凭证。

| 验证 | 实际结果 |
| --- | --- |
| 出勤换版后跨批次完整计薪 | 原工资已付款，新批次再次确认应发 5250 |
| 后继草稿与重复补差 | 建草稿前拒绝，建草稿后同一 100 元补差在另一批再次确认 |
| 同源费用跨入口和科目 | 月结确认主营与管理各 100 |
| 社保更正后的成本消费 | 旧 5650 成本仍被新分摊采用并进入确认月结，来源复核返回空问题集 |
| 同月多工资批次成本覆盖 | 仅常规与常规加补差分别确认 5650 和 5750 |
| 结构化绩效补差与后继草稿（最终复核） | 已确认实发 1.50 后，仅创建后继草稿即能在另一批再确认实发 2.00；总差额应为 2.00 |
| 个人社保两版与补差（最终复核） | 新版未封账时已用 1000、零社保补差被拒；仅封账新版后已用 500、补差实发 100 通过 |
| 个人社保连续三版（最终复核） | 最新版封账前已用 1500，封账后仍为 1000，零社保补差仍被拒 |
| 模型与迁移离线比较 | 字段、显式约束及索引一致 |
| 实际部署库、MySQL 并发与全套回归 | 本轮未验证，修复后应在隔离 MySQL 环境补充 |

优先处理四项 P1，并在现有测试中增加相应反例及合法对照。随后同步物理字典、状态枚举、版本与消费规则，再按 HR-15 和财务问题确定成本范围、期别和完整单据。索引效果需要结合真实查询与规模做 EXPLAIN、锁等待和性能验证。本轮对已有索引完成结构核对，性能结论留待该项验证。

本报告与既有线路图修订建议关联维护，后续逐项记录修复证据及验证状态。 [线路图修订建议](three-system-flow-alignment.md) · [开发进度](../development-progress.md)


<a id="final-review"></a>

## 7. 最终复核记录

2026 年 11 月 16 日再次安排三名复核者各自完整审阅，主审逐项核验并重新通过正常服务执行四项 P1 反例。重新直接读取工资原件正文及四张文本表，核对已确认业务决策、正式字典、全部 HR/PM 模型与迁移、业务服务、开发进度和修改清单。项目导图及参考工作簿仍沿正式整理文档追溯，实际 MySQL 与存量数据未纳入本轮。

原四项 P1 均保留；P1-02 扩大到结构化补差基线及待处理替代保护；新增 P2-07 个人社保实发占用。主审独立复跑两版及三版社保反例和结构化补差反例，金额及状态与上述记录一致。应发冻结、实发确认、封账及付款的状态规则分别维护；业务列表展示仍按原页面契约，服务防重按各自确认状态和采用范围选择。

字典和模型计数、26 张差异表、模型与迁移终态再次核对一致；表查看入口的全部字段与现行仓库匹配。当前清单共 12 项：四项 P1、七项 P2 和字典同步，全部待实施。P2-07 宜与 P1-02 同轮修订版本查询，但分别验收应发和实发占用。并发、实际 MySQL 约束效果、存量迁移与性能仍需后续专项验证。 [修改执行清单](three-system-flow-alignment.md#6-数据库修改执行清单)
