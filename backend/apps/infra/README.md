# 基础设施

审计模型、公共时间戳基类、健康接口与数据库检查。

## 内容与使用

- models.py：当前模型定义。
- apps.py：Django 应用配置。
- migrations/：数据库结构迁移。
- [services/](services/README.md)：目录、身份、授权/受控写及敏感访问的安全审计，完整基础设施服务待实现。
- tests/：本应用测试。
- model_base.py：公共时间戳抽象模型。
- api/：健康接口。
- management/：Django 管理命令。
