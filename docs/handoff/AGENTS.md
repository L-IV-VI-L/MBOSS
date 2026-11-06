# AGENTS.md

本文件是 Codex 在本仓库工作的**硬约定**。与它冲突的任何建议以本文件为准。

完整背景见 `README.md`；业务规则见 `docs/02-业务逻辑说明.md`；表结构见 `docs/03-数据库设计.md` + `docs/04-建表SQL.sql`。

---

## 1. 项目是什么

几十人规模公司的**月度薪酬 + 佣金核算系统**，MBOSS 平台的第一个业务模块。
Python + Django 5 + DRF + MySQL 8.0.16+ + Vue 3 + Ant Design Vue，部署在 Windows 内网单机。

**当前状态：设计 100% 完成，编码 1%（仅 `code/backend/kit/` 金额工具）。从搭骨架开始。**

---

## 2. 目录约定

```
backend/
├── config/settings/{base,dev,prod}.py    # 配置，不含业务
├── apps/core|org|rbac|infra/             # ④ 平台层
├── apps/hr/                              # ③ 业务层（本期唯一业务模块）
│   ├── apps.py                           # ModuleSpec 注册
│   ├── menus.py  permissions.py          # 声明式菜单/权限项
│   ├── services/                         # ★ 业务逻辑唯一所在地
│   └── api/                              # View 只做校验+调 service+返回
└── kit/                                  # ④ 通用工具，不是 Django app
```

依赖方向只有一个：**`apps/*` 可依赖 `kit` 与平台层，平台层绝不依赖 `apps/hr`。**

---

## 3. 命令

```bash
cd code/backend
python -m unittest kit.test_money -v      # 金额工具测试，必须全绿
python manage.py makemigrations && python manage.py migrate
python manage.py sync_module              # 同步声明式菜单与权限项
python manage.py runserver
```

---

## 4. 绝对禁止

1. **金额禁止 `float`**。任何金额运算必须走 `kit/money.py`（`d()` / `round_money()` / `percent_of()` / `allocate()` / `fmt()`）。
   - 传 `float` 进 `d()` 会抛 `TypeError`，这是设计如此，**不要 try/except 吞掉，也不要把 float 转成 str 绕过**。
   - 禁止使用内置 `round()` 处理金额（银行家舍入，`round(2.5)==2`）。
   - 金额对外输出必须是字符串（`fmt()`），不能是 JSON number。
2. **平台层禁止 import 业务模块**。`apps/org`、`apps/rbac`、`apps/infra`、`apps/core`、`kit` 里出现 `from apps.hr...` 即违规。
3. **禁止跨模块 ORM join**。跨模块取数走对方的 `services/`。
4. **禁止把业务逻辑写进 View 或 Model.save()**。只写在 `services/`。
5. **禁止用 `platform` / `sys` / `os` 作为 app 名**（遮蔽标准库）。
6. **禁止把 `kit` 做成 Django app**。
7. **禁止把菜单写死在前端路由**，菜单由后端下发。
8. **禁止新建 outbox / 同步事件表**。飞书同步状态字段直接挂在实体上。
9. **禁止提前抽象"通用工作流引擎"**。只有一个模块用时抽象必然错。
10. **禁止自己编业务规则**。拿不准就停下来问（见 §6）。

---

## 5. 必须遵守

1. **表名 = `{app_label}_{model}`**：`hr_salary`、`org_employee`、`rbac_role`、`infra_dict`。用 Django 默认规则，不要逐个手写 `db_table` 以免漏。
2. **一张表只有一个拥有者模块**（映射表见 `docs/05-平台架构设计.md` 附录 A）。
3. **数据库连接字符串必须带 `charset=utf8mb4`**。
4. **新增模块时平台层零改动**：模块只在自己的 `apps.py` 里 `registry.register(ModuleSpec(...))`。这是架构验收标准。
5. **权限四层分离**：菜单 / 操作 / 数据范围 / 字段（`field_state` ∈ `PLAIN`/`MASKED`/`HIDDEN`）。
   字段权限必须在**服务端**裁剪，前端隐藏只是体验优化。**导出文件同样要裁剪**。
6. **写业务代码前先写测试**，尤其是金额与提成分配相关逻辑。`kit/test_money.py` 是范例：用例来自真实算错场景，不是随机数。
7. **每完成一步就跑 `python -m unittest`**，不要把测试留到最后。

---

## 6. 遇到不确定时

`README.md` §7 列了 12 条未拍板事项。**这些不要自己决定、不要写"看起来合理"的实现**。

正确做法：

- 表结构相关 → 按 `docs/04-建表SQL.sql` 原样落地，不要改字段和约束。
- 业务规则未定（缺勤扣薪、兼职个税口径、净结款口径、账期锁）→ 写 `raise NotImplementedError("业务口径待确认：<具体问题>")` 并留 `# TODO(口径)` 注释，然后**告知用户**。
- 架构选项未定（Python 版本、JWT/Session）→ 按 `README.md` §7 的"建议"列执行，并在提交说明里标注"按建议默认值实现，待确认"。

---

## 7. 编码风格

- 中文注释，说明**为什么**而不是做了什么。
- service 函数单一职责，参数用显式关键字参数，不用 `**kwargs` 转发。
- 异常用平台统一异常（`kit/exceptions.py`），不要在各处 `raise Exception`。
- 时间统一用 `datetime`；账期字段按 `docs/04-建表SQL.sql` 用 `VARCHAR(16)`，值格式固定 `YYYY-MM`（如 `2026-11`）。
