# MBOSS

MBOSS 是面向电商代运营公司的企业业务支撑平台。项目管理、人力资源和财务在同一套工程与公共基座上按业务职责统一开发，统一登录后可进入已获授权的人力资源、项目管理、财务管理和平台设置。本机入口为 [MBOSS 工作台](http://127.0.0.1:5174/)。

## 文件索引

| 要做什么 | 打开文件 | 文件用途 |
| --- | --- | --- |
| **升级已有系统** | **[排班与场次登记升级指南](docs/scheduling-upgrade.md)** | 从停写备份到数据库迁移、前后端切换、罗盘截图识别验收和故障回退。 |
| 首次安装 | [Windows 原生与 Docker Compose 安装指南](docs/deploy-on-another-computer.md) | 选择部署方式，完成空库初始化、密钥配置、管理员登录和服务启动。 |
| 核对数据库变更 | [项目管理迁移说明](backend/apps/pm/migrations/README.md) | 查看每项迁移改动的表、历史数据影响与回退限制。 |
| 维护 Windows 服务器 | [Windows Server 运维手册](docs/windows-server-native-deployment.md) | 配置服务身份、权限、HTTPS 入口，完成上线检查。 |
| 配置岗位与账号 | [内置岗位与开户授权](docs/plans/account-role-presets.md) | 核对岗位范围和成员授权。发布代码不会创建账号或自动授权。 |
| 复测容器安装 | [容器安装验收](.github/workflows/README.md) | 手工触发全新 Linux 环境的安装、登录和重启验证。 |
| 查其他资料 | [专题文档索引](docs/README.md) | 按主题查找使用指南、开发规范和三系统业务规则。 |

## 项目全貌

| 组成 | 职责 | 当前阶段 |
| --- | --- | --- |
| 公共平台 | 账号、组织、角色权限与委派、字典、审计、私有文件 | 通用能力已接入前端，基座验收进行中 |
| 项目管理 | 客户与项目、参与关系、排班和经营数据 | 统一工作台支持项目建档、成员、排班、经营读数及月度结果查询 |
| 人力资源 | 员工档案、任职、人员绩效与薪酬核算 | 工作台支持花名册、任职、月度计薪出勤、绩效方案、工资核算和人员成本。已发布的项目角色方案可按已确认原单独立计提或等额分摊。[项目角色提成](docs/platform-user-guide.md#project-role-commission) |
| 财务 | 结算、收付款、费用及与 HR 的交接 | 统一工作台支持项目月收入台账、结算、应收及回款核销、开票、报销与付款归集 |

项目按品牌方建档，一个品牌项目可关联多个直播间。项目侧维护经营数据，HR 维护员工档案并核算绩效和薪酬。主播、场控等按直播间角色核算，管理岗按品牌项目或所管项目范围核算。 [三系统业务规划](docs/system-planning/README.md)

公共平台通用能力已接入，基座验收继续推进。项目与 HR 的流程、迁移、预览测试和待确认规则见[实施归档](docs/plans/pm-hr-implementation.md)，字段与需求来源见[数据库详细设计](docs/system-planning/09-项目管理与人力资源数据库建表方案.md)。整体状态见[开发进度](docs/development-progress.md)与[基座验收清单](docs/plans/platform-acceptance.md)。当前版本见[版本文件](VERSION)。

首版业务面向管理层，管理层业务全权与敏感数据加密分别保留。普通账号可同时获授不同系统的角色，各资源按动作、字段及数据范围授权。具体配置方式见[统一权限契约](docs/authorization-contract.md#phase-authorization)。

## 目录

现行工程采用模块化单体，前后端在同一仓库中分别维护。后端使用 Django 与 Django REST Framework，前端使用 Vue 3、TypeScript 和 Ant Design Vue，数据库使用 MySQL。技术版本和依赖锁以[开发基线](docs/development-baseline.md)为准。

- [backend/](backend/README.md) 存放 Django 平台、统一权限、受保护 API、迁移、测试和金额工具。
- [frontend/](frontend/README.md) 存放平台页面、共享界面能力、前端依赖锁及浏览器联验。
- [scripts/](scripts/README.md) 提供本机开发会话、数据库启停及环境检查。
- [deploy/](deploy/README.md) 提供发布包、生产启动预检和离线备份恢复工具。
- [docs/](docs/README.md) 按主题组织业务规划、规范、实施验收及历史资料。
- `var/` 保存本机运行数据，`.tools/` 和 `.cache/` 保存工具与缓存。`.env.example` 提供无凭证的配置模板。运行数据、工具缓存和实际凭证留在本地。完整归属见[项目目录约定](docs/project-layout.md)。

## 开发与使用

- 开发与维护先读同级的[仓库开发约定](AGENTS.md)，再按[开发文档指引](docs/README.md#开发前读什么)查找业务依据、后端与 UI 规范及交付后需更新的文档。
- 本机启动与环境操作见[本地开发说明](docs/local-development.md)，演示与管理操作见[平台使用指南](docs/platform-user-guide.md)。
- 接入模块使用[模块接入指南](docs/module-onboarding.md)。权限和界面分别遵守[统一权限契约](docs/authorization-contract.md)与[统一 UI 设计规范](docs/ui-design-spec.md)。

## 待办事项

- [ ] 优化 MBOSS 工作台首屏、切页和业务台账的数据加载。
  - 实施前先列明拟修改的页面、接口和公共模块，说明优化方案、权限影响与验收方式。**修改范围和优化方案均须经用户确认，之后才能开始优化。**
  - 待评估方向包括在单次列表请求内复用权限解析、批量查询菜单和部门名称、合并切页时的身份与菜单请求，以及按需加载台账组件。
  - 5184 演练库只读原型中，岗位列表 SQL 查询从 2,530 次降至 45 次，响应内容一致。实施后复测页面加载时间，并核对数据范围、字段脱敏、撤权和审计。

## 金额工具验证

在项目 Python 环境中执行：

```powershell
cd E:\MBOSS\backend
.\.venv\Scripts\python.exe -B -m unittest kit.test_money -v
```

本地开发目录为 E:\MBOSS，远程仓库为 https://github.com/L-IV-VI-L/MBOSS 。
