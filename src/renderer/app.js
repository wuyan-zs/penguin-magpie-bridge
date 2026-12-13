const accountById = new Map();
let currentStatus = { accounts: [], models: [], proxyPort: 38765, proxyRunning: false, webSession: { sessions: [] } };
let filterText = '';
let pendingConfirmation = null;
let webSessionPoll = null;
let webSessionPollErrorNotified = false;
let webBatch = '';
let sessionRevision = 0;
let lastSessionMarkup = '';
let sessionPollInFlight = false;
const sessionActions = new Map();
const pendingLogins = new Set();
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
  }).catch(() => { throw new Error('无法连接本地服务，请确认程序正在运行。'); });
  const result = await response.json().catch(() => { throw new Error(`本地服务返回了无效响应（HTTP ${response.status}）。`); });
  if (!response.ok) throw new Error(result.error || `本地服务返回 HTTP ${response.status}。`);
  return result;
}

function initializeClientToken() {
  if (!/^[a-f0-9]{64}$/.test(clientToken)) {
    throw new Error('本地页面令牌无效，请重新打开管理页面。');
  }
}

function toast(message, type = 'info', timeout = 4500, node = document.createElement('div')) {
  node.className = `toast ${type}`;
  const icon = type === 'error' ? '!' : type === 'success' ? '✓' : 'i';
  node.innerHTML = `<span class="toast-icon" aria-hidden="true">${icon}</span><span>${escapeHtml(message)}</span>`;
  if (!node.isConnected) $('#toast-region').append(node);
  if (timeout) setTimeout(() => node.remove(), timeout);
  return node;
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
  $('#account-count-label').textContent = String(accounts.length);

  const body = $('#accounts-table-body');
  if (!accounts.length) {
    body.innerHTML = '<tr class="empty-row"><td colspan="5">尚无 API Key 账号</td></tr>';
    return;
  }
  body.innerHTML = accounts.map((account) => {
    const letters = [...account.name].slice(0, 2).join('').toUpperCase();
    const modelError = account.models_error ? ' title="读取模型失败，请尝试刷新"' : '';
    const stateText = account.enabled ? '启用' : '已停用';
    const general = account.balance === null ? '<span class="muted">点击刷新读取</span>' : escapeHtml(money(account.balance, account.currency || 'CNY'));
    return `<tr class="account-row" data-id="${escapeHtml(account.id)}">
      <td><div class="account-main"><span class="account-avatar">${escapeHtml(letters || 'PG')}</span><span class="account-name"><strong>${escapeHtml(account.name)}</strong><small>${escapeHtml(stateText)} · Key 已保护</small></span></div></td>
      <td${modelError}><span class="model-count-chip"><b>${(account.models || []).length}</b></span></td>
      <td class="table-money">${general}</td>
      <td><span class="state-chip ${account.enabled ? 'connected' : 'disconnected'}"><i class="legend-dot ${account.enabled ? 'dot-green' : 'dot-slate'}"></i>${escapeHtml(stateText)}</span></td>
      <td><div class="row-actions"><button class="row-action" type="button" data-action="toggle" data-id="${escapeHtml(account.id)}" ${account.busy ? 'disabled' : ''}>${account.enabled ? '停用' : '启用'}</button><button class="row-action danger" type="button" data-action="remove" data-id="${escapeHtml(account.id)}" ${account.busy ? 'disabled' : ''}>移除</button></div></td>
    </tr>`;
  }).join('');
}

function renderModels() {
  const sources = new Map();
  for (const account of (currentStatus.accounts || []).filter((item) => item.enabled)) {
    for (const model of account.models || []) {
      if (!sources.has(model)) sources.set(model, []);
      sources.get(model).push(account.name);
    }
  }
  const models = [...sources.keys()].sort((left, right) => left.localeCompare(right));
  const filtered = models.filter((model) => model.toLowerCase().includes(filterText));
  $('#model-count').textContent = `${filtered.length} 个模型`;
  const body = $('#models-table-body');
  if (!filtered.length) {
    body.innerHTML = `<tr class="empty-row"><td colspan="3">${models.length ? '没有匹配的模型' : '暂无可用模型'}</td></tr>`;
    return;
  }
  body.innerHTML = filtered.map((model) => `<tr><td><button class="model-id-button" type="button" data-copy-model="${escapeHtml(model)}" title="复制模型 ID">${escapeHtml(model)}</button></td><td><div class="model-sources">${sources.get(model).map((name) => `<span>${escapeHtml(name)}</span>`).join('')}</div></td><td><span class="model-available"><i></i>可用</span></td></tr>`).join('');
}

