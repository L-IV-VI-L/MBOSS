# 资源权限接入

- base.py：ResourceAPIView 固定服务器资源及动作映射，构建当前 PolicyContext；模块仍须调用范围、对象、字段和受控写服务，不能直接输出模型字段。
- [views.py](views.py)、[urls.py](urls.py)：本人导航及角色、授权、委派、成员、模块、权限目录的受保护管理入口。
- [serializers.py](serializers.py)：显式输入/输出字段、嵌套授权白名单及统一服务规则转换。

ManagementAPIView 校验当前身份和查询参数，ControlAPIView 限已改密超级身份；具体写权限仍由事务服务决定。元信息 PATCH 和成员 PUT/DELETE 支持已有受限委派，成功为空 204，不返回未获读取权的字段；原 roles/permissions 等清单和详情读取只供超级控制面。新增 delegated-roles 独立 GET 入口，通过 delegated 服务检查角色 view、显式委派和成员 view，过滤后分页并投影，不开放自由搜索。完整路径、异常和分页见[API 规范](../../../../docs/api-conventions.md)。

全局业务默认拒绝保持生效；只有显式接入的模块可继续检查。列表先 scope.filter 再分页与受控查询，详情通过范围定位，输出使用 project，批量写使用 operations.update_many。复杂子资源需分别授权，不能通过嵌套字典输出。

依赖认证与已发布声明；测试资源路由只在 tests 使用，不在正式配置注册。真实文件和后台任务仍由 BASE-10 接入验收。

business.py 提供声明式业务表单共用的授权分页和创建事务。业务路由负责可信目标、关联范围、字段和业务参数校验。
