# 通用工具

放置不依赖业务应用的工具；本目录不是 Django app，不维护模型和数据库迁移。

## 内容与使用

- [mobile.py](mobile.py) 校验平台员工登录名和 HR 联系方式使用的 11 位中国大陆手机号。
- money.py：Decimal 金额转换、舍入、比例、分配和格式化。
- test_money.py：金额边界与回归测试。
- `csv_mapping.py` 读取原表列名，按明确选定的列或允许的统一值投影，并保留原文件行号供业务预检。
- `workbook_import.py` 以只读方式读取普通 `.xlsx` 工作簿，按经办人选择的工作表、表头行和列映射投影。保留物理行号、日期、数值、空白和文本标识。拒绝公式及错误单元格作为业务值，并限制原文件大小、ZIP 展开量、条目数和扫描范围。

在 backend/ 下执行 `python -B -m unittest kit.test_money -v` 验证金额工具。

执行 `python -B -m unittest kit.test_workbook_import -v` 可使用合成工作簿核对读取与映射边界。
