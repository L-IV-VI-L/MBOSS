# 平台数据模型

本文于 2026-11-06 建立。2026-11-09 的平台基座包括 17 个自有模型和框架 Session。BASE-10 新增 PrivateFile 与 infra.0003，隔离迁移验证见[私有文件记录](plans/private-files-implementation.md)。本机开发库状态见[本地开发说明](local-development.md)。

模型与服务统一遵守 [权限契约 v1](authorization-contract.md)。统一服务读取当前角色、模块、有效部门及逐记录 Grant，保护授权/委派在共同锁内维护；字段裁剪和安全审计不依赖模型自动执行。真实 HR 记录归属、字段及内部取数矩阵仍需接入前决定。

2026-11-07 本轮复验：随机隔离 MySQL 8.4 库完成空库迁移和 83 项测试，核对 13 表实际列、可空性和外键目标；Django check 与官方迁移 dry-run 通过。开发库只读确认仍为 0 张表，不将测试库结构核对写成开发库已落表。补强内容、删除影响、服务职责及锁定设计见[BASE-04 评审验收](plans/platform-model-review.md)；最初的字段匹配记录保留于[核对记录](plans/authorization-model-review.md)，整体实施顺序见[权限基座计划](plans/authorization-foundation.md)。

同日 BASE-05 后续：新增 Resource.definition，保存已发布资源的非执行性声明摘要，迁移 0003 在隔离空库验证，完整测试增至 125 项。目录同步、控制行锁与最小控制面审计已实现，开发库仍未迁移；详细边界见[目录实施记录](plans/module-catalog-implementation.md)。

同日 BASE-06 后续：新增持久限流 LoginBucket 和框架 django_session，启用自定义身份认证与会话版本检查；完整测试 164 项通过，含 14 个自有表结构及最后超级账号竞争。开发库仍未迁移，详见[认证实施记录](plans/authentication-implementation.md)。

## 模型关系

```mermaid
erDiagram
    Department ||--o{ Department : parent
    Department o|--o{ User : current_department
    User ||--o{ UserRole : assigned
    Role ||--o{ UserRole : membership
    Module ||--o{ Resource : declares
    Resource ||--o{ Permission : defines
    Role ||--o{ RoleMenu : navigation
    Permission ||--o{ RoleMenu : menu_only
    Role ||--o{ Grant : authorizes
    Permission ||--o{ Grant : action_only
    Grant ||--o{ GrantDepartment : custom_scope
    Department ||--o{ GrantDepartment : included
    Grant ||--o{ GrantField : field_policy
    Permission ||--o{ GrantField : same_resource_field
    Role ||--o{ RoleDelegation : manager_role
    Role ||--o{ RoleDelegation : target_role
    User o|--o{ AuditLog : actor
    Dictionary ||--o{ DictionaryItem : options
    User ||--o{ PrivateFile : uploader
    Department o|--o{ PrivateFile : upload_snapshot
```

## 17 个自有实体与实际表名

遵循 Django 默认表名规则。类名 UserRole 默认生成 rbac_userrole，而不是 rbac_user_role；不为迎合旧文档手动复制另一套表名。

| 模型 | 实际表名 | 主要字段及含义 |
|---|---|---|
| org.Department | org_department | code、name、parent、is_active；最小部门树 |
| core.User | core_user | username、password、department、is_active、is_superuser、must_change_password、auth_version；账号与员工主档分离 |
| core.LoginBucket | core_loginbucket | key（HMAC）、attempts、window_start；跨进程共享认证尝试计数，无用户外键、不存原始输入，不参与授权关系图 |
| rbac.Module | rbac_module | code、name、version、enabled；模块开关默认关闭 |
| rbac.Resource | rbac_resource | module、code、name、definition；definition 保存归属版本、支持范围、动作及字段语义，非执行脚本；demo.record 仅测试示例 |
| rbac.Permission | rbac_permission | resource、kind、key、code、is_sensitive、parent、path；MENU/ACTION/FIELD 目录 |
| rbac.Role | rbac_role | code、name、is_active、is_builtin、is_protected；默认受保护 |
| rbac.UserRole | rbac_userrole | user、role；账号可有多角色 |
| rbac.RoleMenu | rbac_rolemenu | role、permission；菜单入口授权 |
| rbac.Grant | rbac_grant | role、ACTION permission、scope；同一动作不同范围分别保存 |
| rbac.GrantDepartment | rbac_grantdepartment | grant、department；CUSTOM 授权部门明细 |
| rbac.GrantField | rbac_grantfield | grant、FIELD permission、read_state、can_write；读写策略独立 |
| rbac.RoleDelegation | rbac_roledelegation | manager_role、target_role、can_assign、can_edit；显式委派，不等于拥有敏感数据 |
| infra.AuditLog | infra_auditlog | actor、actor_label、action、resource_code、target_id、request_id、detail、created_at |
| infra.Dictionary | infra_dictionary | code 唯一且不可改；name、description、sort_order、is_active、创建/更新时间 |
| infra.DictionaryItem | infra_dictionaryitem | dictionary 外键 PROTECT；类型内 code 唯一且不可改，name、description、sort_order、is_active、创建/更新时间 |
| infra.PrivateFile | infra_privatefile | owner_user、department（PROTECT，上传快照）、filename、size_bytes、media_type、唯一 storage_key、sha256、固定 security_level、created_at、expires_at、revoked_at |

