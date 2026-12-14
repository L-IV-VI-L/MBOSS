# 角色与授权测试

test_job_roles.py 覆盖预检、补缺、冲突回滚、成员分配、旧版升级和三系统授权隔离。完整桌面联验见 apps.core.tests.frontend_browser.FrontendBrowserTests.test_job_roles。

验证模型、目录、当前统一范围/字段、受限委派、模块门禁及并发；不代表真实工资模型或文件任务已交付。

## 内容与使用

- 测试文件名为 test_*.py。数据库相关测试需使用独立测试库；完整准备与执行方式见 backend/README.md。
- test_model_review.py：编码边界、授权关联变更、敏感能力反向变更与删除策略的评审反例；不代表运行时策略引擎已验收。
- catalog_fixtures.py：仅测试使用的虚构模块和显式归属适配器，不加入正式配置。
- test_catalog_declarations.py：无数据库的完整声明校验、适配器要求与命令默认只读行为。
- test_catalog_sync.py：幂等同步、兼容性拒绝、授权保留、审计回滚、当前模块门禁；TransactionTestCase 使用多连接验证首次发布和真实锁排他性。
- policy_resources.py：未安装到正式应用的瞬时测试模型、虚构归属/金额及声明；只在 test_ 或随机 mboss_model_test_ 库创建固定测试表并清理，不产生业务迁移。
- 虚构 target_context/validate 只模拟显式映射及输入类型，不是工资归属/员工引用或完整月结校验的生产模板，真实模块须提供并验收自己的业务验证。
- test_policy.py：五种范围、历史归属、字段合并/读写/脱敏、查询保护、批量及业务状态，不实现真实工资公式。
- test_delegation.py：管理动作/字段/委派同时检查、敏感和保护目标、全部成员及防自授。
- policy_api.py、test_policy_api.py：只在测试 ROOT_URLCONF 注册的 Session/CSRF 到范围、分页、投影和写入链路；正式路由不导入。
- test_policy_concurrency.py：独立连接下改树防环、撤权先取得锁后的写入拒绝。
- [test_management_api.py](test_management_api.py)：正式 Session/CSRF 管理入口，超级读取/普通写入边界、可写不可读空响应、即时撤权、嵌套白名单、分页及审计回滚。
- [test_delegated_api.py](test_delegated_api.py)：23 项受限读取与目录增量验证；写读分离、委派与保护对象、过滤后总数、部门及 CUSTOM、字段不跨范围拼接、撤权/关闭、未知查询拒绝和旧 Grant 保留。

新增测试注明所覆盖的业务规则、异常边界或回归场景。
