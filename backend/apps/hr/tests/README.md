# 人力资源测试

[通用方案](test_commission_schemes.py)、[项目草稿](test_custom_commission_rules.py)和[专项版本](test_reward_templates.py)覆盖方案修订、已有引用、越权、移除及旧请求重放。使用临时 MySQL 实例，禁止以生产库运行。

[方案与试算](test_custom_commission_rules.py) 验证草稿、发布权限、分段精度和并列分配。[个人月度 ROI](test_custom_commission_roi.py) 核对已确认时段的选档精度、零消耗和补入时段后的重算。[月度核算](test_custom_commission_month.py) 覆盖跨项目角色、旧新来源防重、共享池更正差额与并发确认。

[scheme_binding_data.py](scheme_binding_data.py) 提供 HR 与项目两个经办账号、同名成员和隔离品牌，配合工作台验证方案软关联及个人改选。

[test_workbench_payroll.py](test_workbench_payroll.py) 验证工资单及员工档案两个收入日历入口的月份、来源版本、本人绑定及字段权限。[test_payroll_employee_summary.py](test_payroll_employee_summary.py) 核对两次任用、跨页合计与历史部门。

[test_processing_workbench.py](test_processing_workbench.py) 通过正式会话核对工资奖扣原单重送、更正、冻结月份、试算、原单依据及跨部门限制。

[test_manual_performance_adjustment.py](test_manual_performance_adjustment.py) 验证权限分工、原单不变、跨月及跨年补扣、重送与试算后新增调整。

[test_project_achievements.py](test_project_achievements.py) 验证同品牌排名、字段权限与两类出勤。[achievement_report_data.py](achievement_report_data.py) 为真实工作台准备两个并列第一和一个第三名。

[test_roster_project_links.py](test_roster_project_links.py) 核对花名册多项目关联的边界和事务。[roster_project_browser_data.py](roster_project_browser_data.py) 准备仅有人力菜单的隔离联验账号。

`test_workbench_maintenance.py` 核对建岗默认、个人覆盖、历史任职、改岗、再入职及 v3 工作簿重复提交。历史工资岗级由 `test_workbench_payroll.py` 核对确认快照。

[self_payroll_browser_data.py](self_payroll_browser_data.py) 提供两个同部门、显示名称相同的独立员工账号，以及两个月份的已确认与草稿工资，只用于隔离浏览器联验。

工资构成回归覆盖月中调薪的分段核定额、导入标准、工资换版、出勤字段受限和薪资来源撤权。

工资详情的账单来源回归覆盖分项与仅合计原单、更正确认、同月多任用、离职补差、脱敏和跨部门读取，见 `test_payroll_workbook.py`、`test_processing_workbench.py`、`test_payroll_employee_summary.py` 与 `test_payroll.py`。

`test_payroll_workbook.py` 同时复核手工逐人登记、个人与单位金额、两种来源互相更正、版本重送和跨部门调动。

`test_payroll_workbook.py` 检查正式导入、重复请求、错行、版本更正和跨部门权限。`payroll_workbook_data.py` 为隔离 Edge 联验提供两人的虚构工作簿。

`test_wage_entry.py` 覆盖员工工资标准的重复登记、有效期、换版、跨部门历史、独立确认权及撤权。

[test_wage_settings.py](test_wage_settings.py) 验证薪资设置的关键词与组合查询、实际岗位建议及其分页范围、标准换版和跨部门调动。

[roster_browser_data.py](roster_browser_data.py) 为隔离 Edge 联验建立导入岗位、普通经办人及合成工作簿。[test_roster_upload.py](test_roster_upload.py) 覆盖沿用表内工号、上级关联、导入权限、异常行及重复导入。[test_roster_import.py](test_roster_import.py) 核对旧模板、扩展受限字段、来源重放、字段撤权与整批事务。

上述两组导入测试还验证部分导入的明确确认、预检范围变化、共享上级、上级错误逐层传递、循环引用、失败回滚、成功回执、审计和修正重传。

- `test_attendance_workbench.py` 覆盖出勤单位、待补实际数、部门历史、授权及存量回填。`test_processing_workbench.py` 验证薪资采用正式出勤版本。`test_roi_plan_api.py` 从经办账号发布并绑定方案，核对试算、重叠范围及历史记录。

- `test_monthly_roi.py`、`test_monthly_roi_api.py` 覆盖整月归因、缺段、来源更正与实际工作台的授权、重复提交、核准历史。
- `test_schema.py` 检查隔离 MySQL 库迁移后的员工、任用和方案结构、物理约束及跨模块外键，并验证 HR 接口在权限统一接入前未挂载。
- `test_employment.py` 检查入离职、转岗、任用历史和并发再入职。
- `test_performance.py` 检查公式输入、样例证据、三类方案绑定及历史更正。
- `test_attendance.py`、`test_performance_inputs.py` 和 `test_special_events.py` 检查任用、来源、状态和确认后的版本边界。
- `test_payroll.py`、`test_payroll_corrections.py` 和 `test_payroll_employee_summary.py` 覆盖整薪区间防重、草稿后继、部分换版、个人社保占用，以及按工资月核对跨月付款。
- 从仓库根目录运行 `python scripts/verify_models.py` 执行隔离验证。
