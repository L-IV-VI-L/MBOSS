# MBOSS 前端

本目录为 Vue 3 + TypeScript + Vite 前端，采用 Ant Design Vue 4。登录、改密、工作台和平台管理页面连接 Django API。项目管理和 HR 的首批页面通过本机隔离预览联验。

视觉与交互统一遵循 [UI 设计规范 v1](../docs/ui-design-spec.md)。设计技能输出与各次改版记录不构成独立规范；新模块复用平台主题、布局和图标。

所有模块遵守 [统一权限契约 v1](../docs/authorization-contract.md)。菜单、按钮和字段展示使用后端权限结果；隐藏字段不得先接收明文再在浏览器脱敏。前端不按角色名称自行推断权限，也不把本地缓存的权限作为服务端授权依据。

## 目录与职责

- [src/](src/README.md)：源码入口；platform 维护布局、认证、路由、请求及管理页面，shared 保存公开协议类型与线性图标，assets 保存样式。
- [tests/](tests/README.md)：真实隔离后端与浏览器联验。
- [vite.config.ts](vite.config.ts)：本机开发/预览代理使用 127.0.0.1 后端。5174 切换固定构建时，已打开的标签页可继续加载本机留存版本的菜单脚本和样式。
- [tsconfig.json](tsconfig.json)：严格类型检查；vue-tsc 独立检查 Vue 模板。
- [playwright.config.ts](playwright.config.ts)：Edge 无头联验，由隔离库夹具提供运行环境。
- dist/：构建产物，由构建生成，不提交 Git。
- node_modules/：锁定安装的第三方依赖，不逐目录维护 README 或修改第三方文件。

package.json、package-lock.json、Vite 和 TypeScript 配置均留在本目录。用户上传文件不放在 public/ 或 src/assets/。

前端环境变量使用 frontend/.env*；只有允许公开的配置才可注入浏览器。数据库密码、服务端密钥及加密密钥不得进入前端。根目录 .env 供后端及本地运维脚本读取。

## 版本与安装

Node 24.x、Vue 3.x、Ant Design Vue 4.x 为固定系列；本轮验证运行时 Node 24.22.2/npm 11.19.1。直接依赖全部使用精确版本，完整依赖树与 integrity 保存在 package-lock.json；.npmrc 启用 engine-strict 和 save-exact，缓存位于根目录 .cache/npm。

当前直接版本：Vue 3.5.45、Ant Design Vue 4.2.6、Vue Router 4.6.4、Vite 8.3.6、@vitejs/plugin-vue 6.0.10、TypeScript 5.9.3、vue-tsc 3.3.14、@types/node 24.19.2、Playwright 1.65.0。未使用预发布版本，不因 npm 提示升级 npm 大版本。

在启用项目 Node 环境后执行：

```powershell
cd frontend
npm ci
npm run typecheck
npm run build
npm run dev
```

本地开发地址为 http://127.0.0.1:5173 ，API 代理到 http://127.0.0.1:8000 。仅在服务端进程环境设置 MBOSS_API_TARGET 才能改用另一端口的本机后端；它不是 VITE_ 浏览器变量。构建后 `npm run preview` 使用 4173。预览服务器只用于本地验证，正式同源静态路由和 HTTPS 在 BASE-11 配置。

2026-11-09 按用户要求初始化开发库并创建持久账号 admin，首次登录须改密；密码不保存在代码或文档。当前可用入口为 http://127.0.0.1:5174 （默认 5173 被占用），重启步骤见[本地开发说明](../docs/local-development.md)。没有公开注册；自动浏览器测试继续使用随机隔离库，不重置开发账号。

可见 UI 预览：构建后在仓库根目录执行 `backend/.venv/Scripts/python.exe scripts/verify_models.py --frontend-preview`，自动打开 Edge 并登录随机测试库的虚构管理员。关闭窗口即结束预览并清理，最长四小时；无需初始化开发库。界面设计与技能取舍见[UI 调整记录](../docs/plans/ui-redesign.md)。

## 权限与使用边界

Session 由浏览器同源 Cookie 处理，CSRF 每次写入重新获取；登录/改密后使用新会话，凭证和权限不写 localStorage/sessionStorage。后端 capabilities 控制超级管理入口，当前菜单另行获取；读取失败或会话失效清空页面身份。

平台控制面支持账号新增/编辑/停用/重置密码，角色元信息/保护标记/动作字段/菜单/成员/委派，部门和模块启停。超级身份授予/回收暂不提供 UI，沿用受保护 API/维护流程。普通管理员使用独立受限角色列表、详情、成员与候选读取，按返回字段和当前能力编辑元信息及增删成员；不读取超级清单。入口来自明确授权菜单，读取与写入各自鉴权，详见[实施记录](../docs/plans/delegated-management-implementation.md)。

字典类型与选项维护、只读安全审计查询也已接入；两者需显式菜单、动作和字段授权，超级身份不直接获得数据。字典稳定编码不可改，停用类型禁止选项维护；审计只展示获准字段，支持动作/资源精确匹配和时间区间，不展示原始详情。最新验证见[BASE-09 记录](../docs/plans/dictionary-audit-implementation.md)。

全部授权替换前明确确认；可写不代表可读。委派与字典编辑器有未保存确认，安全退出不被确认拦截。私有文件页支持上传、受控下载和确认撤销，未上传选择有离开确认；接口每次重查内容权限。前端没有通用任意模型 CRUD、业务导出或业务计算。Vite 仍提示公共包超过 500 kB，后续按实际页面使用拆分，不能通过调高告警阈值冒充优化。

## 本机业务预览

在「人事管理 → 人力资源」的员工花名册点击「新建部门」，填写名称，按需选上级部门、排序和有效状态。保存后可在「岗位」选所属部门并填写岗位名称。部门和岗位编码由系统生成，在各自的列表核对。停用部门仍可在档案中核对。

项目管理与 HR 页面可使用隔离库实际保存和查询。启动前按[本地开发说明](../docs/local-development.md)准备本机 MySQL 和锁定的 Node 环境，在 `frontend` 执行 `npm run build:business-preview`。预览产物保存到仓库的 `.cache/business-preview/build`，打开的窗口独立使用启动时的版本。

回到仓库根目录执行以下命令打开可见预览。样例数据随窗口关闭清理。

```powershell
& .\backend\.venv\Scripts\python.exe -B scripts/verify_models.py --business-preview
```

业务预览包含项目目录和维护、排班与经营、项目月度目标、项目财务来源、人工成本分摊和月结，以及花名册、计薪出勤、绩效、工资及人员成本。正式应收可登记、确认、核销及冲回，经营看板可按月份和所选品牌汇总代运营，工资核算可按工资所属月核对发薪状态。可用 `--business-browser` 运行隔离业务联验。正式构建从 `index.html` 启动，业务页面的正式入口在权限统一接入阶段配置。

经营读数和月度出勤均可下载标准 CSV 模板，也可上传 UTF-8 CSV 或普通 XLSX 原表。XLSX 先选工作表和表头行，再下拉选择原列或固定值。预检通过后提交，随后在相应列表查看来源并确认。月中调薪在工资工作台选择确认出勤后显示需要核对的工资段。实发已确认的记录可打开单份工资核对单和 A4 打印预览。
