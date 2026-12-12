/** 项目管理及 HR 的隔离业务预览入口。 */
import { createApp } from 'vue'
import {
  Alert, Button, Checkbox, ConfigProvider, Descriptions, Drawer, Empty, Form, Input, InputNumber,
  Modal, Pagination, Popconfirm, Radio, Select, Space, Spin, Steps, Table, Tabs, Tag,
} from 'ant-design-vue'
import 'ant-design-vue/dist/reset.css'
import '../assets/tokens.css'
import '../assets/main.css'
import '../assets/desktop.css'
import PreviewApp from './PreviewApp.vue'

const app = createApp(PreviewApp)
for (const component of [
  Alert, Button, Checkbox, ConfigProvider, Descriptions, Drawer, Empty, Form, Input, InputNumber,
  Modal, Pagination, Popconfirm, Radio, Select, Space, Spin, Steps, Table, Tabs, Tag,
]) app.use(component)
app.mount('#app')
