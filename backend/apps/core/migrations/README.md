# 账号与身份迁移

保存 Django 模型的数据库结构版本及依赖顺序。

## 内容与使用

- 0003_login_bucket.py：新增持久 HMAC 限流桶；同时启用框架 sessions.0001_initial，新增 django_session。迁移已在隔离 MySQL 验证，开发库未执行。

- 当前为初始迁移草案，曾在独立临时测试库验证；开发库落库状态以 docs/development-progress.md 为准。

模型变化后生成并审查迁移；已应用的迁移保留历史，通过新迁移演进。自动生成文件无需逐行补注释，手写数据迁移必须说明目的与数据影响。
