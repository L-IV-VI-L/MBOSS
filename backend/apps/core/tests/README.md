# 账号与身份测试

job_roles_browser_data.py 只在岗位联验时建立临时样本。用真实授权服务将每个经办账号的角色替换为单个内置岗位，不向浏览器或仓库输出密码。

浏览器联验按平台工作台与业务流程分别建立虚构账号、业务样本及 LiveServer 状态，两个测试均保留正式登录限流。

验证本应用模型约束、环境配置隔离与生产设置。

## 内容与使用

- 测试文件名为 test_*.py。数据库相关测试需使用独立测试库；完整准备与执行方式见 backend/README.md。
- test_authentication.py：真实 Cookie/CSRF 链、强制改密、旧会话撤销、错误计数提交、共享凭证限流、审计/会话保存回滚和默认业务拒绝。
- test_account_services.py：字段注入拒绝、保护账号与最后超级身份、初始化/恢复及 MySQL 多连接竞争。
- [frontend_browser.py](frontend_browser.py)：显式浏览器联验夹具，默认 test_ 发现不会运行；通过 `scripts/verify_models.py --frontend` 在随机库创建虚构账号、启动真实后端和临时前端预览，结束后关闭子进程。要求先锁定安装并构建前端及安装 Edge；凭证只走子进程环境，关闭敏感报告采集。

认证测试的虚构凭证与 MD5 哈希器仅用于隔离测试提速，运行配置仍使用 Django 默认密码哈希器。

frontend_browser.py 还创建受保护委派管理载体、普通可编辑/只读目标、同部门及范围外候选，供普通委派页面验证；凭证随机且只经子进程环境传递，不修改开发库。新增读取声明不自动为项目真实账号赋权。

BASE-09 夹具为虚构管理员显式分配 infra 受保护角色、字典各动作/字段和审计 view，验证超级身份也需 Grant；不把测试授予当作开发账号初始化。

新增测试注明所覆盖的业务规则、异常边界或回归场景。

可见 UI 预览通过 `scripts/verify_models.py --frontend-preview` 显式启用，复用 frontend_browser.py 的隔离库与服务生命周期，不作为后端测试数量增加。正常关闭 Edge 窗口后，夹具关闭前端，Django 与外层脚本回收随机库及授权。
## 文件联验隔离

frontend_browser.py 的文件资源同样显式授权，使用 TemporaryDirectory 覆盖私有存储根；浏览器上传不写实际 var。测试和可见预览结束后随夹具清理临时文件及测试库。

## 本机部署演练

[deployment_probe.py](deployment_probe.py) 仅由 --deployment 显式加载：从清单发布包启动生产 Waitress，使用本机临时 HTTPS 前置器运行浏览器，再停服快照、恢复到新随机库及文件根并验证登录下载；临时凭证目录先收紧 ACL，不改变系统证书信任库。原库和恢复库都不是开发库。

test_production.py 同时检查生产 HTTPS/私有根、运维日志不输出敏感消息，以及轮转保留数量；配置检查使用虚构环境，不连接真实业务库。
