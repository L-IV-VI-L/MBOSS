import type { ObjectDirective } from 'vue'

// 将焦点放在 Ant 实际横向滚动的容器，方向键使用浏览器原生滚动；Tab 可继续到达行操作。
function labelScrollRegion(element:HTMLElement,name:string) {
  const region=element.querySelector<HTMLElement>('.ant-table-content')
  if(!region) return
  region.tabIndex=0
  region.setAttribute('role','region')
  region.setAttribute('aria-label',name)
}
export const tableScroll:ObjectDirective<HTMLElement,string>={
  mounted:(element,binding)=>labelScrollRegion(element,binding.value),
  updated:(element,binding)=>labelScrollRegion(element,binding.value),
}
