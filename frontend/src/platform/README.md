# 平台前端

项目管理的场次登记复用个人登记菜单授权，原实播、参与段和交接入口按权限收进原始台账。独立台账权限仍保留原路径。桌面业务重点样式由 [web-emphasis.css](web-emphasis.css) 统一管理。

排班组件由 [周排期页面](pages/SchedulePage.vue) 组合。[时段编辑器](ScheduleTemplateDialog.vue) 支持直接给某天添加多段时间，或预览模板并套用到多天。[人员安排](ScheduleCrewDialog.vue) 支持分角色安排、多人轮班及双主播份额。[排期数据](scheduleBoard.ts) 统一分页、业务时区和角色显示。切换项目、直播间或周期会取消过期请求并清除勾选。

[健康灯办理区](ProjectHealth.vue)由项目档案列表和项目概况共用，提交动作取自接口。[方案移除确认](SchemeArchive.vue)锁定当前名称、编号和版本，确认后分别调用通用模板、项目草稿或部门专项接口。

[桌面导航与指标](web-workspace.css)和[台账与筛选](web-ledgers.css)由 [page-layouts.css](page-layouts.css) 在各业务基础规则后加载。[检索工具](search.ts)按组件维护文本索引与本次读取的取消信号。翻页、改条件及卸载时可中止旧读取，仍按业务序号核对响应，不复用其他账号的结果。

[项目详情](ProjectTeam.vue)按项目可见范围展示页签。[月度业绩归属](RoleMonthBasis.vue)分别处理原单候选与成员明细，月份、角色或依据变化时清除上次选单，取消过期读取。

[逐页台账布局](ledgerLayouts.json) 按业务路由指定列表标题、桌面优先字段和手机记录字段。`wide` 中的手机字段独占一行。台账与服务端返回的可见字段取交集后展示，完整表格保留其余字段和原单操作。[各页样式入口](page-layouts.css) 按系统归档，每条样式仅作用于对应页面。

[员工核验记录](RosterVerificationHistory.vue) 从员工详情按需读取 HR 核验的出生日期、性别变更、材料索引与经办时间，支持翻页。建档和编辑档案共用一组字段。[花名册分组](rosterFields.ts)

[财务查询导航](financeReportLink.ts) 将已查询的项目名称及起止月份带入对应财务看板和项目月收入台账。目标页仍用自己的授权与金额口径核对条件；原单编号只用于打开指定单据。

[成本分析数据](costAnalysis.ts) 定义按月报版本查询成本、来源及公司可见范围的数据结构，供正式成本分析看板使用。

[MultiRoleShares.vue](MultiRoleShares.vue) 从项目人工分摊工作台读取当月有效岗位，按已确认成本核定各岗普通人工，试算并确认项目承担额，支持旧版回查。

[项目角色方案](CustomCommissionRules.vue)按项目和月份列出角色实际适用版本。[独立编辑页](CommissionRuleEditor.vue)使用[公式表单](CommissionFormula.vue)编辑分档、分段与领取资格，[试算结果](CommissionTrialResult.vue)展示服务端金额及分额。[项目核算人员](CommissionReviewMembers.vue)按所选版本读取可办理成员，再到[月度角色绩效](ProjectPayReview.vue)核对正式来源。

[ScheduleCrew.vue](ScheduleCrew.vue) 在发布候选和历史班次中按岗位列出同一班的可见人员与计划份额。

[ShiftReviewDialog.vue](ShiftReviewDialog.vue) 按打开时的申请编号核对原计划与拟改计划，办理通过或驳回。遇到后继申请时刷新排班列表。
[ShiftRepeat.vue](ShiftRepeat.vue) 展示原班次和未来多日的可用性，按选择生成排班草稿。
[ShiftStaffingReview.vue](ShiftStaffingReview.vue) 比较班次原任职与当前任职，确认复核或提示补齐资料。
[shiftDates.ts](shiftDates.ts) 按北京时间校验排班业务日和跨夜时段。

[ReimbursementPayableLine.vue](ReimbursementPayableLine.vue) 供财务在实际付款表单选择终审原行，按授权核对批准、已付与待付金额。

[BrandStatement.vue](BrandStatement.vue) 在项目详情按业务月查询、登记品牌确认的最终 GSV 及更正单。

[主播数据查询](pages/HostReport.vue) 在经营数据与业绩分组，按本次报告及历史人事资料的授权展示筛选条件。

[ProjectMonthClose.vue](ProjectMonthClose.vue) 在所选项目月份逐行核对实际费用与共享份额，提交经办人核准的用途及来源版本。

[ProjectIncomePlan.vue](ProjectIncomePlan.vue) 支持按业务日期登记结款率和基础服务费，核对上月确认 GSV 和业务月预估。

