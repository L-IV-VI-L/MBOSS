# 部署工具测试

test_tools.py 使用临时目录检查发布白名单、篡改、路径边界、服务与维护租约互斥及快照拒绝覆盖。

运行 `backend/.venv/Scripts/python.exe -m unittest discover -s deploy/tests -v`。此处不连接真实业务库；生产 Waitress、HTTPS 浏览器和 MySQL 备份恢复使用 scripts/verify_models.py --deployment --release 指向已验证发布目录。

在可用 Linux Docker 主机运行 `python3 deploy/tests/compose_smoke.py`，以随机项目名和临时配置完成建库、岗位预检与安装、首次改密、可信 HTTPS 访问和重启验证。
