/** 项目管理及 HR 的隔离业务预览入口。 */
import { createApp } from 'vue'
import {
  Alert, Button, Card, Checkbox, ConfigProvider, Descriptions, Divider, Drawer, Empty, Form, Input, InputNumber,
  Modal, Popconfirm, Radio, Select, Space, Spin, Steps, Table, Tabs, Tag, Tooltip,
} from 'ant-design-vue'
import 'ant-design-vue/dist/reset.css'
import '../assets/main.css'
import PreviewApp from './PreviewApp.vue'

const app = createApp(PreviewApp)
for (const component of [
  Alert, Button, Card, Checkbox, ConfigProvider, Descriptions, Divider, Drawer, Empty, Form, Input, InputNumber,
  Modal, Popconfirm, Radio, Select, Space, Spin, Steps, Table, Tabs, Tag, Tooltip,
]) app.use(component)
app.mount('#app')
