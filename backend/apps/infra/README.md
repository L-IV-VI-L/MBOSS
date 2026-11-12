# 基础设施

通用字典类型/选项、只读安全审计查询、私有文件、公共时间戳基类、健康接口与数据库检查。

## 内容与使用

- models.py：当前模型定义。
- [declaration.py](declaration.py)：infra 模块四个资源；字典/审计仅 ALL，file 使用账号/部门快照及五种范围，动作敏感，显式授权且默认关闭。
- apps.py：Django 应用配置。
- migrations/：数据库结构迁移。
- [services/](services/README.md)：安全事件追加、字典受控读写、审计投影查询。
- tests/：本应用测试。
- model_base.py：公共时间戳抽象模型。
- [api/](api/README.md)：健康、字典、审计入口，公共安全错误中间件与统一分页。
- management/：Django 管理命令。

## 权限接入与边界

遵守[契约 v1](../../../docs/authorization-contract.md) BASE-09 增补：全局资源不伪造部门归属，菜单不提供 API 权限，超级身份也不跳过 Grant。字典元信息受控、id 及选项的 dictionary_id 为公开基础字段；审计 id/created_at 公开，动作/资源/目标/发起人受控，原始 detail、账号外键和 request_id 永不输出。

字典使用统一策略与控制锁，创建及修改成功审计同事务；停用类型禁止选项维护，代码和类型不可变，不物理删除。审计筛选先核对明文权限，查询成功需记录访问事件，不输出凭证和业务明文。关闭模块或撤权影响后续请求；health 为独立存活例外。反例及验证见[实施记录](../../../docs/plans/dictionary-audit-implementation.md)。

审计默认持续保留，无自动清理或导出下载；归档期限、真实业务字典引用和任务仍待后续阶段。任何业务使用选项时须独立验证类型与选项启用状态及历史引用，不用字典字段配置公式。

私有文件由 [services/private_files.py](services/private_files.py) 管理，接口见 [api/files.py](api/files.py)。上传不隐含读取，下载 content 明文权独立检查；固定有效期、逻辑撤销、私有路径及审计失败关闭边界见[实施记录](../../../docs/plans/private-files-implementation.md)。不挂载公开媒体目录，不做业务附件绑定或物理清理。
