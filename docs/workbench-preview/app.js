/* 所有样例账号仅保存在当前标签页内。 */
const byId = id => document.getElementById(id)
// 名称沿用正式导航，同一组页面同时生成常用功能和所属岗位的侧栏。
const workspaces = {
  平台管理员: {name:'平台设置', groups:[
    ['账号与权限', [['roles','角色成员'], ['accounts','账号管理']]]
  ]},
  人力经办: {name:'人力资源', groups:[
    ['出勤与绩效', [['attendance','月度出勤']]],
    ['组织与人员', [['employees','员工花名册']]]
  ]},
  项目负责人: {name:'项目管理', groups:[
    ['排班与实播', [['shifts','排班']]],
    ['项目与团队', [['projects','项目档案']]]
  ]},
  财务经办: {name:'财务管理', groups:[
    ['结算与开票', [['income','结算收入台账'], ['invoices','开票台账']]],
    ['应收与回款', [['receivables','正式应收'], ['receipts','回款记录']]],
    ['收入与对账', [['reconciliation','项目月度对账']]]
  ]}
}
const users = [{name:'陈一',login:'demo01'},{name:'林二',login:'demo02'},{name:'周三',login:'demo03'}]
const selected = new Set(), assigned = new Set()

function expand(button, open) {
  button.setAttribute('aria-expanded', String(open))
  byId(button.getAttribute('aria-controls')).hidden = !open
}

function toggle(button) {
  expand(button, button.getAttribute('aria-expanded') === 'false')
}

function makeLink(page, name) {
  const link = document.createElement('a')
  link.href = '#' + page
  link.textContent = name
  link.dataset.page = page
  return link
}

function drawWorkspace() {
  const job = byId('job').value
  const workspace = workspaces[job]
  const sectionList = byId('nav-sections')
  const systemToggle = byId('system-toggle')
  systemToggle.textContent = workspace.name
  expand(systemToggle, false)
  sectionList.replaceChildren()
  byId('tasks').replaceChildren()
  for (const [group, entries] of workspace.groups) {
    const button = document.createElement('button')
    const links = document.createElement('div')
    links.id = 'group-' + entries[0][0]
    links.className = 'nav-links'
    button.type = 'button'
    button.className = 'disclosure section-toggle'
    button.textContent = group
    button.setAttribute('aria-controls', links.id)
    button.onclick = () => toggle(button)
    sectionList.append(button, links)
    expand(button, false)
    for (const [page, name] of entries) {
      links.append(makeLink(page, name))
      const card = makeLink(page, name)
      const role = document.createElement('small')
      role.textContent = job
      card.prepend(role)
      byId('tasks').append(card)
    }
  }
}

function followPage() {
  const page = location.hash.slice(1)
  if (page === 'main') return
  const links = Array.from(document.querySelectorAll('nav [data-page]'))
  // 浏览器前进、后退及刷新均按本次岗位的可见入口定位。
  const current = links.find(link => link.dataset.page === page) || links[0]
  for (const link of links) {
    if (link === current) link.setAttribute('aria-current', 'page')
    else link.removeAttribute('aria-current')
  }
  const view = current.dataset.page === 'roles' ? 'access' : current.dataset.page === 'home' ? 'home' : 'task'
  for (const section of ['home', 'access', 'task']) byId(section).hidden = section !== view
  const groupLinks = current.closest('.nav-links')
  if (groupLinks) {
    expand(byId('system-toggle'), true)
    expand(groupLinks.previousElementSibling, true)
  }
  byId('task-name').textContent = current.textContent
  byId('crumb').textContent = view === 'home' ? '工作台' : workspaces[byId('job').value].name + ' / ' + current.textContent
  byId('main').focus({preventScroll:true})
}
function render() {
  const term = byId('search').value.trim()
  const filtered = users.filter(user => (user.name + user.login).includes(term))
  byId('people').replaceChildren(...filtered.map(user => {
    const row = document.createElement('tr'), box = document.createElement('input')
    box.type = 'checkbox'; box.setAttribute('aria-label','选择' + user.name)
    box.checked = selected.has(user.login); box.disabled = assigned.has(user.login)
    box.onchange = () => { if(box.checked) selected.add(user.login); else selected.delete(user.login); count() }
    row.insertCell().append(box)
    row.insertCell().textContent = user.name + ' · ' + user.login
    row.insertCell().textContent = assigned.has(user.login) ? '已分配' : '待分配'
    return row
  }))
  byId('empty').hidden = Boolean(filtered.length); count()
}
function count() {
  byId('assign').disabled = !selected.size
  byId('assign').textContent = selected.size ? '添加 ' + selected.size + ' 位成员' : '添加成员'
}
byId('system-toggle').onclick = () => toggle(byId('system-toggle'))
document.querySelector('.skip').onclick = event => {
  event.preventDefault()
  byId('main').focus()
}
byId('job').onchange = () => {
  selected.clear()
  byId('result').textContent = ''
  render()
  drawWorkspace()
  location.hash = 'home'
  followPage()
}
window.addEventListener('hashchange', followPage)
byId('search').oninput = render
byId('reset').onclick = () => { byId('search').value = ''; render() }
byId('assign').onclick = () => {
  byId('confirm-text').textContent = '为 ' + users.filter(u => selected.has(u.login)).map(u => u.name).join('、') + ' 分配财务经办角色。'
  byId('confirm').returnValue = ''; byId('confirm').showModal()
}
byId('confirm').onclose = () => {
  if(byId('confirm').returnValue !== 'save') return
  byId('result').textContent = '已添加 ' + selected.size + ' 位成员。'
  selected.forEach(id => assigned.add(id)); selected.clear(); render()
}
render()
// 演示链接可直接打开相应模拟岗位，样例账号成员数据在刷新后重置。
const initialPage = location.hash.slice(1)
for (const [job, workspace] of Object.entries(workspaces)) {
  if (workspace.groups.some(([, entries]) => entries.some(([page]) => page === initialPage))) {
    byId('job').value = job
    break
  }
}
drawWorkspace()
followPage()
