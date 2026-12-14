# 组织结构

最小部门模型、有效范围依赖与受保护维护服务；不维护员工任职历史。

## 内容与使用

- models.py：部门及组织主档编码流水。流水只保存取号范围和进度，不改动历史主档。
- apps.py：Django 应用配置。
- migrations/：数据库结构迁移。
- [services/](services/README.md)：超级控制面修改部门，共同控制锁、父链检查及同事务审计。
- [api/](api/README.md)：超级控制面列表、详情、新增和修改；白名单、公共分页及真实 Session/CSRF 接入。
- tests/：本应用测试。
