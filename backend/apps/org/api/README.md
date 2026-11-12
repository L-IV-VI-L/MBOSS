# 部门管理 API

本目录发布最小部门的超级控制面，不维护员工花名册或任职历史。

- [urls.py](urls.py)：挂载 `/api/org/departments/` 及指定部门详情。
- [serializers.py](serializers.py)：显式输入/输出白名单，拒绝未知字段，不自动展开关联对象。
- [views.py](views.py)：列表使用公共分页，新增和修改调用 [departments.py](../services/departments.py)，不直接写模型。

遵守[权限契约 v1](../../../../docs/authorization-contract.md)的超级控制面例外：有效且已改密的超级账号才可读取、新建或修改，普通角色委派不授予组织管理。服务在控制锁内重查身份、父链及审计；不存在的详情和更新统一拒绝。没有物理删除、批量写入或导出入口。

成功读取使用白名单 JSON，创建返回 201，修改返回 204；失败及分页遵守[API 规范](../../../../docs/api-conventions.md)。依赖数据库 Session 和 CSRF，开发库迁移及初始化不由 API 自动触发。
