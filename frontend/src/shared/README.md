# 共享类型与界面图标

[tableScroll.ts](tableScroll.ts) 为工作台的横向表格附加可访问名称和键盘焦点，供桌面和窄屏报表共用。

[money.ts](money.ts) 将分摊表单的十进制金额转换为整数分，用于项目人工与共享费用的精确加总和显示。

[decimal.ts](decimal.ts) 将金额、比率等展示值四舍五入到两位小数，保留空值和脱敏标记。录入、核算与排名使用原值。

[mobile.ts](mobile.ts) 为员工手机号开户、花名册入职和编辑表单提供同一套手机号格式检查。

[types.ts](types.ts) 描述后端已发布的最小身份、分页、菜单和控制面配置结构；金额将按后端 Decimal 字符串处理。类型不包含密码哈希、认证版本、数据库配置或未经授权的业务模型。

字段名称与 [API 规范](../../../docs/api-conventions.md) 保持一致；TypeScript 类型不能替代后端输入校验和权限服务。

DelegatedRole、DelegatedMember 的业务字段可省略，表示后端未授予查看；不得用默认值回写隐藏字段。能力字段只用于交互，写入仍由后端重查。

DictionaryRecord 与 AuditRecord 同样以可选字段表示裁剪；审计类型不包含原始 detail、关联身份或请求标识。时间按服务端 ISO 表达传输，前端共用 [dateTime.ts](dateTime.ts) 将带时区的绝对时间按北京时间显示到秒。

PrivateFileRecord 仅含获准元信息和 can_download/can_revoke 提示，不含存储键、摘要、归属或文件内容；download 动作独立决定下载名及内容可读性。

[UiIcon.vue](UiIcon.vue) 提供统一的本地 SVG 线性图标，不增加图标依赖。图标为装饰内容，按钮或链接仍须提供可见文字或可访问名称。
