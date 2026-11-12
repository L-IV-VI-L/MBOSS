# 基础设施测试

验证本应用模型约束及健康接口。

## 内容与使用

- test_platform_schema.py：在隔离 MySQL 迁移完成后核对 17 个自有平台表的列、可空性和外键目标，以及框架会话表；不操作开发库。
- [test_private_files.py](test_private_files.py)：真实 Session 与隔离磁盘验证上传/下载/撤销、独立动作字段、多角色范围不拼接、过期、大小/格式/路径拒绝、摘要篡改与审计回滚。流式响应由测试客户端包装器负责关闭，避免直接 close 触发测试事务连接清理。
- [test_dictionary_audit.py](test_dictionary_audit.py)：字典读写分离、父子独立授权、编码唯一/不可变、停用与恢复、写审计回滚、只读审计字段裁剪与服务端遮蔽、隐藏字段筛选拒绝、撤权及模块关闭。
- [test_api_protocol.py](test_api_protocol.py)：公共 JSON 错误、调试路由安全、认证/方法/重试头及无数据库健康检查；故障探针只挂在测试 URLConf。

- 测试文件名为 test_*.py。数据库相关测试需使用独立测试库；完整准备与执行方式见 backend/README.md。

新增测试注明所覆盖的业务规则、异常边界或回归场景。
