// 离线样例中的原单及试算均使用整数分，仅在显示时转换为元。
const projectNames = ['甲项目', '乙项目'];
const sampleDocuments = [
  ['甲项目', '2026-10-05', '结款', 1000000],
  ['甲项目', '2026-10-05', '应收', 1000000],
  ['甲项目', '2026-10-06', '到账', 800000],
  ['甲项目', '2026-10-07', '核销', 600000],
  ['甲项目', '2026-10-08', '发票', 600000],
  ['乙项目', '2026-10-10', '结款', 500000],
  ['乙项目', '2026-10-10', '应收', 500000],
  ['乙项目', '2026-10-12', '发票', 500000],
  ['甲项目', '2026-11-01', '发票', 400000],
  ['甲项目', '2026-11-02', '到账', 200000],
  ['甲项目', '2026-11-03', '核销', 400000],
  ['乙项目', '2026-11-05', '到账', 500000],
  ['乙项目', '2026-11-06', '核销', 500000],
].map(([project, date, type, cents]) => ({ project, date, type, cents }));

const laborForm = document.getElementById('labor');
const financeFilter = document.getElementById('filter');
const navigationButtons = document.querySelectorAll('nav button');
let activeMode = 'labor';

function formatAmount(cents) {
  return (cents / 100).toLocaleString('zh-CN', {
    minimumFractionDigits: 2,
    maximumFractionDigits: 2,
  });
}

function calculateAllocation() {
  const controlCents = Math.round(Number(laborForm.elements.control.value) * 100);
  const contentCents = Math.round(Number(laborForm.elements.content.value) * 100);
  const result = document.getElementById('result');

  if (controlCents + contentCents !== 800000) {
    result.textContent = '请调整两岗金额，普通人工须合计 8,000.00 元。';
    return;
  }

  // 场控人工在两个项目均分，单出的 1 分归甲。内容人工归乙，提成各归原项目。
  const firstControlShare = Math.ceil(controlCents / 2);
  const firstProjectCents = 120000 + firstControlShare;
  const secondProjectCents = 80000 + controlCents - firstControlShare + contentCents;
  result.textContent = `甲项目 ${formatAmount(firstProjectCents)} 元　乙项目 ${formatAmount(secondProjectCents)} 元　合计 10,000.00 元`;
}

function sumDocuments(documents, type) {
  return documents
    .filter((record) => record.type === type)
    .reduce((total, record) => total + record.cents, 0);
}

function openSourceDocuments(records, allowedTypes) {
  const lines = records
    .filter((record) => allowedTypes.includes(record.type))
    .map(({ project, date, type, cents }) => {
      const paragraph = document.createElement('p');
      paragraph.textContent = `${project} · ${date} · ${type}　${formatAmount(cents)} 元`;
      return paragraph;
    });
  document.getElementById('lines').replaceChildren(...lines);
  document.getElementById('source').showModal();
}

function renderFinance() {
  const month = financeFilter.elements.month.value;
  const selectedProject = financeFilter.elements.project.value;
  const visibleProjects = projectNames.filter((project) =>
    selectedProject === '全部项目' || selectedProject === project
  );
  const showIncome = activeMode === 'income';
  const labels = showIncome
    ? ['结款收入', '净开票', '收入减净开票']
    : ['期间到账', '期间核销', '月底未核销到账', '月底应收余额'];
  const totals = labels.map(() => 0);

  const columnHeaders = labels.map((label) => `<th class="num">${label}（元）</th>`);
  document.getElementById('cols').innerHTML =
    `<tr><th>项目</th>${columnHeaders.join('')}<th>原单</th></tr>`;
  const projectRows = document.getElementById('records');
  projectRows.replaceChildren();

  for (const project of visibleProjects) {
    // 发生额只看所选月份；月底余额累计至该月的最后一天。
    const recordsToMonthEnd = sampleDocuments.filter((record) =>
      record.project === project && record.date.slice(0, 7) <= month
    );
    const monthlyRecords = recordsToMonthEnd.filter((record) => record.date.startsWith(month));
    let amounts;
    if (showIncome) {
      const income = sumDocuments(monthlyRecords, '结款');
      const invoiced = sumDocuments(monthlyRecords, '发票');
      amounts = [income, invoiced, income - invoiced];
    } else {
      const appliedToMonthEnd = sumDocuments(recordsToMonthEnd, '核销');
      amounts = [
        sumDocuments(monthlyRecords, '到账'),
        sumDocuments(monthlyRecords, '核销'),
        sumDocuments(recordsToMonthEnd, '到账') - appliedToMonthEnd,
        sumDocuments(recordsToMonthEnd, '应收') - appliedToMonthEnd,
      ];
    }

    amounts.forEach((amount, index) => {
      totals[index] += amount;
    });
    const amountCells = amounts.map((amount) => `<td class="num">${formatAmount(amount)}</td>`);
    const row = document.createElement('tr');
    row.innerHTML = `<td>${project}</td>${amountCells.join('')}<td><button>查看原单</button></td>`;
    row.querySelector('button').onclick = () => {
      if (showIncome) {
        openSourceDocuments(monthlyRecords, ['结款', '发票']);
      } else {
        openSourceDocuments(recordsToMonthEnd, ['应收', '到账', '核销']);
      }
    };
    projectRows.append(row);
  }

  document.getElementById('kpis').innerHTML = labels.map((label, index) =>
    `<article>${label}（元）<b>${formatAmount(totals[index])}</b></article>`
  ).join('');
}

