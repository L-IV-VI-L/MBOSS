# 角色与授权迁移

[0005_pm_operating_self_scope.py](0005_pm_operating_self_scope.py) 更新已发布的五份经营资源声明。已有本人授权或已批准转部门时阻止直接回退。迁移不自动分配角色。

`0004_project_transfer_historical_ownership.py` 在业务表就绪后迁移结算及排班资源的归属标识。既有角色和字段授权保持原记录。回退条件见统一权限契约。

保存 Django 模型的数据库结构版本及依赖顺序。

## 内容与使用

- 0001_initial.py：角色、模块、资源、权限目录及授权关联的初始结构。
- 0002_validate_catalog_identifiers.py：记录模块、资源和权限编码验证器；四项 AlterField 的 MySQL SQL 均为 no-op，不增加数据库格式约束。
- 0003_resource_definition.py：为 Resource 增加 JSON 声明摘要，保存已发布的归属版本、范围、动作与字段语义；既有行默认为空，存在旧权限时须显式核对迁移，不自动认领。
- BASE-04 已完成独立临时 MySQL 空库迁移及模型验证；开发库仍未落表，当前状态以[开发进度](../../../../docs/development-progress.md)为准。

模型变化后生成并审查迁移；已应用的迁移保留历史，通过新迁移演进。自动生成文件无需逐行补注释，手写数据迁移必须说明目的与数据影响。
