# 基础设施管理命令

提供 check_database 命令，检查数据库连接及版本、字符集等环境信息。

## 内容与使用

- check_database.py：数据库只读检查；在 backend/ 下执行 `python manage.py check_database`。

命令依赖已配置的数据库连接，不能用健康接口替代此检查。
