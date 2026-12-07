/* 所有样例账号仅保存在当前标签页内。 */
const byId = id => document.getElementById(id)
const menus = { 平台管理员:['角色成员','账号管理'], 人力经办:['月度出勤','员工花名册'], 项目负责人:['排班','项目档案'], 财务经办:['回款记录','项目月度对账'] }
const users = [{name:'陈一',login:'demo01'},{name:'林二',login:'demo02'},{name:'周三',login:'demo03'}]
const selected = new Set(), assigned = new Set()
function show(id, title) {
  for (const item of ['home','access','task']) byId(item).hidden = item !== id
  byId('crumb').textContent = title || (id === 'home' ? '工作台' : '平台设置 / 角色成员')
  document.querySelectorAll('nav button').forEach(btn => { if(btn.dataset.to === id) btn.setAttribute('aria-current','page'); else btn.removeAttribute('aria-current') })
  byId('main').focus({preventScroll:true})
}
function home() {
  const job = byId('job').value
  document.querySelector('nav [data-to=access]').hidden = job !== '平台管理员'
  byId('tasks').replaceChildren(...menus[job].map(name => {
    const btn = document.createElement('button'), sub = document.createElement('small')
    sub.textContent = job; btn.append(sub,document.createTextNode(name))
    btn.onclick = () => { if(name === '角色成员') show('access'); else { byId('task-name').textContent = name; show('task',name) } }
    return btn
  }))
  show('home')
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
document.querySelectorAll('[data-to]').forEach(btn => btn.onclick = () => show(btn.dataset.to))
byId('job').onchange = () => { selected.clear(); byId('result').textContent=''; render(); home() }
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
render(); home()
