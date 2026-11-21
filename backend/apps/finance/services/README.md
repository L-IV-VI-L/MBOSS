# 财务服务

`income.py` 按项目和结算单号登记版本化的收入来源。`reconciliation.py` 分别按结算业务月、开票日、到账时刻和核销生效日取数。

`project_income_sources.py` 按页批量读取已确认的项目月目标、实绩和扣罚来源。`project_income_finance.py` 按结算业务月核对实际结款与收入，并将关联应收的核销和余额还原到月末。

`receivables.py` 是应收读写入口。确认核销与项目财务反馈更正共用项目锁，余额按有效日从原始应收和追加流水派生。

`reimbursements.py` 负责报销主单和费用明细的原子登记、合计、防重、分页与详情回查。