function renderProxy() {
  const address = `http://127.0.0.1:${currentStatus.proxyPort || 38765}/v1`;
  $('#base-url').value = address;
  $('#proxy-port').value = String(currentStatus.proxyPort || 38765);
  const running = currentStatus.proxyRunning === true;
  $('#proxy-port').disabled = running;
  $('#proxy-pill').classList.toggle('running', running);
  $('#proxy-pill').innerHTML = `<span></span>${running ? '已运行' : '未运行'}`;
  $('#status-lamp').classList.toggle('running', running);
  $('#status-copy').textContent = running ? '代理运行中' : '代理未运行';
  const button = $('#proxy-toggle');
  button.textContent = running ? '停止代理' : '启动代理';
  button.classList.toggle('stop', running);
}

function renderWebSessions() {
  const sessions = currentStatus.webSession?.sessions || [];
  const inlineBatch = sessions.length === 1 && sessions[0].connected;
  $('#web-batch-actions').hidden = inlineBatch;
  $('#web-sessions-refresh').disabled = Boolean(webBatch);
  $('#web-sessions-checkin').disabled = Boolean(webBatch);
  $('#web-sessions-refresh').textContent = webBatch === 'refresh' ? '检查中…' : '全部检查';
  $('#web-sessions-checkin').textContent = webBatch === 'checkin' ? '签到中…' : '一键签到';
  $('#web-session-count').textContent = `${sessions.length} 个网页登录账号`;
  const root = $('#web-session-list');
  if (!sessions.length) {
    root.innerHTML = '';
    lastSessionMarkup = '';
    return;
  }
  const markup = sessions.map((session) => {
    const state = session.state || 'not_connected';
    const connected = session.connected === true;
    const failed = ['expired', 'error'].includes(state);
    const loginPending = ['launching', 'waiting_login'].includes(state);
    const action = sessionActions.get(session.id);
    const checking = action === 'refresh' || state === 'checking';
    const signing = action === 'checkin' || session.checkin_busy;
    const disabled = action || session.checkin_busy ? 'disabled' : '';
    const stateText = checking ? '检查中' : connected ? '已连接' : failed ? (state === 'expired' ? '登录已过期' : '检查失败') : loginPending ? (state === 'waiting_login' ? '等待登录' : '正在打开') : '未连接';
    const checkin = session.checked_in_today === true ? '今日已签到' : session.checked_in_today === false ? '尚未签到' : '未知';
    const checkedAt = session.last_checked_at ? new Intl.DateTimeFormat('zh-CN', { hour: '2-digit', minute: '2-digit', second: '2-digit' }).format(new Date(session.last_checked_at * 1000)) : '—';
    if (!connected) {
      const controls = loginPending
        ? `<button class="button button-quiet" type="button" data-web-action="cancel" data-id="${escapeHtml(session.id)}" ${disabled}>取消</button>`
        : `<button class="button button-quiet" type="button" data-web-action="login" data-id="${escapeHtml(session.id)}" ${disabled}>${failed ? '重新登录' : '登录账号'}</button>`;
      return `<article class="web-session-pending" data-web-session-id="${escapeHtml(session.id)}"><span class="pending-dot ${failed ? 'error' : ''}"></span><strong>${escapeHtml(session.name || '网页登录')}</strong><span class="pending-message">${escapeHtml(session.message || stateText)}</span><div class="web-session-actions">${controls}<button class="button button-danger" type="button" data-web-action="remove" data-id="${escapeHtml(session.id)}" ${disabled}>移除</button></div></article>`;
    }
    const checkinControl = !inlineBatch && session.checked_in_today === false
      ? `<button class="button button-checkin" type="button" data-web-action="checkin" data-id="${escapeHtml(session.id)}" ${disabled || (checking ? 'disabled' : '')}>${signing ? '签到中…' : '立即签到'}</button>`
      : '';
    const batchControl = inlineBatch
      ? `<button class="button button-checkin" type="button" data-web-action="checkin-all" title="为所有可签到账号签到" ${disabled || (webBatch || checking ? 'disabled' : '')}>${signing ? '签到中…' : '一键签到'}</button>`
      : '';
    return `<article class="web-session-row" data-web-session-id="${escapeHtml(session.id)}">
      <div class="web-session-row-top"><div class="web-session-identity"><span class="web-session-avatar">${escapeHtml([...String(session.name || 'PG')].slice(0, 2).join('').toUpperCase())}</span><span><strong>${escapeHtml(session.name || 'Penguin Go')}</strong></span></div><span class="session-state connected"><i></i><span>${stateText}</span></span></div>
      <div class="web-session-details"><div><span>Gemini 专用额度</span><strong>${session.google_credit === null || session.google_credit === undefined ? '—' : escapeHtml(money(session.google_credit))}</strong></div><div><span>通用余额</span><strong>${session.general_balance === null || session.general_balance === undefined ? '—' : escapeHtml(money(session.general_balance))}</strong></div><div><span>今日签到</span><strong>${checkin}</strong></div><div><span>最近检查</span><strong>${checkedAt}</strong></div></div>
      <div class="web-session-row-footer"><div class="web-session-actions">${checkinControl}
        <button class="button button-outline" type="button" data-web-action="refresh" data-id="${escapeHtml(session.id)}" ${disabled || (checking ? 'disabled' : '')}>${checking ? '检查中…' : '检查'}</button>${batchControl}
        <button class="button button-quiet" type="button" data-web-action="login" data-id="${escapeHtml(session.id)}" ${disabled}>重新登录</button>
        <button class="button button-danger" type="button" data-web-action="remove" data-id="${escapeHtml(session.id)}" ${disabled}>移除</button></div></div>
    </article>`;
  }).join('');
  if (markup !== lastSessionMarkup) {
    root.innerHTML = markup;
    lastSessionMarkup = markup;
  }
}

