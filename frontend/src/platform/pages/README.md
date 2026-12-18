# 页面

[SchedulePage.vue](SchedulePage.vue) 是项目排班入口。周排期可安排人员并申请换人，月排班按日定位。[ShiftRegistrations.vue](ShiftRegistrations.vue) 按待登记、待确认和已实播处理场次。当班场控和有权限的运营均可填写金额、上传截图并识别。单主播主图识别后填入空白项，多人逐人点选，手动修改优先。运营代填后由其他运营核准。原始台账保留交接、历史读数、实播和参与段。[LedgerPage.vue](LedgerPage.vue) 保留复核、历史修改和受限账号入口。

已发布时段按日历接口给出的权限显示「撤销排班」。确认时核对项目、房间、时间和人员，撤销后刷新周排期及通知名单。只撤销当前时段，历史班次按原规则办理审核。排班页的「发布记录」可查看原快照、重新发布或用「跨房间发布」选择同项目连续七天内的班次。原链接自动跳转到 `/pm/shifts#history`。只有发布菜单权限的账号仍可直接打开原入口。

[使用助手](AssistantPage.vue) 负责会话、提问和问题反馈。[手册目录](AssistantManual.vue) 打开时按当前权限读取章节，检索标题与正文。[步骤正文](AssistantArticle.vue) 在对话和手册中以纯文本展示操作、提示与出处，样式由 [助手页面样式](assistant-page.css) 和组件局部样式维护。

[客户交付与回执](ClientDeliveryPanel.vue) 嵌入品牌月结，按确认月结生成对客月报并按版本显示回执；点击异议可查看同一张异常单。

[财务报表归档](FinancialStatements.vue) 按主体、报表种类和截止日查询。财务可上传 PDF 或 XLSX，查阅有效版及历史版，并按授权发布、下载和撤销原件。

[部门月度核薪](PayrollWorkspace.vue) 在人力首页按部门和工资所属月汇总出勤、工资核算、有效实发和人员成本。[本月办理明细](PayrollWorkspaceRecords.vue) 从所选环节的授权台账显示前五条记录，进入完整台账时带入同一部门和月份。

[项目月结工作区](ProjectMonthWorkspace.vue) 按品牌和月份排列收入、总成本及利润，人工成本包含在总成本内。[人工依据](MonthLaborSources.vue) 可打开该版本采用的分摊行，待月结时核对当期可用的来源。两类原单均须具备来源读权。月结经办、原单返回与后台刷新沿用当前选择。具备项目对账权限的岗位还可以查看[同月票款](ProjectMonthFinance.vue)。

[项目异常](ProjectExceptions.vue) 按品牌项目、月份和状态筛选。可从班次经营日报或健康灯进入[登记表单](ExceptionCreate.vue)。在[异常详情](ExceptionDetail.vue)由获准的岗位分派、提交执行反馈和复盘，办理记录能回查验证班次和发现原单。

[今日需处理](TodayWork.vue) 在首页和项目工作台汇总本人管理品牌的已结束未回填班次、当月确认 GSV 低于自然日进度的项目、本人跟进的未关闭异常。经营偏差只对已有确认金额及有效目标作提示。异常期限按北京时间区分逾期、今日到期与明日到期。点击事项可进入对应的实播登记、经营月报或异常原单。

[财务分析看板](FinanceAnalysis.vue) 从项目对账授权进入收入与开票、回款分析。筛选部门、项目和期间后可以打开项目原单；回款存量可单独指定截至日。

财务系统首页「款项概览」按同一授权范围并列最终结款额、净开票额和实际到账额。财务核对客户服务款采用净开票额，实际到账额按到账凭据原额汇总，退款另列。每张金额卡按自身口径打开原单。一个匹配品牌直接看明细，多个品牌先列项目，再按实际发生日期与金额核对。返回概览时沿用原来提交的筛选。

[成本分析看板](CostAnalysis.vue) 依项目人工成本报表授权进入，从各月已发布的公司经营月报核对人工、直接及共享成本。看板用各月版本回查项目或科目来源。[看板样式](finance-analysis.css) 由三张财务看板共用。

[SchemeLibrary.vue](SchemeLibrary.vue) 默认打开按项目和核算月查询的角色方案。「通用方案库」页签提供通用方案的创建、关联项目及回查。项目角色方案编辑与试算使用独立页面。

[项目人工成本报表](ProjectLaborReport.vue) 按月查看项目人工、收入和占比，可回查月结原单。

[公司经营月报](CompanyReport.vue) 按出表版本查看全项目结款收入、成本及公司费用，展开项目和费用可回查原单。[经营费用月报](MonthlyExpenses.vue) 按财务凭据主体、月份和科目查询个人获准查看的费用。

