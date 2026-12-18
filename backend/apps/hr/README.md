# 人力资源

花名册、组织部门、岗位、考勤、薪资设置及绩效方案的常用列表在同一次读取中复用权限来源。花名册仍按任职生效时间、任职归属和可见字段检索。查询或翻页会重新读取权限，写入时另行复核。

部门和岗位目录支持 `choices=1`。下拉候选沿用列表的字段和分页，省略每行的操作清单。新建部门同时使用 `hierarchy=create`，保留 `can_create_root`、`can_create_child` 和可见层级。调整上级仍用 `hierarchy=1` 排除本部门及其后代。原有列表请求保持完整操作信息。

已保存的方案由[通用方案](commission_scheme_api.py)、[项目角色草稿](custom_commission_api.py)和[部门专项](special_reward_api.py)分别维护。编辑和移除均在授权事务中重新校验当前记录及版本，保留已发布和已关联的核算依据。

员工建档和编辑档案支持 HR 核验出生日期、性别及材料索引。有效居民身份证优先派生；无有效号码时分别采用有依据的补录值。核验、更正及证件替代均可在当前员工详情按权限回查。[派生与核验](services/identity_demographics.py)

[实播时薪来源](services/performance_hours.py) 按员工、实际角色、直播间和实播业务月取当前确认的参与段。重叠时间取并集，按总秒数和方案小时单价核算。确认来源后可从工资回查；补录或更正来源会触发复核。

[自定义提成方案接口](custom_commission_api.py) 按项目授权读取或保存角色草稿、试算并发布版本。[月度核算接口](custom_commission_month_api.py) 从项目成员的实际角色核对已确认业绩，再生成个人绩效。[核算批次与分额模型](commission_run_models.py) 保留每次修订及各任用采用的绩效来源。

[核算人员筛选](custom_commission_navigation.py)为方案列表和项目档案共用。按项目、角色和业务月核对成员与来源权限，再由月度核算接口校验预期版本并确认绩效。

[payroll_api.py](payroll_api.py) 从有效工资详情或可见人事档案提供个人收入日历，按稳定员工定位各月工资单。[payroll_month_totals.py](payroll_month_totals.py) 按行授权与币种汇总。

[手工绩效调整](manual_adjustment_api.py) 提供原绩效候选、登记、独立复核和按归属月、发放月、姓名、状态查单。已发工资的手工调整依据与调整台账共用[调整服务](services/manual_adjustments.py)中的原单字段投影。

[achievement_api.py](achievement_api.py) 提供按月、品牌与岗位查询的人员业绩表；[achievement_declaration.py](achievement_declaration.py) 声明项目部门范围与敏感字段。

业绩查询按业务月和项目提供实际任职名称候选。名称条件可用于仅存岗位文本的旧任职，按目录编号查询沿用岗位目录权限。

[roster_project_links.py](roster_project_links.py) 从在职员工详情读取可选品牌和角色，复用项目成员写入口，按授权整批关联。

[withdraw_hire_api.py](withdraw_hire_api.py) 在办理误建入职撤销时复核管理员密码、对象与字段权限。

[account_binding_api.py](account_binding_api.py) 为当前任用读取可绑定账号及原关联。写入由既有行命令调用账号绑定服务，本人工资使用稳定员工的身份映射。

[payroll_wage_source.py](payroll_wage_source.py) 在确认实发详情复核各段采用的工资标准及核算时保存的出勤折算值。

[social_bill_access.py](social_bill_access.py) 在花名册与工资详情复核社保账单归属及读取权限。工资详情按已确认工资保存的账单版本查回原始金额。

`payroll_workbook_api.py` 提供工资与社保工作簿导入、员工详情的月度社保账单查询、手工登记、更正及确认。

`wage_api.py` 在员工详情提供工资标准历史、草稿登记和确认。工资核算按生效区间引用同一套标准。

[wage_settings_api.py](wage_settings_api.py) 按当前任职、原工资标准归属与花名册字段权限展示薪资设置，支持组合查询及当前可查薪资的实际岗位候选。
薪资设置的每个任职另返回社保账单入口标记。选月后按原人月接口校验全部相关部门。

[roster_import_api.py](roster_import_api.py) 提供正式花名册模板、预检和确认接口，逐行验证目标部门、岗位与各字段的导入权。

[payroll_filters.py](payroll_filters.py) 按确认工资的历史任职、工号及部门查询。[payroll_api.py](payroll_api.py) 独立投影工资详情金额。

确认工资的「应发加减项」沿用本笔应发和明细的字段权限。两项均获明文授权后，从已核对的工资行按项目汇总。

[payroll_month_totals.py](payroll_month_totals.py) 在项目筛选中汇总同一人同月同币种的获准实发，沿用工资来源的明文、脱敏及敏感访问审计。

本目录维护员工、任用、任职和绩效方案。员工 ID 跨任用周期稳定，每次入职的工号保存在任用记录中。

