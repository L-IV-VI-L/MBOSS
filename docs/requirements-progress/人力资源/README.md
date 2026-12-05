# 人力资源系统 · 功能需求与开发进展

[返回三系统总览](../总览.md) · [阅读与维护说明](../README.md)

本系统覆盖员工建档、组织与项目关系、出勤、绩效、工资社保、查询和账号权限。项目运营提供已确认的实播及个人归因，HR 核对出勤、绩效和工资，财务按已确认应发反馈个税。已确认工资与单位社保形成项目人工分摊的依据。

**进度口径**　2026-11-21 演练工作台（5184）核对了 7 个模块、26 项原图需求，整项已实现 1 项、部分实现 9 项、未见实现 16 项。表中粗体状态对应这次盘点。“本地”指盘点后已在本地工作台或接口验证、仍待发布到演练实例的能力。“隔离预览”说明已有可复用的实现。待确认项先核对业务规则，再按最后一列验收。[原图逐项核对](../../plans/three-system-functional-gap-review.md#human-resources) · [开发进度](../../development-progress.md)

项目角色绩效支持本人 GSV 与实播时薪。GSV 采用业务月已确认的本人归因；时薪按本人已确认参播时间计算，重叠部分只计一次。可以在一份方案内合计两项。提交绩效后，核薪人员可核对工资的绩效来源。[办理步骤](../../platform-user-guide.md#project-role-commission)

## 员工花名册（4 项）

| 编号与功能 | 功能要求 | 已开发的形式与进度 | 实现与验收要点 |
| --- | --- | --- | --- |
| HR-01 员工建档 | 登记姓名、工号、联系方式、证件、性别、家庭住址、部门、入离职日期、员工类型和底薪。 | **部分实现**。花名册可登记任用、岗位、联系方式、地址和证件，底薪沿用任用对应的工资标准。本地手工登记、编辑及 Excel 新入职统一校验本人和紧急联系人手机号。[手机号核验](../../plans/stability-and-next-iteration.md#hr-roster-mobile)。本地校验居民身份证结构、出生日期及校验位；有相应权限时可查看派生年龄和性别。 | 员工详情可核对本次任用的有效基本工资。5184 待复验，无证件员工口径待确认。[工资标准](../../plans/stability-and-next-iteration.md#hr-wage-entry) · [派生字段](../../plans/stability-and-next-iteration.md#hr-identity-demographics) |
| HR-02 批量导入花名册 | 用 Excel 批量建立首次入职档案及任用。 | 本地可下载中文模板，按列登记基础任用、联系方式和证件，逐行核对所属部门、岗位、用工类型和入职日，再整批确认。确认后可按行核对获准的工号并打开该次任用的档案。旧版英文模板可重送。 | 同一来源行沿用原工号；已撤销的行报错并阻止整批建档。再入职从离职花名册办理，底薪由工资标准维护。5184 待发布。[逐人回查](../../plans/stability-and-next-iteration.md#hr-import-receipt) · [模板与验收](../../plans/stability-and-next-iteration.md#hr-roster-chinese-template) · [首次入职规则](../../plans/stability-and-next-iteration.md#hr-roster-import) |
| HR-03 删除员工 | 管理员再次验密，仅撤销误建且无后续业务的首次入职。 | **本地已实现，5184 待复验**。从在职或待入职花名册办理，原工号、任用和审计保留。 | 核对错误密码、后续单据、Excel 原行重送，以及正确建档后取得新工号。[开发与验收](../../plans/stability-and-next-iteration.md#hr-withdraw-hire) |
| HR-04 花名册筛选与详情 | 按姓名、工号、部门、岗级、岗位、项目、入职日期、年龄及性别筛选，进入个人与项目详情。 | **部分实现**。本地支持这些条件组合查询。列表与详情显示本段任职的部门和岗位，部门改名时并列登记名与现名。岗位可选任职名称或目录编号。年龄与性别由可校验的居民身份证派生。待入职按首日项目查人，详情可查本次任用中的项目、角色与直播间，并打开获准的项目档案。 | [所属部门](../../plans/stability-and-next-iteration.md#hr-roster-department) · [待入职项目](../../plans/stability-and-next-iteration.md#hr-pending-projects) · [岗位筛选](../../plans/stability-and-next-iteration.md#hr-roster-position-names) · [组合与项目验证](../../plans/stability-and-next-iteration.md#hr-roster-search) · [身份证样本](../../plans/stability-and-next-iteration.md#hr-identity-demographics)。无证件人员口径待确认，5184 待复验。 |

## 组织与项目关系（3 项）

| 编号与功能 | 功能要求 | 已开发的形式与进度 | 实现与验收要点 |
| --- | --- | --- | --- |
| HR-05 维护部门 | 维护部门编码、名称及上下级关系，核对部门级别，处理停用和误建记录。 | **已实现**。本地组织部门列表可查上级名称和级别；选上级时预览建档或调整后的级别。顶级为第 1 级。 | 复验跨页查询、局部范围、阻止循环及调动后的子部门级别。层级显示改进待发布至 5184。[原图与验收](../../plans/stability-and-next-iteration.md#hr-department-level) |
| HR-06 岗位与岗级 | 岗位关联部门和岗级，可查看、编辑或删除。 | **本地实现**。按部门建岗、修改默认岗级、启停或删除未引用岗位。入职、再入职、调岗可采用默认或改个人值，旧任职和工资保留原岗级。 | 5184 待发布及复验。[原图与验收](../../plans/stability-and-next-iteration.md#hr-position-grade) |
| HR-07 员工关联项目 | HR 按姓名查人，从项目清单多选并确认，每人最多 10 个。 | 本地员工详情已支持项目多选和逐项定角色。按有效期间去重品牌，同一品牌下的多个直播间或角色共用一个名额。 | 跨部门、整批回滚、项目建档和并发占用最后名额均在本地联验。5184 待复验。[操作与证据](../../plans/stability-and-next-iteration.md#hr-roster-project-links) |

## 出勤管理（2 项）

| 编号与功能 | 功能要求 | 已开发的形式与进度 | 实现与验收要点 |
| --- | --- | --- | --- |
| HR-08 飞书实际出勤 | 按工号、工作日核对飞书打卡和实际计薪出勤。 | **5174 模拟联调通过**。月度出勤可读模拟响应、逐日核对、查看原始流水，确认后供工资试算采用。 | 普通 HR 验证跨夜、去重、缺卡折半和更正。出勤 #2 为 2.5/3 天，试算 5,000 元。真实企业的飞书授权和取数另行联验。[原单和浏览器实操](../../plans/monthly-business-rules.md#12-月-5-日飞书模拟考勤与工资试算) |
| HR-09 设置应出勤 | 按员工任用和月份录入应出勤数，供工资核算采用。 | 本地可登记应出勤、按月和人员找待补记录、补录实际数并确认。每次更正另存一版，按原单使用日、小时或场。 | 核对应出勤 20 天、实际零天的补录和确认，按月标准 1,000 元、实际 18/20 天时工资采用 900 元。5184 待复验。[出勤办理](../../plans/stability-and-next-iteration.md#hr-attendance-followup) · [工资采用](../../plans/stability-and-next-iteration.md#hr-formal-sources) |

## 绩效方案（6 项）

| 编号与功能 | 功能要求 | 已开发的形式与进度 | 实现与验收要点 |
| --- | --- | --- | --- |
| HR-10 项目绩效方案与基数 | 在项目和角色上确定计提指标、比例与生效月，保留可回查的版本。 | **5174 已验收**。HR 可使用 9 份合作草稿搭建项目角色方案，按项目选取财务确认净额或结款减已确认消耗。支持本人 GSV、实播时薪及项目计提前利润。部门专项提供 7 类参数和独立版本。 | 普通财务更正原单，HR 在两项目分别核对 2,720 元和 2,800 元。模拟手机试算并回查专项奖金池改版前后的分配。样例和缺少个人依据的排名、个人结款率只用于试算。[办理步骤](../../platform-user-guide.md#hr-如何给项目选择净结款口径) · [原单与验收](../../plans/monthly-business-rules.md#12-月-5-日项目净结款与部门专项) |
| HR-11 排名提成 | 不同业绩名次采用不同佣金比例。 | HR 方案可配置各名次的佣金比例，排名范围为同一项目的主播 GSV。HR-23 业绩查询已采用并列跳号（1、1、3）。 | 工资计算遇到并列时采用的佣金和分配规则待确认。[查询口径](../../plans/stability-and-next-iteration.md#hr-project-achievements) |
| HR-12 佣金平分 | 用约定比例建立佣金池，在参与人员间平分。 | HR 方案可保存平分规则及佣金比例。 | 工资取数、参与人员及尾差分配另行确认。届时验两人平分、期间换人及金额除不尽。 |
| HR-13 岗位佣金 | 选择岗位，输入自定义佣金比例。 | 本地方案表单可直接选择有权查看的在用岗位，能区分不同部门的同名岗位。保存后可查岗位、比例和获准查看的停用状态。 | 5184 待复验，工资取数及正式计算另行确认。[选择与回读](../../plans/stability-and-next-iteration.md#hr-position-commission) |
| HR-14 绑定绩效方案 | 项目可软关联，为单人或全体当前成员选择方案。 | 「通用方案库」可建档、绑定人员及回查关联。「项目角色方案」按项目和核算月列出适用版本，可在独立页编辑、试算，随后进入项目档案核对当月人员。已确认业绩支持独立计提或整体等分，同人跨项目分别计提后可一并入薪。 | 从通用方案复制后须补齐角色、来源、分配方式和生效月份。排名、权重及缺少正式取数的指标可试算。[项目角色与工资验收](../../plans/stability-and-next-iteration.md#project-role-commission) · [关联回查](../../plans/stability-and-next-iteration.md#hr-scheme-linked-projects) · [双入口与人员验收](../../plans/stability-and-next-iteration.md#scheme-team-review) |
| HR-15 手工调整绩效 | 已确认绩效可登记增减，含总经理绩效。 | HR 登记原绩效、差额及原因，由另一名审批人确认。已结月差额保留原归属月，进入下一个未结工资月。可按姓名、归属月、发放月和审批状态查单。 | 复核草稿、跨月补差及工资实际采用的调整行。5184 待发布。[调整查询](../../plans/stability-and-next-iteration.md#hr-adjustment-query) · [工资回查](../../plans/stability-and-next-iteration.md#hr-pay-adjustment-source) · [登记与审批](../../plans/stability-and-next-iteration.md#hr-manual-performance) |

## 工资与社保（6 项）

| 编号与功能 | 功能要求 | 已开发的形式与进度 | 实现与验收要点 |
| --- | --- | --- | --- |
| HR-16 个人薪资构成 | 按人登记三项工资、六类补贴及工资奖扣，核对绩效来源。 | 本地可从工资奖扣登记奖励、扣罚和其他扣罚，逐笔确认、换版、在试算中选用。已确认工资详情可核对原单行号和依据。工资试算可按月选历史任职，已离职员工也可补算。工资标准按 C-30 采用。 | 5184 待发布。新个人绩效方案计薪口径另行确认。[按月选择任职](../../plans/stability-and-next-iteration.md#hr-payroll-period-assignment) · [工资奖扣](../../plans/stability-and-next-iteration.md#hr-wage-entries) · [工资标准](../../plans/stability-and-next-iteration.md#hr-wage-entry) |
| HR-17 社保基数与金额 | 核对个人和单位的养老、医疗、失业及各自合计。 | 本地可从薪资设置的员工行或花名册详情登记同一人月实际账单，核对双方合计、确认及更正。Excel 与手工来源共用人月版本。 | 按 C-31 登记实际缴费。5184 待复验。[薪资设置办理社保](../../plans/stability-and-next-iteration.md#hr-salary-social) · [单人办理](../../plans/stability-and-next-iteration.md#hr-social-entry) · [批量办理](../../plans/stability-and-next-iteration.md#hr-payroll-workbook) |
| HR-18 批量导入薪资及社保 | 用固定 Excel 模板批量录入多名员工的工资标准与实际社保账单。 | 本地可核对每行期间、工资项目和出勤口径，或缴费基数、三险各方缴费及合计。错误按 Excel 行定位。 | 整批登记草稿后可从行内回查并确认原版本。重送沿用原版，更正显示前版及原因。5184 待发布。[逐行核对及原单](../../plans/stability-and-next-iteration.md#hr-payroll-workbook-review) · [导入验收](../../plans/stability-and-next-iteration.md#hr-payroll-workbook) |
| HR-19 更正个人薪资 | 按 C-34，草稿及已确认工资标准均通过新版本更正。已确认工资差错按补差办理。 | 本地员工详情可更正草稿或从已确认标准调整，Excel 可填前版版本号及原因。原稿、原工资及补差各自留存。 | 复验旧草稿、同键重送、跨月生效与原工资来源。5184 待发布。[更正验收](../../plans/stability-and-next-iteration.md#hr-wage-correction) |
| HR-20 个人所得税 | 财务对每张已确认应发工资单回填税额，HR 核对后确认实发。 | 本地按 C-42 实现。「工资核算」可回填金额和财务来源单号，并按权限查看反馈金额与版本。 | 未反馈时暂停确认，财务填零可正常采用；工资更正须匹配新版应发。5184 待发布。[回填及原单验收](../../plans/stability-and-next-iteration.md#hr-finance-tax) |
| HR-21 汇总综合收入 | 汇总个人工资、绩效、奖励和扣罚，核对应发及实发。 | 本地按 C-41 并列显示综合收入（已确认应发）与实发。「明细与来源」逐类分别列出加项、减项及两列合计，可回查采用的工资行。 | 复验同类正负调整分别累计、个人社保与个税单列及受限账号。5184 待发布。[工资加减项](../../plans/stability-and-next-iteration.md#hr-gross-composition) · [综合收入](../../plans/stability-and-next-iteration.md#hr-gross-income) |

## 收入与业绩查询（2 项）

| 编号与功能 | 功能要求 | 已开发的形式与进度 | 实现与验收要点 |
| --- | --- | --- | --- |
| HR-22 查询薪资、绩效及综合收入 | 按部门、岗位、岗级区间、姓名查薪资设置，按项目等条件查工资，在个人详情按日历查综合收入。 | 薪资设置可查在职人员和有效标准，工资结果可按参与项目选人。从花名册人员详情或工资单都能按工资月核对应发、实发、分币种合计及可见原单。 | 再入职、历史部门及本人绑定分别核验。5184 待发布。[档案收入日历](../../plans/stability-and-next-iteration.md#hr-roster-income-calendar) · [工资单日历](../../plans/stability-and-next-iteration.md#hr-income-calendar) · [岗位查询](../../plans/stability-and-next-iteration.md#hr-wage-position-search) · [薪资设置](../../plans/stability-and-next-iteration.md#hr-wage-settings) · [项目筛选](../../plans/stability-and-next-iteration.md#hr-payroll-project-filter) |
| HR-23 查询项目业绩与排名 | 按岗位、项目看 GSV、投产、出勤总时长及业绩排名。 | 本地可按业务月和品牌，选择岗位档案或当月任职名称。只有岗位名称的旧记录和月中更名的任职都可查询。 | 项目内主播按确认 GSV 并列跳号，筛选后保留原名次；主播显示项目参播小时，其他人员显示 HR 月计薪量及单位。5184 待发布。[岗位查询](../../plans/stability-and-next-iteration.md#hr-achievement-position-history) · [业绩取数](../../plans/stability-and-next-iteration.md#hr-project-achievements) |

## 账号与权限（3 项）

| 编号与功能 | 功能要求 | 已开发的形式与进度 | 实现与验收要点 |
| --- | --- | --- | --- |
| HR-24 管理员与普通账号 | 普通员工用手机号和初始密码开户，管理账号用用户名和密码。 | 本地「平台设置 → 账号管理 → 新建账号」默认员工手机号，可切换管理用用户名。已有账号保留原登录名。首次登录须改密，账号角色单独分配。 | 号码与原用户名共用唯一标识。更换登录手机号后须用新号重新登录。5184 待发布。[开户验收](../../plans/stability-and-next-iteration.md#hr-phone-login) |
| HR-25 按功能授权 | 平台管理员决定员工可查看或办理的功能、字段和数据范围。 | 按 C-40，HR 经办角色只办业务，账号分配角色和权限配置在「平台设置」办理。工作台和接口分别鉴权。 | 核对 HR 可以建岗，但无法为他人分配角色或修改权限。按账号加减单项权限尚未确定。[授权边界验收](../../plans/stability-and-next-iteration.md#hr-grant-boundary) |
| HR-26 员工查看本人工资 | 员工以最低必要权限登录，只能查本人已确认的工资。 | 11 月 21 日的 5184 盘点为**未见实现**。本地花名册现支持按登录名或显示名称绑定、更换、解除。员工从工资结果按本人范围查询历史实发及获准的金额。 | 同部门两名员工分别登录，核对历史月、工资明细、草稿排除和改绑后的会话。5184 待复验。[本人工资验收](../../plans/stability-and-next-iteration.md#hr-self-payroll) |

**业务口径**　[HR 字段字典](../../system-planning/10-HR数据库详细字段字典.md) · [薪资核算规则](../../system-planning/05-薪资核算规则.md) · [绩效方案与个人 ROI](../../system-planning/13-绩效方案自定义规则设计.md) · [权限契约](../../authorization-contract.md)

**经办与验证**　[工作台办理说明](../../platform-user-guide.md) · [出勤与 ROI 验收样本](../../plans/stability-and-next-iteration.md#hr-formal-sources) · [工资与项目月结样本](../../plans/stability-and-next-iteration.md#iteration-delivery) · [本人范围与工资更正用例](../../../backend/apps/hr/tests/test_processing_workbench.py)