[RevenueBoard.vue](RevenueBoard.vue) 按实际结款月及项目条件查询最终结款，回查结算原单。[BoardProgress.vue](../BoardProgress.vue) 在收入和经营看板显示有效目标、时间和上期对标。[ProfitRanking.vue](ProfitRanking.vue) 在「项目月结」按历史等级汇总已结利润并展示逐月原单。

[HostReport.vue](HostReport.vue) 是「项目管理 → 经营数据与业绩 → 主播数据查询」，按业务日起止查询每人实播总时长和小时均成交排名并保留翻页条件。[用工材料](../HostWorkReview.vue) 支持按历史任职核验试用、实习主播归类。

[直播业绩登记](SelfGsvPage.vue) 复用「个人 GSV 登记」菜单和地址。员工从首页或本人排班详情进入，按项目、直播间、角色选择班次，在[当前班次](DutyWorkspace.vue)办理上播、上下班交接或临时顶班。共享交接只上传一张截图，对方核对后保存到两人时段边界。运营核准对应实播段后，个人台账可追到实际场次、参与段和历版截图。支付指标与待核差额均保留原口径。

[主播待播列表](DutyHostQueue.vue) 从[工作台入口](DutyShortcut.vue)进入。默认按服务端业务日看今日，查询参数 `pending=all` 显示今日和未来。只让当天能匹配本人可写任务的行办理登记。已开始的班次保留在原办理区，指定班次链接不混入其他班次。

「个人 GSV 登记」仍支持按已确认参与段手填读数，留存一至两张抖音截图（单张最大 4 MiB）、补充草稿或更正提交。月累计列出已提交和已复核的个人 GSV，点参与段的「历史登记」可查看旧版截图。独立经办人从「登记复核」核对原图，跨多个经营区间时逐段填写金额。

[截图识别控件](GsvRecognition.vue) 在新选的截图能够预览后识别 GSV，已留存的当前版截图可手动识别。员工核对候选金额、选择上播前或下播时，替换已有读数时需再确认。识别失败仍可手工填写和提交。

新增和调整页面先按[统一 UI 设计规范](../../../../docs/ui-design-spec.md)选择页面模式，实际可用能力以 API 和权限契约为准。

- [WageSettingsPage.vue](WageSettingsPage.vue) 可按部门、姓名、岗级和岗位查在职人员，在工资标准与社保分别获准时从同一员工行进入原单。窄屏将两项归入该行的「操作」。
- [LoginPage.vue](LoginPage.vue)：账号密码登录，提交后清空密码，不持久保存凭证。
- [PasswordPage.vue](PasswordPage.vue)：本人改密及强制改密流程。
- [HomePage.vue](HomePage.vue)：本人身份、真实存活状态、当前菜单和平台管理入口。
- [AccountsPage.vue](AccountsPage.vue) 维护新员工手机号或管理用用户名开户、改号、启停及密码重置。分配角色沿用账号行的独立操作。
- [RolesPage.vue](RolesPage.vue)：角色分页与创建；配置交由上级 RoleEditor。
- [DelegatedRolesPage.vue](DelegatedRolesPage.vue)：普通委派目标分页、隐藏字段占位、重新激活时重读；详情由上级 DelegatedRoleEditor 维护。
- [DepartmentsPage.vue](DepartmentsPage.vue)：部门分页、新建和改树，规则由后端检查。
- [PositionGroups.vue](PositionGroups.vue) 用于岗位管理，按当前账号能读取的部门归集完整岗位目录。每个部门可独立展开查看岗位及状态。
- [ModulesPage.vue](ModulesPage.vue)：模块开关，修改前确认并读取提交结果。
- [DictionariesPage.vue](DictionariesPage.vue)：字典类型和选项分页维护，子项采用独立 URL，可直接定位父类型；隐藏字段不回填默认值。
- [AuditPage.vue](AuditPage.vue)：只读审计分页、动作/资源精确匹配和起止时间筛选；查询许可来自后端，不显示原始详情。
- [FilesPage.vue](FilesPage.vue)：有效文件分页、单文件选择/上传、受控下载与确认撤销；未上传选择有离开确认，文件名及操作许可由后端分别输出。
- [UnavailablePage.vue](UnavailablePage.vue)：服务故障提示与重新连接。
- [主播外部排名](HostExternalRankings.vue) 随主播数据查询的项目、期间显示。具备外榜权限的运营可预检来源文件、确认、更正并查看历史。仅获外榜菜单的岗位可从项目管理单独进入。

控件隐藏只影响交互，所有数据请求仍由后端授权。页面不进行薪资计算、不编造业务指标，也不把模型 ID 当成当前登录身份。

统一登录后由 HomePage 展示获准系统，SystemPage 展示该系统可用功能，LedgerPage 按正式资源权限呈现记录、创建表单及行级操作。操作配置按 HR、项目、财务和发票分别维护。报销单详情可回看签审轮次和当时的费用明细，开票台账提供版本登记、确认、更正和打印原件。