[InvoiceProjectBasis.vue](InvoiceProjectBasis.vue) 在开票表单和发票详情中按业务月核对项目合同、经营依据和月末应收。

[ProjectPenalties.vue](ProjectPenalties.vue) 在收入约定内按月显示结款预估、扣罚与扣罚后预估，支持经理登记与更正。

[payrollProcessingActions.ts](payrollProcessingActions.ts) 在人工分摊表中仅按本行可读的方式显示秒数或项目个数。
[CountShares.vue](CountShares.vue) 提供岗位人工的选人、选部门、逐项核对和尾差确认。月中变动时经办人可核对每项有效期间、承担金额、已填合计和差额。

[HostShares.vue](HostShares.vue) 展示主播实播分摊的项目时长及人民币金额，办理零实播人工核对、尾差和更正。

[ProjectSalesExpenses.vue](ProjectSalesExpenses.vue) 在项目详情按月登记、更正和回查销售费用。表单与历史依据按服务器投影显示。

[ShiftQueryPanel.vue](ShiftQueryPanel.vue) 按排班接口返回的可查字段提供项目、人员、业务日及状态筛选。

[ProjectManagement.vue](ProjectManagement.vue) 嵌入项目人员页，按日期查询项目经理、负责人及分管项目，使用成员接口设置和更换经理。

`DepartmentTransfer.vue` 在项目详情按服务器给出的动作办理提报和双部门复核，显示指定生效日及历史。

`ProjectHealth.vue` 嵌入项目概况，使用服务器返回的可办动作和字段展示提报、复核与分页历史。

[MetricQueryPanel.vue](MetricQueryPanel.vue) 按历史项目、部门及月度筛选，展示全部已确认月报的经营合计与本页 GMV 图表。

[ManualPerformanceResult.vue](ManualPerformanceResult.vue) 在调整登记中按月份及员工检索可办理的原绩效。从已筛选的台账打开时带入绩效归属月。台账按服务端返回的可用字段显示姓名、归属月、发放月和审批状态条件。

岗位管理分部门显示获准读取的默认岗级。花名册选择岗位后带出默认值，人工覆盖才提交个人岗级，未改时由任职服务在提交时确定。[RosterGradeHistory.vue](RosterGradeHistory.vue) 在员工详情按需读取本次任用的历史岗级。

[rosterFields.ts](rosterFields.ts) 统一花名册列表和个人详情的部门显示。登记名及目录现名由任职接口提供，旧数据缺少登记名时标明「现名」。

登记入职使用同一份 `hireRequired` 配置生成字段列表和必填分组。`checkHire` 仅检查可见字段及当前条件下的关联要求。提交后由表单提供错误汇总、字段提示和聚焦，最终仍由任职接口校验。职务可留空，详情中同名的岗位与职务只显示一次。

登记入职和八列花名册可沿用已有工号。留空、使用原模板或办理再入职时，工号按 `jg`、姓名拼音首字母小写、入职日期 `YYYYMMDD` 生成，例如 `jgzs20261215`。重号依次追加 `-02`、`-03`。转正和编辑档案只对接口允许改号、且当前工号可读的在职任用显示输入框。留空或填写原工号均省略该字段。新工号提交后立即生效，计划未来转正且需要当日改号时，可先留空，到转正日再通过编辑档案填写。

[HireManager.vue](HireManager.vue) 在登记入职时按需分页检索可见员工。直属上级的搜索和取消独立于必填目录，返回值取员工编号 `employee_id`。部门或岗位目录加载失败时保留下拉框和重试入口。

[ProjectIncomePlan.vue](ProjectIncomePlan.vue) 在项目详情按业务日期核对、登记合同税率和该月预计回款日。

[RosterAccountBinding.vue](RosterAccountBinding.vue) 从花名册行操作按登录名选择账号，核对当前关联后更换或解除。

[DepartmentParent.vue](DepartmentParent.vue) 用于人力资源的部门创建与调整上级，展示可选目标及保存后的级别。

[ReimbursementApplicant.vue](ReimbursementApplicant.vue) 在费用报销表单按报销日期、所选部门取人。更换条件即清除原选择，无法查名单时可凭既有填单权限填写员工编号。

[PayrollSourceChoices.vue](PayrollSourceChoices.vue) 在试算和更正工资时按任职及月份勾选绩效和奖扣，支持全选可用奖扣及按已知编号补充来源。[AttendanceAssignment.vue](AttendanceAssignment.vue) 在月度出勤、工资奖扣和工资试算中分别按办理权限加载历史任职。

[PayrollGrossComposition.vue](PayrollGrossComposition.vue) 按本笔已确认工资的项目核对加项、减项和综合收入。