function renderWebSession(session) {
  if (session) currentStatus.webSession = session;
  renderWebSessions();
}

function renderAll() {
  renderAccounts();
  renderModels();
  renderProxy();
  renderWebSession();
}

async function refreshStatus() {
  const revision = sessionRevision;
  const updated = await api('/api/status');
  if (revision !== sessionRevision) updated.webSession = currentStatus.webSession;
  currentStatus = updated;
  renderAll();
}

async function refreshAll() {
  const buttons = [$('#refresh-accounts'), ...$$('[data-refresh]')];
  if (buttons.some((button) => button.disabled)) return;
  if (!currentStatus.accounts.some((account) => account.enabled)) return toast('请先添加并启用 API Key 账号。', 'info');
  const labels = buttons.map((button) => button.textContent);
  for (const button of buttons) {
    button.disabled = true;
    button.textContent = '读取中…';
  }
  try {
    const refreshed = await api('/api/accounts/refresh', { method: 'POST', body: {} });
    currentStatus.accounts = refreshed.accounts;
    currentStatus.models = refreshed.models;
    renderAll();
    const enabled = refreshed.accounts.filter((account) => account.enabled);
    const failed = enabled.filter((account) => account.models_error || account.balance_error);
    if (failed.length) {
      const first = failed[0];
      toast(`${failed.length} 个账号刷新不完整。读取“${first.name}”的${first.models_error ? '模型' : '余额'}失败：${first.models_error || first.balance_error}`, 'error', 7000);
    } else {
      toast(`已更新 ${enabled.length} 个账号与 ${refreshed.models.length} 个模型。`, 'success');
    }
  } catch (error) {
    await refreshStatus().catch(() => {});
    toast(error.message || String(error), 'error', 5200);
  } finally {
    buttons.forEach((button, index) => {
      button.disabled = false;
      button.textContent = labels[index];
    });
  }
}

