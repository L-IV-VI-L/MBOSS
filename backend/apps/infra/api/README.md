# 基础设施 API

[pagination.py](pagination.py) 的报表快照供月度经营指标和个人收入日历使用，确保分页来源与合计在同一次查询中一致。

提供进程存活接口 `/api/infra/health/`、字典维护和审计查询，以及公共 API 协议实现。

## 内容与使用

- urls.py：接口路由。
- [files.py](files.py)：元信息分页/详情、原始二进制上传、仅附件下载和逻辑撤销；复用 Session/CSRF，文件上传的 CSRF 检查使用原始 Django 请求，防止 DRF 提前解析正文。
- views.py：请求处理。
- [management.py](management.py)：字典父子列表/详情和创建/修改、审计只读列表/详情；操作进入服务层鉴权，不按超级身份放行。
- [serializers.py](serializers.py)：字典元信息及审计精确筛选白名单，未知字段和不合法时间区间整体拒绝。
- [protocol.py](protocol.py)：DRF 安全异常转换及最外层 API 响应中间件，错误只返回固定 code/detail，保留认证、方法和重试头；不向 API 返回开发调试页。
- [pagination.py](pagination.py)：统一有界分页和单值查询白名单，调用方必须先授权及过滤范围，再分页。

存活响应不代表数据库连接、认证或业务功能就绪。

使用约束见[API 规范](../../../../docs/api-conventions.md)，公共协议不代替模块授权、对象检查或字段裁剪。

字典写入均返回空 204；审计不提供 POST/PATCH/DELETE、导出或下载。字典列表附 create_fields、逐行 editable_fields，审计列表附 query_fields，仅用于界面提示。原始审计 detail 不属于可输出字段。
