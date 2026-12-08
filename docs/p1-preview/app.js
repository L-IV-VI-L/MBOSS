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

function selectMode(button) {
  activeMode = button.dataset.mode;
  navigationButtons.forEach((item) => item.removeAttribute('aria-current'));
  button.setAttribute('aria-current', 'page');
  document.querySelector('h1').textContent = button.textContent;
  document.getElementById('allocation').hidden = activeMode !== 'labor';
  document.getElementById('finance').hidden = activeMode === 'labor';

  if (activeMode === 'labor') {
    calculateAllocation();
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
navigationButtons[0].click();
