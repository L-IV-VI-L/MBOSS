# 财务测试

[财报归档测试](test_financial_statements.py) 以普通财务角色验证两种期间、草稿发布和撤销、旧版与新版下载字节、下载授权变更、文件写入回滚和提交重送。

[财务看板接口](test_finance_analytics.py) 核对跨项目汇总与分页、跨月补票及冲红换开、净核销、退款和截至日余额，同时检查当前部门、历史部门、明文字段与原单钻取。

[财务看板验收数据](finance_analytics_browser_data.py) 创建独立的验收部门、两家模拟品牌及只读财务岗位，供两看板在浏览器核对跨期原单及截至日余额。

[报表科目测试](test_expense_mappings.py) 覆盖生效月、历史补设、同月更正、版本冲突、重试、主体隔离和字段权限，并核对手录、报销费用各自采用的配置。

[经营费用月报测试](test_monthly_expense_report.py) 验证页数独立的小计、跨月疑似同号、缺科目和零金额，同时检查原单金额或报表权限受限时的输出。

[公司月报测试](test_company_reports.py) 使用[两个项目及公司原单](company_month_data.py) 核对收入 170,000 元的样例、房号均摊、跨月结款、全公司授权、版本追溯和月初补报。

[实付关联测试](test_manual_payment_matches.py) 核对直接项目、共享项目份额及公司承担，覆盖重复关联、分摊变动与跨部门可见性。[共享付款实操数据](shared_match_data.py) 提供两个项目、一笔共享差旅和一笔公司差旅，用于普通财务的浏览器验收。

[经营费用补录测试](test_manual_expenses.py) 覆盖凭据多行、六类手录科目、重送、换版、按月读取和历史归属授权。[浏览器测试数据](manual_expense_data.py) 为普通登记人与确认人生成独立会话。

覆盖截至日金额、部分及跨月核销、冲回、重送、期初补录、反馈更正和并发。同目录预览路由仅用于隔离业务联验。

[项目月收入工作台](test_project_income_workbench.py)覆盖收入与结款分别取数、跨月回看、原单冲突及权限裁剪。[项目来源](test_project_income_sources.py)核对有效版本、批量读取和零值保留。[浏览器样本](project_income_browser_data.py)提供普通财务账号与两个月的项目数据。

旧驾驶舱样本选取 2026 年 8 至 9 月三个项目的 6 条月明细，保留固定来源版本和原行号。按项目及月汇总核对预估、实收与预计未回款，回款服务用例使用显式 TEST 单号和模拟时间验证登记、确认及重送。 [月度样本](legacy_cockpit_months.json) · [金额对照](test_legacy_cockpit_sample.py) · [回款服务回归](test_cockpit_receipts.py)

报销测试覆盖多行保存、预算空值和零、精确合计、重送、主单与明细回查，以及隔离请求校验。

[成本分析回归](test_cost_analysis.py) 从已冻结的公司经营月报复算项目成本并钻取原单，覆盖共享份额、实际发生费用、项目过滤、旧快照、新旧版本、未出表月份与岗位权限。

[双项目跨两个月回归](test_two_month_costs.py) 联验同一组出勤文件、工资、实播、人工分摊、财务票款、项目月结及公司月报。[业务样本](two_month_cost_data.py) 同时提供浏览器验收使用的普通只读财务账号。各岗位输入和预期金额见[人工复算账本](../../../../docs/plans/two-month-cost-acceptance.md)。

结算开票分别覆盖[普通财务接口及字段范围](test_invoice_settlement_workbench.py)、[首次开票与后续更正的版本留存](test_invoice_settlement_versions.py)和[旧票升级](test_invoice_settlement_migration.py)。从已确认结算到开票、对账与项目利润的同月样本见[六岗联调](../../pm/tests/test_three_system_month_close.py)。
