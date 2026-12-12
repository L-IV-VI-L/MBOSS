/** 组件与页面共用本地 B 端设计令牌，Ant 主题算法使用解析后的真实颜色。 */
import { onBeforeUnmount, shallowRef } from 'vue'

const css = getComputedStyle(document.documentElement)
const token = (name: string) => css.getPropertyValue(name).trim()

function readTheme() {
  return {
    token: {
      colorPrimary: token('--el-color-primary'),
      colorSuccess: token('--el-color-success-text'),
      colorWarning: token('--el-color-warning-text'),
      colorError: token('--el-color-danger-text'),
      colorInfo: token('--el-color-info-text'),
      colorText: token('--el-text-color-primary'),
      colorTextSecondary: token('--el-text-color-regular'),
      colorBorder: token('--el-text-color-secondary'),
      colorBorderSecondary: token('--el-border-color'),
      colorBgLayout: token('--el-bg-color-page'),
      borderRadius: parseInt(token('--web-control-radius') || token('--radius-lg'), 10),
      controlHeight: 36,
      fontFamily: token('--el-font-family'),
    },
    components: { Table: { cellPaddingBlock: 11, cellPaddingInline: 16 }, Modal: { borderRadiusLG: 20 } },
  }
}

/** 弹窗挂在 body 下，跨桌面断点时也要与当前页面使用同一套组件颜色。 */
export function useWorkspaceTheme() {
  const theme = shallowRef(readTheme())
  const desktop = window.matchMedia('(min-width: 761px)')
  const refresh = () => { theme.value = readTheme() }
  desktop.addEventListener('change', refresh)
  onBeforeUnmount(() => desktop.removeEventListener('change', refresh))
  return theme
}
