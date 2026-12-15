# 浏览器联验

[电脑端内置岗位](job-roles.spec.ts)由 `apps.core.tests.frontend_browser.FrontendBrowserTests.test_job_roles` 启动。独立临时库中分别验证三个全功能角色的单独登录、跨部门办理、平台隔离，以及新账号多选保存后重新打开。复用换班、交接、月度归属、工资、开票和项目收入用例时，夹具标志 `MBOSS_E2E_JOB_PRESETS` 选择桌面操作和分岗断言。

[已保存方案与项目档案](scheme-maintenance.spec.ts)验证桌面滚动、入口遮挡、关联锁定、保存后刷新、取消和确认删除。[项目健康灯](project-health.spec.ts)同时覆盖项目概况和列表直达入口。使用后端浏览器夹具提供的临时账号及相应项目。

[月度业绩归属](role-month-review.spec.ts) 验证候选为空、待选结算、切月单次请求及跨角色的归属确认、核薪和票款对账。

[财务看板](finance-analytics.spec.ts) 用独立财务岗位验证两项目的跨月结款、补票、退款与核销，按截至日查应收原单并验证窄屏。对应 Django 用例为 `FrontendBrowserTests.test_finance_analytics`。

[成本分析](cost-analysis.spec.ts) 复用两月业务联验原单。普通财务按项目、月份及公司范围对平已核对成本，回查采用的月报和费用原单。桌面与窄屏流程均由 `FrontendBrowserTests.test_cost_analysis` 运行。

[工作台与岗位权限](workbench-journeys.spec.ts)从实际菜单逐页打开四个工作区，覆盖组合词、中文输入法、键盘焦点及花名册切换条件时的请求取消，用六个普通岗位验证入口，并按账号搜索、批量增加与移除角色成员。对应 Django 用例为 `FrontendBrowserTests.test_workbench_redesign`。

[公司经营月报](company-report.spec.ts) 由普通财务从首页选月出表。桌面核对结款原单，模拟手机核对房租的两笔份额、公司承担的营业外支出及项目月结。

[个人 GSV 登记用例](self-gsv.spec.ts) 使用主播、场控和复核人三个独立会话。覆盖 390px 窄屏、上传失败重试、已保存截图、历史版本、本人月累计，以及跨两个经营区间的差额分摊。隔离浏览器夹具为 `FrontendBrowserTests.test_self_gsv`。

[本机 OCR 联验](self-gsv-ocr-live.spec.ts) 在隔离库中用主播账号上传六张自动绘制的模拟截图，核对真实的引擎结果、员工采纳和提交后的差额。提供简体中文 OCR 的 Windows 宿主可运行 `FrontendBrowserTests.test_self_gsv_ocr_live`。

该用例还固定识别接口响应，验证换图时的迟到结果、多候选选择、已有读数的替换确认、识别失败后的重试和手填。浏览器运行真实的截图预览、表单与登记服务。

[自定义提成用例](custom-commission.spec.ts) 从正式绩效方案页面配置个人与整体业绩，核对分段精度、并列分额、草稿刷新和发布后临时试算。涵盖窄屏结果、迟到响应，以及从当月版本进入项目核对真实来源。通用方案与成员绑定可单独运行 Django 的 `FrontendBrowserTests.test_commission_library`。

[五项撤销用例](withdraw-drafts.spec.ts) 在默认工作台隔离联验中核对工资奖扣、手工绩效调整、经营费用、结算收入草稿和未认领银行流水。验证取消、撤销原因、保留原记录和同号重录。

[经营费用补录用例](manual-expenses.spec.ts) 分别用财务登记和确认会话办理部门手续费，核对确认前后的有效版本，再按费用月份查回更正凭据。

[shift-location.spec.ts](shift-location.spec.ts) 使用普通排班账号从菜单换项目、重新选人并保存跨日班次。[project-team.spec.ts](project-team.spec.ts) 从项目详情带入项目并选择直播间。

[payroll-period-assignment.spec.ts](payroll-period-assignment.spec.ts) 验证普通 HR 按工资月选已离职员工原任职、切月清空选项并核对试算应发。

[brand-statements.spec.ts](brand-statements.spec.ts) 验证部门经理品牌对账、跨月更正、负责人查阅及旧月报。

[attendance-followup.spec.ts](attendance-followup.spec.ts) 使用普通 HR 账号从待补出勤登记零天，在窄屏确认后回查原版及补录版。

[revenue-board.spec.ts](revenue-board.spec.ts) 用财务与经理账号从项目管理入口筛选收入并打开结算原单。

[operating-scope.spec.ts](operating-scope.spec.ts) 包含部门经理组合筛选主播时长和本人账号在手机宽度核对本人实播的操作。

[payroll-self.spec.ts](payroll-self.spec.ts) 验证管理员和本人从工资详情切月、账号解绑后的范围，以及普通薪资经办从花名册选月、核对金额和打开原单。

[project-health.spec.ts](project-health.spec.ts) 使用项目部门经理和负责人分别验收扣罚登记、更正、零金额与只读核对。

