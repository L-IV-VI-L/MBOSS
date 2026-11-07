# 基础设施 API

提供只读进程存活接口 `/api/infra/health/`。

## 内容与使用

- urls.py：接口路由。
- views.py：请求处理。

存活响应不代表数据库连接、认证或业务功能就绪。
