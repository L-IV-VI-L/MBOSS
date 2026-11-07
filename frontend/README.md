# MBOSS 前端

此目录只存放前端工程。当前尚未初始化 Vue 工程。

所有模块遵守 [统一权限契约 v1](../docs/authorization-contract.md)。菜单、按钮和字段展示使用后端权限结果；隐藏字段不得先接收明文再在浏览器脱敏。前端不按角色名称自行推断权限，也不把本地缓存的权限作为服务端授权依据。

后续目录约定：

- src/platform/：布局、认证、路由、请求封装及通用组件。
- src/modules/hr/：HR 模块页面、接口封装、组件与路由声明。
- src/shared/：共享类型、常量和工具。
- src/assets/：由前端代码引用的图片、图标和样式。
- public/：需要原样复制的公开静态资源。
- dist/：构建产物，由构建生成，不提交 Git。

package.json、package-lock.json、Vite 和 TypeScript 配置均留在本目录。用户上传文件不放在 public/ 或 src/assets/。

前端环境变量使用 frontend/.env*；只有允许公开的配置才可注入浏览器。数据库密码、服务端密钥及加密密钥不得进入前端。根目录 .env 供后端及本地运维脚本读取。