[workspace.spec.ts](workspace.spec.ts) 的人工分摊用例核对场控、部门经理、主播及受限账号的权重显示。

[live-income.spec.ts](live-income.spec.ts) 从工作台填两端累计读数，核对确认差额、原始凭据及更正版本。

[shift-operating-day.spec.ts](shift-operating-day.spec.ts) 从普通账号的项目排班打开日报、核对跨日改班、通过或驳回申请，并检查窄屏及旧窗口换单。

[operating-scope.spec.ts](operating-scope.spec.ts) 使用场控、主播及部门经理核对班次经营范围、违规详情，以及排班组合筛选、日期区间与窄屏操作。

[project-hierarchy.spec.ts](project-hierarchy.spec.ts) 从项目档案办理经理任命和负责人换任，同时复查分管的另一项目和历史名单。

`department-transfer.spec.ts` 通过三个普通账号核验当前项目的部门经理提报、单侧管理权限限制、跨部门复核及生效归属。

`project-health.spec.ts` 使用项目负责人和部门经理两个会话，操作提报、驳回、再次提报和通过，并在窄屏核对结果。

[manual-performance-adjustments.spec.ts](manual-performance-adjustments.spec.ts) 通过登记、审批、核薪与财务会话办理跨月补发。登记人按归属月找草稿，审批人在手机宽度按发放月核对已确认调整，核薪人从工资行回查原绩效金额、增减额和调整原因。

[roster-project-links.spec.ts](roster-project-links.spec.ts) 以普通 HR 账号从花名册按姓名查人，批量关联两个品牌并核对持久化的人员角色。

[project-achievements.spec.ts](project-achievements.spec.ts) 以 HR 只读账号在真实页面验证主播并列跳号、岗位筛选、非主播计薪出勤及窄屏布局。

[scheme-position.spec.ts](scheme-position.spec.ts) 用普通 HR 的方案菜单核对跨部门同名岗位、百分比录入和刷新后的实际编号。

[roster-withdraw.spec.ts](roster-withdraw.spec.ts) 验证花名册撤销时的取消、二次验密、窄屏提交和已发生业务的提示。

[scheme-create-link.spec.ts](scheme-create-link.spec.ts) 用仅有 HR 方案菜单的普通账号，在桌面和窄屏核对创建后直接选项目、关闭选择器以及同名方案的实际绑定编号。
[scheme-member-review.spec.ts](scheme-member-review.spec.ts) 检查项目端区分已关联与其他可选方案、个人改选后更新名册，以及全员名单变化时重新核对。

`roster-profile.spec.ts` 从岗位管理创建默认岗级，办理个人入职和调岗并回查。`roster-import.spec.ts` 通过普通经办账号核对模板、重复导入和两名员工的实际岗级。两条流程分别验证本人及紧急联系人号码的格式提示、Excel 错行定位和更正后建档。
其中的岗位查询用例覆盖在职、已离职及待入职三种状态，按任职名称查找对应员工后进入详情，并核对窄屏操作。

[project-income-plan.spec.ts](project-income-plan.spec.ts) 从正式项目详情登记结款条件、税率和预计回款日，核对整月公式、换约提示及手机历史查询。

[project-health.spec.ts](project-health.spec.ts) 还使用同一组真实项目成员分别验收经理登记销售费用和负责人只读回查。

[payroll-self.spec.ts](payroll-self.spec.ts) 核对含奖励、扣罚的历史工资，以及两名员工的本人明细权限、解除和更换绑定。

工资月结场景用九项原工资标准和 18/20 天实操核对薪资构成，包括 390 像素窄屏。

[payroll-processing.spec.ts](payroll-processing.spec.ts) 从三类工资奖扣原单办到试算、实发和原单回查。项目经办人在窄屏按行核对直接费用与共享份额，再查月结科目汇总。HR 更正社保后，原工资可核对采用版本、账单合计和实发。

同一流程还以获准跨两个项目查询的核薪账号，逐项核对整月实发 880 元与项目成本分摊。

`payroll-workbook.spec.ts` 还覆盖空月份手工登记、必填项、零金额、手机宽度、更正草稿和确认。

`payroll-workbook.spec.ts` 经正式人力资源菜单下载工资与社保模板，对两人预检、纠错、整批导入及重送，并在各自详情分别确认工资与社保。

`wage-standard.spec.ts` 用普通 HR 从员工花名册登记并确认九项工资标准，核对次月换版及原月试算的 1,450 元。

[wage-settings.spec.ts](wage-settings.spec.ts) 从独立薪资设置菜单选择任职、确认工资标准，在窄屏的同一员工行登记和确认六项社保实缴额，并核对查询条件和工资标准合计。

[roster-import.spec.ts](roster-import.spec.ts) 使用普通导入经办账号下载八列模板，核对表内工号与自动工号、同表上级、暂缓绑定、预检和重送。两种首次入职模板都覆盖只导入通过人员、按原行号修正后重传、已导入记录跳过。八列表另核验错误行筛选、无可导入人员时隐藏部分导入按钮，原模板核验同名同日入职员工的重号后缀和各自档案。