// 各行保存一个实际承担额，跨项目付款以两个份额入表。待归属原额保留在成本合计之外。
const costs = [
  ['2022-03', '甲项目', '人工', 60000, '三月人工分摊更正版'],
  ['2022-03', '乙项目', '人工', 60000, '三月人工分摊更正版'],
  ['2022-03', '甲项目', '直接成本', 8000, '甲项目直接费用'],
  ['2022-03', '甲项目', '共享费用', 3000, '三月共享付款 60 元 · 甲项目份额'],
  ['2022-03', '乙项目', '共享费用', 3000, '三月共享付款 60 元 · 乙项目份额'],
  ['2022-03', '', '公司承担', 4000, '三月公司承担费用'],
  ['2022-04', '甲项目', '人工', 40000, '四月人工分摊'],
  ['2022-04', '乙项目', '人工', 70000, '四月人工分摊'],
  ['2022-04', '乙项目', '直接成本', 5000, '乙项目直接费用'],
  ['2022-04', '甲项目', '共享费用', 4500, '四月共享付款 90 元 · 甲项目份额'],
  ['2022-04', '乙项目', '共享费用', 4500, '四月共享付款 90 元 · 乙项目份额'],
  ['2022-04', '', '公司承担', 3000, '四月公司承担费用'],
  ['2022-04', '', '待归属', 700, '四月待归属原额'],
].map(([period, project, type, cents, label]) => ({period, project, type, cents, label}));
const costFilter = document.getElementById('cost-filter');

function renderCosts() {
  const {period, project} = costFilter.elements;
  const rows = costs.filter(row => (!period.value || row.period === period.value) &&
    (!project.value || row.project === project.value));
  const known = rows.filter(row => row.type !== '待归属').reduce((sum, row) => sum + row.cents, 0);
  const cards = [['已核对成本', known]];
  if (!project.value) {
    cards.push(['公司承担', sumDocuments(rows, '公司承担')], ['待归属', sumDocuments(rows, '待归属')]);
  }
  document.getElementById('cost-totals').replaceChildren(...cards.map(([label, amount]) => {
    const card = document.createElement('article');
    card.textContent = label + '（元）';
    const figure = document.createElement('b');
    figure.textContent = formatAmount(amount);
    card.append(figure);
    return card;
  }));
  const table = document.getElementById('cost-projects');
  table.replaceChildren();
  for (const name of project.value ? [project.value] : projectNames) {
    const records = rows.filter(row => row.project === name);
    const amounts = ['人工','直接成本','共享费用'].map(label => sumDocuments(records, label));
    const row = table.insertRow();
    row.insertCell().textContent = name;
    for (const value of [...amounts, amounts.reduce((sum, current) => sum + current, 0)]) {
      const cell = row.insertCell();
      cell.className = 'num';
      cell.textContent = formatAmount(value);
    }
    const button = document.createElement('button');
    button.textContent = '查看来源';
    button.onclick = () => {
      document.getElementById('lines').replaceChildren(...records.map(source => {
        const line = document.createElement('p');
        line.textContent = source.period + ' · ' + source.label + '　' + formatAmount(source.cents) + ' 元';
        return line;
      }));
      document.getElementById('source').showModal();
    };
    row.insertCell().append(button);
  }
}

function selectMode(button) {
  activeMode = button.dataset.mode;
  navigationButtons.forEach((item) => item.removeAttribute('aria-current'));
  button.setAttribute('aria-current', 'page');
  document.querySelector('h1').textContent = button.textContent;
  document.getElementById('allocation').hidden = activeMode !== 'labor';
  document.getElementById('finance').hidden = activeMode !== 'income' && activeMode !== 'cash';
  document.getElementById('cost').hidden = activeMode !== 'cost';

  if (activeMode === 'labor') {
    calculateAllocation();
  } else if (activeMode === 'cost') {
    renderCosts();
  } else {
    renderFinance();
  }
}

navigationButtons.forEach((button) => {
  button.onclick = () => selectMode(button);
});
laborForm.onsubmit = (event) => {
  event.preventDefault();
  calculateAllocation();
};
financeFilter.onsubmit = (event) => {
  event.preventDefault();
  renderFinance();
};
costFilter.onsubmit = (event) => {
  event.preventDefault();
  renderCosts();
};
navigationButtons[0].click();
