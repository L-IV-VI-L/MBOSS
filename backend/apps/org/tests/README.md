# 组织结构测试

验证本应用模型约束。

## 内容与使用

- 测试文件名为 test_*.py。数据库相关测试需使用独立测试库；完整准备与执行方式见 backend/README.md。
- test_services.py：超级身份、参数白名单、父链及审计失败回滚；改树竞争联验位于 rbac/tests/test_policy_concurrency.py。
- [test_api.py](test_api.py)：正式 Session/CSRF 下创建/查询、父链拒绝、未知输入、审计回滚和安全缺失目标响应。

新增测试注明所覆盖的业务规则、异常边界或回归场景。
