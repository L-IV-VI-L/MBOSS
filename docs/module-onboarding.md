# 后续模块接入指南

更新于 2026-11-20。本文面向后续接入工作台的业务资源。规则维护入口为[权限契约 v1](authorization-contract.md)、[API 规范](api-conventions.md)、[UI 规范](ui-design-spec.md)和[开发基线](development-baseline.md)；本文只提供实施顺序及代码导航。

本文描述三系统业务功能完成后的统一权限接入阶段。当前在现有基座内统一设计和开发业务，数据库阶段先保留标识、人员映射、业务归属及必要操作记录；三个系统的首批资源已使用正式声明、权限配置与站内路由。接入范围见[统一工作台实施记录](plans/unified-platform-onboarding.md)，规划沿革见[开发顺序决策](system-planning/03-待确认事项与决策记录.md) C-10。

## 1. 先写清接入范围

每个模块开始编码前，记录资源清单、独立动作、公开/受控/内部字段、可写字段、敏感能力、归属来源和支持范围。还需说明状态前提、父子资源边界、审计事件，以及失败和撤权结果。审批、导入、导出、下载不从 view/create/update 自动取得权限。

归属来自服务端记录或已验证的目标映射；客户端提供关联 id 只能用于定位，必须验证关联关系和目标归属。明确使用“当前部门”还是“记录快照”，不得根据请求参数临时选择更宽范围。只声明确实具备适配器和验证能力的范围；PROJECT 尚未支持，新需求先调整契约和影响说明。

未确认业务口径和数据来源列为待办，不生成占位公式、费率、审批流或生产权限种子。平台层不反向依赖业务模块，金额复用 Decimal 与 backend/kit/money.py。

## 2. 声明与发布

1. 按职责建立应用及 services/api/tests/migrations 目录；每个项目维护目录及上级同步中文 README，手写模块、核心函数和复杂逻辑补中文注释。
2. 在模块 declaration.py 中构造 ModuleSpec/ResourceSpec，声明 ActionSpec、FieldSpec、MenuSpec 和 OwnershipAdapter。定义参考 [declarations.py](../backend/apps/rbac/services/declarations.py)。
3. 将可信声明路径加入 MBOSS_MODULE_DECLARATIONS；应用注册和 URL 只加入已审查的实现。目录从配置加载，不接受 HTTP 或任意导入路径。加载入口为 [registry.py](../backend/apps/rbac/services/registry.py)。
4. 执行 `python backend/manage.py sync_modules` 做无数据库声明检查。隔离库应用迁移后，才显式运行 `sync_modules --apply` 验证发布；不在 AppConfig.ready、请求处理或服务启动时自动同步。
5. 新模块默认关闭、无角色和授权；用隔离夹具显式启用和分配测试能力，不能将测试账号或默认授权写入生产迁移。

新增资源/字段可按兼容规则增量发布；既有编码、归属、范围或字段语义不能靠普通同步静默覆盖。变更或回退需要契约影响、授权迁移、兼容方案及测试，不能删掉目录表再重新生成。

## 3. 服务和 API 的调用位置

| 环节 | 实施位置与顺序 |
|---|---|
| 身份和动作 | 从 request.user 取得身份，在受控 API 基类及服务中检查当前状态；不用角色中文名和 is_superuser 绕过业务资源 |
| 列表 | context = for_user(actor) → context.scope(resource, action).filter(queryset) → 获准筛选/计数/分页 → 每行 project；分页前不能先查全表再在 Python 删除越权行 |
| 详情 | 在动作范围内定位对象，再做对象/字段检查；不存在和无权都按统一 403，不先泄露存在性 |
| 新增 | 输入白名单校验 → 从可信映射建立目标 → require_create 返回可信 Ownership → 将该归属传给 require_write_fields 检查实际提交字段 → 业务校验和保存 |
| 修改/转移归属 | 对原对象检查写字段和范围，再对最终目标归属检查；提供 update_context，不能只验修改前或修改后的一个位置 |
| 查询/排序/聚合 | 先检查相关字段在授权范围内是否允许明文用于查询，避免通过数量和排序推断隐藏内容；不开放任意 ORM 参数 |
| 子资源/嵌套 | 父资源可读不代表子资源可读；关联展开需独立资源检查，不能把模型序列化器的所有关联直接返回 |
| 批量 | 先验证整个批次，再同事务执行；一项越界或状态不符则整体失败，不返回部分成功泄露范围 |
| 输出 | 只提供声明过的标量白名单给 project；隐藏字段省略、脱敏在后端完成，写成功不自动返回未获读权的字段 |