[roster-profile.spec.ts](roster-profile.spec.ts) 通过登记入职核对手填工号的前导零及空工号自动生成，检查转正时填写正式工号、转正后编辑档案单独改号，以及修改其他资料时不会重复提交原工号。

[project-budget.spec.ts](project-budget.spec.ts) 从项目详情进入「项目月度目标」并填报月度目标，核对首日、最后一日、确认采用与更正后的金额。[project-team.spec.ts](project-team.spec.ts) 覆盖 HR 建绩效方案、项目关联及个人改选，并从项目详情进入排班。

项目人员浏览器用例从项目详情关联第二名主播和场控，填写 40% 与 60%，保存并从班次详情查回三名参与人员。

[workspace.spec.ts](workspace.spec.ts) 通过 Playwright 和真实 Edge 浏览器访问构建产物；覆盖 Session/CSRF 登录、强制改密、普通账号拒绝、部门/账号/角色配置、模块启停、旧会话失效和窄屏布局。不 mock API，不向开发库写数据。

经营汇总用例在两页之间切换，核对 GMV 和 GSV 总额，缩小至单品牌后打开来源，并在 390 像素宽度核对布局。

已有 9 条流程覆盖受限管理员的只读字段、未保存确认、元信息修改、成员增删、范围外候选不可见及后台撤权清理；记录请求保证普通页面不调用超级读取端点。夹具显式创建受保护管理角色、普通目标及虚构候选，不自动赋予真实账号权限。

BASE-09 增加 2 条，共 11 条流程：字典类型/选项创建编辑、稳定编码、停用/恢复、只读审计筛选与窄屏，以及未授权账号拒绝和模块停用后旧页退出。审计筛选等待匹配请求成功并核对结果条数，防止把筛选前已有行当成成功。权限目录增多后，授权选择器按名称检索，不依赖虚拟列表首屏位置。

先在 frontend 运行 `npm ci`、`npm run build`，再从仓库根目录运行：

```powershell
& backend/.venv/Scripts/python.exe scripts/verify_models.py --frontend
```

后端 [frontend_browser.py](../../backend/apps/core/tests/frontend_browser.py) 只在随机测试库创建虚构账号并启动 LiveServer、临时本机前端预览；一次性凭证只通过子进程环境传递。Playwright 配置位于 [playwright.config.ts](../playwright.config.ts)，没有此夹具环境时拒绝单独启动。

测试输出和无凭证界面截图在忽略的 `.cache/frontend-*`，不提交 Git。关闭 trace/video 和自动失败截图，避免凭证表单或 Cookie 进入测试报告。使用本机已安装的 Microsoft Edge；后续其他运行环境需显式准备兼容浏览器。本目录不存放真实账号密码。

## 可见预览

本机生产部署演练使用 `scripts/verify_models.py --deployment --release <发布目录>`，同一套流程访问 HTTPS 静态产物与真实 Waitress，检查 Secure/HttpOnly Cookie。仅此隔离模式允许本机临时自签证书；直接 API 写入显式发送同源 Origin，不能放松后端 CSRF。详细边界见[本机部署说明](../../docs/local-deployment.md)。

workspace.spec.ts 新增私有文件真实往返：选择后离开确认、上传空 204、下载名与字节比对、375 px 布局、逻辑撤销及旧地址拒绝。文件夹具用临时目录，测试结束清理；公共模块停用和普通账号反例同时覆盖文件入口。

[preview.mjs](preview.mjs) 使用同一真实后端夹具自动登录虚构管理员，供本机查看 UI。构建后运行 `scripts/verify_models.py --frontend-preview`（使用项目 Python）；需要桌面会话和本机 Edge。窗口关闭或四小时到期后，夹具关闭前后端、清理随机库和临时授权。不写入开发库，不保存浏览器凭证；退出登录后可关闭窗口并重跑命令获得新预览。强制终止父进程可能打断清理，应优先正常关闭浏览器。

## 直播业绩交接联验

`FrontendBrowserTests.test_live_duty` 在隔离库创建当天两班和次日一班。浏览器分别登录主播、前后场控、运营和经理账号，核对今日与全部待播、预览和上播后的数量，再从工作台进入登记、上传一张共用交接截图并核对各自的月台账。场控使用 390 × 844 的触屏视口，上传合成凭据。[浏览器用例](live-duty.spec.ts)

## 业务页面联验

[工作台二级分组](workspace-nav-groups.spec.ts)与财务看板共用部门范围内的普通只读账号，验证桌面、图标侧栏、窄屏抽屉、键盘操作及打开台账时的菜单定位。[侧栏办理助手](workflow-navigation.ts)只展开目标获授权入口所在的业务分组，供既有岗位用例复用。

[business-browser.mjs](business-browser.mjs) 操作真实项目创建、方案试算确认及员工任用服务。构建和启动命令见[本机业务预览](../README.md#本机业务预览)。验证使用随机 MySQL 库、合成数据和回环 LiveServer，测试结束清理。
