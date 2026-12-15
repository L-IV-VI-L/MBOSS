# 业务页面

[隔离预览入口](preview.ts) 引入共享主题和分页组件。[预览工作区](PreviewApp.vue) 按项目运营、人事管理分组加载各业务页。隔离库使用虚构样例，正式 Web 入口由平台路由提供。

[reimbursementAmounts.ts](reimbursementAmounts.ts) 按整数分核对完整费用单，并派生人民币大写。[ReimbursementTotal.vue](ReimbursementTotal.vue) 在正式工作台与隔离预览共用同一合计和错误提示。

[reimbursementSubjects.ts](reimbursementSubjects.ts) 为正式工作台和隔离预览的报销行提供同一份二级科目分组。各表单保留数据源允许的其余科目。

- `ProjectsPage.vue` 提供项目列表、建档、目标初始化、绩效方案匹配与直播间角色绑定更正。
- `ProjectLifecyclePage.vue` 提供项目变更和项目月度目标维护。首次填报后，可查看目标分解、更正月度目标并确认新版本。经办人可分别预览并采用业务日、直播间及项目人员的权重拆分。`TargetObjectWeights.vue` 提供直播间和人员的对象选择、权重录入、尾差指定及结果预览。
- `ProjectHealthHistory.vue` 按指定北京时间核对项目健康度的生效版本、变更原因及实际变化。
- `SchedulePage.vue` 提供房间人员、排班、人员来源复核和版本发布。`ScheduleStaffingIssues.vue` 展示当前或历史采用的任用与任职段。`OperatingPage.vue` 提供实际直播、经营读数和个人归因。
- `LiveReferenceReview.vue` 从已确认实播或参与段打开更正前引用核对，可按记录类型查直接引用及经经营、出勤或绩效明细追溯的引用。
- `LiveFactRevision.vue` 登记实播与参与段更正草稿。列表另行确认新版本，保留历史确认版本与各自的引用入口。
- `MonthlyMetricsPage.vue` 提供品牌月度经营的手工来源、确认与历史版本。`MonthlyOperatingRollup.vue` 供经办人核对实播汇总、登记或更正无实播业务日及选择采用的月度 GSV 依据。
- `ProjectOverviewPage.vue` 提供项目月度看板与实播分析，可按品牌查看各房间的确认小计、漏数原因及待核对场次。`ProjectComparisonPanel.vue` 并排查看指定品牌同月的已确认 GSV、目标和版本。
- 项目月度看板按业务月、部门和品牌的共同筛选计算汇总，逐项标示确认金额和覆盖范围。
- 代运营汇总按明确选择的品牌和月份计算。分摊余额及未归项目费用按月份单列。
- `ProjectGmvChart.vue` 显示当前筛选品牌或连续业务月的确认 GMV，`ProjectGmvSource.vue` 查看实际采用的月报及冻结场次、区间和读数。
- `ProjectMonthResultSeries.vue` 按业务月区间和历史归属查询确认收入与经营利润，使用 `MonthResultSnapshot.vue` 查看精确月结版本的金额和来源。
- `AllocationBalancesPanel.vue` 按月份和来源部门核对人工成本未分配余额、尾差及共享费用分摊，显示确认小计与待复核来源。
- `ProjectTargetGsvPanel.vue` 核对业务日、直播间和主播的分解 GSV 目标、确认实播金额及来源，业务日证据包含各直播间覆盖和无实播确认。
- `FinanceSourcesPage.vue` 提供结算、月度财务、费用、违规和责任来源。`SharedExpenseAllocationPanel.vue` 用于按已确认费用填写品牌份额并核对余额。`MonthResultPage.vue` 选择有效分摊版本并提示月结来源待复核。
- `CollectionReviewPanel.vue` 按品牌和明确月份口径核对结算、开票、到账、退款及其关联单号和历史版本。
- `ReceivablesPage.vue` 在隔离预览中登记和确认正式应收，查询截至日余额和账龄，并核销或冲回到账凭证。
- `ProjectReceiptsPanel.vue` 在正式应收页按项目登记回款、查看到账版本并确认凭证，沿用项目财务来源服务。可以先确认回款，再选正式应收逐笔核销。
- `RevenueEstimatesPanel.vue` 按预估版本及同品牌同月确认的财务输入核对项目扣罚，展示扣罚前后的预估。
- `MonthResultPage.vue` 与经营看板显示采用来源的复核原因。现行结果仅将受影响字段标为待复核，快照详情可回看原值。
- `RosterPage.vue` 提供花名册查询与任用变更。
- `PayrollMonthPayment.vue` 按工资所属月核对应发和已发人员，实际付款日期取确认回执。
- 花名册支持组合筛选指定在职日的历史部门、岗位、岗级、确认品牌成员关系及入职日期。
- 花名册可查看基准日前已离职的任用，按最后在职日核对历史任职和项目关系，打开原档案或从原工号办理再入职。
- 员工入职、再入职及转岗可明确登记岗级。`EmployeeProjectHistory.vue` 从员工档案查品牌、管理及直播间角色的有效区间。
- `EmployeeScheduleImpact.vue` 查看同一员工未开始的班次、已采用的任用及按计划时段重新核对的任职。
- `RosterWorkbookImport.vue` 下载首次入职模板，查询目录编码，逐行预检 XLSX 后整批办理入职并回读生成的工号。
- `AttendancePage.vue`、`PerformancePage.vue` 和 `SpecialEventPage.vue` 提供月度出勤、绩效输入和专项事实。
- `AttendancePage.vue` 按所选计薪任用及月份分页读取实播证据，并可打开原出勤版本，核对当时登记的计薪数量和实际采用时段。
- `HrAchievementPage.vue` 按业务日、品牌、历史部门及岗位、员工、用工类型和实播角色分页核对实际参与与个人 GSV 来源。
- `PerformancePage.vue` 可为单品牌整月的结款方案选择确认结款及同月目标，并填写覆盖说明。历史依据可查看原单据和版本，来源更正后提示重新复核。
- `OperatingPage.vue` 与 `AttendanceImportDialog.vue` 使用 `CsvColumnMapping.vue` 选择原表列或固定值，`WorkbookImportSource.vue` 用于选择 XLSX 文件、工作表和表头。逐行预检展示采用值，提交后在各自列表确认。
- 经营读数导入可选择场次或直播间业务日范围。房间业务日支持原表列或固定房间关联及日期。
- `FunnelSourcesPanel.vue` 在正式实播场次及隔离预览中共用原表录入、口径选择和历史详情。正式入口固定场次，按服务端返回的操作能力提供登记、确认和定义维护。
- `PerformanceResultsPage.vue` 的方案表单使用 `RoleMergePolicyEditor.vue` 设置同直播间的角色组和互斥优先顺序。`PayrollPage.vue` 可预览整组采用和排除依据，复核互斥角色组补差，并查询工资确认时的明细。
- `PayrollGrossHandoff.vue` 检查所选工资批次版本的应发确认状态，下载供财务核税和回填的整批 CSV。
- `SocialTotalsImport.vue` 提供社保合计模板、员工编号查询、逐行预检、整批登记与逐人确认入口。个人和单位的缺失值及确认零分别显示。
- `WageStandardsImport.vue` 支持固定工资标准模板、查询前版编号、逐行预检和按组登记，可跳转至相应员工及月份逐条确认。
- `PayrollTaxImport.vue` 按选中工资批次提供财务税额模板、文件选择、逐行预检和整批提交。经办人填写财务来源编号及版本，报告保留行号、校验状态和回填记录。
- `PayrollBatchReconciliation.vue` 核对所选工资批次版本的应发、税额、实发和付款回执，按币种显示确认金额、覆盖条数与前版差额。
- `PayrollSourceReadiness.vue` 按批次和任用显示试算、应发及实发的来源状态。可按姓名或历史工号查找并重新检查，不保存工资或改变来源。
- `PayrollBatchCoverage.vue` 在所选批次版本核对已有工资、候选任用和尚未匹配任用的草稿，筛选后可打开实际来源或工资依据。
- `PayrollNetArchive.vue` 下载已封账批次的冻结实发归档，按任用保留核对金额。
- 工资核算的出勤差额核对显示原工资采用的出勤、累计已入账基线、最新确认出勤及剩余差额。经办人选定入账月后可登记待审正差，并从已采用工资回看冻结依据。
- `EmployeeMonthPayroll.vue` 按姓名或任用工号找到员工，在同一工资月核对各次任用、批次版本、金额和待补齐项。
- `PayrollSlipDialog.vue` 从工资工作台或员工月度工资打开单条已确认工资核对单，并提供浏览器 A4 打印预览。
- `MonthlyResultExport.vue` 用于绩效和人员成本 CSV 交付。经办人按月选择当前确认结果或指定确认版本。当前人员成本可按部门交付。
- `preview.ts` 和 `PreviewApp.vue` 是本机隔离预览入口，沿用平台主题，业务区填满侧栏以外的空间，项目运营和人事管理各自可展开。

在隔离预览中，页面通过同源接口写入随机测试库。启动方式见[前端说明](../../README.md)。正式业务入口随统一授权阶段接入。