[PayrollIncomeCalendar.vue](PayrollIncomeCalendar.vue) 从员工档案或工资单详情选择工资月，展示可见合计、分页原单和获准的原单入口。

[PayrollWageSource.vue](PayrollWageSource.vue) 在工资详情按计薪段展示月标准各项、出勤折算和本段计入应发。

[PayrollSocialSource.vue](PayrollSocialSource.vue) 在已确认工资详情对照原账单险种、两方月合计及本笔实扣。仅登记合计的旧账单直接展示合计。

[SocialBillEntry.vue](SocialBillEntry.vue) 在个人社保账单中登记或更正六项实际缴费，实时核对两方合计，保存后回到所属月的版本列表。

`RosterImport.vue` 承载首次入职、工资及社保 Excel 的模板下载和整批预检。`RosterSocialBills.vue` 在员工详情按所属月展示可见账单，可核对实缴分项、两方合计及确认状态。

[PayrollImportReview.vue](PayrollImportReview.vue) 在工资社保预检中按行展开标准或双边三险金额。提交后从相应行打开实际保存版本，复用个人工资标准及社保账单弹窗办理确认。

`RosterWages.vue` 从员工详情读取获准的个人工资标准，可登记九项金额、复核草稿和基于已确认版调薪。

[RosterImport.vue](RosterImport.vue) 在员工花名册提供首次入职 Excel 导入。桌面端默认按八列花名册一键上传，已有工号沿用，空工号展示后端预检返回的预生成工号或已导入工号。上级可填同表或在职人员。对后端允许暂缓绑定的行，逐行勾选或撤销都会作废旧预检凭据，按 Excel 物理行号提交 `skip_manager_lines` 并重新预检。确认导入沿用本次预检的选择。切换模板、更换文件或来源标识会清除勾选和预检结果。原模板入口继续按来源标识预检和自动取号。确认后可从行内打开员工详情，再返回本批结果。

八列表和原首次入职模板都支持部分导入。预检同时有待建档人员和错误行且服务端给出 `partial_token` 时，显示「仅导入通过的 N 人」。经办人点击后将该凭据作为 `preview_token` 并带 `allow_partial: true` 提交。回执保留原有行号、每行结果和可访问的员工档案。「仅看错误行」只切换显示范围，「继续上传」保留原台账标识并清空文件、预检凭据与暂缓勾选。工资标准和社保账单仍需全部通过预检。

[PayrollPerformanceSources.vue](PayrollPerformanceSources.vue) 在已发工资的详情中按工资行展开已采用的手工绩效调整，显示两个月份、增减金额及原单审核依据。

「项目月度目标」提供填报月度目标、查看目标分解、更正月度目标和确认月度目标四项操作。从项目详情进入时带入该项目，金额和每日明细直接使用接口保存的十进制结果。

[PayrollFilters.vue](PayrollFilters.vue) 在工资结果中按服务端授权显示月份区间和人员查询条件。

[OpeningRoomStaff.vue](OpeningRoomStaff.vue) 管理建档时的直播间分配。单房间随名单同步，多房间逐间勾选。保存前只暂存选择，后端按成员权限与项目一起提交。

[ShiftHostField.vue](ShiftHostField.vue) 依据房间、时段和岗位读取主播或场控候选。获准时能在当前排班中单独关联人员，经候选接口复核后带入。双主播放在同一班次，计划份额用百分数输入。

[ShiftLocation.vue](ShiftLocation.vue) 供排班菜单和项目详情选项目及房间，业务日变化时核对可见的绑定有效期。

[ScheduleReleaseFields.vue](ScheduleReleaseFields.vue) 用于逐日追加发布范围并核对班次修订。

[ProjectTeam.vue](ProjectTeam.vue) 按当前项目的授权显示房间、成员角色及本项目已选的个人方案。它与 [SchemeBinding.vue](SchemeBinding.vue) 通过 [schemeBindings.ts](schemeBindings.ts) 共用 HR 绑定查询。方案创建在 HR 办理，工作台步骤见[使用指南](../../../docs/platform-user-guide.md)。
[SchemeLinkedProjects.vue](SchemeLinkedProjects.vue) 在 HR 方案库按编号分页回查项目备选关系，显示有权查看的名称与编码。

[commissionSchemes.ts](commissionSchemes.ts) 为 HR 方案库和项目选择器提供同一套规则说明。绑定名单与可办理的范围来自项目绑定接口。

[RosterFilters.vue](RosterFilters.vue) 按字段授权加载花名册筛选条件，在同一岗位选择框中提供目录编号和所选任职状态、部门内的任职名称。[RosterProjects.vue](RosterProjects.vue) 在所选任用详情中分页显示项目经历，并可打开项目档案。

