# 部署工具测试

test_tools.py 使用临时目录检查发布白名单、篡改、路径边界、服务与维护租约互斥及快照拒绝覆盖。

运行 `backend/.venv/Scripts/python.exe -m unittest discover -s deploy/tests -v`。此处不连接真实业务库；生产 Waitress、HTTPS 浏览器和 MySQL 备份恢复使用 scripts/verify_models.py --deployment --release 指向已验证发布目录。
