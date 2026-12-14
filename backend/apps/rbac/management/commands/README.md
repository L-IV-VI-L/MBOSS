# 声明校验与目录同步

- sync_modules.py：从 `MBOSS_MODULE_DECLARATIONS` 加载可信声明；默认仅校验，不查询或修改数据库。添加 `--apply` 才发布到已迁移的数据库，并同事务记录审计。

在 backend 中运行 `python manage.py sync_modules`。实际发布前核对目标环境和迁移状态，再运行 `python manage.py sync_modules --apply`；本轮未对开发库执行发布。命令不创建角色、分配授权或自动启用模块，也不接受任意导入路径参数。

publish_workbench 校验工作台声明。使用 --apply 发布或修复受保护全权角色与成员，增加 --enable 时显式启用三个业务模块和平台审计所用模块。

sync_job_roles 默认只读核对数据库和十二个内置角色定义。添加 --apply 才补齐缺项，冲突整批拒绝，不更新业务账号和成员。执行后再预检应显示待新增 0、已一致 12。