function showConfirm({ title, message, label, onConfirm }) {
  pendingConfirmation = onConfirm;
  $('#confirm-title').textContent = title;
  $('#confirm-message').textContent = message;
  $('#confirm-yes').textContent = label || '确定';
  $('#confirm-dialog').returnValue = 'cancel';
  $('#confirm-dialog').showModal();
}

async function runAccountAction(id, action) {
  const account = accountById.get(id);
  if (!account) return;
  if (action === 'toggle') return withBusy(id, async () => {
    const enabled = !account.enabled;
    const updated = await api(`/api/accounts/${encodeURIComponent(id)}`, { method: 'PATCH', body: { enabled } });
    Object.assign(account, updated);
    renderModels();
    toast(`账号“${account.name}”已${updated.enabled ? '启用' : '停用'}。`, 'success');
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
  const titles = { accounts: '账号管理', models: '模型清单', proxy: '本地代理' };
  $('#page-title').textContent = titles[name] || titles.accounts;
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
  if (!name || !apiKey) {
    (name ? $('#account-key') : $('#account-name')).focus();
    return toast('请填写账号名称和 Penguin Go API Key。', 'error');
  }
  if (!apiKey.startsWith('ep_')) return toast('Penguin Go API Key 应以 ep_ 开头。', 'error');
  button.disabled = true;
  button.textContent = '验证中…';
  try {
    const saved = await api('/api/accounts', { method: 'POST', body: { name, apiKey } });
    accountForm.reset();
    accountForm.hidden = true;
    $('#account-add-toggle').setAttribute('aria-expanded', 'false');
    currentStatus.accounts = saved.accounts;
    renderAll();
    toast(`“${name}”已验证并安全保存。`, 'success');
    await refreshAll();
  } catch (error) {
    toast(error.message || String(error), 'error', 5200);
  } finally {
    button.disabled = false;
    button.innerHTML = '<span aria-hidden="true">＋</span> 验证并添加';
  }
});

$('#account-add-toggle').addEventListener('click', () => {
  const form = $('#account-form');
  form.hidden = !form.hidden;
  $('#account-add-toggle').setAttribute('aria-expanded', String(!form.hidden));
  if (!form.hidden) $('#account-name').focus();
  toast(form.hidden ? '已收起添加表单。' : '可输入账号名称和 API Key。', 'info', 2200);
});

$('#accounts-table-body').addEventListener('click', (event) => {
  const button = event.target.closest('button[data-action]');
  if (button) void runAccountAction(button.dataset.id, button.dataset.action);
});

$('#models-table-body').addEventListener('click', async (event) => {
  const button = event.target.closest('button[data-copy-model]');
  if (!button) return;
  try {
    await navigator.clipboard.writeText(button.dataset.copyModel);
    toast(`已复制模型 ID：${button.dataset.copyModel}`, 'success', 2200);
  } catch (error) {
    toast('无法写入剪贴板，请手动复制模型 ID。', 'error');
  }
});

$('#model-filter').addEventListener('input', (event) => {
  filterText = event.target.value.trim().toLowerCase();
  renderModels();
});

$$('[data-copy]').forEach((button) => button.addEventListener('click', async () => {
  const input = document.getElementById(button.dataset.copy);
  try {
    await navigator.clipboard.writeText(input.value);
    toast('Base URL 已复制。', 'success', 2400);
  } catch (error) {
    toast('无法写入剪贴板，请手动复制 Base URL。', 'error');
  }
}));

$('#proxy-toggle').addEventListener('click', async () => {
  const button = $('#proxy-toggle');
  const running = currentStatus.proxyRunning;
  const port = Number($('#proxy-port').value.trim());
  if (!running && (!Number.isInteger(port) || port < 1 || port > 65535)) return toast('端口必须是 1 到 65535 之间的整数。', 'error');
  if (!running && !currentStatus.accounts.some((account) => account.enabled && account.models?.length)) return toast('请先添加账号并读取可用模型。', 'error');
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

$('#refresh-accounts').addEventListener('click', () => void refreshAll());
$$('[data-refresh]').forEach((button) => button.addEventListener('click', () => void refreshAll()));

function updateSession(previousId, updated) {
  const sessions = currentStatus.webSession.sessions;
  const index = sessions.findIndex((item) => item.id === previousId || item.id === updated?.id);
  if (index >= 0) sessions.splice(index, 1, ...(updated ? [updated] : []));
  else if (updated && previousId === null) sessions.push(updated);
  sessionRevision += 1;
}

async function performSessionAction(session, action) {
  if (sessionActions.has(session.id)) throw new Error('账号正在处理其他操作。');
  sessionActions.set(session.id, action);
  sessionRevision += 1;
  renderWebSessions();
  try {
    const route = action === 'remove' ? 'disconnect' : action;
    const body = { sessionId: session.id };
    if (action === 'refresh') body.wait = true;
    const result = await api(`/api/web-session/${route}`, { method: 'POST', body });
    if (action === 'remove' || action === 'cancel') pendingLogins.delete(session.login_attempt);
    if (action === 'remove') {
      updateSession(session.id, null);
      return result;
    }
    const updated = action === 'checkin' ? result.session : result;
    if (!updated?.id) throw new Error('服务尚未返回账号结果，请检查状态。');
    updateSession(session.id, updated);
    if (action === 'refresh' && (!updated.connected || updated.state !== 'connected')) {
      throw new Error(updated.message || '未能确认网页登录状态。');
    }
    if (action === 'checkin' && updated.checked_in_today !== true) {
      throw new Error('尚未确认签到结果，请检查账号状态。');
    }
    if (action === 'login') pendingLogins.add(updated.login_attempt);
    return result;
  } finally {
    sessionActions.delete(session.id);
    renderWebSessions();
  }
}

function availableForAction(session) {
  return session.connected && session.state === 'connected' && !session.checkin_busy && !sessionActions.has(session.id);
}

async function runWebBatch(action) {
  if (webBatch) return;
  const signing = action === 'checkin';
  const sessions = currentStatus.webSession.sessions;
  const candidates = sessions.filter((session) => availableForAction(session) && (!signing || session.checked_in_today === false));
  let already = signing ? sessions.filter((session) => session.connected && session.state === 'connected' && session.checked_in_today === true).length : 0;
  const skipped = sessions.length - candidates.length - already;
  if (!candidates.length) {
    if (already > 0 && !skipped) return toast(`${already} 个账号今日都已签到。`, 'success');
    if (!sessions.length) return toast('请先添加并登录网页账号。', 'info');
    const status = already ? `已签到 ${already} 个。` : '';
    return toast(`${status}暂无可${signing ? '签到' : '检查'}的账号，已跳过 ${skipped} 个。请检查登录或账号状态。`, 'info');
  }

  webBatch = action;
  const verb = signing ? '签到' : '检查';
  const notice = toast(`正在为 ${candidates.length} 个账号${verb}…`, 'info', 0);
  try {
    const results = await Promise.allSettled(candidates.map((session) => performSessionAction(session, action)));
    let succeeded = 0;
    const failures = [];
    results.forEach((result, index) => {
      if (result.status === 'rejected') {
        failures.push(`${candidates[index].name}：${result.reason?.message || '请求失败'}`);
      } else if (signing && result.value.already_checked_in) {
        already += 1;
      } else {
        succeeded += 1;
      }
    });
    const counts = [`${signing ? '新签到' : '成功'} ${succeeded} 个`];
    if (signing) counts.push(`已签到 ${already} 个`);
    if (skipped) counts.push(`跳过 ${skipped} 个`);
    if (failures.length) counts.push(`失败 ${failures.length} 个`);
    const detail = failures.slice(0, 2).join('；');
    toast(`${verb}完成，${counts.join('，')}。${detail}`, failures.length ? 'error' : 'success', failures.length ? 9000 : 5500, notice);
  } catch (error) {
    toast(`${verb}失败：${error.message}`, 'error', 6500, notice);
  } finally {
    webBatch = '';
    renderWebSessions();
  }
}

$('#web-sessions-refresh').addEventListener('click', () => void runWebBatch('refresh'));
$('#web-sessions-checkin').addEventListener('click', () => void runWebBatch('checkin'));

$('#web-session-add').addEventListener('click', async () => {
  const button = $('#web-session-add');
  button.disabled = true;
  const notice = toast('正在打开网页登录窗口…', 'info', 0);
  try {
    const session = await api('/api/web-session/login', { method: 'POST', body: {} });
    pendingLogins.add(session.login_attempt);
    updateSession(null, session);
    renderWebSessions();
    toast('请在登录窗口完成网页登录。', 'info', 4500, notice);
  } catch (error) {
    toast(`打开登录窗口失败：${error.message}`, 'error', 6500, notice);
  } finally {
    button.disabled = false;
  }
});

$('#web-session-list').addEventListener('click', async (event) => {
  const button = event.target.closest('[data-web-action]');
  if (!button || button.disabled) return;
  const action = button.dataset.webAction;
  if (action === 'checkin-all') return runWebBatch('checkin');
  const session = currentStatus.webSession.sessions.find((item) => item.id === button.dataset.id);
  if (!session) return toast('这个账号已不在列表中，请刷新后重试。', 'error');
  const verb = { refresh: '检查', checkin: '签到', login: '登录', cancel: '取消登录', remove: '移除' }[action];
  const notice = toast(`正在${verb}“${session.name}”…`, 'info', 0);
  try {
    const result = await performSessionAction(session, action);
    const messages = {
      refresh: `“${session.name}”检查完成，余额与签到状态已更新。`,
      checkin: result.already_checked_in ? '这个账号今日已签到。' : '签到成功，余额已更新。',
      login: '请在登录窗口完成网页登录。',
      cancel: '已取消网页登录。',
      remove: `已移除“${session.name}”。`,
    };
    toast(messages[action], action === 'login' ? 'info' : 'success', 5000, notice);
  } catch (error) {
    toast(`${verb}失败：${error.message}`, 'error', 7000, notice);
  }
});

async function refreshWebSessions() {
  const revision = sessionRevision;
  const updated = await api('/api/web-session');
  if (revision !== sessionRevision) return;
  currentStatus.webSession = updated;
  for (const session of updated.sessions) {
    if (!pendingLogins.has(session.login_attempt) || ['launching', 'waiting_login', 'checking'].includes(session.state)) continue;
    pendingLogins.delete(session.login_attempt);
    if (session.connected) toast(`“${session.name}”登录成功。`, 'success');
    else toast(`网页登录失败：${session.message || '请重新登录。'}`, 'error', 6500);
  }
  renderWebSessions();
}

$('#confirm-dialog').addEventListener('close', async (event) => {
  const action = pendingConfirmation;
  pendingConfirmation = null;
  if (!action) return;
  if (event.target.returnValue !== 'ok') return toast('已取消移除账号。', 'info', 2500);
  await action();
});

$('.reveal-key').addEventListener('click', () => {
  const field = $('#account-key');
  field.type = field.type === 'password' ? 'text' : 'password';
  toast(field.type === 'password' ? '已隐藏 API Key。' : '已显示 API Key。', 'info', 2200);
});

$('#open-data').addEventListener('click', async () => {
  try {
    await api('/api/open-directory', { method: 'POST' });
    toast('已打开程序目录。', 'success');
  } catch (error) { toast(error.message || String(error), 'error'); }
});
$('#exit-app').addEventListener('click', async () => {
  if (!window.confirm('退出后台程序会同时停止本地代理。确定继续吗？')) return toast('已取消退出。', 'info', 2500);
  try {
    await api('/api/app/exit', { method: 'POST' });
    clearInterval(webSessionPoll);
    webSessionPoll = null;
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
  if (webSessionPoll) clearInterval(webSessionPoll);
  webSessionPoll = setInterval(async () => {
    if (sessionPollInFlight) return;
    sessionPollInFlight = true;
    try {
      await refreshWebSessions();
      webSessionPollErrorNotified = false;
    } catch (error) {
      if (webSessionPoll && !webSessionPollErrorNotified) toast(error.message || '无法读取网页登录状态。', 'error', 6500);
      webSessionPollErrorNotified = true;
    } finally {
      sessionPollInFlight = false;
    }
  }, 1500);
}

initialize().catch((error) => toast(`本地桥接服务无法连接：${error.message || error}`, 'error', 8000));
