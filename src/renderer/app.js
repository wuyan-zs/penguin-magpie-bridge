const accountById = new Map();
let currentStatus = { accounts: [], models: [], proxyPort: 38765, proxyRunning: false };
let filterText = '';
let pendingConfirmation = null;
const $ = (selector, root = document) => root.querySelector(selector);
const $$ = (selector, root = document) => [...root.querySelectorAll(selector)];
let clientToken = $('meta[name="penguin-client"]')?.content || '';
const escapeHtml = (value) => String(value ?? '').replace(/[&<>"']/g, (char) => ({ '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;' })[char]);
const safeNumber = (value) => {
  const number = Number(value);
  return Number.isFinite(number) ? number : null;
};
const money = (value, currency = 'CNY') => {
  const number = safeNumber(value);
  return number === null ? '—' : new Intl.NumberFormat('zh-CN', { style: 'currency', currency, minimumFractionDigits: 2, maximumFractionDigits: 2 }).format(number);
};

async function api(path, { method = 'GET', body } = {}) {
  const response = await fetch(path, {
    method,
    headers: { 'X-Penguin-Client': clientToken, ...(body === undefined ? {} : { 'Content-Type': 'application/json' }) },
    body: body === undefined ? undefined : JSON.stringify(body),
    cache: 'no-store',
  });
  const result = await response.json().catch(() => ({}));
  if (!response.ok) throw new Error(result.error || `本地服务返回 HTTP ${response.status}。`);
  return result;
}

function initializeClientToken() {
  if (!/^[a-f0-9]{64}$/.test(clientToken)) {
    throw new Error('本地页面令牌无效，请重新打开管理页面。');
  }
}

function toast(message, type = 'info', timeout = 3800) {
  const node = document.createElement('div');
  node.className = `toast ${type}`;
  const icon = type === 'error' ? '!' : type === 'success' ? '✓' : 'i';
  node.innerHTML = `<span class="toast-icon">${icon}</span><span>${escapeHtml(message)}</span>`;
  $('#toast-region').append(node);
  setTimeout(() => node.remove(), timeout);
}

function withBusy(id, action) {
  const account = accountById.get(id);
  if (!account || account.busy) return;
  account.busy = true;
  renderAccounts();
  return Promise.resolve().then(action).catch((error) => toast(error.message || String(error), 'error', 5200)).finally(() => {
    account.busy = false;
    renderAccounts();
  });
}

function renderAccounts() {
  const accounts = currentStatus.accounts || [];
  accountById.clear();
  for (const account of accounts) accountById.set(account.id, account);
  const enabled = accounts.filter((account) => account.enabled);
  $('#stat-accounts').textContent = String(accounts.length);
  $('#stat-enabled').textContent = `${enabled.length} 个启用`;
  $('#account-count-label').textContent = accounts.length ? `${accounts.length} 个账号 · ${enabled.length} 个启用` : '等待添加账号';
  const generalSum = enabled.reduce((sum, account) => sum + (safeNumber(account.balance) ?? 0), 0);
  $('#stat-general').textContent = enabled.some((account) => account.balance !== null) ? money(generalSum) : '—';
  $('#stat-models').textContent = String((currentStatus.models || []).length);

  const body = $('#accounts-table-body');
  if (!accounts.length) {
    body.innerHTML = '<tr class="empty-row"><td colspan="5"><div class="empty-state"><span class="empty-icon">◈</span><strong>还没有添加账号</strong><span>填写 Penguin Go API Key 开始配置多账号桥接</span></div></td></tr>';
    return;
  }
  body.innerHTML = accounts.map((account) => {
    const letters = [...account.name].slice(0, 2).join('').toUpperCase();
    const modelError = account.models_error ? ' title="读取模型失败，请尝试刷新"' : '';
    const stateText = account.enabled ? '启用' : '已停用';
    const general = account.balance === null ? '<span class="muted">点击刷新读取</span>' : escapeHtml(money(account.balance, account.currency || 'CNY'));
    return `<tr class="account-row" data-id="${escapeHtml(account.id)}">
      <td><div class="account-main"><span class="account-avatar">${escapeHtml(letters || 'PG')}</span><span class="account-name"><strong>${escapeHtml(account.name)}</strong><small>${escapeHtml(stateText)} · Key 已保护</small></span></div></td>
      <td>${general}</td>
      <td${modelError}><span class="model-count-chip"><b>${(account.models || []).length}</b> 个</span></td>
      <td><span class="state-chip ${account.enabled ? 'connected' : 'disconnected'}"><i class="legend-dot ${account.enabled ? 'dot-green' : 'dot-slate'}"></i>${escapeHtml(stateText)}</span></td>
      <td><div class="row-actions"><button class="row-action" type="button" data-action="toggle" data-id="${escapeHtml(account.id)}" ${account.busy ? 'disabled' : ''}>${account.enabled ? '停用' : '启用'}</button><button class="row-action danger" type="button" data-action="remove" data-id="${escapeHtml(account.id)}" ${account.busy ? 'disabled' : ''}>移除</button></div></td>
    </tr>`;
  }).join('');
}

function renderModels() {
  const models = currentStatus.models || [];
  const filtered = models.filter((model) => model.toLowerCase().includes(filterText));
  $('#model-count').textContent = `${filtered.length} 个模型`;
  $('#model-grid').innerHTML = filtered.length ? filtered.map((model) => `<article class="model-card"><span class="model-card-icon">${escapeHtml(model.slice(0, 1).toUpperCase())}</span><span class="model-card-copy"><strong title="${escapeHtml(model)}">${escapeHtml(model)}</strong><span>Penguin Go · MMSP</span></span><button class="model-copy" type="button" data-copy-model="${escapeHtml(model)}" aria-label="复制模型 ID ${escapeHtml(model)}" title="复制模型 ID">⧉</button></article>`).join('') : `<div class="empty-card"><span class="empty-icon">◇</span><strong>${models.length ? '没有符合条件的模型' : '模型清单还为空'}</strong><span>${models.length ? '请尝试修改筛选词' : '添加账号后点击“读取模型与余额”'}</span></div>`;
}

function renderProxy() {
  const address = `http://127.0.0.1:${currentStatus.proxyPort || 38765}/v1`;
  $('#base-url').value = address;
  $('#footer-address').textContent = address;
  $('#proxy-port').value = String(currentStatus.proxyPort || 38765);
  const running = currentStatus.proxyRunning === true;
  $('#proxy-pill').classList.toggle('running', running);
  $('#proxy-pill').innerHTML = `<span></span>${running ? '正在运行' : '未运行'}`;
  $('#status-lamp').classList.toggle('running', running);
  $('#status-copy').textContent = running ? '代理正在运行 · 仅本机可访问' : '本地服务就绪';
  $('#proxy-indicator').className = `legend-dot ${running ? 'dot-green' : 'dot-slate'}`;
  $('#proxy-help').textContent = running ? `Magpie 可使用 ${address} 发送请求。` : '尚未启动。请先添加账号并读取模型清单。';
  const button = $('#proxy-toggle');
  button.textContent = running ? '停止代理' : '启动代理';
  button.classList.toggle('stop', running);
}

function renderAll() {
  renderAccounts();
  renderModels();
  renderProxy();
}

async function refreshStatus() {
  currentStatus = await api('/api/status');
  renderAll();
}

async function refreshAll() {
  const button = $('#refresh-all');
  button.disabled = true;
  button.textContent = '读取中…';
  try {
    const refreshed = await api('/api/accounts/refresh', { method: 'POST', body: {} });
    currentStatus.accounts = refreshed.accounts;
    currentStatus.models = refreshed.models;
    renderAll();
    toast(`已更新 ${refreshed.accounts.length} 个账号与 ${refreshed.models.length} 个模型。`, 'success');
  } catch (error) {
    await refreshStatus().catch(() => {});
    toast(error.message || String(error), 'error', 5200);
  } finally {
    button.disabled = false;
    button.innerHTML = '<span aria-hidden="true">⟳</span> 刷新数据';
  }
}

function showConfirm({ title, message, label, onConfirm }) {
  pendingConfirmation = onConfirm;
  $('#confirm-title').textContent = title;
  $('#confirm-message').textContent = message;
  $('#confirm-yes').textContent = label || '确定';
  $('#confirm-dialog').showModal();
}

async function runAccountAction(id, action) {
  const account = accountById.get(id);
  if (!account) return;
  if (action === 'toggle') return withBusy(id, async () => {
    await api(`/api/accounts/${encodeURIComponent(id)}`, { method: 'PATCH', body: { enabled: !account.enabled } });
    await refreshStatus();
  });
  if (action === 'remove') showConfirm({ title: `移除“${account.name}”？`, message: 'API Key 将从本机 DPAPI 加密配置中移除。', label: '移除账号', onConfirm: async () => {
    try {
      await api(`/api/accounts/${encodeURIComponent(id)}`, { method: 'DELETE' });
      currentStatus.accounts = currentStatus.accounts.filter((item) => item.id !== id);
      renderAll();
      toast('账号已移除。', 'success');
    } catch (error) { toast(error.message || String(error), 'error'); }
  } });
}

function wireTabs() {
  $$('.nav-tab').forEach((button, index, buttons) => {
    button.addEventListener('click', () => switchTab(button.dataset.tab));
    button.addEventListener('keydown', (event) => {
      if (!['ArrowLeft', 'ArrowRight', 'Home', 'End'].includes(event.key)) return;
      event.preventDefault();
      const next = event.key === 'Home' ? 0 : event.key === 'End' ? buttons.length - 1 : (index + (event.key === 'ArrowRight' ? 1 : -1) + buttons.length) % buttons.length;
      buttons[next].focus();
      switchTab(buttons[next].dataset.tab);
    });
  });
}

function switchTab(name) {
  $$('.nav-tab').forEach((tab) => {
    const selected = tab.dataset.tab === name;
    tab.classList.toggle('active', selected);
    tab.setAttribute('aria-selected', String(selected));
    tab.tabIndex = selected ? 0 : -1;
  });
  $$('[data-panel]').forEach((panel) => {
    const selected = panel.dataset.panel === name;
    panel.hidden = !selected;
    panel.classList.toggle('hidden', !selected);
  });
  if (name === 'models') renderModels();
  if (name === 'proxy') renderProxy();
}

$('#account-form').addEventListener('submit', async (event) => {
  event.preventDefault();
  const accountForm = event.currentTarget;
  const form = new FormData(accountForm);
  const name = String(form.get('name') || '').trim();
  const apiKey = String(form.get('apiKey') || '').trim();
  const button = $('.add-account-button', accountForm);
  if (!name || !apiKey) return toast('请填写账号名称和 Penguin Go API Key。', 'error');
  button.disabled = true;
  button.textContent = '验证中…';
  try {
    const saved = await api('/api/accounts', { method: 'POST', body: { name, apiKey } });
    accountForm.reset();
    currentStatus.accounts = saved.accounts;
    renderAll();
    toast(`“${name}”已验证并安全保存。`, 'success');
    await refreshStatus();
    await refreshAll();
  } catch (error) {
    toast(error.message || String(error), 'error', 5200);
  } finally {
    button.disabled = false;
    button.innerHTML = '<span aria-hidden="true">＋</span> 验证并添加';
  }
});

$('#accounts-table-body').addEventListener('click', (event) => {
  const button = event.target.closest('button[data-action]');
  if (button) void runAccountAction(button.dataset.id, button.dataset.action);
});

$('#model-grid').addEventListener('click', async (event) => {
  const button = event.target.closest('button[data-copy-model]');
  if (!button) return;
  await navigator.clipboard.writeText(button.dataset.copyModel);
  toast(`已复制模型 ID：${button.dataset.copyModel}`, 'success', 2200);
});

$('#model-filter').addEventListener('input', (event) => {
  filterText = event.target.value.trim().toLowerCase();
  renderModels();
});

$$('[data-copy]').forEach((button) => button.addEventListener('click', async () => {
  const input = document.getElementById(button.dataset.copy);
  await navigator.clipboard.writeText(input.value);
  toast('Base URL 已复制。', 'success', 2400);
}));

$('#proxy-toggle').addEventListener('click', async () => {
  const button = $('#proxy-toggle');
  const running = currentStatus.proxyRunning;
  const port = Number($('#proxy-port').value.trim());
  if (!running && (!Number.isInteger(port) || port < 1 || port > 65535)) return toast('端口必须是 1 到 65535 之间的整数。', 'error');
  if (!running && currentStatus.models.length === 0) return toast('请先添加账号并读取可用模型。', 'error');
  button.disabled = true;
  button.textContent = running ? '正在停止…' : '正在启动…';
  try {
    const result = await api(`/api/proxy/${running ? 'stop' : 'start'}`, { method: 'POST', body: running ? {} : { port } });
    currentStatus.proxyRunning = result.running;
    currentStatus.proxyPort = result.port || port || currentStatus.proxyPort;
    renderProxy();
    toast(result.running ? '本地代理已启动。Magpie 只需填写 Base URL。' : '本地代理已停止。', 'success');
  } catch (error) {
    toast(error.message || String(error), 'error', 5200);
    await refreshStatus().catch(() => {});
  } finally {
    button.disabled = false;
    renderProxy();
  }
});

$('#refresh-all').addEventListener('click', () => void refreshAll());
$('#refresh-accounts').addEventListener('click', () => void refreshAll());
$$('[data-refresh]').forEach((button) => button.addEventListener('click', () => void refreshAll()));

$('#confirm-dialog').addEventListener('close', async (event) => {
  if (event.target.returnValue !== 'ok' || !pendingConfirmation) return;
  const action = pendingConfirmation;
  pendingConfirmation = null;
  await action();
});

$('.reveal-key').addEventListener('click', () => {
  const field = $('#account-key');
  field.type = field.type === 'password' ? 'text' : 'password';
});

$('#open-data').addEventListener('click', () => void api('/api/open-directory', { method: 'POST' }).catch((error) => toast(error.message || String(error), 'error')));
$('#exit-app').addEventListener('click', async () => {
  if (!window.confirm('退出后台程序会同时停止本地代理。确定继续吗？')) return;
  try {
    await api('/api/app/exit', { method: 'POST' });
    toast('后台代理已退出，可以关闭此浏览器标签页。', 'success');
  } catch (error) { toast(error.message || String(error), 'error'); }
});

async function initialize() {
  initializeClientToken();
  const response = await fetch('/health', { headers: { 'X-Penguin-Client': clientToken }, cache: 'no-store' });
  const health = await response.json();
  if (!response.ok || !health.client || !/^[a-f0-9]{64}$/.test(health.client)) throw new Error('本地服务令牌无效。');
  if (clientToken !== health.client) throw new Error('本地页面令牌不匹配，请从系统托盘重新打开管理界面。');
  wireTabs();
  $('#status-copy').textContent = '正在连接本地服务…';
  await refreshStatus();
}

initialize().catch((error) => toast(`本地桥接服务无法连接：${error.message || error}`, 'error', 8000));
