# 前端静态样式

[tokens.css](tokens.css) 集中管理基础变量和桌面分色。[desktop.css](desktop.css) 管理桌面通用控件、登录、提示、按钮及挂载在页面外层的浮层。

[main.css](main.css) 定义登录页、工作台、表格及窄屏布局，依赖 Ant Design Vue 的组件基础样式。不使用外部字体、追踪资源或用户上传文件；本目录文件会进入公开构建产物，不得放入凭证。

样式规则及尺寸统一维护于[UI 设计规范](../../../docs/ui-design-spec.md)，本目录不另立色值或布局标准。组件颜色在 App.vue 的 ConfigProvider 中同步配置；调整颜色时同时核对正文与控件对比度。
