# 权限基座模型与字段核对记录

核对日期：2026-11-07（北京时间）。核对对象：[权限基座计划](authorization-foundation.md)、[权限契约 v1](../authorization-contract.md)、当前源码模型及初始迁移。

后续推进：本文件保留初次静态核对的范围与结果，以下“本次”均指该次核对。随后已完成模型补强、事务服务设计及隔离 MySQL 83 项复验，BASE-04 已收口；最新证据和仍待实现的边界见[BASE-04 评审与迁移验收](platform-model-review.md)，状态以[开发进度](../development-progress.md)为准。

再后续的 BASE-05 声明、同步和控制锁实现及 125 项验证见[目录实施记录](module-catalog-implementation.md)；下面关于服务缺失的描述属于初次核对快照，不覆盖最新进度。

## 1. 本次实际完成的检查

- 阅读 core、org、rbac、infra 的模型、初始迁移、现有模型测试、服务目录和认证配置，核对数据结构与执行能力。
- 使用项目虚拟环境 Python，以隔离配置加载 13 个自有模型，读取真实 ORM 字段、数据库列名、外键目标、删除策略、枚举和约束；没有手工推测字段名。
- 使用 MigrationLoader(None)、ProjectState 和 MigrationAutodetector 对比迁移终态与当前模型，结果无差异；本次不连接数据库执行迁移。
- 同一隔离配置下运行 Django 系统检查，结果无报错。该检查不证明授权服务可用，也不替代 MySQL 执行验证。
- 使用开发配置只读查询 MySQL information_schema：当前开发库表数为 0，13 个预期平台表均未落库，因此不能声称已完成模型与实际数据库列的逐列比较。

本次未运行会创建临时库并授予测试权限的 verify_models.py，也未重新执行业务接口或权限端到端测试；现有服务尚未实现，不具备完整测试入口。此前 58 项测试和隔离 MySQL 迁移通过属于既有历史记录，不作为本次复验结果。

## 2. 现有模型与计划的逐项匹配

以下是当前模型及迁移草案中的结构，尚不是开发库已有表。

| 模型 / 表 | 与计划直接相关的真实字段 | 已匹配内容 | 尚缺的执行或语义 |
|---|---|---|---|
| Department / org_department | id、code、name、parent_id、is_active、sort_order | 部门标识唯一；parent_id 可空且 PROTECT；可表达部门树和停用状态 | 有效部门链解析、部门迁移/停用后的范围检查、并发防循环 |
| User / core_user | username、department_id、is_active、is_superuser、must_change_password、auth_version | department_id 可空，指向同一 org_department；账号与员工分离 | 登录协议、auth_version 校验与更新、停用及强制改密流程、最后超级账号保护 |
| Module / rbac_module | code、version、enabled | 模块开关默认关闭 | 模块声明注册、关闭后所有入口统一阻止 |
| Resource / rbac_resource | module_id、code | 资源关联唯一所属模块，code 唯一 | 编码完整语法校验、范围适配器及字段目录声明 |
| Permission / rbac_permission | resource_id、kind、key、code、is_sensitive、parent_id、path | MENU/ACTION/FIELD 分类，resource/kind/key 联合唯一 | 注册同步时语法与类型校验、公开/受控/内部字段分类、敏感能力声明 |
| Role / rbac_role | code、is_active、is_builtin、is_protected | 可停用，默认受保护 | 受保护角色写入控制、敏感授权检查及并发管理 |
| UserRole / rbac_userrole | user_id、role_id | 用户与角色多对多，同一关联唯一 | 分配前的管理动作、委派、目标账号及受保护身份检查 |
| RoleMenu / rbac_rolemenu | role_id、permission_id | 菜单授权独立存储，关联唯一 | 不能由菜单授权推导业务操作授权；写入时必须校验 MENU 类型 |
| Grant / rbac_grant | role_id、permission_id、scope | 角色/动作/范围联合唯一；五种 scope 受 CHECK 限制，PROJECT 不合法 | 只读取有效 ACTION 授权；范围求值、多角色合并及对象检查 |
| GrantDepartment / rbac_grantdepartment | grant_id、department_id | 指向同一部门表，授权/部门联合唯一 | 仅供 CUSTOM 使用，有效部门校验；空明细不能解释成 ALL |
| GrantField / rbac_grantfield | grant_id、permission_id、read_state、can_write | 字段绑定具体 Grant；读取默认 HIDDEN，写入默认 false | 字段与动作同资源校验、逐记录合并、脱敏及写入白名单 |
| RoleDelegation / rbac_roledelegation | manager_role_id、target_role_id、can_assign、can_edit | 分配和元信息维护分开，不能自委派 | 与平台管理动作共同检查，受保护目标及普通角色敏感能力限制 |
| AuditLog / infra_auditlog | actor_id、actor_label、action、resource_code、target_id、request_id、detail | 可保存操作者快照、目标和脱敏详情；actor 删除时 SET_NULL | 审计脱敏、业务接口只增不改、关键成功审计同事务、失败尝试独立留痕 |

