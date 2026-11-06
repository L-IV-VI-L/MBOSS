# 平台数据模型草案

日期：2026-11-06。范围：平台基座；状态：Django 模型和迁移已构建并通过临时 MySQL 验证，开发库尚未落表。不是权限引擎或业务系统的完整实现。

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
```

## 13 个自有实体与实际表名

遵循 Django 默认表名规则。类名 UserRole 默认生成 rbac_userrole，而不是 rbac_user_role；不为迎合旧文档手动复制另一套表名。

| 模型 | 实际表名 | 主要字段及含义 |
|---|---|---|
| org.Department | org_department | code、name、parent、is_active；最小部门树 |
| core.User | core_user | username、password、department、is_active、is_superuser、must_change_password、auth_version；账号与员工主档分离 |
| rbac.Module | rbac_module | code、name、version、enabled；模块开关默认关闭 |
| rbac.Resource | rbac_resource | module、code、name；例如 demo.record，仅用作示例 |
| rbac.Permission | rbac_permission | resource、kind、key、code、is_sensitive、parent、path；MENU/ACTION/FIELD 目录 |
| rbac.Role | rbac_role | code、name、is_active、is_builtin、is_protected；默认受保护 |
| rbac.UserRole | rbac_userrole | user、role；账号可有多角色 |
| rbac.RoleMenu | rbac_rolemenu | role、permission；菜单入口授权 |
| rbac.Grant | rbac_grant | role、ACTION permission、scope；同一动作不同范围分别保存 |
| rbac.GrantDepartment | rbac_grantdepartment | grant、department；CUSTOM 授权部门明细 |
| rbac.GrantField | rbac_grantfield | grant、FIELD permission、read_state、can_write；读写策略独立 |
| rbac.RoleDelegation | rbac_roledelegation | manager_role、target_role、can_assign、can_edit；显式委派，不等于拥有敏感数据 |
| infra.AuditLog | infra_auditlog | actor、actor_label、action、resource_code、target_id、request_id、detail、created_at |

表内通用主键为 BIGINT 自增，除审计外包含创建/更新时间。用户名当前作为唯一登录标识，不提前收集手机号或员工薪资。账号当前部门可空；SELF 按资源 owner_user_id 判定，后续员工映射另行设计。

启用 django.contrib.auth 与 contenttypes 以配合自定义用户模型和 Django 迁移系统，会额外产生 auth_group、auth_group_permissions、auth_permission、django_content_type、django_migrations 等框架表；没有 auth_user。框架默认权限不作为业务四层权限来源，未将 Group/Permission 自动赋给用户。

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
| 模型 full_clean | 部门/菜单循环；模块资源前缀与权限 code；MENU/ACTION/FIELD 用途；字段与动作同资源；部门明细仅用于 CUSTOM；受保护角色不能作为普通委派目标 |
| 后续事务服务 | 每次写入调用校验；角色修改后重查已有委派；委派者身份及授权上限；敏感字段授权保护；最后一个有效超级管理员；账号停用/角色变更 auth_version；完整审计与脱敏；权限撤回与缓存失效 |
| 后续策略引擎 | 账号和角色有效、模块启用、菜单入口、动作范围、逐记录字段裁剪、写字段白名单、导出及下载鉴权；未知或缺失上下文默认拒绝 |

Django 的 save、objects.create、bulk_create 不会自动调用 full_clean，模型级校验不能声称为数据库保证；当前未对外开放模型写接口。跨表检查无法全部通过 MySQL CHECK 表达，必须由后续服务在事务与适当锁内执行。部门自关联检查不放在引用自增 id 的 MySQL CHECK 中。

CUSTOM 尚无部门明细时不意味着 ALL；未来引擎必须解释为空范围。尚未支持 PROJECT 范围，数据库 scope 校验会拒绝该值。

删除策略：部门被子部门、账号或授权引用时 PROTECT；权限/资源/模块被使用时 PROTECT；角色被账号或委派目标引用时 PROTECT；角色授权明细随角色级联。超级管理员、内置角色、审计记录的业务删除规则仍需服务层限制。审计 actor 可空并保存标签快照，JSON detail 当前只定义存储结构，不能自动保证脱敏或只增不改。

User 使用 AbstractBaseUser 管理密码，普通账号不自动获得角色；create_user 拒绝超级标记，显式 create_superuser 要求密码。此处是构造接口，不是完整的防越权服务。AUTHENTICATION_BACKENDS 仍为空，User.has_perm/has_module_perms 固定拒绝，尚无登录或授权成功接口。JWT/Session 未在此阶段决定。

## 迁移与验证

- org.0001_initial：部门。
- core.0001_initial：自定义用户，先于 RBAC 建立。
- rbac.0001_initial：角色、模块、资源、目录及授权关系。
- core.0002_initial：补用户 roles 关联，解开用户和 UserRole 之间的迁移依赖环。
- infra.0001_initial：审计存储。

58 项测试在随机命名、独立的 MySQL 8.4 库中通过，包含原有 40 项和新增 18 项模型测试；空库迁移及 makemigrations --check --dry-run 通过。临时库和临时授权已清理，mboss_dev 应用表仍为 0。

本机复验：在 backend 中执行 `.venv/Scripts/python.exe ../scripts/verify_models.py`。脚本会校验本机实例数据目录，仅为随机测试库临时授权，不修改开发库表；需要本地忽略目录里的管理凭证。普通 manage.py test 需要自行准备独立测试库权限。

## 下一步与未决项

本次先构建可评审模型，不执行开发库 migrate，不创建管理员、菜单种子或业务角色。BASE-04 保持进行中。

需在落库前评审：账号单部门是否足够；资源/权限 code；敏感角色委派策略；框架附属表与自有表清单；删除、审计及并发校验的服务边界。随后实现模块注册、认证与权限服务。前端工程仍可独立推进。