PrivateFile 不接收客户端归属或磁盘路径；随机存储键、摘要及归属为内部字段。expires_at 是访问到期时间，revoked_at 是逻辑撤销；两者不触发物理删除。文件与审计同事务登记，失败清理本次新建对象；进程崩溃的孤立对象需后续核对策略，不能按过期时间直接删除整个目录。

字典只表示通用枚举，不保存脚本、金额公式、凭证或任意 JSON。服务层禁止移动选项和物理删除；父类型停用后禁止选项写入，停用项仍可管理查看。默认启用、排序 0、说明为空；提交非默认值仍要求对应字段写权。列表按公开 id 稳定分页，不用隐藏 sort_order 推断。业务选项引用须由各模块明确启用与历史追溯规则。

审计查询白名单与字段授权不从 JSON detail 自动生成；detail、actor_id、request_id 始终内部。默认持续保留，无自动清理；历史记录查询不映射到发起人当前部门。

表内通用主键为 BIGINT 自增，除审计和私有文件外包含创建/更新时间。用户名当前作为唯一登录标识，不提前收集手机号或员工薪资。账号当前部门可空；SELF 按资源 owner_user_id 判定，后续员工映射另行设计。

启用 django.contrib.auth、contenttypes 与数据库 Session，会额外产生 auth_group、auth_group_permissions、auth_permission、django_content_type、django_migrations 和 django_session 框架表；没有 auth_user。框架默认权限不作为业务四层权限来源，未将 Group/Permission 自动赋给用户。

## 具体授权如何保存

同一账号的角色可以同时保存：

- demo.record.action.view + ALL + salary=HIDDEN。
- demo.record.action.view + DEPT + salary=PLAIN。
- demo.record.action.update + DEPT + salary.can_write=True。

每条 Grant 各有自己的字段策略和指定部门列表；存储上不会把 ALL 与 update 合并。实际请求还须由后续策略引擎检查动作及记录归属。

权限 code 规范为 resource_code.kind.key，例如 demo.record.action.view、demo.record.field.salary。相较原交接简写增加 kind，避免动作与字段标识冲突；尚未接入任何实际模块，不影响既有生产数据。

## 约束分层

| 层次 | 当前已具备或后续职责 |
|---|---|
| 数据库约束 | code/username 唯一；用户角色、角色菜单、授权部门、授权字段、委派关系唯一；同角色同动作同范围唯一；合法 scope/kind/read_state；委派双方不同且至少有一个管理动作；非菜单不能有菜单属性；外键完整性 |
| 模型 full_clean | 部门/菜单循环；目录编码格式、前缀与完整 code；MENU/ACTION/FIELD 用途及被引用后的反向变更检查；字段与动作同资源；CUSTOM 明细与范围一致；敏感能力不落普通角色；保护标记变更重查已有敏感授权及委派 |
| 已实现声明/发布服务 | 全量声明校验；范围适配器和字段分类要求；已发布摘要及编码兼容性保护；默认关闭且不授予角色；固定控制行锁、发布和模块开关成功审计同事务；当前模块门禁 |
| 已实现认证/账号服务 | 固定会话期限与版本校验、CSRF、持久限流；控制锁内重查身份；受保护凭证/状态/超级标记；最后有效超级账号；成功审计同事务和初始化恢复 |
| 已实现授权/组织事务 | 角色授权完整替换、委派与受影响成员保护、最小部门改树，成功审计同事务；受控批量先核验全部范围/字段/状态再写入，任一失败回滚 |
| 已实现统一策略 | 账号/角色/模块当前状态、有效部门链与 SELF、同动作逐记录字段合并、裁剪/脱敏/写字段及查询保护，export/download 独立授权；未知上下文不扩大范围 |
| 已实现字典与审计查询 | 父子独立授权、编码/归属不可变、统一锁与审计回滚；审计白名单投影、明文筛选检查及访问记录 |
| 后续业务及基础设施接入 | 真实 HR 归属/字段/状态及子资源矩阵，文件、任务及审计归档清理；不得以通用测试替代真实入口验收 |