[RosterProjectLinkForm.vue](RosterProjectLinkForm.vue) 从在职员工详情多选项目，按品牌和直播间分别选角色后整批提交。

[AchievementPage.vue](pages/AchievementPage.vue) 提供按业务月查询的项目人员业绩列表、岗位与品牌项目筛选。

布局、页面与组件交互遵循[统一 UI 设计规范](../../../docs/ui-design-spec.md)，复用共享主题，不按模块建立独立视觉规则。

- [api.ts](api.ts)：同源 JSON、原始文件上传、二进制附件下载共用 CSRF 和固定错误处理；下载名来自 download 响应，不借用列表文件名，临时 Blob URL 使用后释放；写入不自动重放。
- [session.ts](session.ts)：本人身份、后端控制面能力和当前菜单，全部只驻留内存。
- [router.ts](router.ts)：登录、强制改密、控制面交互守卫；不是授权实现。
- [usePage.ts](usePage.ts)：分页加载、错误清空和过期响应隔离。
- [useResourcePage.ts](useResourcePage.ts)：字典/审计/文件分页及服务端能力提示，重新激活重读、清空旧数据并隔离过期响应。
- [resourceMenus.ts](resourceMenus.ts)：已接入菜单的固定路由映射，导航与工作台共用。
- [AppShell.vue](AppShell.vue) 管理桌面侧栏、窄屏导航抽屉、当前位置和账号菜单。[WorkspaceNav.vue](WorkspaceNav.vue) 按系统列出有权查看的业务分组。各分组可独立展开或收起，进入业务页时会展开当前入口所在的分组。桌面侧栏、图标浮层和移动导航共用这套交互。
- [RoleEditor.vue](RoleEditor.vue)：角色元信息、保护标记、完整授权、成员及委派。
- [DelegatedRoleEditor.vue](DelegatedRoleEditor.vue)：普通委派的受限详情、获准元信息及成员维护；未保存确认、逐页读取和撤权清理。
- [DictionaryEditor.vue](DictionaryEditor.vue)：字典字段授权、稳定编码、未保存确认及状态修改确认；只提交获准字段。
- [pages/](pages/README.md)：各功能页面。

依赖[统一权限契约 v1](../../../docs/authorization-contract.md)和[API 规范](../../../docs/api-conventions.md)。身份只从 Session 取得，控制面入口来自后端 capabilities；不读角色中文名推断权限。普通账号显示本人工作台和后端菜单，不读取超级目录。

完整角色配置仅供后端允许的平台控制面使用；普通委派使用独立受限端点，读权与写权不互推。业务菜单按后端返回展示，仅为已接入的稳定菜单编码生成白名单路由；未接入的页面明确标注，不链接到任意后端提供地址。生产同源路由及 HTTPS 由部署阶段配置。

统一工作台的系统分组维护在 resourceMenus.ts，正式业务表单与路由对应表维护在 businessResources.ts。AccountRoles.vue 按账号维护普通角色，LedgerField.vue 和 ReimbursementLines.vue 处理正式业务表单。

payrollProcessingActions.ts 定义工资、成本及分摊的表单与字段标签，动作由后端按行授权返回。

[AttendanceFilters.vue](AttendanceFilters.vue) 按可用字段筛选待补实际出勤和待确认草稿。已选月份带入登记表。

[AttendanceFilePreview.vue](AttendanceFilePreview.vue) 在月度出勤页预览 HR 上传的工作簿，按工号姓名核对当月任职，展示原表逐日结果及折算附件，并可定位台账。

月度出勤使用 LedgerPage 的登记、确认和更正表单。AttendanceAssignment.vue 按所属月选择当时有效的任职。RoiPlanScope.vue 属于历史方案实现。现行方案入口及个人绑定按 C-26 维护。[决策记录](../../../docs/system-planning/03-待确认事项与决策记录.md)

[MetricScreenshot.vue](MetricScreenshot.vue) 供场次经营区间和指标原单共用，支持粘贴、上传、原图比对、人工采用及已有金额核对。[FunnelMonthReport.vue](FunnelMonthReport.vue) 在实播场次的高阶指标面板按项目月、来源模板查看逐场人数、四段转化与原单。

[角色编辑](RoleEditor.vue)和[账号分配角色](AccountRoles.vue)使用[发布目录中的中文名称](permissionCatalog.ts)。账号分配中的[权限明细](RolePermissionPreview.vue)按需读取所选角色的已保存配置，分别展示菜单、操作、数据范围和受控字段。

- `pages/AssistantPage.vue`：使用助手、手册引用和受权的问题反馈。