当前实现参考 [policy.py](../backend/apps/rbac/services/policy.py)、[operations.py](../backend/apps/rbac/services/operations.py)、[API 基类](../backend/apps/rbac/api/base.py)和[分页](../backend/apps/infra/api/pagination.py)。ResourceAPIView 只完成显式入口/动作接入，不能代替服务的对象、字段、归属及状态检查；ManagementAPIView 也不会自动完成业务授权。ControlAPIView 仅用于契约明确的超级控制面，不是新模块的通用放行方式。

写服务使用既有 durable 事务及统一控制锁，在锁内重新读取权限、归属和业务状态。关键写入与成功审计同事务；敏感读取在输出前完成审计，失败不输出数据。拒绝事件在回滚后留痕，遵循既有基类与服务的去重约定；不要把字段全文、凭证或文件正文写入审计。避免在粗粒度锁内运行网络调用、耗时文件解析或未受限批次。

## 4. 可参考的实现与不可复制的假设

| 来源 | 可参考内容 | 必须另行处理 |
|---|---|---|
| [字典服务](../backend/apps/infra/services/dictionaries.py) | 父子独立授权、白名单写入、同事务审计、204 后另凭读权查询 | 字典是全局 ALL 资源，不能复制其空 Ownership 到有部门归属的业务 |
| [私有文件服务](../backend/apps/infra/services/private_files.py) | 上传快照、独立 download/content、私有路径、过期/撤销、失败关闭 | 不是业务附件绑定/工资导出或任务服务，不会对文件内部业务字段脱敏 |
| [普通委派服务](../backend/apps/rbac/services/delegated.py) | 授权范围与显式委派取交集、受限读取及实时交互提示 | 保护成员和委派语义属于 RBAC，不应成为所有业务资源的角色名判断 |
| [测试资源](../backend/apps/rbac/tests/policy_resources.py)与[测试 API](../backend/apps/rbac/tests/policy_api.py) | 独立于 HR 的权限反例和端到端测试结构 | 瞬时模型/虚构映射只用于测试，不注册到正式应用、正式 URL 或生产迁移 |

涉及导出/异步任务时，必须补齐契约规定的可信发起人、原授权和当前授权交集、执行时及下载时再次鉴权。当前基座没有通用任务引擎；不要将独立文件上传成功当作业务任务已获准执行。

## 5. 前端接入

复用共享布局、主题和 [api.ts](../frontend/src/platform/api.ts)，不添加另一套 UI 规则或自行升级依赖。菜单映射加入 [resourceMenus.ts](../frontend/src/platform/resourceMenus.ts)，路由在 [router.ts](../frontend/src/platform/router.ts) 声明已接入菜单编码；只使用固定站内路由，不把后端 path 当成任意跳转地址。

可选类型字段代表可能被后端裁剪，不能用默认值回写隐藏字段。按钮和可编辑字段取服务端实时提示；后端提交时仍重查。刷新/重新激活要清空旧授权数据，离开后丢弃迟到响应。处理加载、空状态、错误、失效登录、撤权、未保存内容和破坏性动作确认；写失败不自动重放。

文件、公式和账号凭证不进入 public、localStorage 或浏览器日志。新页面按 UI 规范验收键盘标签、焦点、长文本和窄屏；只有真实服务支持的能力才展示为可用。

## 6. 模块准入证据

逐项按契约第 7 节落实，至少覆盖：默认拒绝/仅菜单、超级身份无默认业务权、多角色不跨动作或范围补字段、猜测 id/跨部门、创建及改归属越界、隐藏字段查询推断、未知字段整单拒绝、批量回滚、审计失败、当前会话撤权/模块停用，以及该模块实际涉及的导出下载和防间接自授。

已有通用反例见 [RBAC 测试索引](../backend/apps/rbac/tests/README.md)。它们验证策略服务，不免除新模块的归属适配、HTTP 输入、业务状态和输出矩阵测试。对不适用的项记录原因；尚未实现的入口保持关闭，不以“不适用”掩盖开放接口的缺口。

测试仅在随机隔离库及临时文件根进行。新增应用的测试标签要加入受控验证入口，保证完整回归确实运行该应用；不能只新建 tests 目录就声称已纳入。上线前还需核对新存储是否进入备份/恢复范围、发布包是否包含模块代码而排除运行数据、生产配置检查、迁移及目录增量兼容。没有证据的项保留未完成。