账号角色通过 User.roles 的 through 模型 UserRole 关联，不能在 core_user 上寻找一个直接 role_id 字段。GrantField.permission_id 指向 FIELD 类 Permission，Grant.permission_id 指向 ACTION 类 Permission；两者不能混淆。

## 3. 部门与业务字段怎样匹配

### 3.1 已核对的公共关联

- User.department_id、GrantDepartment.department_id 和 Department.parent_id 均引用 org_department.id，不需要为权限再建立另一棵部门树。
- Department.id 是内部关联键，code 是唯一编码，name 不唯一。授权不能使用部门中文名称进行匹配。
- User.department_id 允许为空。此时需要账号部门的 DEPT/DEPT_AND_CHILD 无可用上下文，不能扩大到全部；CUSTOM 或 SELF 仍需按各自明确上下文独立判断。
- CUSTOM 只使用该 Grant 的有效指定部门集合，不自动扩大到下级；DEPT_AND_CHILD 需沿有效部门链查找。停用节点不能作为穿透中间节点继续扩大范围。

### 3.2 还不能对号入座的业务字段

当前尚无 HR 员工、核算结果、业务项目等真实模型，也没有通用 owner_user_id 业务字段。不能因为 User 有 department_id，就声称业务记录的数据范围已匹配完成。

每个后续资源必须明确并通过适配器提供：

| 上下文 | 模块必须说明的问题 |
|---|---|
| 记录的权限部门 | 来自员工任职、记录保存的权限归属还是其他显式关系？历史期间与当前归属如何区分？ |
| 记录的账号所有者 | 是否存在可靠的员工到账号映射？创建人、员工本人、项目负责人不能自动视为同一所有者。 |
| 查询过滤与对象归属 | 列表过滤条件和单条对象检查是否表达同一归属规则？嵌套关联是否分别授权？ |
| 创建及改归属目标 | 目标是否由服务端验证，是否同时检查原范围、目标范围和归属字段写权限？ |
| 字段标识与展示值 | API 字段、数据库列、关联及派生字段怎样映射到稳定 FIELD 编码？脱敏由谁实现？ |

首版不为未来业务统一强加 department_id 或 owner_user_id 数据列，可由受控适配器从明确关系取得；但不能缺少归属说明，也不能由请求体自称所有者或部门来决定权限。

客户公司与其多个项目的业务关系，不自动映射为权限部门；员工在项目中的主播、运营等业务角色，也不自动生成 RBAC 授权。

## 4. 已识别的实现缺口与处理方式

