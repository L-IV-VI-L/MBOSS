# 页面

新增和调整页面先按[统一 UI 设计规范](../../../../docs/ui-design-spec.md)选择页面模式，实际可用能力以 API 和权限契约为准。

- [LoginPage.vue](LoginPage.vue)：账号密码登录，提交后清空密码，不持久保存凭证。
- [PasswordPage.vue](PasswordPage.vue)：本人改密及强制改密流程。
- [HomePage.vue](HomePage.vue)：本人身份、真实存活状态、当前菜单和平台管理入口。
- [AccountsPage.vue](AccountsPage.vue)：分页、新建、编辑、停用/启用和重置账号密码。
- [RolesPage.vue](RolesPage.vue)：角色分页与创建；配置交由上级 RoleEditor。
- [DelegatedRolesPage.vue](DelegatedRolesPage.vue)：普通委派目标分页、隐藏字段占位、重新激活时重读；详情由上级 DelegatedRoleEditor 维护。
- [DepartmentsPage.vue](DepartmentsPage.vue)：部门分页、新建和改树，规则由后端检查。
- [ModulesPage.vue](ModulesPage.vue)：模块开关，修改前确认并读取提交结果。
- [DictionariesPage.vue](DictionariesPage.vue)：字典类型和选项分页维护，子项采用独立 URL，可直接定位父类型；隐藏字段不回填默认值。
- [AuditPage.vue](AuditPage.vue)：只读审计分页、动作/资源精确匹配和起止时间筛选；查询许可来自后端，不显示原始详情。
- [FilesPage.vue](FilesPage.vue)：有效文件分页、单文件选择/上传、受控下载与确认撤销；未上传选择有离开确认，文件名及操作许可由后端分别输出。
- [UnavailablePage.vue](UnavailablePage.vue)：服务故障提示与重新连接。

控件隐藏只影响交互，所有数据请求仍由后端授权。页面不进行薪资计算、不编造业务指标，也不把模型 ID 当成当前登录身份。
