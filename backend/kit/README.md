# 通用工具

放置不依赖业务应用的工具；本目录不是 Django app，不维护模型和数据库迁移。

## 内容与使用

- money.py：Decimal 金额转换、舍入、比例、分配和格式化。
- test_money.py：金额边界与回归测试。

在 backend/ 下执行 `python -B -m unittest kit.test_money -v` 验证金额工具。
