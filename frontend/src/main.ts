/** 应用入口，按需注册本轮使用的组件；不读取后端环境文件。 */
import { createApp } from 'vue'
import { Alert, Button, Checkbox, ConfigProvider, Drawer, Empty, Form, Input, InputNumber, Modal, Pagination, Popconfirm, Radio, Select, Space, Spin, Switch, Table, Tabs, Tag } from 'ant-design-vue'
import 'ant-design-vue/dist/reset.css'
import './assets/tokens.css'
import './assets/main.css'
import './assets/desktop.css'
import App from './App.vue'
import { router } from './platform/router'
import { tableScroll } from './shared/tableScroll'

const app = createApp(App)
for (const component of [Alert, Button, Checkbox, ConfigProvider, Drawer, Empty, Form, Input, InputNumber, Modal, Pagination, Popconfirm, Radio, Select, Space, Spin, Switch, Table, Tabs, Tag]) app.use(component)
app.directive('table-scroll', tableScroll)
app.use(router)
app.mount('#app')