Django 的 save、objects.create、bulk_create 不会自动调用 full_clean，模型级校验不能声称为数据库保证。现有身份 API 只能经受保护事务服务写入，不提供任意模型写接口；其他模块的跨表条件仍须服务在事务与锁内执行。部门自关联检查不放在引用自增 id 的 MySQL CHECK 中。

CUSTOM 尚无部门明细时不意味着 ALL；未来引擎必须解释为空范围。尚未支持 PROJECT 范围，数据库 scope 校验会拒绝该值。

删除策略：部门被子部门、账号或授权引用时 PROTECT；权限/资源/模块被使用时 PROTECT；角色被账号或委派目标引用时 PROTECT；角色授权明细随角色级联。超级管理员、内置角色、审计记录的业务删除规则仍需服务层限制。审计 actor 可空并保存标签快照，JSON detail 当前只定义存储结构，不能自动保证脱敏或只增不改。

User 使用 AbstractBaseUser 管理密码，普通账号不自动获得角色；模型管理器仅为构造接口，不能当作受保护写服务。现已启用 AccountBackend 和数据库 Session，认证只证明身份；User.has_perm/has_module_perms 及未接入的业务 API 仍固定拒绝。框架 createsuperuser/changepassword 被受控命令覆盖，防止绕过事务和审计。

## 迁移与验证

- org.0001_initial：部门。
- core.0001_initial：自定义用户，先于 RBAC 建立。
- rbac.0001_initial：角色、模块、资源、目录及授权关系。
- core.0002_initial：补用户 roles 关联，解开用户和 UserRole 之间的迁移依赖环。
- infra.0001_initial：审计存储。
- infra.0002_dictionaries：只新增字典两表、唯一约束和父类型外键，不修改或清洗已有审计记录。
- rbac.0002_validate_catalog_identifiers：记录模块、资源、权限 code/key 的严格验证器；sqlmigrate 确认四项均为 no-op，不改变物理列。
- rbac.0003_resource_definition：增加 Resource.definition 非空 JSON 列，默认空对象；已有权限但缺少摘要时，普通同步拒绝自动认领。
- core.0003_login_bucket：新增 HMAC 登录/当前密码验证计数；sessions.0001_initial 由 Django 提供，新增服务端会话表。

2026-11-07 完整 83 项测试在随机命名、独立的 MySQL 8.4 库中通过：既有 58 项、本轮 24 项模型评审反例，以及 1 项迁移后结构核对。空库迁移、Django check、makemigrations --check --dry-run 和 0002 SQL 审查通过。临时库和临时授权已清理，mboss_dev 应用表仍为 0；未做尚未实现的权限服务及并发验收。

后续 BASE-05 完整 125 项通过：既有 83 项加 42 项声明、同步、门禁和控制锁测试，包含真实 MySQL 多连接首次发布和排他锁检查；0003 SQL 已审查，迁移无漂移。当前临时库及授权已清理，开发库仍为空。该并发测试不覆盖尚未实现的最后超级账号、部门树及授权写服务。

最新 BASE-06 完整 164 项通过：新增 39 项认证与账号验证，包含会话故障回滚、字段注入、版本失效和真实多连接最后超级账号保护。迁移无漂移，隔离库及临时权限已清理；部门树和授权写服务并发仍未实现，不计入本轮验收。

BASE-07 后续完整 229 项通过：新增 65 项范围、字段、委派、API 与状态/批量及并发验证，覆盖部门双向改树、撤权持锁后的写入拒绝。测试用 auth_test_record 为未安装到应用的瞬时模型，仅在受校验隔离库创建/清理，不属于生产表、HR 模型或迁移。生产模型仍为 14 个，官方迁移 dry-run 无差异。

本机复验：在 backend 中执行 `.venv/Scripts/python.exe ../scripts/verify_models.py`。脚本会校验本机实例数据目录，仅为随机测试库临时授权，不修改开发库表；需要本地忽略目录里的管理凭证。普通 manage.py test 需要自行准备独立测试库权限。

## 下一步与未决项

BASE-04 模型评审与隔离验证已完成；开发库未执行 migrate，未创建管理员、菜单种子或业务角色。

v1 基线采用账号一个可空权限部门、稳定资源/权限 code、动作范围内字段合并、受保护授权由超级管理员维护，以及受限的普通角色元信息委派。账号权限部门不等于员工任职模型；如实际需要多归属，先变更契约再落库。

通用策略及模拟准入已通过；其他直接 ORM 写入不会自动取得锁或调用校验。下一步接通用 API 规范与受保护管理界面；真实文件任务及 HR 资源矩阵按 AUTH-HR-13～16 单独验收。开发库迁移前仍复核完整计划，不由测试模型触发业务建表。
