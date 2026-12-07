/** 组件与页面共用本地 B 端设计令牌，Ant 主题算法使用解析后的真实颜色。 */
const css = getComputedStyle(document.documentElement)
const token = (name: string) => css.getPropertyValue(name).trim()

export const mbossTheme = {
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
    borderRadius: parseInt(token('--radius-lg'), 10),
    controlHeight: 36,
    fontFamily: token('--el-font-family'),
  },
  components: { Table: { cellPaddingBlock: 11, cellPaddingInline: 16 }, Modal: { borderRadiusLG: 20 } },
}
