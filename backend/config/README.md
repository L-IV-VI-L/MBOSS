# Django 工程配置

维护环境读取、分环境配置、根路由及 WSGI/ASGI 入口。

## 内容与使用

- env.py：读取、校验环境变量。
- settings/：公共、开发和生产配置。
- urls.py：存活接口、认证自助及受保护账号控制面；业务路由待统一授权接入。
- wsgi.py、asgi.py：服务进程入口。
- __init__.py：配置 MySQL 的 PyMySQL 驱动兼容入口。

实际凭证通过环境配置提供，不写入源码。
