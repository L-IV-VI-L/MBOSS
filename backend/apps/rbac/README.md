# 角色与授权

模块目录、统一范围/字段执行、受控授权与受限委派。已通过虚构资源和完整 Session API 联验，真实业务、文件及任务按各自阶段接入。

后续实现必须遵守 [统一权限契约 v1](../../../docs/authorization-contract.md)。本应用提供唯一的授权合并、委派和范围/字段策略入口；业务模块声明资源并通过适配器接入，不复制算法或直接修改权限表。

## 内容与使用

- models.py：当前模型定义。
- validators.py：权限目录编码格式校验，供模型与声明注册复用，不执行访问授权。
- declaration.py：内置 rbac.role 管理资源，契约 v1、仅 ALL，assign/edit 为敏感管理动作；管理角色受保护且只能由超级控制面授予。
- apps.py：Django 应用配置。
- migrations/：数据库结构迁移。
- [services/](services/README.md)：声明、发布、当前策略、字段裁剪、受控批量和授权/委派的统一入口。
- [api/](api/README.md)：ResourceAPIView 与本人当前菜单；新模块必须显式接入，前端隐藏不代替后端检查。
- [management/](management/README.md)：受服务器维护权限保护的目录命令，默认只校验，显式 --apply 才写库。
- tests/：本应用测试。

当前只注册本人菜单 HTTP 入口，不注册测试业务路由或通用任意模型 CRUD。普通角色只能经明确委派管理，Role 资源没有员工部门/所有者含义；部门等范围通过业务模块显式适配，平台不引用 HR。角色元信息/成员不能用通用 update_many 绕过 authorization.py 的保护检查。导出/下载使用自己的动作，文件与任务真实入口尚待 BASE-10。

权限与错误语义见契约，接入接口、默认拒绝、模块关闭、撤权及并发证据见[BASE-07 实施记录](../../../docs/plans/authorization-implementation.md)。核心代码和 AUTH-HR 核对均不代表真实薪资业务或人员授权已确认。
