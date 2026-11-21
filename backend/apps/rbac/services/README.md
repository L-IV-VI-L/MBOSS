# 角色与授权服务

提供声明发布、当前统一范围/字段、受限委派和受控批量执行。账号身份由 core 提供，平台授权独立于 HR。[独立私有文件](../../../../docs/plans/private-files-implementation.md)已接入统一策略。业务导出与后台任务按契约逐项接入。

已实现接口及边界以[统一权限契约 v1](../../../../docs/authorization-contract.md)及[实施记录](../../../../docs/plans/authorization-implementation.md)为准，不在业务模块复制算法或按中文角色名放行。

## 内容与使用

- declarations.py：不可变声明类型、字段分类、归属适配器协议与全量纯校验，不访问数据库。
- registry.py：只从服务端 `MBOSS_MODULE_DECLARATIONS` 加载声明，不在启动时写库。
- control.py：统一事务锁入口；缺少保留的 platform 锁行时拒绝变更，不自动初始化。
- catalog.py：维护命令使用的幂等发布、受保护模块开关服务及逐次读取数据库状态的资源门禁；同步不创建角色或分配授权。
- policy.py：for_user、scope、对象/目标、逐记录字段、输出投影、查询字段和委派检查；每次使用重读当前权限，不跨动作合并。
- authorization.py：超级控制面角色/授权/委派配置与普通角色受限成员/元信息维护，全部采用共同控制锁和安全审计。
- [management.py](management.py)：超级控制面的只读角色、完整配置、成员、委派和目录查询；不将普通管理员的编辑或分配权扩展为读取权。
- [delegated.py](delegated.py)：普通委派独立读取；角色 view 与显式委派交集、成员 view 范围及字段投影，保护过滤先于总数/分页，返回当前编辑提示。
- operations.py：全部目标、字段、目标归属及业务状态通过后执行批量修改，任一失败整体回滚。

声明和回调来自可信代码，不能由请求体提供。写服务采用独立 durable 事务，不可放在外层请求事务中；校验回调不得提前写库，持锁期间不做网络调用或耗时导出。查询模型必须显式绑定，首版 ORM 只允许 default 库；真实员工账号和历史部门由模块适配，不按碰巧相同的 id 判断。

policy.assignable_users 统一排除本人、超级身份和受保护角色成员，供既有委派校验与新成员读取复用；它本身不提供 view 授权，也不把成员读取部门范围变成 assign 写入限制。

资源门禁只检查已注册、已同步及模块启用，不能取代账号、动作、范围、字段和业务状态检查。目录变更与成功审计同事务，失败后单独记录固定分类；数据库和锁异常不能降级放行。

workbench.py 在目录发布与身份变更的控制锁内维护统一工作台专用角色。普通账号的跨系统角色绑定使用 authorization.replace_account_roles，分配范围可从 management.account_roles 查看。
