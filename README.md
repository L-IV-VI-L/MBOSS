# MBOSS

企业业务支撑平台，首期提供月度薪酬与项目佣金核算。

当前项目版本：`0.1.0`（开发基线，尚未实现业务功能）。

## 目录

- `backend/`：后端代码，目前包含已交接的金额工具及测试。
- `docs/handoff/`：交接材料归档（已移除无用的第三方视觉参考）；其中的开发命令与建议不代表已执行。
- `docs/development-baseline.md`：当前开发版本、环境及未决事项。
- `.env.example`：本地配置模板，不含真实凭证。
- `scripts/`：开发会话、数据库启停及环境检查。
- `docs/local-development.md`：已安装版本和日常启动命令。

## 金额工具验证

在可用的 Python 环境中执行：

```powershell
cd backend
python -B -m unittest kit.test_money -v
```

Django 项目骨架、数据库迁移、认证权限和前端尚未创建。

本地开发目录为 `E:\MBOSS`，远程仓库为 https://github.com/L-IV-VI-L/MBOSS 。