| 问题 | 当前事实 | 实施方式 |
|---|---|---|
| 模型校验不足以保护入口 | full_clean 包含部分跨表校验，但 save、objects.create、bulk_create 不会自动执行它 | 所有业务写入口进入服务，显式校验并在事务及适当锁内重查相关对象；数据库约束仅作其能表达的最后防线 |
| 编码校验尚不完整 | SlugField 与当前 clean 不能单独保证契约全部编码语法和语义 | BASE-05 注册及同步服务统一校验目录，未知或冲突声明整体失败，新权限不自动授权 |
| 支持范围与字段分类没有执行入口 | 模型保存权限目录，不保存可执行的业务查询逻辑或脱敏器 | 使用代码声明的资源规格和适配器；数据库不存任意 SQL 或用户表达式，不补一张通用规则脚本表 |
| 多角色与字段执行缺失 | Grant 与 GrantField 分层结构正确，services 仍为占位 | 在当前请求上下文中按资源、操作、对象覆盖关系求有效 Grant，再合并范围与字段，不产生全局字段权限 |
| 账号凭证失效未实现 | 已有 auth_version，认证后端和 DRF 认证列表为空，尚无登录接口 | BASE-06 选定认证方式后实现凭证校验及版本维护；每个请求重新解析有效角色、模块和部门 |
| 防间接自授不靠单字段保证 | RoleDelegation.clean 仅覆盖部分受保护目标检查，模型无法表达完整事务边界 | 管理服务同时检查管理动作、委派、目标账号、普通/受保护角色和全部受影响成员；明确锁对象与锁顺序并做并发测试 |
| 审计仍只有存储模型 | detail 是普通 JSON，未自动脱敏，也未限制业务更新和删除 | 建立唯一审计写入口、脱敏白名单、成功同事务和失败独立记录策略，权限与审计失败不得静默放行 |
| 文件和任务不在 13 表内 | 尚无授权文件元数据和任务模型 | BASE-10 或真实调用需求出现时单独设计；未完成前不开放真实异步导出和文件下载 |

Department.clean 目前能检查已有上级链循环，但它不是数据库级防循环约束，亦不能单独覆盖并发改树。部门变更服务要统一处理写入、有效链、关联账号和当前授权的影响，不能只在页面上隐藏被停用部门。

## 5. 统一服务的实现分层已明确

接口语义沿用契约，不在本次另创一套权限 API。以下为实现路径，不表示接口已可调用。

1. 注册层读取模块声明，核验资源、操作、字段、支持范围及适配器，然后幂等同步权限目录。
2. for_user 由已认证账号构造当前请求的 PolicyContext，读取账号及有效角色、模块、部门和授权，不信任客户端提交的身份或授权结论。
3. scope 返回指定资源与操作的范围，由模块适配器转换为数据库过滤；require_object/require_create 使用一致的归属上下文检查对象及目标。
4. read_fields 按当前记录对应的有效 Grant 返回读取策略，由受控输出层裁剪或脱敏；require_write_fields 检查写字段，越权即拒绝，不静默丢弃后保存。
5. require_delegation 与账号、角色、授权管理服务合作，在事务中校验管理边界；审计与关键成功变更一起提交。
6. 列表、统计、导入导出、下载和任务都调用同一服务链。不得只依赖前端、Django 默认 has_perm 或模型校验。

首次实现用隔离测试资源提供明确的部门与所有者上下文，验证契约反例，避免为了测试基座提前实现 HR 或项目业务。

## 6. 当前准备程度与下一步

结论：字段与模型层的初步匹配已完成，模型和迁移草案无漂移；统一执行路径已明确，但不能宣称所有实现细节已经定稿或真实权限行为已经验证。

实施前分别落实：

- BASE-04：完整模型评审、关联及删除影响、服务不变量与锁定方案；在隔离 MySQL 复验后再决定开发库落表。
- BASE-05/07：模块声明和适配器的具体类型、范围过滤与对象检查的一致性、字段目录与脱敏接入、错误及批量写入策略，按契约形成可测试接口。
- BASE-06：JWT 或 Session、登录和退出、失效及恢复策略；认证选择可能增加框架表或凭证存储，不能提前将 13 表视为最终表清单。
- BASE-09/10：审计策略、敏感访问、文件和任务的可信发起人、归属、有效期及撤权；不把未设计的文件/任务能力算作权限基座已有能力。
- 真实业务接入前：逐资源确认权限部门、所有者和业务字段对应，尤其区分当前权限部门与历史任职、项目归属及成本归属。

本次仅完成核对和计划归档，未修改模型或执行数据库迁移；BASE-04 继续进行中，BASE-05～07 不标记完成。