- `models.py` 定义员工、证件受限载荷、任用和任职历史、部门岗位目录，以及绩效方案、版本、计算项、规则和适用关系。
- `attendance_models.py`、`performance_input_models.py` 和 `special_event_models.py` 分别保存出勤依据、绩效采用的来源和专项事实。
- `performance_result_models.py`、`payroll_input_models.py`、`payroll_models.py` 和 `employee_cost_models.py` 保存绩效结果、工资与社保版本、应发及实发、财务回执和人员月成本。
- [migrations/](migrations/README.md) 保存本应用的 Django 迁移。绩效适用关系引用项目管理的品牌项目和项目直播间，迁移先建立双方的主档再添加跨应用关系。
- [services/](services/README.md) 实现按日期查询花名册、入离职和转岗、绩效方案登记、试算及范围确认。
- [roster_filters.py](roster_filters.py) 按字段和任职范围提供花名册组合查询、目录候选及按任职状态去重的岗位名称。[roster_projects.py](roster_projects.py) 按任用和项目关系的共同期间返回可见经历。
- [tests/](tests/README.md) 验证实际迁移和业务服务。
- `attendance_api.py` 和 `roi_plan_api.py` 提供月度出勤及直播间 ROI 方案的正式工作台接口。前者按月登记、确认或更正计薪出勤，后者试算并发布所选房间角色的指标方案。两个入口分别通过同目录对应的声明发布权限。

方案确认绑定具体版本，并保存试算样例和预期金额。绩效结果固定任用、方案、项目成员或管理项目范围及采用的来源。工资结果按任用核算，确认应发后生成指纹供财务回填税额，项目侧接收已确认人员月成本的版本和合计。独立补差关联原工资版本和原任职，在选定入账月确认。 [实施归档](../../../docs/plans/pm-hr-implementation.md)

岗位引用现有组织部门。手工登记、再入职、原模板导入和八列花名册中工号留空的新员工，统一使用 `jg` + 姓名拼音首字母小写 + 本次入职日期 `YYYYMMDD` 生成工号。例如张三的 `jgzs20261215` 已占用时，同日入职的赵四依次尝试 `jgzs20261215-02`、`jgzs20261215-03`。已有工号不批量变更。转岗保留当前工号，任职段记录当时的岗位名称。

八列花名册保留「工号」表头。已填工号沿用原值，空值按姓名和入职日期查重后预排，重传须核对来源及原入职资料。直属上级可留空或匹配同表及授权范围内的在职员工。多名下属可填同一位上级的姓名。同名匹配到多个工号时应填对应上级的工号。仅查不到上级时可逐行选择「暂不绑定」并重新预检，导入后在下属的「编辑档案」补录。

八列花名册与原首次入职模板均可在部分行预检失败时单独确认通过的新增人员。未通过的上级和依赖该行的下属暂不写入。修正后可重传整表，已导入且资料一致的人员沿用原档案。整份工作簿无法解析时须先修复文件。

员工档案按具体员工读取联系方式，证件号码写入加密存储后仅返回登记状态及类型。试用转正追加正式任职段，可选填正式工号，留空沿用当前工号。转正后也可在花名册编辑档案单独补填。换号后旧号保留，禁止复用。已确认工资保留确认时的工号快照。

统一工作台的人事接口位于 urls.py，部门、岗位及员工的字段和部门范围见 declaration.py。花名册按本地业务日的有效任用、任职筛选，新增部门、岗位、入职均进入实际主档。

花名册列表按页读取可见部门的目录名称。详情复用相同的名称投影，任职登记名取该段任职保存的部门快照。

工作台“已确认工资”按工资所属月列出每个批次、每个任用的有效实发结果。部门范围采用工资采用的历史任职归属。后继版本仅确认应发时，原版实发继续有效。补差沿用原工资部门。实发金额支持隐藏、脱敏和明文，只有已取得受保护角色明文授权的账号才会触发实发解密，敏感读取记录账号和结果编号。工资确认时间与银行付款日期分别维护。

[wage_entry_api.py](wage_entry_api.py) 提供员工工资奖扣的登记、确认、更正和试算选单；[wage_entry_declaration.py](wage_entry_declaration.py) 声明原单权限。

正式工资核算与人员月成本由 processing_api.py 提供，试算、确认及修订按工资形成时的任职归属办理。员工本人查询使用单独维护的账号绑定。

[payroll_workspace.py](payroll_workspace.py) 给部门月度核薪提供各环节记录数。出勤、工资核算、有效实发和人员月成本分别使用自己的查看范围与工资所属月；指定部门时按原单历史部门过滤，无唯一归属的记录保留在全部授权范围中。出勤与人员成本还核对经办人可见的员工任职与部门关联。卡片不读取个人金额。四个阶段的路径为 `/api/hr/payroll-workspace/{attendance,runs,results,costs}/`，支持 `period_month` 和可选的 `workspace_department`。工资确认时间和银行发放日期仍取各自原单。
[pay_period_api.py](pay_period_api.py) 提供工资试算与奖扣登记共用的月份任职分页。业务月候选及工资试算用同一计薪起日规则，两个办理入口分别核验自己的创建权。
