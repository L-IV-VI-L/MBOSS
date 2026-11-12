# 角色与授权

模块目录、统一范围/字段执行、受控授权与受限委派。已通过虚构资源和完整 Session API 联验，已接入独立私有文件，业务导出及任务按各自阶段接入。

后续实现必须遵守 [统一权限契约 v1](../../../docs/authorization-contract.md)。本应用提供唯一的授权合并、委派和范围/字段策略入口；业务模块声明资源并通过适配器接入，不复制算法或直接修改权限表。

## 内容与使用

- models.py：当前模型定义。
- validators.py：权限目录编码格式校验，供模型与声明注册复用，不执行访问授权。
- declaration.py：内置 rbac.role（仅 ALL，view/assign/edit 为敏感动作）及 rbac.member 只读资源（ALL/DEPT/DEPT_AND_CHILD/CUSTOM）；管理角色受保护且只能由超级控制面授予，新增声明不自动赋权。
- apps.py：Django 应用配置。
- migrations/：数据库结构迁移。
- [services/](services/README.md)：声明、发布、当前策略、字段裁剪、受控批量和授权/委派的统一入口。
- [api/](api/README.md)：ResourceAPIView、本人菜单及受保护角色/授权/委派/成员/模块管理；新模块必须显式接入，前端隐藏不代替后端检查。
- [management/](management/README.md)：受服务器维护权限保护的目录命令，默认只校验，显式 --apply 才写库。
- tests/：本应用测试。

当前注册本人菜单及[管理 API](../../../docs/api-conventions.md)，不注册测试业务路由或通用任意模型 CRUD。超级控制面只读查询走 management.py，普通元信息/成员写入仍须同时满足管理动作、字段与明确委派，成功不回显数据。Role 资源没有员工部门/所有者含义；部门范围通过业务模块显式适配，平台不引用 HR。角色元信息/成员不能用通用 update_many 绕过 authorization.py 的保护检查。导出与下载使用各自的动作。[BASE-10](../../../docs/plans/private-files-implementation.md)记录独立私有文件验收。业务导出与后台任务随对应模块接入。

权限与错误语义见契约，接入接口、默认拒绝、模块关闭、撤权及并发证据见[BASE-07 实施记录](../../../docs/plans/authorization-implementation.md)。核心代码和 AUTH-HR 核对均不代表真实薪资业务或人员授权已确认。

普通委派读取由 services/delegated.py 单独提供：角色 view 与有效委派取交集，成员 view 再按账号部门适配和保护条件过滤，逐对象投影后输出；不使用超级清单或编辑权推导读权。读取范围不改变既有 assign 写入语义，证据见[BASE-08 记录](../../../docs/plans/delegated-management-implementation.md)。
