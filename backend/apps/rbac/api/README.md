# 资源权限接入

- base.py：ResourceAPIView 固定服务器资源及动作映射，构建当前 PolicyContext；模块仍须调用范围、对象、字段和受控写服务，不能直接输出模型字段。
- views.py、urls.py：本人菜单端点，只返回当前有效导航，不授予 API。

全局业务默认拒绝保持生效；只有显式接入的模块可继续检查。列表先 scope.filter 再分页与受控查询，详情通过范围定位，输出使用 project，批量写使用 operations.update_many。复杂子资源需分别授权，不能通过嵌套字典输出。

依赖认证与已发布声明；测试资源路由只在 tests 使用，不在正式配置注册。真实文件和后台任务仍由 BASE-10 接入验收。
