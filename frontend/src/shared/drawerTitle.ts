import type { ObjectDirective } from 'vue'

/** Ant 抽屉通过传送节点挂载；在实际面板上绑定可朗读标题，含关闭按钮与正文。 */
function labelPanel(title: HTMLElement) {
  const panel = title.closest('.ant-drawer-content')
  if (!panel) return
  panel.setAttribute('role', 'dialog')
  panel.setAttribute('aria-modal', 'true')
  panel.setAttribute('aria-labelledby', title.id)
}
export const drawerTitle: ObjectDirective<HTMLElement> = { mounted: labelPanel, updated: labelPanel }
