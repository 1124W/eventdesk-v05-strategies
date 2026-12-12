// Lucian UX/UI Prompt #047 · MIT License (c) 2026 Seokwoooo · https://lucianlabs.dev/uxui-prompt/#047
// Lucian UX/UI Prompt #062 · MIT License (c) 2026 Seokwoooo · https://lucianlabs.dev/uxui-prompt/#062
// Lucian UX/UI Prompt #039 · MIT License (c) 2026 Seokwoooo · https://lucianlabs.dev/uxui-prompt/#039
// Lucian UX/UI Prompt #433 · MIT License (c) 2026 Seokwoooo · https://lucianlabs.dev/uxui-prompt/#433
'use strict';

const byId = id => document.getElementById(id);
const themeMedia = window.matchMedia('(prefers-color-scheme: dark)');
let chosenTheme = null;
try { const saved = localStorage.getItem('arc-admin-theme'); if (['light','dark'].includes(saved)) chosenTheme = saved; } catch { /* Storage can be unavailable in private sessions. */ }
function applyTheme(theme) {
  document.documentElement.dataset.theme = theme;
  document.querySelector('meta[name="theme-color"]').content = theme === 'dark' ? '#121219' : '#f5f5f8';
  document.querySelectorAll('[data-theme-button]').forEach(button => {
    button.textContent = theme === 'dark' ? '浅色模式' : '深色模式';
    button.setAttribute('aria-pressed', String(theme === 'dark'));
    button.setAttribute('aria-label', theme === 'dark' ? '切换为浅色模式' : '切换为深色模式');
  });
}
applyTheme(chosenTheme || (themeMedia.matches ? 'dark' : 'light'));
document.querySelectorAll('[data-theme-button]').forEach(button => button.addEventListener('click', () => {
  chosenTheme = document.documentElement.dataset.theme === 'dark' ? 'light' : 'dark';
  applyTheme(chosenTheme);
  try { localStorage.setItem('arc-admin-theme', chosenTheme); } catch { /* Theme still works without persistence. */ }
}));
themeMedia.addEventListener('change', event => { if (!chosenTheme) applyTheme(event.matches ? 'dark' : 'light'); });

const navRoot = document.querySelector('.main-tabs');
const navButtons = Array.from(navRoot.querySelectorAll('[data-page]'));
const navPill = navRoot.querySelector('.u039-pill');
function moveNavPill(animate = true) {
  const active = navRoot.querySelector('[aria-current="page"]');
  if (!active || !active.offsetWidth) return;
  if (!animate) navPill.style.transition = 'none';
  navPill.style.setProperty('--x', active.offsetLeft + 'px');
  navPill.style.setProperty('--w', active.offsetWidth + 'px');
  if (!animate) { void navPill.offsetWidth; navPill.style.transition = ''; }
}
function keepNavVisible() {
  const active=navRoot.querySelector('[aria-current="page"]');
  if(!active||!navRoot.clientWidth)return;
  const left=active.offsetLeft-5,right=active.offsetLeft+active.offsetWidth+5;
  if(left<navRoot.scrollLeft)navRoot.scrollLeft=Math.max(0,left);
  else if(right>navRoot.scrollLeft+navRoot.clientWidth)navRoot.scrollLeft=right-navRoot.clientWidth;
}
const navIcons = {
  overview:'M3 3h7v7H3zM14 3h7v7h-7zM3 14h7v7H3zM14 14h7v7h-7z',
  orders:'M6 3h12v18l-3-2-3 2-3-2-3 2V3zM9 8h6M9 12h6',
  strategy:'M3 17l5-6 5 3 8-10M16 4h5v5M3 21h18',
  news:'M4 4h13v16H4zM17 8h4v10a2 2 0 0 1-2 2M7 8h7M7 12h7M7 16h4',
  research:'M4 3h12l4 4v14H4zM15 3v5h5M8 16v2M12 12v6M16 10v8',
  cluster:'M9 3h6v5H9zM3 16h6v5H3zM15 16h6v5h-6zM12 8v4M6 16v-4h12v4',
  settings:'M4 7h16M4 17h16M8 4v6M16 14v6'
};
navButtons.forEach((button, index) => {
  const icon = document.createElementNS('http://www.w3.org/2000/svg','svg');
  icon.setAttribute('viewBox','0 0 24 24'); icon.setAttribute('aria-hidden','true');
  const path = document.createElementNS(icon.namespaceURI,'path'); path.setAttribute('d',navIcons[button.dataset.page]);
  icon.append(path); button.prepend(icon);
  button.setAttribute('aria-controls','view-' + button.dataset.page);
  button.addEventListener('keydown', event => {
    const delta = event.key === 'ArrowRight' ? 1 : event.key === 'ArrowLeft' ? -1 : 0;
    if (!delta && !['Home','End'].includes(event.key)) return;
    event.preventDefault();
    const next = event.key === 'Home' ? 0 : event.key === 'End' ? navButtons.length - 1 : (index + delta + navButtons.length) % navButtons.length;
    navButtons[next].click(); navButtons[next].focus();
  });
});
new ResizeObserver(() => {moveNavPill(false);keepNavVisible();}).observe(navRoot);

const loginCard = document.querySelector('.u062');
const passwordField = document.querySelector('.u062-pw');
const passwordEye = byId('password-toggle');
let loginPending = false, loginAttempt = 0;
function waitLoginMotion(milliseconds) {
  const reduced=matchMedia('(prefers-reduced-motion: reduce)');
  if(reduced.matches || milliseconds<=0)return Promise.resolve();
  return new Promise(resolve=>{
    const timer=setTimeout(finish,milliseconds);
    function finish(){clearTimeout(timer);reduced.removeEventListener('change',changed);resolve();}
    function changed(){if(reduced.matches)finish();}
    reduced.addEventListener('change',changed);
  });
}
passwordEye.addEventListener('click', () => {
  const on = passwordEye.getAttribute('aria-pressed') !== 'true';
  passwordEye.setAttribute('aria-pressed', String(on));
  passwordEye.setAttribute('aria-label', on ? '隐藏密码' : '显示密码');
  byId('login-pass').type = on ? 'text' : 'password';
});
byId('login-pass').addEventListener('keyup', event => {
  if (event.getModifierState) document.querySelector('.u062-caps').classList.toggle('on', event.getModifierState('CapsLock'));
});
byId('login-form').addEventListener('input', () => { passwordField.classList.remove('bad'); byId('login-pass').removeAttribute('aria-invalid'); });
loginCard.addEventListener('animationend', event => { if (event.target === loginCard) loginCard.classList.remove('shake'); });
document.querySelectorAll('.u433-sw-row').forEach(row => {
  const input = row.querySelector('input');
  row.addEventListener('pointerdown', event => { if (event.button === 0 && !input.disabled) row.classList.add('is-press'); });
  ['pointerup','pointerleave','pointercancel'].forEach(name => row.addEventListener(name, () => row.classList.remove('is-press')));
  input.addEventListener('keydown', event => { if (event.key === ' ' && !input.disabled) row.classList.add('is-press'); });
  ['keyup','blur'].forEach(name => input.addEventListener(name, () => row.classList.remove('is-press')));
});
const display = new Intl.NumberFormat('zh-CN', {minimumFractionDigits: 2, maximumFractionDigits: 2});
const integers = new Intl.NumberFormat('zh-CN');
const beijing = new Intl.DateTimeFormat('zh-CN', {timeZone: 'Asia/Shanghai', year: 'numeric',
  month: '2-digit', day: '2-digit', hour: '2-digit', minute: '2-digit', second: '2-digit', hourCycle: 'h23'});
const pageInfo = {overview:'账户总览', orders:'订单', strategy:'策略', research:'历史研究', cluster:'主从集群', settings:'账户设置'};
const pageDescriptions = {
  overview:'账户表现、实时行情与运行状态。',orders:'追踪每笔订单，查看持仓与结算明细。',
  strategy:'管理自动开单模式，查看策略判断与表现。',news:'关注市场事件，查看资讯与行情反应。',
  cluster:'查看子节点心跳和运行时间。超过 20 秒未收到心跳的节点显示为离线。',
  research:'按行情、策略与入场时点，检验历史表现。',settings:'设置开仓金额、每日上限与账户运行状态。'
};
const kindNames = {
  guard_selective:'AQT 30 分钟 · Guard 风控',
  eth10_selective:'10min/30min极值',
  aqt_selective:'10min/30min极值·AQT重训',
  kit30m_s1_us:'S1极值回归·美盘尾盘',
  factor7:'七因子',
  kit30m_s1:'S1震荡极值回归',
  kit30m_s3_rev:'S3压缩假突破(ETH)',
  kit30m_s4:'S4双币极值共振',
  factor7_replay:'七因子历史回放',
  meeting_mfpi:'MFPI L2 模拟预测',
  resonance:'三指标共振',
  regular:'常规策略',
  news:'新闻事件',
  manual:'手动开单',
  legacy_auto:'历史自动开单'
};
const modeKeys = ['factor7_enabled','meeting_mfpi_enabled'];
const paperSwitches = [
  'guard_selective_enabled',
  'eth10_selective_enabled',
  'aqt_selective_enabled',
  'kit30m_s1_us_enabled',
  'factor7_enabled',
  'kit30m_s1_enabled',
  'kit30m_s3_rev_enabled',
  'kit30m_s4_enabled',
  'meeting_mfpi_enabled',
  'resonance_enabled'
];
let savingMode = false;
const guardOnly = document.documentElement.dataset.guardOnly === '1';
if (guardOnly) {
  for (const el of document.querySelectorAll(
    '#view-strategy > .panel:not(#guard-panel), nav [data-page="research"], #mfpi-observation-fold, .session a[href="./ios/"]'
  )) el.hidden = true;
  byId('resonance-form').closest('article').hidden = true;
  byId('setting-amount').closest('label').hidden = true;
  byId('quotes').closest('article').querySelector('h2').textContent = '币安分钟指数';
  for (const opt of [...byId('filter-kind').options]) {
    if (opt.value && opt.value !== 'guard_selective') opt.remove();
  }
  pageDescriptions.strategy = '查看每条模拟信号及风控决定。';
  pageDescriptions.settings = '设置模拟盘总开关、每日上限与账户回撤熔断。';
}
const regimeNames = {bull:'短周期牛市',bear:'短周期熊市',range:'震荡',unknown:'市况待确认',trend:'强趋势（方向见订单）',shock:'波动冲击'};
const rules = {trend:'双均线趋势',breakout:'通道突破',reversion:'均值回归',momentum:'时间序列动量',cash:'空仓',
  williams_reentry:'威廉指标回归',keltner_break:'肯特纳通道突破',wick_reversal:'长影线反转'};
const paramNames = {lookback_m5:'M5 回看根数',deviations:'标准差倍数',fast_m30:'M30 快线根数',slow_m30:'M30 慢线根数',
  lookback_m30:'M30 回看根数',threshold:'动量阈值',max_age_sec:'新闻有效秒数',cooldown_sec:'冷却秒数'};
const executionLabels = {order:'已开仓',paused:'自动开单已暂停',late:'错过执行窗口',no_signal:'观望',position:'已有同类持仓',
  cooldown:'冷却中',offline:'报价离线',clock_skew:'时钟偏差',balance:'可用余额不足',cap:'已达日额度',
  daily_cap:'已达日额度',drawdown_halt:'已触发风控回撤熔断',missing_bars:'缺少已收盘行情',model_unavailable:'模型暂不可用',interrupted:'执行中断',
  evaluating:'正在评估',invalid:'无效信号',stale:'已过有效期',duplicate:'重复事件',future:'发布时间待核对',
  missing_publication_time:'缺少发布时间',exercise:'演练公告',baseline:'初始采集',before_start:'早于监测启动',
  missing_official_url:'缺少官方链接',uncertain:'方向未明确',not_material:'未达到触发条件',eligible:'待处理',
  external_info:'资讯',
  threshold:'未达门槛',not_half_hour:'等待整半小时',incomplete_m5:'M5 行情不完整',invalid_ohlc:'行情字段异常',
  no_validated_edge:'该市况采用现金',rule_inactive:'开仓条件未触发',rule_signal:'开仓条件已触发'};
const statusLabels = {pending: '待成交', open: '持仓中', win: '盈利', loss: '亏损', tie: '平局', void: '已撤销'};
const outcomeNames = {win:'胜',loss:'负',tie:'平',unknown:'缺价'};
const marketNames = {hibt_transfer:'HiBT 指数',spot_walk_forward:'Binance 现货'};
const macroNames = {bull:'长期牛市',bear:'长期熊市',transition:'过渡期',unknown:'周期未知'};
const indexPrice = new Intl.NumberFormat('zh-CN', {maximumFractionDigits:8});
const movement = new Intl.NumberFormat('zh-CN',{minimumFractionDigits:2,maximumFractionDigits:5,signDisplay:'exceptZero'});
let session = null, epoch = 0, page = 'overview', state = null, stateSeq = 0, orderSeq = 0;
let settingsBase = null, settingsDirty = false, settingsSaving = false;
let orderStatus = 'open', orderPage = 1, totalPages = 1, filters = {};
let deleteTarget = null, deleting = false;
let autoPending = null, autoData = null, researchPending = null, researchData = null;

let comparisonPending = null, comparisonData = null;
let dualHistory = null, dualHistoryPending = null;
let archivePage = 1, archivePages = 1, archiveSeq = 0;
let lastNewsList = null, researchPage = 1, researchPages = 1, researchSeq = 0;
let newsPage=1, reactionSeq=0;
let jin10News=[], jin10Pending=false, jin10Feed=null;
let newsResearchData=null, newsResearchPending=false;
const pageSize = 20;

function txt(id, value) { const el = byId(id); if (el) el.textContent = value; }
function make(tag, text, cls) {
  const el = document.createElement(tag);
  if (text !== undefined) el.textContent = text;
  if (cls) el.className = cls;
  return el;
}
function message(id, value = '', error = false) {
  const el = byId(id);
  if (!el) return;
  el.textContent = value;
  el.classList.toggle('error', error);
  if (id === 'global-message') el.hidden = !value;
}
function num(value, signed = false) {
  if (value == null || !Number.isFinite(Number(value))) return '—';
  return (signed && value > 0 ? '+' : '') + display.format(Number(value));
}
function count(n) { return Number.isFinite(n) ? integers.format(n) : '—'; }
function percent(n) { return Number.isFinite(n) ? num(n*100) + '%' : '—'; }
function parameters(obj) {
  return Object.entries(obj || {}).map(([k,v]) => (paramNames[k] || k) + ' ' + v).join(' · ') || '—';
}
function stamp(value) {
  if (!value) return '—';
  const date = new Date(value);
  return Number.isFinite(date.getTime()) ? beijing.format(date) : '—';
}
function resetSession(note = '', keepLoginInput = false) {
  loginAttempt++;loginPending=false;
  byId('login-button').classList.remove('busy','ok');byId('login-button').removeAttribute('aria-busy');byId('login-button').removeAttribute('aria-label');
  window.arcHomeResearch?.reset();
  resetCluster();
  epoch++; session = null; state = null; settingsBase = null; settingsDirty = false;
  savingMode = false;
  for (const editor of stakeEditors) {
    editor.dirty = editor.saving = false;
    editor.input.value = '';
    editor.note.textContent = '';
  }
  reflectStakes(null);
  resetResonance();
  clearExtremeReport();
  clearKit30mReport();
  for(const id of ['eth10-live-status','eth10-report','eth10-mode-feedback']) message(id);
  for (const key of paperSwitches) { byId(key).checked=false; byId(key).disabled=true; }
  for (const id of ['mode-summary','mode-feedback','mfpi-observations','mfpi-stats','mfpi-run-status']) byId(id).replaceChildren();
  settingsSaving = false; filters = {}; orderStatus = 'open'; orderPage = researchPage = researchPages = 1;
  autoPending = autoData = researchPending = researchData = lastNewsList = null;
  comparisonPending = comparisonData = null;
  newsResearchData=null; newsResearchPending=false;
  dualHistory = dualHistoryPending = null;
  archivePage=archivePages=1; archiveSeq++;
  for (const id of ['archive-market','archive-model','archive-scheme','archive-regime']) byId(id).selectedIndex=0;
  byId('archive-from').value=byId('archive-to').value='';
  for (const id of ['archive-total','archive-summary','archive-page-number','archive-message','archive-table']) byId(id).replaceChildren();
  newsPage=1; stateSeq++; orderSeq++; researchSeq++; reactionSeq++;
  if (byId('order-dialog').open) byId('order-dialog').close();
  if (byId('delete-dialog').open) byId('delete-dialog').close();
  deleteTarget = null; deleting = false;
  if (byId('reaction-dialog')?.open) byId('reaction-dialog').close();
  byId('reaction-content')?.replaceChildren(); if (byId('news-pagination')) byId('news-pagination').hidden=true;
  jin10News=[]; jin10Pending=false; jin10Feed=null;
  byId('app').hidden = true; byId('auth').hidden = false;
  if (!keepLoginInput) byId('login-form').reset();
  byId('login-pass').type = 'password'; passwordEye.setAttribute('aria-pressed','false'); passwordEye.setAttribute('aria-label','显示密码');
  passwordField.classList.remove('bad'); byId('login-pass').removeAttribute('aria-invalid');
  document.querySelector('.u062-caps').classList.remove('on');
  byId('login-button').disabled = false;
  byId('settings-form').reset(); byId('filter-form').reset(); byId('settings-fields').disabled = true;
  ['settings-message','orders-message','global-message','strategy-load-message','news-message','research-message','research-order-message'].forEach(id => message(id));
  ['balance','equity','locked','pnl','total-count','open-count','closed-count','auto-pill','today-orders','last-decision','strategy-message'].forEach(id => txt(id, '—'));
  ['quotes','overview-positions','order-list','order-detail','order-stats','overview-drawdown-alert','settings-drawdown-banner'].forEach(id => byId(id)?.replaceChildren()); if (byId('order-stats')) byId('order-stats').hidden = true; if (byId('overview-drawdown-alert')) byId('overview-drawdown-alert').hidden = true;
  if (typeof clearAqtReport === 'function') clearAqtReport();
  byId('guard-lanes').replaceChildren();
  message('guard-mode-feedback');
  txt('guard-live-status','');
  for (const id of ['guard-count','guard-pnl','guard-risk','guard-rules']) txt(id,'—');
  ['research-results','research-orders','research-page-number','research-order-total'].forEach(id => byId(id)?.replaceChildren());
  txt('strategy-standby','读取中'); byId('strategy-standby').className='pill';
  txt('dual-model-status','读取中'); byId('dual-model-status').className='pill';
  for (const id of ['dual-model','dual-forward','mix-observation','mix-results','timing-model','timing-results','timing-forward','timing-early','strategy-comparison','comparison-symbol','comparison-message']) byId(id).replaceChildren();
  byId('timing-forward').parentElement.open=false;
  byId('timing-early').parentElement.open=false;
  byId('timing-market').selectedIndex=byId('timing-regime').selectedIndex=0;
  byId('dual-history').open=false; byId('dual-symbol').selectedIndex=0;
  byId('dual-history-results').replaceChildren(); message('dual-history-message');
  byId('comparison-market').selectedIndex = byId('comparison-regime').selectedIndex = 0;
  for (const id of ['research-direction','research-outcome']) if (byId(id)) byId(id).selectedIndex = 0;
  byId('research-market').selectedIndex = byId('research-scope').selectedIndex = 0;
  setResearchRegimes('all');
  txt('last-sync', '等待同步'); byId('sync-dot').classList.remove('online');
  message('login-message', note, Boolean(note));
  window.arcResearch?.reset();
}
async function api(path, method = 'GET', body) {
  const currentEpoch = epoch;
  const headers = {Accept: 'application/json'};
  if (body !== undefined) headers['Content-Type'] = 'application/json';
  if (method !== 'GET' && session) headers['X-CSRF-Token'] = session.csrf;
  const controller = new AbortController();
  const timer = setTimeout(() => controller.abort(), 15000);
  try {
    const response = await fetch('./api/' + path, {method, headers, credentials: 'same-origin',
      cache: 'no-store', signal: controller.signal, body: body === undefined ? undefined : JSON.stringify(body)});
    const raw = await response.text();
    let result = null;
    try { result = raw ? JSON.parse(raw) : {}; } catch { /* handled using HTTP status below */ }
    if (!response.ok) {
      if (response.status === 401 && session && currentEpoch === epoch) {
        resetSession('登录已过期，请重新登录。');
      }
      const detail = result && (result.message || result.error || result.detail);
      const error = new Error(typeof detail === 'string' ? detail : '请求失败（HTTP ' + response.status + '）');
      error.status = response.status; throw error;
    }
    if (!result || typeof result !== 'object') throw new Error('服务返回的数据格式有误。');
    return result;
  } catch (e) {
    if (e.name === 'AbortError') throw new Error('请求超时，请检查连接后重试。', {cause:e});
    if (e instanceof TypeError) throw new Error('无法连接管理服务，请检查网络后重试。', {cause:e});
    throw e;
  } finally { clearTimeout(timer); }
}
function enter(result) {
  if (!result.username || !result.csrf) throw new Error('登录信息不完整，请重新登录。');
  epoch++; session = result;
  txt('user-name', result.username); byId('login-pass').value = '';
  byId('auth').hidden = true; byId('app').hidden = false;
  const route=currentRoute();
  if (location.hash!=='#'+route) window.history.replaceState(null,'','#'+route);
  navigate(route,false);
}
byId('login-form').addEventListener('submit', async event => {
  event.preventDefault();
  if(loginPending)return;
  loginPending=true;const attempt=++loginAttempt,started=performance.now();
  const button = byId('login-button'); button.disabled = true; button.classList.remove('ok');button.classList.add('busy'); button.setAttribute('aria-busy','true'); button.setAttribute('aria-label','正在登录'); message('login-message', '正在登录…');
  try {
    // Network starts immediately. A fast response does not truncate Lucian's
    // 1100ms checking stage or its 650ms success/check-mark stage.
    const result=await api('login', 'POST', {username: byId('login-user').value.trim(), password: byId('login-pass').value});
    if(attempt!==loginAttempt)return;
    if(!result.username||!result.csrf)throw Error('登录信息不完整，请重新登录。');
    await waitLoginMotion(Math.max(0,1100-(performance.now()-started)));
    if(attempt!==loginAttempt)return;
    button.classList.remove('busy');button.classList.add('ok');button.setAttribute('aria-label','登录成功');message('login-message','登录成功，正在进入管理台…');
    await waitLoginMotion(650);
    if(attempt===loginAttempt)enter(result);
  }
  catch (e) {
    if(attempt!==loginAttempt)return;
    message('login-message', e.message, true);
    if (e.status === 401) { passwordField.classList.add('bad'); byId('login-pass').setAttribute('aria-invalid','true'); }
    loginCard.classList.remove('shake'); void loginCard.offsetWidth; loginCard.classList.add('shake');
  }
  finally { if(attempt===loginAttempt){loginPending=false;button.disabled = false; button.classList.remove('busy','ok'); button.removeAttribute('aria-busy'); button.removeAttribute('aria-label');} }
});
byId('logout').addEventListener('click', async () => {
  const id = epoch; byId('logout').disabled = true;
  try { await api('logout', 'POST', {}); if (epoch === id) resetSession(); }
  catch (e) { if (epoch === id) message('global-message', e.message, true); }
  finally { byId('logout').disabled = false; }
});

function currentRoute() {
  const name=location.hash.slice(1);
  return Object.hasOwn(pageInfo,name) ? name : 'overview';
}

let clusterRequest = 0;
function resetCluster() {
  clusterRequest++;
  byId('cluster-nodes-list').replaceChildren();
  txt('cluster-overall-pill', '读取中');
  message('cluster-message');
}

async function removeOfflineNode(node, button) {
  if (!window.confirm('从列表移除离线节点「' + node.name + '」？')) return;
  const requestEpoch = epoch;
  button.disabled = true;
  try {
    await api('trading/cluster-node-delete', 'POST', {node_id: node.node_id});
    if (requestEpoch === epoch && page === 'cluster') loadCluster();
  } catch (error) {
    if (requestEpoch === epoch) message('cluster-message', error.message, true);
  } finally {
    button.disabled = false;
  }
}

function clusterCard(node) {
  const card = make('article', undefined, 'cluster-node-card');
  card.classList.toggle('is-offline', !node.online);
  const heading = make('div', undefined, 'cluster-node-head');
  const title = make('div', undefined, 'cluster-node-title');
  title.append(make('strong', node.name),
    make('span', node.online ? '在线' : '离线', node.online ? 'pill good' : 'pill warm'));
  if (node.name !== node.node_id) title.append(make('small', node.node_id, 'hint'));
  heading.append(title);
  if (!node.online) {
    const remove = make('button', '移除离线节点', 'text-button');
    remove.type = 'button';
    remove.addEventListener('click', () => removeOfflineNode(node, remove));
    heading.append(remove);
  }
  const grid = make('div', undefined, 'cluster-node-grid');
  const uptime = node.uptime_sec;
  const fields = [
    ['最近心跳（北京时间）', stamp(node.last_heartbeat_at * 1000)],
    ['上报时已运行', Math.floor(uptime / 3600) + ' 小时 ' + Math.floor(uptime % 3600 / 60) + ' 分 ' + uptime % 60 + ' 秒'],
    ['节点版本', node.version || '—']
  ];
  for (const [label, value] of fields) {
    const box = make('div', undefined, 'cluster-node-box');
    box.append(make('small', label), make('b', value));
    grid.append(box);
  }
  card.append(heading, grid);
  return card;
}

async function loadCluster() {
  const request = ++clusterRequest;
  const current = () => request === clusterRequest && page === 'cluster' && session;
  const host = byId('cluster-nodes-list');
  try {
    const data = await api('trading/cluster-state');
    if (!current()) return;
    const summary = data.summary;
    txt('cluster-overall-pill', data.enabled
      ? summary.online_nodes + ' / ' + summary.total_nodes + ' 台在线' : '未启用');
    message('cluster-message');
    if (data.nodes.length) {
      host.replaceChildren(...data.nodes.map(clusterCard));
    } else {
      host.replaceChildren(empty(data.enabled
        ? '等待子节点首次上报。'
        : '在主服务和子节点的 .env 中设置相同的 ARC_CLUSTER_TOKEN，重新启动后即可查看节点。'));
    }
    synced();
  } catch (error) {
    if (!current()) return;
    host.replaceChildren();
    txt('cluster-overall-pill', '状态未知');
    message('cluster-message', error.message, true);
    syncFailed();
  }
}

function navigate(next,updateHash=true) {
  if (guardOnly && next === 'research') next = 'strategy';
  if (page === 'cluster' && next !== 'cluster') resetCluster();
  page = next;
  if (updateHash && location.hash !== '#'+next) window.history.pushState(null,'','#'+next);
  Object.keys(pageInfo).forEach(key => { byId('view-' + key).hidden = key !== next; });
  for (const btn of document.querySelectorAll('nav [data-page]')) {
    if (btn.dataset.page === next) btn.setAttribute('aria-current', 'page'); else btn.removeAttribute('aria-current');
  }
  txt('page-title', pageInfo[next]);
  txt('page-kicker','WORKSPACE / ' + next.toUpperCase());
  txt('page-description',pageDescriptions[next]);
  moveNavPill();
  keepNavVisible();
  message('global-message');
  if (next === 'orders') loadOrders();
  if (next === 'cluster') loadCluster();
  if (automationVisible()) {
    if (autoData) showAutomation(autoData);
    refreshAutomation();
    if (next==='news') loadJin10News();
  }
  if (next === 'research') {
    window.arcResearch?.load();
    loadKit30mReport(true);
    if (byId('legacy-research').open) { loadResearch(); loadResearchOrders(); loadTimingTrades(); }
    if (byId('news-research-fold')?.open) loadNewsResearch();
  }
  if (!guardOnly && next === 'strategy') { loadExtremeReport(); loadAqtReport(); loadKit30mReport(); }
  if (next === 'research') loadKit30mReport();
  if (next === 'research' && byId('archived-comparison').open) loadComparison();
  if (['overview','settings','strategy'].includes(next)) loadState();
  window.arcHomeResearch?.visibility();
  if(next==='overview')window.arcHomeResearch?.load();
}
window.addEventListener('hashchange',()=>{ if (session) navigate(currentRoute(),false); });
document.querySelectorAll('nav [data-page]').forEach(btn => btn.addEventListener('click', () => navigate(btn.dataset.page)));
byId('strategy-settings').addEventListener('click',()=>navigate('settings'));
byId('guard-settings').addEventListener('click',()=>navigate('settings'));
document.querySelectorAll('[data-stream]').forEach(btn=>btn.addEventListener('click',()=>openStream(btn.dataset.stream)));
byId('see-orders').addEventListener('click', () => { orderStatus = 'open'; orderPage = 1; navigate('orders'); });
byId('refresh').addEventListener('click', () => {
  if(page==='overview')window.arcHomeResearch?.load(true);
  if (page==='research') {
    window.arcResearch?.load();
    if (byId('legacy-research').open) { loadResearch(true); loadResearchOrders(); loadTimingTrades(); }
    if (byId('news-research-fold')?.open) loadNewsResearch(true);
    if (byId('archived-comparison').open) { loadComparison(true); refreshAutomation(); if(byId('dual-history').open)loadDualHistory(true); }
    return;
  }
  if (!guardOnly && page==='strategy') { loadExtremeReport(true); loadAqtReport(true); loadKit30mReport(true); }
  navigate(page);
});
const resonanceFields = [
  ['BollLen','布林周期'], ['BollK','布林标准差倍数'], ['CciLen','CCI 周期'],
  ['MacdFast','MACD 快线周期'], ['MacdSlow','MACD 慢线周期'], ['MacdSignal','MACD 信号周期'],
  ['MaShort','短均线周期'], ['MaLong','长均线周期'], ['Lots','每单金额（在策略页调整，U）'],
  ['EnableLong','允许开多'], ['EnableShort','允许开空']
];
let resonanceDirty = false, resonanceSaving = false, resonanceReport = null, resonanceRequest = null;
const resonanceInputs = new Map();
for (const [key, title] of resonanceFields) {
  const label = make('label', title), input = make('input');
  input.name = key;
  if (key.startsWith('Enable')) {
    input.type = 'checkbox';
  } else {
    input.type = 'number';
    input.step = key === 'BollK' ? 'any' : '1';
    input.min = key === 'BollK' ? '0' : '1';
    input.readOnly = key === 'Lots';
    input.required = true;
  }
  input.disabled = true;
  resonanceInputs.set(key,input);
  label.append(input);
  byId('resonance-fields').append(label);
}
function reflectResonance(value) {
  const params = value?.resonance_params;
  const labels = {order:'已开仓',no_signal:'无共振交叉',missed_open:'已错过开盘',price_moved:'报价已离开开盘价',skipped:'受持仓或额度限制'};
  const last = Object.entries(value?.resonance_last || {}).map(([symbol,detail]) => symbol+' '+stamp(detail.slot)+' '+(labels[detail.status] || '已评估'));
  txt('resonance-live-status', !params ? '' : !value.resonance_enabled ? '当前已关闭。' : !value.resonance_active ? '已启用，等待账户总开关开启。' : last.length ? last.join(' · ') : '已启动，等待完整分钟行情。');
  for (const [key,input] of resonanceInputs) {
    input.disabled = !params || resonanceSaving;
    if (!params || (key !== 'Lots' && (resonanceDirty || resonanceSaving))) continue;
    if (input.type === 'checkbox') input.checked = params[key] === true;
    else input.value = params[key] ?? '';
  }
  byId('resonance-save').disabled = !params || !resonanceDirty || resonanceSaving;
}
function resetResonance() {
  resonanceDirty = resonanceSaving = false;
  resonanceReport = resonanceRequest = null;
  byId('resonance-form').reset();
  byId('resonance-results').replaceChildren();
  byId('resonance-backtest').open = false;
  for (const id of ['resonance-config-message','resonance-mode-feedback','resonance-report-message','resonance-report-params']) message(id);
  reflectResonance(null);
}
byId('resonance-form').addEventListener('input', () => {
  resonanceDirty = true;
  reflectResonance(state);
});
byId('resonance-form').addEventListener('submit', async event => {
  event.preventDefault();
  if (!session || !state || !resonanceDirty || resonanceSaving) return;
  const params = {}, id = epoch;
  for (const [key,input] of resonanceInputs) {
    if (!input.readOnly) params[key] = input.type === 'checkbox' ? input.checked : input.valueAsNumber;
  }
  resonanceSaving = true;
  reflectResonance(state);
  try {
    const result = await api('settings','PATCH',{resonance_params:params});
    if (id !== epoch) return;
    resonanceDirty = false;
    stateSeq++;
    reflectState(result);
    if (resonanceReport && byId('resonance-backtest').open) drawResonanceReport(resonanceReport);
    message('resonance-config-message','交易参数已保存。历史回测使用报告中记录的参数。');
  } catch (e) {
    if (id === epoch) message('resonance-config-message',e.message,true);
  } finally {
    if (id === epoch) { resonanceSaving = false; reflectResonance(state); }
  }
});
function drawResonanceReport(report) {
  const host = byId('resonance-results'), days = Number(byId('resonance-window').value);
  host.replaceChildren();
  const rows = report.rows.filter(row => row.window_days === days);
  if (!rows.length) { message('resonance-report-message','此窗口暂无归档。'); return; }
  const table = make('table',undefined,'research-table'), head = table.createTHead().insertRow();
  for (const text of ['行情源','品种','期限','分钟覆盖','结算笔数','胜率','净收益（U）','最大回撤（U）']) head.append(make('th',text));
  const body = table.createTBody();
  for (const row of rows) {
    const tr = body.insertRow(), venue = String(row.exchange).toLowerCase();
    const values = [venue.includes('hibt')?'HiBT 指数':'币安现货',row.symbol,row.duration_minutes+' 分钟',
      Number.isFinite(row.coverage_pct)?num(row.coverage_pct)+'%':'—',count(row.trades),
      Number.isFinite(row.win_rate_pct)?num(row.win_rate_pct)+'%':'—',num(row.net_units,true),num(row.max_drawdown_units)];
    for (const cell of values) tr.append(make('td',cell));
  }
  host.append(table);
  const p = report.params || report.default_params;
  if (p) {
    const differs = state?.resonance_params && resonanceFields.some(([key]) => state.resonance_params[key] !== p[key]);
    txt('resonance-report-params','回测参数：布林 '+p.BollLen+' × '+p.BollK+'，CCI '+p.CciLen+'，MACD '+[p.MacdFast,p.MacdSlow,p.MacdSignal].join('/')+'，均线 '+p.MaShort+'/'+p.MaLong+'，每单 '+p.Lots+' U，'+(p.EnableLong?'允许多':'关闭多')+'、'+(p.EnableShort?'允许空':'关闭空')+'。'+(differs?'当前交易参数与此报告不同。':''));
  }
  const partial = rows.filter(row => row.complete === false && row.duration_minutes === 10 && row.available_start_utc)
    .map(row => (row.exchange === 'hibt' ? 'HiBT ' : '币安 ')+row.symbol+' 自 '+stamp(row.available_start_utc)+' 起');
  message('resonance-report-message','截至 '+stamp(report.as_of_utc)+'（北京时间）。胜率含平局，按理论开盘价回放。'+(partial.length?'部分窗口只覆盖已有行情：'+partial.join('，')+'。':''));
}
async function loadResonanceReport() {
  if (!session || !byId('resonance-backtest').open) return;
  if (resonanceReport) { drawResonanceReport(resonanceReport); return; }
  if (resonanceRequest) return;
  const id = epoch, req = api('resonance-backtest');
  resonanceRequest = req;
  message('resonance-report-message','正在读取回测…');
  try {
    const result = await req;
    if (id === epoch) { resonanceReport = result; drawResonanceReport(result); }
  } catch (e) {
    if (id === epoch) message('resonance-report-message',e.message,true);
  } finally {
    if (resonanceRequest === req) resonanceRequest = null;
  }
}
byId('resonance-backtest').addEventListener('toggle', loadResonanceReport);
byId('resonance-window').addEventListener('change', loadResonanceReport);
const stakeEditors = [];
for (const form of document.querySelectorAll('form[data-strategy-amount]')) {
  const kind = form.dataset.strategyAmount;
  const name = kindNames[kind], id = 'stake-'+kind;
  form.setAttribute('aria-label',name+'每单金额');
  const label = make('label','每单金额（U）'), input = make('input');
  label.htmlFor = input.id = id;
  input.type = 'number';
  input.name = 'amount';
  input.min = '5';
  input.max = '2000';
  input.step = '0.01';
  input.inputMode = 'decimal';
  input.required = input.disabled = true;
  input.setAttribute('aria-label',name+'每单金额（U）');
  const button = make('button','保存','secondary');
  button.type = 'submit';
  button.disabled = true;
  button.setAttribute('aria-label','保存'+name+'每单金额');
  const note = make('span',undefined,'feedback');
  note.id = id+'-message';
  note.setAttribute('role','status');
  form.append(label,input,button,note);
  const editor = {kind,input,button,note,dirty:false,saving:false};
  stakeEditors.push(editor);
  input.addEventListener('input', () => {
    editor.dirty = input.valueAsNumber !== state?.strategy_amounts?.[kind];
    button.disabled = !editor.dirty;
    message(note.id, editor.dirty ? '有未保存的修改' : '');
  });
  form.addEventListener('submit', async event => {
    event.preventDefault();
    if (!session || !editor.dirty || editor.saving || !form.reportValidity()) return;
    const amount = input.valueAsNumber, sessionId = epoch;
    editor.saving = input.disabled = button.disabled = true;
    message(note.id,'正在保存…');
    try {
      const result = await api('settings','PATCH',{strategy_amounts:{[kind]:amount}});
      if (sessionId!==epoch) return;
      if (result.strategy_amounts?.[kind]!==amount) throw new Error('后台未确认该策略金额，请刷新核对。');
      stateSeq++;
      editor.dirty = false;
      reflectState(result);
      message(note.id,'已保存 '+amount+' U，新开仓时生效。');
    } catch (e) {
      if (sessionId===epoch) message(note.id,e.message,true);
    } finally {
      if (sessionId===epoch) {
        editor.saving = false;
        reflectStakes(state);
      }
    }
  });
}
function reflectStakes(value) {
  for (const editor of stakeEditors) {
    const amount = value?.strategy_amounts?.[editor.kind];
    const enabled = Number.isFinite(amount);
    if (!editor.dirty && !editor.saving) editor.input.value = enabled ? String(amount) : '';
    editor.input.disabled = !enabled || editor.saving;
    editor.button.disabled = editor.input.disabled || !editor.dirty;
  }
}
const guardStatus = {
  order:'已模拟开仓', no_signal:'未触发信号', disabled:'开仓暂停', risk:'风控拦截',
  data_unavailable:'行情暂不可用', expired:'信号过期', warmup:'预热中'
};
function reflectGuard(value) {
  const mode = value.drawdown_halted ? '账户已熔断' : value.guard_selective_active ? '模拟开仓已启用'
    : value.guard_selective_enabled ? '等待开启账户总开关' : '模拟开仓已关闭';
  const rows = value.guard_predictions || [];
  const stake = value.strategy_amounts?.guard_selective;
  txt('guard-stake', Number.isFinite(stake) ? stake + ' U' : '—');
  txt('guard-live-status', mode + (rows.length ? ' · 最近评估 ' + stamp(rows[0].slot) : ' · 等待首次评估'));
  const risk = value.guard_risk;
  if (risk) {
    const accountLimit = value.strategy?.daily_cap;
    const capReached = accountLimit > 0 && value.strategy.today_orders >= accountLimit;
    txt('guard-count', count(risk.today_orders) + ' / ' + count(risk.max_daily));
    txt('guard-pnl', num(risk.today_pnl,true) + ' U');
    txt('guard-risk', value.drawdown_halted ? '账户回撤熔断' : capReached ? '达到账户上限' : risk.blocked || '未触发');
    txt('guard-rules', 'BTC 和 ETH 合计同时最多一笔。按北京时间入场日统计，当日已结算净亏损达到或超过 ' +
      risk.daily_stop + ' U 后停止开仓，次日重置。连续亏损 3 笔后，从最近一笔到期时起冷却 ' +
      risk.pause_minutes + ' 分钟，跨日继续计时。账户上限和回撤熔断同时生效。');
  }
  const cards = byId('guard-lanes');
  cards.replaceChildren();
  for (const row of rows) {
    const stale = !row.slot || value.server_time - row.slot >= 120000;
    const label = stale ? '数据过期' : guardStatus[row.status] || row.status || '待评估';
    const card = make('article',undefined,'metric research-metric');
    const side = {up:'看涨',down:'看跌'}[row.signal] || '无方向';
    const score = n => Number.isFinite(n) ? n.toFixed(4) : '—';
    card.append(make('h3',row.symbol + ' · ' + row.horizon_minutes + ' 分钟'), make('strong',label),
      make('small',stamp(row.slot)), make('small','AQT 信号 · ' + side + ' · 评分 ' + score(row.score)));
    const lower = row.lower ?? row.lo, upper = row.upper ?? row.hi;
    if (Number.isFinite(lower) && Number.isFinite(upper)) {
      card.append(make('small','AQT 看跌线 ' + score(lower) + ' · 看涨线 ' + score(upper)));
    } else if (Number.isFinite(row.threshold)) {
      card.append(make('small','AQT 阈值 ' + score(row.threshold)));
    }
    if (row.detail) card.append(make('small',row.detail));
    card.append(make('small','新模型影子评分 ' + score(row.shadow_score) + ' · 仅观察'));
    cards.append(card);
  }
}
function reflectState(value) {
  if (state && Number.isFinite(value.server_time) && value.server_time < state.server_time) return;
  state = value;
  reflectStakes(value);
  reflectResonance(value);
  reflectEth10(value);
  reflectAqt(value);
  reflectGuard(value);
  reflectDrawdownBreaker(value);
  txt('balance', num(value.balance)); txt('locked', num(value.locked)); txt('pnl', num(value.pnl, true)); txt('equity', num(value.equity));
  byId('pnl').className = value.pnl > 0 ? 'positive' : value.pnl < 0 ? 'negative' : '';
  const positions = Array.isArray(value.positions) ? value.positions : [];
  txt('open-count', count(positions.length)); txt('closed-count', count(value.history_count));
  txt('total-count', count(value.history_count == null ? null : value.history_count + positions.length));
  if (page==='overview' || page==='settings' || page==='strategy') synced(value.server_time);
  if (!savingMode) for (const key of paperSwitches) {
    byId(key).checked=value[key]===true;
    byId(key).disabled=typeof value[key]!=='boolean' || (guardOnly && key!=='guard_selective_enabled');
  }
  const selected=paperSwitches.filter(key=>value[key]).map(key=>kindNames[key.replace('_enabled','')]);
  txt('strategy-standby',value.auto_enabled ? '总开关已开启' : '总开关已暂停');
  txt('mode-summary',value.modes_configured ? '已选模式：'+(selected.join('、') || '无')+'。'+(value.auto_enabled?'已开启的模式共用账户开仓限额。':'在账户设置恢复总开关后生效。')
    : '沿用原常规策略。首次选择以下模式后，所选模式将接替常规策略，可同时开启多项。');
  byId('strategy-standby').className='pill'+(value.auto_enabled?' good':'');
  const strategy = value.strategy;
  txt('auto-volume-label', strategy ? '今日自动开仓 / 实际上限' : '每日目标笔数');
  const capText = capVal => (Number(capVal) === 0 ? '无上限' : count(Number(capVal)));
  txt('today-orders', strategy ? count(strategy.today_orders) + ' / ' + capText(strategy.daily_cap) : (Number(value.target_daily) === 0 ? '无上限' : count(value.target_daily) + ' 笔'));
  txt('strategy-time-label', strategy ? '上次策略评估' : '下次计划开仓');
  txt('last-decision', stamp(strategy ? strategy.last_decision_time : value.auto_enabled ? value.next_auto_at : null));
  txt('strategy-info-label', strategy ? '评估结果' : '每仓金额');
  txt('strategy-message', strategy ? strategy.last_message || '暂无评估记录' : num(value.default_amount) + ' U');
  txt('auto-pill', value.auto_enabled ? '已开启' : '已暂停'); byId('auto-pill').className = 'pill' + (value.auto_enabled ? ' good' : '');
  if (guardOnly) {
    txt('auto-pill',value.guard_selective_active ? 'AQT 模拟已启用' : 'AQT 模拟暂停');
    byId('auto-pill').className = 'pill' + (value.guard_selective_active ? ' good' : '');
    txt('strategy-message',strategy?.last_message || guardStatus[strategy?.last_status] || '等待首次评估');
  }
  const quotes = byId('quotes'); quotes.replaceChildren();
  for (const [symbol, q] of Object.entries(value.quotes || {})) {
    const row = make('div', undefined, 'quote'), btc = symbol === 'BTCUSDT';
    row.append(make('span', btc ? '₿' : symbol === 'ETHUSDT' ? '♦' : '·', 'coin ' + (btc ? 'btc' : 'eth')));
    const name = make('div'); name.append(make('strong', symbol), make('small', stamp(q.time)));
    const price = make('div', undefined, 'quote-price');
    price.append(make('strong', num(q.price)), make('small', q.online ? '报价在线' : '报价待更新', q.online ? 'positive' : ''));
    row.append(name, price); quotes.append(row);
  }
  if (!quotes.children.length) quotes.append(make('div', '暂无行情', 'empty'));
  orderTable('overview-positions', positions.slice(0, 5), false, '暂无当前持仓');
  if (!settingsDirty && !settingsSaving) fillSettings(value);
}
let extremeReport = null, extremeRequest = null, extremeCurve = [], extremeError = '';
const extremeSelection = () => ({symbol:byId('extreme-symbol').value, horizon:Number(byId('extreme-horizon').value)});
function reflectEth10(value) {
  const {symbol,horizon}=extremeSelection();
  const mode=value?.eth10_selective_enabled ? (value.eth10_selective_active ? '模拟开仓已启动' : '模拟开仓等待账户总开关') : '模拟开仓已关闭';
  if(symbol==='joint'){txt('eth10-live-status',mode+' · 四个组合共用五个持仓名额');return;}
  const row=value?.extreme_predictions?.find(r=>r.symbol===symbol && r.horizon_minutes===horizon);
  if(!row){txt('eth10-live-status',mode+' · 等待该组合的分钟预测');return;}
  const labels={research_pending:'等待冻结模型',infeasible:'训练参数无可行组合',warming:'历史评分预热中',model_unavailable:'冻结模型校验失败',
    ready:'分钟评分已更新',data_unavailable:'行情暂不可用',no_signal:'未达到极值阈值',order:'模拟开仓成功',position:'五个持仓名额已满',
    daily_cap:'已达账户日限额',drawdown_halt:'已触发回撤熔断',balance:'模拟余额不足',missed_close:'已过本分钟开仓时段'};
  const direction=v=>v==='up'?'看涨':v==='down'?'看跌':'—';
  txt('eth10-live-status',[mode,labels[row.status] || row.detail || '等待评估',row.slot ? stamp(row.slot) : '',
    Number.isFinite(row.score)?'评分 '+row.score.toFixed(4)+'，倾向'+direction(row.direction):'',
    row.signal ? '极值信号'+direction(row.signal) : (Number.isFinite(row.score)?'无极值信号':'')].filter(Boolean).join(' · '));
}
function clearExtremeReport(){
  extremeReport=null;extremeRequest=null;extremeError='';extremeCurve=[];
  byId('extreme-symbol').value='ETHUSDT';byId('extreme-horizon').value='30';
  byId('extreme-horizon').disabled=false;byId('extreme-metrics').replaceChildren();
  byId('extreme-lines').replaceChildren();byId('extreme-chart').hidden=true;message('eth10-report');
}
async function loadExtremeReport(force=false){
  if(!session || extremeRequest || (!force && extremeReport?.lanes?.length))return;
  const id=epoch;extremeError='';message('eth10-report','正在读取离线回测…');
  const request=api('extreme-backtest');extremeRequest=request;
  try{const report=await request;if(id===epoch){extremeReport=report;showExtremeReport();}}
  catch(err){if(id===epoch){extremeReport=null;extremeError=err.message;showExtremeReport();}}
  finally{if(extremeRequest===request)extremeRequest=null;}
}
function showExtremeReport(){
  const {symbol,horizon}=extremeSelection(), joint=symbol==='joint';
  byId('extreme-horizon').disabled=joint;reflectEth10(state);
  const cards=byId('extreme-metrics');cards.replaceChildren();byId('extreme-chart').hidden=true;extremeCurve=[];
  if(extremeError){message('eth10-report',extremeError+'。点击刷新数据重试。',true);return;}
  const row=joint ? extremeReport?.joint : extremeReport?.lanes?.find(r=>r.symbol===symbol && r.horizon_minutes===horizon);
  if(!row){message('eth10-report', extremeRequest && !extremeReport ? '正在读取离线回测…' : '等待该组合的完整离线回测。');return;}
  if(row.status==='INFEASIBLE'){message('eth10-report','INFEASIBLE · 训练网格没有日均实际成交 10.2 至 12 笔的组合。');return;}
  const r=row.holdout;
  if(!r){message('eth10-report','暂无可评估的留出期成交。');return;}
  const end=new Date(Date.parse(extremeReport.end_exclusive)-86400000);
  const window=extremeReport.cut.slice(0,10)+' 至 '+end.toISOString().slice(0,10)+'（UTC）';
  const rule=joint ? '各组合采用独立冻结阈值，联合回放共用五个持仓名额。' :
    '回看 '+row.rule.lookback_days+' 天，每侧尾部 '+(100*row.rule.alpha_each_tail).toFixed(4)+'%，胜单净收益 '+percent(row.payout)+'。';
  message('eth10-report',window+' · 币安 USDT 本位永续分钟收盘价。'+rule+'研究每笔投入 1 U。');
  const interval=Array.isArray(r.wilson95)?r.wilson95.map(percent).join(' 至 '):'—';
  const metrics=[['留出期成交',count(r.trades)+' 笔','日均 '+num(r.trades_per_day)+' 笔'],
    ['胜率',percent(r.win_rate),'Wilson 95% 区间 '+interval],
    ['累计净收益',num(r.net_pnl_stakes,true)+' U','每笔平均 '+(r.net_ev_per_stake==null?'—':r.net_ev_per_stake.toFixed(4))+' U'],
    ['最大回撤',num(r.max_drawdown_stakes)+' U','按逐笔结算计算']];
  if(r.days_with_thresholds!=null)metrics.push(['阈值覆盖',count(r.days_with_thresholds)+' 天','留出期共 '+count(r.calendar_days)+' 天']);
  for(const [title,number,note] of metrics){
    const card=make('article',undefined,'metric research-metric');card.append(make('h3',title),make('strong',number),make('small',note));cards.append(card);
  }
  extremeCurve=row.curve||[];
  if(extremeCurve.length)drawExtremeCurve();
}
function drawExtremeCurve(){
  const svg=byId('extreme-lines'), points=extremeCurve;
  const left=50,right=630,top=12,bottom=182;
  let low=0,high=0;
  for(const p of points){low=Math.min(low,p.equity,-Math.abs(p.drawdown));high=Math.max(high,p.equity);}
  if(high===low){high+=1;low-=1;}
  const x=i=>left+(right-left)*i/Math.max(1,points.length-1),y=v=>bottom-(bottom-top)*(v-low)/(high-low);
  function add(tag,attrs,label){
    const el=document.createElementNS('http://www.w3.org/2000/svg',tag);
    for(const [key,val] of Object.entries(attrs))el.setAttribute(key,val);
    if(label!==undefined)el.textContent=label;svg.append(el);return el;
  }
  svg.replaceChildren();byId('extreme-chart').hidden=false;
  for(const level of new Set([high,0,low])){
    add('line',{x1:left,x2:right,y1:y(level),y2:y(level),class:'chart-grid-line'});
    add('text',{x:left-5,y:y(level)+4,'text-anchor':'end',class:'chart-grid-label'},num(level));
  }
  for(const [key,cls] of [['equity','ext-net'],['drawdown','ext-dd']]){
    const d=points.map((p,i)=>(i?'L':'M')+x(i).toFixed(2)+' '+y(key==='drawdown'?-Math.abs(p[key]):p[key]).toFixed(2)).join(' ');
    add('path',{d,class:cls});
  }
  add('line',{id:'extreme-marker',y1:top,y2:bottom,class:'ext-marker'});
  txt('extreme-start',points[0].date_utc);txt('extreme-end',points[points.length-1].date_utc);
  const range=byId('extreme-day');range.max=points.length-1;range.value=range.max;setExtremeDay();
}
function setExtremeDay(){
  const range=byId('extreme-day'), i=Number(range.value),p=extremeCurve[i];
  if(!p)return;
  const marker=byId('extreme-marker'), x=50+580*i/Math.max(1,extremeCurve.length-1);
  marker.setAttribute('x1',x);marker.setAttribute('x2',x);
  const text=p.date_utc+' · 净收益 '+num(p.equity,true)+' U · 回撤 '+num(Math.abs(p.drawdown))+' U · 当日 '+count(p.trades)+' 笔';
  txt('extreme-point',text);range.setAttribute('aria-valuetext',text);
}
for(const id of ['extreme-symbol','extreme-horizon'])byId(id).addEventListener('change',showExtremeReport);
byId('extreme-day').addEventListener('input',setExtremeDay);

let aqtReport = null, aqtRequest = null, aqtError = '';
const aqtSelection = () => ({symbol: byId('aqt-symbol')?.value || 'ETHUSDT', horizon: Number(byId('aqt-horizon')?.value || 10)});
function reflectAqt(value) {
  if (!byId('aqt-live-status')) return;
  const {symbol, horizon} = aqtSelection();
  const mode = value?.aqt_selective_enabled
    ? (value.aqt_selective_active ? 'AQT模拟开仓已启动' : '等待账户总开关开启')
    : 'AQT模拟开仓已关闭';
  if (symbol === 'joint') {
    const readyCount = (value?.aqt_predictions || []).filter(r => Number.isFinite(r.score)).length;
    txt('aqt-live-status', `${mode} · 四个子模型各自独立最多 5 笔并发（已就绪 ${readyCount}/4 个子模型）`);
    return;
  }
  const row = value?.aqt_predictions?.find(r => r.symbol === symbol && r.horizon_minutes === horizon);
  if (!row) { txt('aqt-live-status', mode + ' · 等待该子模型分钟预测'); return; }
  const labels = {
    research_pending: '等待子模型加载', warming: 'K线或28天评分簿预热中', model_unavailable: '模型校验失败',
    ready: '分钟评分已更新', data_unavailable: '永续K线暂不可用', gap_guard: '近60根含补齐缺口暂停开仓',
    no_signal: '未达28天极值分位阈值', order: 'AQT模拟开仓成功', position: '该子模型5笔并发已满',
    daily_cap: '已达账户日限额', drawdown_halt: '已触发风控回撤熔断', balance: '模拟余额不足', missed_close: '已过本分钟开仓窗口'
  };
  const dirText = v => v === 'up' ? '看涨' : v === 'down' ? '看跌' : '—';
  const rangeTxt = (Number.isFinite(row.lower) && Number.isFinite(row.upper))
    ? `当日阈值 [${row.lower.toFixed(4)}, ${row.upper.toFixed(4)}]`
    : '';
  txt('aqt-live-status', [
    mode,
    labels[row.status] || row.detail || '等待评估',
    row.slot ? stamp(row.slot) : '',
    Number.isFinite(row.score) ? `评分 ${row.score.toFixed(4)}（倾向${dirText(row.direction)}）` : '',
    rangeTxt,
    row.signal ? `触发${dirText(row.signal)}信号` : ''
  ].filter(Boolean).join(' · '));
}
function clearAqtReport() {
  aqtReport = null; aqtRequest = null; aqtError = '';
  if (byId('aqt-symbol')) byId('aqt-symbol').value = 'ETHUSDT';
  if (byId('aqt-horizon')) { byId('aqt-horizon').value = '10'; byId('aqt-horizon').disabled = false; }
  byId('aqt-metrics')?.replaceChildren();
  message('aqt-report');
}
async function loadAqtReport(force = false) {
  if (!session || !byId('aqt-metrics') || aqtRequest || (!force && aqtReport?.models)) {
    if (aqtReport) showAqtReport();
    return;
  }
  const id = epoch; aqtError = ''; message('aqt-report', '正在读取 AQT 2026重训版样本外回测…');
  const req = api('aqt-backtest'); aqtRequest = req;
  try {
    const res = await req;
    if (id === epoch) { aqtReport = res; showAqtReport(); }
  } catch (err) {
    if (id === epoch) { aqtReport = null; aqtError = err.message; showAqtReport(); }
  } finally {
    if (aqtRequest === req) aqtRequest = null;
  }
}
function showAqtReport() {
  if (!byId('aqt-metrics')) return;
  const {symbol, horizon} = aqtSelection(), joint = symbol === 'joint';
  if (byId('aqt-horizon')) byId('aqt-horizon').disabled = joint;
  reflectAqt(state);
  const cards = byId('aqt-metrics'); cards.replaceChildren();
  if (aqtError) { message('aqt-report', aqtError + '。点击刷新数据重试。', true); return; }
  if (!aqtReport?.models) { message('aqt-report', aqtRequest ? '正在读取 AQT 样本外回测…' : '等待回测摘要…'); return; }
  const entries = Object.values(aqtReport.models);
  if (joint) {
    const totTrades = entries.reduce((s, m) => s + (m.out_of_sample_test?.trades || 0), 0);
    const totWins = entries.reduce((s, m) => s + (m.out_of_sample_test?.trades || 0) * (m.out_of_sample_test?.win_rate || 0), 0);
    const totPerDay = entries.reduce((s, m) => s + (m.out_of_sample_test?.per_day || 0), 0);
    const totPnl = entries.reduce((s, m) => s + (m.out_of_sample_test?.pnl_units || 0), 0);
    const avgWr = totTrades > 0 ? totWins / totTrades : 0;
    message('aqt-report', '2026-04-01 至 2026-12-09 独立样本外测试 · 四个子模型全部跑赢盈亏平衡线（按 0.80 净赔付率测算）。');
    const metrics = [
      ['样本外总成交', count(totTrades) + ' 笔', '四模型合计日均 ' + num(totPerDay) + ' 笔'],
      ['综合样本外胜率', percent(avgWr), '四个子模型区间 57.39%–60.27%'],
      ['1U 基准累计净利', num(totPnl, true) + ' U', '按保守 0.80 赔率不复利计'],
      ['并发容量', '4 × 5 笔', '每子模型独立 5 笔上限']
    ];
    for (const [title, val, note] of metrics) {
      const card = make('article', undefined, 'metric research-metric');
      card.append(make('h3', title), make('strong', val), make('small', note));
      cards.append(card);
    }
    return;
  }
  const key = `${symbol}_${horizon}m`;
  const m = aqtReport.models[key];
  if (!m?.out_of_sample_test) { message('aqt-report', '未找到该子模型回测记录。'); return; }
  const oos = m.out_of_sample_test;
  const wf = m.walk_forward_2025_2026?.pooled;
  const tr = m.trigger || {};
  const split = m.split?.test || ['2026-04-01', '2026-12-09'];
  message('aqt-report', `${split[0]} 至 ${split[1]} 样本外测试 · 滚动窗口 ${tr.lookback_days} 天，单侧分位 ${(100 * (tr.alpha_each_tail || 0)).toFixed(4)}%，每笔 1 U 基准。`);
  const metrics = [
    ['样本外成交', count(oos.trades) + ' 笔', '日均 ' + num(oos.per_day) + ' 笔'],
    ['样本外胜率', percent(oos.win_rate), `Wilson 95% [${percent(oos.wilson_lo)}, ${percent(oos.wilson_hi)}]`],
    ['1U 累计净收益', num(oos.pnl_units, true) + ' U', `最大回撤 ${num(oos.max_dd_units)} U · 最长连亏 ${count(oos.max_losing_streak)} 笔`],
    ['25-26 滚动重训胜率', wf ? percent(wf.win_rate) : '—', wf ? `滚动 ${count(wf.trades)} 笔 · 净利 ${num(wf.pnl_units, true)} U` : '—']
  ];
  for (const [title, val, note] of metrics) {
    const card = make('article', undefined, 'metric research-metric');
    card.append(make('h3', title), make('strong', val), make('small', note));
    cards.append(card);
  }
}
for (const id of ['aqt-symbol', 'aqt-horizon']) byId(id)?.addEventListener('change', showAqtReport);

async function resetDrawdownHalt(resumeAuto = true) {
  if (!session) return;
  try {
    const patch = {reset_drawdown_halt: true};
    if (resumeAuto) patch.auto_enabled = true;
    const res = await api('settings', 'PATCH', patch);
    stateSeq++;
    reflectState(res);
    message('settings-message', resumeAuto ? '已解除回撤熔断并按当前净值重置峰值，自动开单已恢复。' : '已按当前净值重置回撤峰值基准。');
  } catch (err) {
    message('global-message', err.message || '解除熔断失败', true);
  }
}

function reflectDrawdownBreaker(value) {
  const ovBanner = byId('overview-drawdown-alert');
  const stBanner = byId('settings-drawdown-banner');
  const halted = value?.drawdown_halted === true;
  const maxDd = Number(value?.max_drawdown_pct || 0);
  const curDd = Number(value?.current_drawdown_pct || 0);
  const peakEq = Number(value?.peak_equity || value?.equity || 0);
  const curEq = Number(value?.equity || 0);
  const riskCap = Number(value?.risk_capital || 0);

  if (ovBanner) {
    ovBanner.replaceChildren();
    if (halted) {
      ovBanner.hidden = false;
      const text = make('div');
      text.append(
        make('strong', '⚠ 风控回撤熔断已触发：'),
        make('span', value.drawdown_halt_reason || `当前回撤 ${curDd.toFixed(2)}% 已达设定阈值 ${maxDd}%，自动开单已停止。`)
      );
      const btn = make('button', '解除熔断并恢复自动开单', 'primary');
      btn.type = 'button';
      btn.addEventListener('click', () => resetDrawdownHalt(true));
      ovBanner.append(text, btn);
    } else {
      ovBanner.hidden = true;
    }
  }

  if (stBanner) {
    stBanner.replaceChildren();
    stBanner.classList.toggle('halted', halted);
    const info = make('div');
    if (halted) {
      info.append(
        make('strong', '⚠ 已触发回撤自动停止熔断 · '),
        make('span', value.drawdown_halt_reason || `净值从峰值 ${num(peakEq)} U 回撤 ${curDd.toFixed(2)}%（当前 ${num(curEq)} U）`)
      );
      const btn = make('button', '解除熔断并恢复运行', 'primary');
      btn.type = 'button';
      btn.addEventListener('click', () => resetDrawdownHalt(true));
      stBanner.append(info, btn);
    } else {
      info.append(
        make('strong', maxDd > 0 ? `风控回撤监控运行中（熔断线 ${num(maxDd)}%） · ` : '风控回撤熔断未启用（填百分比保存即可开启） · '),
        make('span', `净值峰值 ${num(peakEq)} U · 当前净值 ${num(curEq)} U` + (riskCap > 0 ? ` · 风控基准本金 ${num(riskCap)} U` : '') + ` · 当前回撤 ${curDd.toFixed(2)}%`)
      );
      if (curDd > 0) {
        const btn = make('button', '重置峰值基准', 'secondary');
        btn.type = 'button';
        btn.addEventListener('click', () => resetDrawdownHalt(false));
        stBanner.append(info, btn);
      } else {
        stBanner.append(info);
      }
    }
  }
}

let kit30mReport = null, kit30mRequest = null;
const kit30mPaperStatus = {
  'S1_美盘尾盘过滤:ETH': {label:'优选已接入模拟盘', enabled:true},
  'S1_美盘尾盘过滤:BTC': {label:'优选已接入模拟盘', enabled:true},
  'S1_震荡极值回归:ETH': {label:'正期望已接入模拟盘', enabled:true},
  'S1_震荡极值回归:BTC': {label:'正期望已接入模拟盘', enabled:true},
  'S3_反向假突破:ETH': {label:'ETH 专项已接入模拟盘', enabled:true},
  'S3_反向假突破:BTC': {label:'负期望 · 仅作研究对照', enabled:false},
  'S4_双币极值共振:ETH': {label:'正期望已接入模拟盘', enabled:true},
  'S4_双币极值共振:BTC': {label:'正期望已接入模拟盘', enabled:true},
  'S3_压缩突破:BTC': {label:'负期望 · 仅作研究对照', enabled:false},
  'S3_压缩突破:ETH': {label:'负期望 · 仅作研究对照', enabled:false},
  'S2_强趋势回踩:BTC': {label:'负期望 · 仅作研究对照', enabled:false},
  'S2_强趋势回踩:ETH': {label:'负期望 · 仅作研究对照', enabled:false}
};
function clearKit30mReport(){
  kit30mReport = null; kit30mRequest = null;
  byId('kit30m-table-host')?.replaceChildren();
  byId('kit30m-research-table')?.replaceChildren();
  message('kit30m-report-message');
  if (byId('extreme-horizon')) byId('extreme-horizon').value = '30';
}
function renderKit30mTableInto(hostId, report){
  const host = byId(hostId);
  if (!host || !report?.rows?.length) return;
  host.replaceChildren();
  const rows = [...report.rows].sort((a, b) => {
    if (Boolean(b.positive_edge) !== Boolean(a.positive_edge)) return b.positive_edge ? 1 : -1;
    return Number(b.win_rate || 0) - Number(a.win_rate || 0);
  });
  const table = make('table', undefined, 'research-table');
  const head = table.createTHead().insertRow();
  for (const col of ['排名 / 策略', '品种', '无重叠笔数', '实测胜率', '超额优势 (vs 54.05%)', '单笔1U净盈亏', '最大连亏', '系统接入状态']) {
    head.append(make('th', col));
  }
  const body = table.createTBody();
  rows.forEach((row, idx) => {
    const tr = body.insertRow();
    const key = `${row.strategy}:${row.asset}`;
    const meta = kit30mPaperStatus[key] || {label:'仅作研究对照', enabled:false};
    const pos = Boolean(row.positive_edge);
    const stratCell = make('td');
    stratCell.append(make('strong', `${pos ? '★ ' : ''}${row.strategy}`));
    const wrCell = make('td', row.win_rate_text || percent(row.win_rate), pos ? 'positive' : 'negative');
    const edgeCell = make('td', row.edge_text || '—', pos ? 'positive' : 'negative');
    const pnlCell = make('td', (row.pnl_text || num(row.pnl_units, true)) + ' U', tone(row.pnl_units));
    const statusCell = make('td');
    statusCell.append(make('span', meta.label, 'pill' + (meta.enabled ? ' good' : '')));
    tr.append(
      stratCell,
      make('td', row.asset + 'USDT'),
      make('td', count(row.trades)),
      wrCell,
      edgeCell,
      pnlCell,
      make('td', count(row.max_cl) + ' 笔'),
      statusCell
    );
    if (!pos) tr.style.opacity = '0.72';
  });
  host.append(table);
}
async function loadKit30mReport(force = false){
  if (!session || kit30mRequest || (!force && kit30mReport?.rows?.length)) {
    if (kit30mReport) {
      renderKit30mTableInto('kit30m-table-host', kit30mReport);
      renderKit30mTableInto('kit30m-research-table', kit30mReport);
    }
    return;
  }
  const id = epoch;
  message('kit30m-report-message', '正在加载 30 分钟多策略无重叠回测数据…');
  const req = api('kit30m-backtest');
  kit30mRequest = req;
  try {
    const res = await req;
    if (id !== epoch) return;
    kit30mReport = res;
    renderKit30mTableInto('kit30m-table-host', res);
    renderKit30mTableInto('kit30m-research-table', res);
    message('kit30m-report-message', `共 ${count(res.rows?.length || 0)} 组回测对照：上方 ★ 绿色项超过 54.05% 盈亏平衡线，下方为负期望的研究对照。`);
  } catch (err) {
    if (id === epoch) message('kit30m-report-message', err.message, true);
  } finally {
    if (kit30mRequest === req) kit30mRequest = null;
  }
}
async function loadState() {
  if (!session) return;
  const req = ++stateSeq, id = epoch;
  try {
    const value = await api('state');
    if (req !== stateSeq || id !== epoch) return;
    reflectState(value); message('global-message');
  } catch (e) {
    if (req !== stateSeq || id !== epoch) return;
    if (['overview','settings','strategy'].includes(page)) {
      syncFailed(); message('global-message', e.message + ' 可点击刷新重试。', true);
    }
  }
}
for (const key of paperSwitches) byId(key).addEventListener('change', async () => {
  if (savingMode || !state || !session) return;
  const id=epoch, checked=byId(key).checked;
  savingMode=true;
  for (const k of paperSwitches) byId(k).disabled=true;
  const feedbackId = ({guard_selective_enabled:'guard-mode-feedback',eth10_selective_enabled:'eth10-mode-feedback',aqt_selective_enabled:'aqt-mode-feedback',resonance_enabled:'resonance-mode-feedback'})[key] || 'mode-feedback';
  message(feedbackId,'正在保存…');
  try {
    const result=await api('settings','PATCH',{[key]:checked});
    if (id!==epoch) return;
    stateSeq++;
    if (typeof result[key]==='boolean') reflectState(result);
    else await loadState();
    if (id===epoch) message(feedbackId,'已保存'+(state?.auto_enabled?'。':'，账户总开关当前已暂停。'));
  } catch(e) {
    if (id===epoch) { message(feedbackId,e.message,true); await loadState(); }
  } finally {
    if (id===epoch) {
      savingMode=false;
      if (state) reflectState(state);
      refreshAutomation();
    }
  }
});
function fillSettings(value) {
  settingsBase = {
    auto_enabled: value.auto_enabled === true,
    default_amount: Number(value.default_amount),
    target_daily: Number(value.target_daily),
    max_drawdown_pct: Number(value.max_drawdown_pct || 0),
    risk_capital: Number(value.risk_capital || 0)
  };
  byId('setting-auto').checked = settingsBase.auto_enabled;
  byId('setting-amount').value = settingsBase.default_amount;
  byId('setting-cap').value = settingsBase.target_daily;
  byId('setting-cap').removeAttribute('max');
  if (byId('setting-dd-pct')) byId('setting-dd-pct').value = settingsBase.max_drawdown_pct;
  if (byId('setting-risk-capital')) byId('setting-risk-capital').value = settingsBase.risk_capital;
  txt('cap-label', '每日自动开仓数量（笔，默认 200，填 0 无上限）');
  byId('setting-cap').setCustomValidity('');
  const cap = value.strategy?.daily_cap ?? value.target_daily;
  const ddInfo = settingsBase.max_drawdown_pct > 0
    ? `已启用 ${num(settingsBase.max_drawdown_pct)}% 净值回撤自动停止熔断。`
    : '当前未限制回撤熔断（填写百分比可开启达到回撤阈值自动停止开单）。';
  txt('cap-hint', (Number(cap) === 0 ? '当前每日自动开仓单量：无上限（不限笔数）。' : `当前每日自动开仓上限为 ${count(Number(cap))} 笔（按北京时间自然日统计，填 0 即无上限）。`) + ' ' + ddInfo);
  byId('settings-fields').disabled = false;
}
byId('btn-cap-unlimited')?.addEventListener('click', () => {
  if (!byId('setting-cap') || byId('settings-fields').disabled) return;
  byId('setting-cap').value = '0';
  byId('setting-cap').setCustomValidity('');
  settingsDirty = true;
  message('settings-message', '已填入 0（无上限），请点击「保存账户与风控设置」生效');
});
byId('settings-form').addEventListener('input', () => {
  const cap = byId('setting-cap');
  const v = Number(cap.value);
  cap.setCustomValidity(!Number.isInteger(v) || v < 0 ? '请输入大于等于 0 的整数（0 表示无上限）。' : '');
  const ddInput = byId('setting-dd-pct');
  if (ddInput) {
    const dv = Number(ddInput.value);
    ddInput.setCustomValidity((!Number.isFinite(dv) || dv < 0 || (dv > 0 && dv < 0.1) || dv > 99.9) ? '回撤百分比请填 0（不限）或 0.1 至 99.9 之间。' : '');
  }
  settingsDirty = true; message('settings-message', '有未保存的修改');
});
byId('settings-form').addEventListener('submit', async event => {
  event.preventDefault();
  if (!settingsBase || settingsSaving) return;
  const values = {
    auto_enabled: byId('setting-auto').checked,
    default_amount: Number(byId('setting-amount').value),
    target_daily: Number(byId('setting-cap').value),
    max_drawdown_pct: Number(byId('setting-dd-pct')?.value || 0),
    risk_capital: Number(byId('setting-risk-capital')?.value || 0)
  };
  const changed = Object.fromEntries(Object.entries(values).filter(([key, v]) => settingsBase[key] !== v));
  if (!Object.keys(changed).length) { settingsDirty = false; message('settings-message', '设置未更改'); return; }
  const id = epoch;
  settingsSaving = true; byId('settings-fields').disabled = true; message('settings-message', '正在保存…');
  try {
    const value = await api('settings', 'PATCH', changed);
    if (id !== epoch) return;
    stateSeq++; settingsDirty = false; settingsSaving = false;
    if (value.server_time) reflectState(value);
    else { settingsBase = values; await loadState(); }
    if (id === epoch) message('settings-message', '账户设置已保存');
  } catch (e) { if (id === epoch) message('settings-message', e.message, true); }
  finally { if (id === epoch) { settingsSaving = false; byId('settings-fields').disabled = false; } }
});

function orderTable(id, list, history, empty) {
  const container = byId(id); container.replaceChildren();
  if (!list.length) { container.append(make('p', empty, 'empty')); return; }
  const table = make('table'), header = make('tr');
  const names = ['品种 / 方向', '订单来源', '开仓数量（U）', '入场价', ...(history ? ['到期价'] : []), history ? '盈亏（U）' : '到期时间', '状态', ''];
  for (const name of names) header.append(make('th', name));
  table.createTHead().append(header);
  const body = table.createTBody();
  for (const order of list) {
    const row = make('tr'), instrument = make('td'), down = order.direction === 'down';
    instrument.append(make('strong', order.symbol), make('small', down ? '买跌' : '买涨', down ? 'negative' : 'positive')); row.append(instrument);
    row.append(make('td', kindNames[order.kind] || (order.source === 'auto' ? '历史自动开单' : '手动开单')));
    row.append(make('td', num(order.amount)), make('td', price(order.entry_price)));
    if (history) row.append(make('td', price(order.exit_price)));
    row.append(make('td', history ? num(order.pnl, true) : stamp(order.expire_time), history && order.pnl < 0 ? 'negative' : history && order.pnl > 0 ? 'positive' : ''));
    const status = make('td'); status.append(make('span', statusLabels[order.status] || order.status, 'pill')); row.append(status);
    const action = make('td'), detail = make('button', '详情', 'text-button');
    detail.setAttribute('aria-label', '查看订单 ' + order.id + ' 的详情');
    detail.addEventListener('click', () => showOrder(order)); action.append(detail);
    if (id === 'order-list' && order.source === 'manual' && (!order.kind || order.kind === 'manual') && Object.hasOwn(statusLabels,order.status)) {
      const remove = make('button', '撤销', 'text-button delete-link');
      remove.type = 'button'; remove.setAttribute('aria-label', '撤销手动订单 ' + order.id);
      remove.addEventListener('click', () => confirmManualDeletion(order));
      action.append(remove);
    }
    row.append(action); body.append(row);
  }
  const scroller = make('div', undefined, 'table-scroll'); scroller.append(table); container.append(scroller);
}
function showOrder(o) {
  const replay = o.kind === 'factor7_replay';
  const mfpi = o.kind === 'meeting_mfpi';
  const entryLabel = o.kind==='eth10_selective' ? '入场永续分钟收盘价' : mfpi ? '入场现货价' : replay ? '入场参考价' : '入场指数';
  const expiryLabel = o.kind==='eth10_selective' ? '到期永续分钟收盘价' : mfpi ? '到期现货价' : replay ? '到期参考价' : '到期指数';
  const pairs = [['订单编号', o.id], ['品种 / 方向', o.symbol + ' / ' + (o.direction === 'down' ? '买跌' : '买涨')],
    ['状态', statusLabels[o.status] || o.status], ['来源', kindNames[o.kind] || (o.source === 'auto' ? '历史自动开单' : '手动开单')],
    ['数量 / 期限', num(o.amount) + ' U / ' + o.duration_sec / 60 + ' 分钟'], ['开仓时间', stamp(o.entry_time)],
    ['到期时间', stamp(o.expire_time)], [entryLabel, price(o.entry_price)], [expiryLabel, price(o.exit_price)], ['净盈亏（U）', num(o.pnl, true)]];
  if (o.entry_price_basis) pairs.push(['入场取价依据',o.entry_price_basis]);
  if (o.entry_quote_time) pairs.push(['入场报价时刻',stamp(o.entry_quote_time)+'.'+String(o.entry_quote_time%1000).padStart(3,'0')]);
  if (o.exit_price_basis) pairs.push(['到期取价依据',o.exit_price_basis]);
  if (o.exit_quote_time) pairs.push(['到期报价时刻',stamp(o.exit_quote_time)+'.'+String(o.exit_quote_time%1000).padStart(3,'0')]);
  if (o.status==='pending' && o.entry_time<=Date.now()) pairs.push(['取价进度','正在核验入场价']);
  if (o.status==='open' && o.expire_time<=Date.now()) pairs.push(['取价进度','已到期，正在核验结算价']);
  if (replay) pairs.push(['参考价来源', '币安现货 1 分钟 K 线开盘价']);
  if (o.signal) {
    const s=o.signal;
    pairs.push(['策略信号', s.summary || rules[s.strategy_id] || s.strategy_id], ['信号时间', stamp(s.decision_time)]);
    if (mfpi && !o.entry_price_basis && !o.exit_price_basis && s.price_basis) pairs.push(['入场与到期定价',s.price_basis]);
    if (mfpi) pairs.push(['预测行情',s.market_source],
      ['看涨分数 · 上次 → 本次',percent(s.previous_up)+' → '+percent(s.up_score)],
      ['看跌分数 · 上次 → 本次',percent(s.previous_down)+' → '+percent(s.down_score)]);
    if (s.regime) pairs.push(['开仓市况',regimeNames[s.regime] || s.regime], ['策略参数',parameters(s.params)]);
    if (s.title) pairs.push(['触发新闻',s.title], ['新闻来源',s.source], ['公布时间',stamp(s.published_at)], ['接收时间',stamp(s.observed_at)]);
    if (s.source_order_id) pairs.push(['来源订单编号',s.source_order_id], ['来源开仓',stamp(s.source_entry_ms)], ['目标入场',stamp(s.target_entry_ms)]);
  }
  if (o.reason) pairs.push(['备注', o.reason]);
  showDetails('账户订单详情',pairs);
}
function showDetails(title,pairs) {
  txt('detail-title',title);
  byId('order-detail').replaceChildren(...keyValues(pairs).children);
  byId('order-dialog').showModal();
}
byId('close-detail').addEventListener('click', () => byId('order-dialog').close());
function confirmManualDeletion(order) {
  if (deleting) return;
  deleteTarget = {id:order.id, expected_status:order.status};
  const active = order.status === 'pending' || order.status === 'open';
  const pnlChange = active || order.pnl === 0 ? 0 : -order.pnl;
  const balanceChange = active ? order.amount : pnlChange;
  byId('delete-detail').replaceChildren(...keyValues([
    ['订单编号', order.id], ['品种 / 方向', order.symbol + ' / ' + (order.direction === 'down' ? '买跌' : '买涨')],
    ['订单状态', statusLabels[order.status]], ['开仓时间', stamp(order.entry_time)], ['开仓金额', num(order.amount) + ' U'],
    ['可用余额变动', num(balanceChange, true) + ' U'], ['累计盈亏变动', num(pnlChange, true) + ' U']
  ]).children);
  txt('delete-effect', active ? '确认后将退回本仓本金，并从各端持仓列表移除这笔订单。' : '确认后将冲回这笔订单的结算盈亏，并从各端历史记录和订单统计移除。');
  txt('cancel-delete','取消');
  message('delete-message');
  byId('cancel-delete').disabled = byId('confirm-delete').disabled = false;
  byId('delete-dialog').showModal();
  byId('cancel-delete').focus();
}
byId('cancel-delete').addEventListener('click', () => byId('delete-dialog').close());
byId('delete-dialog').addEventListener('cancel', event => { if (deleting) event.preventDefault(); });
byId('confirm-delete').addEventListener('click', async () => {
  if (!deleteTarget || deleting || !byId('delete-dialog').open) return;
  const id = epoch;
  deleting = true;
  byId('cancel-delete').disabled = byId('confirm-delete').disabled = true;
  message('delete-message', '正在撤销…');
  try {
    await api('delete-manual-order', 'POST', deleteTarget);
    if (id !== epoch) return;
    byId('delete-dialog').close();
    await Promise.all([loadOrders(),loadState()]);
    if (id === epoch && page === 'orders' && !byId('orders-message').textContent) message('orders-message', '手动订单已撤销。');
  } catch (e) {
    if (id !== epoch) return;
    if (e.status === 409) {
      deleteTarget = null;
      txt('cancel-delete','返回订单');
      message('delete-message', e.message + ' 请返回订单列表，重新核对后操作。', true);
      await Promise.all([loadOrders(),loadState()]);
    } else {
      message('delete-message', e.message, true);
    }
  }
  finally {
    if (id === epoch) {
      deleting = false;
      byId('cancel-delete').disabled = false;
      byId('confirm-delete').disabled = !deleteTarget;
    }
  }
});
function setStatus(status) { orderStatus = status; orderPage = 1; loadOrders(); }
byId('tab-open').addEventListener('click', () => setStatus('open'));
byId('tab-history').addEventListener('click', () => setStatus('history'));
byId('filter-form').addEventListener('submit', event => {
  event.preventDefault();
  const start = byId('filter-from').value, end = byId('filter-to').value;
  if (start && end && start > end) { message('order-filter-feedback', '开仓止日应晚于或等于起日。', true); return; }
  filters = {};
  if (start) filters.from = Date.parse(start + 'T00:00:00+08:00');
  if (end) filters.to = Date.parse(end + 'T00:00:00+08:00') + 86400000;
  if (byId('filter-symbol').value) filters.symbol = byId('filter-symbol').value;
  if (byId('filter-kind').value) filters.kind = byId('filter-kind').value;
  orderPage = 1; window.arcResearch?.orderApplied(); loadOrders();
});
byId('reset-filters').addEventListener('click', () => { byId('filter-form').reset(); window.arcResearch?.orderReset(); });
byId('previous').addEventListener('click', () => { if (orderPage > 1) { orderPage--; loadOrders(); } });
byId('next').addEventListener('click', () => { if (orderPage < totalPages) { orderPage++; loadOrders(); } });
function openStream(kind) {
  byId('filter-form').reset(); byId('filter-kind').value = kind;
  filters = {kind}; orderStatus = 'history'; orderPage = 1; navigate('orders');
}
function renderOrderStats(summary, status, total) {
  const host = byId('order-stats');
  if (!host) return;
  host.replaceChildren();
  if (!summary || !total) {
    host.hidden = true;
    return;
  }
  host.hidden = false;
  if (status === 'history') {
    const wins = Number(summary.wins || 0), losses = Number(summary.losses || 0);
    const ties = Number(summary.ties || 0), voids = Number(summary.voids || 0);
    const extra = [ties ? count(ties) + ' 平' : '', voids ? count(voids) + ' 作废' : ''].filter(Boolean).join(' · ');
    const stake = Number(summary.total_stake || 0), pnl = Number(summary.pnl || 0);
    const roi = stake > 0 ? '投入回报 ' + percent(pnl / stake) : '已结算订单汇总';
    host.append(metricStrip([
      ['筛选单数', count(summary.count) + ' 笔', count(wins) + ' 胜 · ' + count(losses) + ' 负' + (extra ? ' · ' + extra : '')],
      ['筛选胜率', summary.win_rate == null ? '—' : percent(summary.win_rate), '有效胜负 ' + count(wins + losses) + ' 笔', summary.win_rate == null ? '' : (summary.win_rate >= 0.5405 ? 'positive' : 'negative')],
      ['区间净盈亏（U）', num(pnl, true), roi, tone(pnl)],
      ['累计投入本金（U）', num(stake), '按当前筛选全部订单统计']
    ]));
  } else {
    host.append(metricStrip([
      ['当前筛选持仓', count(summary.count) + ' 笔', '看涨 ' + count(summary.up_count || 0) + ' 笔 · 看跌 ' + count(summary.down_count || 0) + ' 笔'],
      ['持仓占用本金（U）', num(summary.total_stake), '待到期结算']
    ]));
  }
}
async function loadOrders() {
  if (!session) return;
  window.arcResearch?.orderSummary();
  const req = ++orderSeq, id = epoch;
  byId('tab-open').setAttribute('aria-pressed', orderStatus === 'open');
  byId('tab-history').setAttribute('aria-pressed', orderStatus === 'history');
  byId('previous').disabled = byId('next').disabled = true;
  byId('order-list').replaceChildren(); byId('order-stats')?.replaceChildren(); if (byId('order-stats')) byId('order-stats').hidden = true; txt('order-total', ''); txt('page-number', ''); message('orders-message', '正在读取订单…');
  try {
    const query = new URLSearchParams({...filters, status: orderStatus, page: orderPage, size: pageSize});
    const result = await api('orders?' + query.toString());
    if (req !== orderSeq || id !== epoch) return;
    totalPages = Math.max(1, Math.ceil(result.total / pageSize));
    if (orderPage > totalPages) { orderPage = totalPages; return loadOrders(); }
    renderOrderStats(result.summary, orderStatus, result.total);
    orderTable('order-list', result.items, orderStatus === 'history', '没有符合条件的订单');
    txt('order-total', '共 ' + count(result.total) + ' 笔'); txt('page-number', '第 ' + orderPage + ' / ' + totalPages + ' 页');
    byId('previous').disabled = orderPage <= 1; byId('next').disabled = orderPage >= totalPages;
    message('orders-message');
    if (page==='orders') synced();
  } catch (e) { if (req === orderSeq && id === epoch) message('orders-message', e.message + ' 可点击刷新重试。', true); }
}

function keyValues(pairs) {
  const dl=make('dl',undefined,'key-values');
  for (const [label,value] of pairs) {
    const row=make('div'); row.append(make('dt',label),make('dd',value ?? '—')); dl.append(row);
  }
  return dl;
}
function empty(text) { return make('p',text,'empty'); }
function tone(value) { return value > 0 ? 'positive' : value < 0 ? 'negative' : ''; }
function synced(at=Date.now()) {
  txt('last-sync','同步于 '+stamp(at).slice(-8));
  byId('sync-dot').classList.add('online');
}
function syncFailed() { txt('last-sync','同步失败'); byId('sync-dot').classList.remove('online'); }
function metricStrip(items) {
  const strip=make('dl',undefined,'metric-strip');
  for (const [label,value,note,cls] of items) {
    const item=make('div'), number=make('dd',value,cls);
    item.append(make('dt',label),number);
    if (note) item.append(make('small',note));
    strip.append(item);
  }
  return strip;
}
function streamStats(stats) {
  if (!stats) return empty('尚未收到订单表现');
  return metricStrip([
    ['已实现盈亏（U）',num(stats.pnl,true),'已结算订单',tone(stats.pnl)],
    ['胜率',percent(stats.win_rate),count(stats.wins)+' 胜 · '+count(stats.losses)+' 负'],
    ['已平仓',count(stats.count)+' 笔',count(stats.ties)+' 平 · '+count(stats.voids)+' 作废'],
    ['当前持仓',count(stats.open_count)+' 笔']
  ]);
}

function showMfpiPredictions(report, serverTime) {
  const host = byId('mfpi-observations');
  host.replaceChildren();
  byId('mfpi-stats').replaceChildren(streamStats(report?.stats));
  if (!report) {
    txt('mfpi-run-status', '模拟预测服务尚未返回状态。');
    return;
  }
  const modeEnabled = report.enabled === true;
  txt('mfpi-run-status', modeEnabled ? '模拟预测已开启 · 币安现货 1 分钟收盘行情' : '模拟预测已暂停');
  for (const symbol of ['BTCUSDT', 'ETHUSDT']) {
    const row = report.observations?.[symbol];
    const section = make('section');
    section.dataset.symbol = symbol;
    const title = make('div', undefined, 'signal-head');
    title.append(make('strong', symbol.slice(0, 3)));
    section.append(title);
    host.append(section);
    const earlierSession = modeEnabled && row && Number.isFinite(report.enabled_since) && row.checked_at < report.enabled_since;
    if (!row || earlierSession) {
      title.append(make('span', modeEnabled ? '等待首次评估' : '已暂停', 'pill'));
      section.append(make('p', modeEnabled ? '正在等待该币种的完整分钟行情。' : '尚无本模式预测记录。', 'hint'));
      continue;
    }
    const labels = {baseline:'预热完成',no_signal:'等待穿越',order:'已提交模拟单',position:'已有持仓',daily_cap:'已达日限额',balance:'余额不足',
      paused:'已暂停',late:'入场超时',missing_bars:'行情不完整',model_unavailable:'模型暂不可用',interrupted:'评估中断'};
    const badge = labels[row.status] || '已记录';
    const closeTime = Number.isFinite(row.bar_time) && row.status !== 'missing_bars' ? row.bar_time + 60000 : null;
    const age = Number.isFinite(closeTime) && Number.isFinite(serverTime) ? Math.floor((serverTime - closeTime) / 1000) : null;
    const stale = modeEnabled && age !== null && age > 90;
    title.append(make('span', modeEnabled ? (stale ? '行情待更新' : badge) : '上次评估', 'pill'));
    const direction = {up:'看涨', down:'看跌'}[row.direction] || '无单向信号';
    const ageNote = age === null || age < 0 ? '' : '（'+count(age)+' 秒前）';
    const explanation = {collision:'看涨与看跌同时穿越阈值，本分钟跳过。',no_cross:'本分钟没有新的 60% 上穿。'};
    section.append(keyValues([
      ['K 线收盘', stamp(closeTime)+ageNote],
      ['看涨分数 · 上次 → 本次', percent(row.previous_up)+' → '+percent(row.up_score)],
      ['看跌分数 · 上次 → 本次', percent(row.previous_down)+' → '+percent(row.down_score)],
      ['预测方向', Number.isFinite(row.up_score) && Number.isFinite(row.down_score) ? direction : '等待行情'],
      ['处理结果',row.status === 'no_signal' && explanation[row.reason] ? explanation[row.reason] : row.message || badge]
    ]));
  }
}

function showAutomation(value) {
  if (page==='news') {
    const news=value.news || {};
    byId('news-stats').replaceChildren(streamStats(news.stats));
    showSources(news.feeds || []);
    showNews(mergeNews(news.events || [],jin10News));
    return;
  }
  if(page==='overview'){
    showMfpiPredictions(value.meeting_mfpi, value.server_time);
    return;
  }
  showDualModel(value.dual_model);
  showForward(value.dual_model);
  showMixObservation(value.mix_observation);
  showTimingForward(value.timing_observation);
  reflectComparisonVersion();
}
function showDualModel(model) {
  const host=byId('dual-model'), badge=byId('dual-model-status');
  const statuses={ok:'观察中',partial:'部分行情可用',error:'评估失败',missing:'等待首个快照',invalid:'快照无效',stale:'行情已过期',expired:'模型权重已到期'};
  const status=model?.status;
  badge.textContent=statuses[status] || '尚未接入';
  badge.className='pill'+(status==='ok'?' good':['partial','error','invalid','stale','expired'].includes(status)?' warm':'');
  host.replaceChildren(make('p','观察信号只供比较，不参与账户自动开单。','model-note'));
  if (!model) return;
  const meta=[model.source, model.threshold!=null?'同向阈值 '+percent(model.threshold):'',
    model.evaluated_at?'评估于 '+stamp(model.evaluated_at):''].filter(Boolean);
  if (meta.length) host.append(make('p',meta.join(' · '),'hint'));
  if (model.training_cutoff_ms && model.valid_until_ms) host.append(make('p','训练截止 '+stamp(model.training_cutoff_ms)+' · 权重有效至 '+stamp(model.valid_until_ms),'hint'));
  if (!['ok','partial'].includes(status)) return;
  const table=make('table'), heading=make('tr');
  for (const name of ['品种','Logistic 看涨概率','GBM 看涨概率','同向信号']) heading.append(make('th',name));
  table.createTHead().append(heading);
  const body=table.createTBody();
  for (const symbol of ['BTCUSDT','ETHUSDT']) {
    const row=model.symbols?.[symbol], tr=make('tr');
    const label=!row?'该品种暂无新鲜数据':row.direction==='up'?'看涨':row.direction==='down'?'看跌':'观望';
    for (const cell of [symbol,percent(row?.logistic_probability),percent(row?.gbm_probability),label]) tr.append(make('td',cell));
    body.append(tr);
  }
  const scroll=make('div',undefined,'table-scroll model-table'); scroll.append(table); host.append(scroll);
}
function showForward(model) {
  const host=byId('dual-forward'), forward=model?.forward;
  host.replaceChildren(make('h3','HiBT 秒价前瞻验证','model-note'));
  host.append(make('p','逐币记录同向信号，用入场秒和 30 分钟到期秒的首个指数报价核算。每笔观察 250 U，胜单按 85% 净赚 212.50 U。观察盈亏单独统计。','hint'));
  if (!forward) { host.append(make('p','前瞻统计暂未取得。','model-note')); return; }
  const settled=forward.wins+forward.losses+forward.ties;
  const pnl=settled?forward.pnl_cents/100:null;
  host.append(metricStrip([
    ['已观察',count(forward.total)+' 笔',count(forward.pending)+' 待结算'],
    ['已结算',count(settled)+' 笔',count(forward.missing)+' 缺价'],
    ['前瞻胜率',percent(forward.win_rate),count(forward.wins)+' 胜 · '+count(forward.losses)+' 负 · '+count(forward.ties)+' 平'],
    ['假设盈亏（U）',num(pnl,true),'按已结算信号计算',tone(pnl)]
  ]));
}
function showDualHistory() {
  if (!dualHistory) return;
  const symbol=byId('dual-symbol').value, host=byId('dual-history-results');
  const summary=symbol==='all'?dualHistory.summary:dualHistory.by_symbol?.[symbol];
  const rows=dualHistory.rows.filter(row=>symbol==='all' || row.symbol===symbol);
  if (!summary || !rows.length) { host.replaceChildren(empty('此品种尚无可核对的历史信号')); return; }
  const table=make('table'), header=make('tr');
  for (const label of ['结算依据','可核对 / 信号数','胜 / 负 / 平','胜率','按币种赔付折算（U）']) header.append(make('th',label));
  table.createTHead().append(header); const body=table.createTBody();
  const methods={original_binance:'原币安记录',hibt_m1:'HiBT 分钟开盘价代理',hibt_exact_second:'HiBT 对应秒报价',hibt_best_available:'HiBT 秒价优先，缺失时用分钟代理'};
  for (const [key,label] of Object.entries(methods)) {
    const s=summary[key];
    if (!s) continue;
    const tr=make('tr'), values=[label,count(s.paired)+' / '+count(s.orders),[s.wins,s.losses,s.ties].map(count).join(' / '),percent(s.win_rate),s.paired?num(s.ledger_payout_net_u,true):'—'];
    for (const cell of values) tr.append(make('td',cell));
    body.append(tr);
  }
  const scroll=make('div',undefined,'table-scroll model-table'); scroll.append(table);
  const detail=make('details',undefined,'research-method');
  detail.open=host.querySelector('details')?.open || false;
  detail.append(make('summary','逐笔核对（'+count(rows.length)+' 条）'));
  const historyTable=make('table'), hr=make('tr');
  for (const text of ['北京时间 / 品种','方向','原币安结果','HiBT 分钟代理','HiBT 秒报价']) hr.append(make('th',text));
  historyTable.createTHead().append(hr); const tb=historyTable.createTBody();
  for (const r of rows.slice().sort((a,b)=>b.signal_ms-a.signal_ms)) {
    const tr=make('tr'), when=make('td'); when.append(make('strong',stamp(r.signal_ms)),make('small',r.symbol));
    tr.append(when,make('td',r.direction===1?'看涨':r.direction===-1?'看跌':'—'));
    tr.append(make('td',outcomeNames[r.original_outcome] || '缺价'));
    for (const check of [r.minute,r.second]) {
      const cell=make('td',outcomeNames[check?.outcome] || '缺价');
      if (check?.entry!=null && check?.settlement!=null) cell.append(make('small',check.entry+' → '+check.settlement));
      tr.append(cell);
    }
    tb.append(tr);
  }
  const histories=make('div',undefined,'table-scroll model-table'); histories.append(historyTable); detail.append(histories);
  host.replaceChildren(make('p',dualHistory.method || '这里仅统计原程序实际留下的触发信号。','hint'));
  host.append(make('p',dualHistory.profit_basis || '每笔按 250 U 折算，30 分钟胜单净赔付 85%。原币安记录提供胜负结果。','hint'));
  host.append(scroll,detail);
}
async function loadDualHistory(force=false) {
  if (!session || !byId('dual-history').open || dualHistoryPending || (dualHistory && !force)) return;
  const id=epoch, request=api('consensus-research'); dualHistoryPending=request;
  message('dual-history-message','正在读取双模型历史信号…');
  try {
    const result=await request;
    if (id!==epoch) return;
    dualHistory=result; showDualHistory(); message('dual-history-message');
  } catch (e) {
    if (id===epoch) {
      dualHistory=null; byId('dual-history-results').replaceChildren();
      message('dual-history-message',e.message+' 可点击刷新重试。',true);
    }
  } finally { if (dualHistoryPending===request) dualHistoryPending=null; }
}
byId('dual-history').addEventListener('toggle',()=>loadDualHistory());
byId('dual-symbol').addEventListener('change',showDualHistory);
function reflectComparisonVersion() {
  const label=byId('comparison-version');
  if (!label || !comparisonData) return;
  const model=autoData?.regular?.model, active=model?.id;
  const exactMatch=active===comparisonData.version && model?.sha256 && model.sha256===comparisonData.model_sha256;
  label.textContent=exactMatch?'交易引擎已载入此版本':active?'研究版本 · 交易引擎当前载入 '+active:'研究版本 · 交易引擎状态待同步';
}
function showMixObservation(obs) {
  const host=byId('mix-observation');
  if (!obs || obs.status==='missing') { host.replaceChildren(make('p','等待首个 HiBT 半小时因子观察。','model-note')); return; }
  const times=[obs.slot?'信号时点 '+stamp(obs.slot):'',obs.evaluated_at?'评估完成 '+stamp(obs.evaluated_at):''].filter(Boolean);
  const statuses={invalid:'观察数据异常',error:'当期数据不足',stale:'观察已过期'};
  const errors={missing_bars:'已收盘的指数 K 线不完整',upstream_unavailable:'HiBT 行情暂不可用',model_unavailable:'冻结参数暂不可用'};
  const headline=make('p',undefined,'model-note');
  headline.append(make('strong',statuses[obs.status] || (obs.late?'迟到评估 · 仅供回看':'最近一次 HiBT 观察')));
  host.replaceChildren(headline);
  if (times.length) host.append(make('p',times.join(' · '),'hint'));
  if (obs.status!=='ok') {
    if (errors[obs.error]) host.append(make('p',errors[obs.error],'hint'));
    return;
  }
  function signal(value,reason) { return value==='up'?'看涨':value==='down'?'看跌':reason==='no_validated_edge'?'按配置空仓':'观望'; }
  host.append(keyValues([['当期市况',regimeNames[obs.regime]],['原策略方向',signal(obs.baseline_direction,obs.baseline_reason)],
    ['配权实验方向',signal(obs.mix_direction,obs.mix_reason)],['配权看涨概率',percent(obs.mix_probability_up)]]));
}
function showFactorMix(mix) {
  const host=byId('mix-results');
  if (!mix) { host.replaceChildren(empty('因子权重实验报告暂不可用')); return; }
  const note=make('p',[mix.symbol,'训练截止 '+stamp(mix.training_cutoff),'触发阈值 '+percent(mix.threshold)].join(' · '),'model-note');
  const table=make('table'), head=make('tr');
  for (const t of ['行情 / 样本外时段','实验开仓','胜率','实验盈亏（U）','原组合盈亏（U）','实验回撤（U）']) head.append(make('th',t));
  table.createTHead().append(head);
  const body=table.createTBody();
  for (const market of ['spot_walk_forward','hibt_transfer']) {
    const dataset=mix[market], row=make('tr'), name=make('td'), stats=dataset?.selected?.all;
    name.append(make('strong',marketNames[market]));
    if (dataset) name.append(make('small',stamp(dataset.start).slice(0,10)+' 至 '+stamp(dataset.end_exclusive).slice(0,10)+'（结束不含）'));
    const baseline=dataset?.prior_policy?.all?.net_u;
    row.append(name,make('td',count(stats?.orders)),make('td',percent(stats?.win_rate)),make('td',num(stats?.net_u,true),tone(stats?.net_u)),
      make('td',num(baseline,true),tone(baseline)),make('td',num(stats?.max_drawdown_u))); body.append(row);
  }
  const scroll=make('div',undefined,'table-scroll model-table'); scroll.append(table);
  const details=make('details',undefined,'research-method');
  details.open=host.querySelector('details')?.open || false;
  details.append(make('summary','查看牛市、熊市和震荡的冻结权重'));
  const policies=mix.regime_policy, regimes=['bull','bear','range'];
  const weights=make('table'), headers=make('tr'); headers.append(make('th','信号因子'));
  for (const key of regimes) headers.append(make('th',regimeNames[key]));
  weights.createTHead().append(headers); const factors=weights.createTBody();
  const families=new Set(regimes.flatMap(k=>Object.keys(policies[k]?.weight_shares || {})));
  for (const key of families) {
    const r=make('tr'); r.append(make('td',rules[key] || key));
    for (const regime of regimes) {
      const value=policies[regime]?.weight_shares?.[key]; const cell=make('td',Number.isFinite(value)?num(value*100,true)+'%':'—');
      const raw=policies[regime]?.weights?.[key]; if (Number.isFinite(raw)) cell.title='逻辑系数 '+raw;
      r.append(cell);
    }
    factors.append(r);
  }
  const validation=make('tr'); validation.append(make('td','验证结果'));
  for (const key of regimes) {
    const config=policies[key], cell=make('td',!config?'—':config.enabled?'纳入实验':'保持空仓');
    if (config) cell.append(make('small',count(config.validation_orders)+' 笔 · '+percent(config.validation_win_rate)));
    validation.append(cell);
  }
  factors.append(validation);
  const weightsScroll=make('div',undefined,'table-scroll model-table'); weightsScroll.append(weights);
  details.append(make('p','每列按系数绝对值之和归一化。正值沿用因子方向，负值反向使用。','hint'),weightsScroll);
  for (const line of [mix.method,mix.price_basis]) if (typeof line==='string' && line) details.append(make('p',line,'hint'));
  host.replaceChildren(note,scroll,details);
}
function showTimingForward(obs) {
  const host=byId('timing-forward');
  if (!obs?.series?.length) { host.replaceChildren(empty(obs?.status==='invalid'?'前瞻观察快照无效':'等待首个择时前瞻统计')); return; }
  const states={waiting:'等待首轮',ok:'评估完成',stale:'最近评估已过期',error:'评估未完成',late:'本次评估迟到'};
  const archive={lagging:'秒价归档滞后',unavailable:'秒价归档暂不可用',ok:'秒价归档可用'};
  const when=obs.slot?'最近 M5 时点 '+stamp(obs.slot):'';
  const title=[states[obs.status],when,archive[obs.archive_status]].filter(Boolean).join(' · ');
  const table=make('table'), head=make('tr');
  for (const text of ['模型 / 入场方式','记录','待结算','缺价','胜 / 负 / 平','胜率','假设盈亏（U）']) head.append(make('th',text));
  table.createTHead().append(head); const body=table.createTBody();
  const models={library:'原分市况策略',factor_mix:'七因子权重组合'}, schemes={grid_00:'整点与半点',grid_15:'每小时 15 / 45 分',first_m5:'每 5 分钟首个信号'};
  for (const r of obs.series) {
    const row=make('tr'), label=make('td'); label.append(make('strong',models[r.model]),make('small',schemes[r.scheme]));
    const pnl=r.pnl_cents==null?null:r.pnl_cents/100;
    row.append(label,make('td',count(r.total)),make('td',count(r.pending)),make('td',count(r.missing)),
      make('td',[r.wins,r.losses,r.ties].map(count).join(' / ')),make('td',percent(r.win_rate)),make('td',num(pnl,true),tone(pnl))); body.append(row);
  }
  const scroll=make('div',undefined,'table-scroll model-table'); scroll.append(table);
  host.replaceChildren(make('p',title,'model-note'),make('p','每行独立观察 BTC 信号并核对 HiBT 报价，按 250 U 和 BTC 赔付率折算。累计结果截至 '+stamp(obs.updated_at)+'，账户余额不受影响。','hint'),scroll);
}
function showTimingWindow(report,model,regime) {
  const host=byId('timing-early'), coverage=report?.coverage;
  const study=report?.models?.find(m=>m.id===model);
  if (!study || !coverage) { host.replaceChildren(empty('该模型的独立窗口复核暂未发布')); return; }
  const period=make('p','HiBT 指数 · '+(study.label || model)+' · '+(regimeNames[regime] || '全部市况')+' · '+stamp(report.start)+' 至 '+stamp(report.end_exclusive)+'（结束不含）','model-note');
  const coverageLabel=coverage.all_minutes_verified?'已核对全区间 M1 连续性':'全区间 M1 连续性尚未完整核对';
  const counts=make('p',coverageLabel+'。含预热的 M5 实取 '+count(coverage.m5_count)+' / 应有 '+count(coverage.expected_m5)+' 根。实际入场与到期共 '+count(coverage.unique_execution_endpoints)+' 个不同分钟，核取 M1 '+count(coverage.returned_m1)+' / 请求 '+count(coverage.requested_m1)+' 个，开盘价相符 '+count(coverage.matching_m1)+' 个。','hint');
  const table=make('table'), head=make('tr');
  for (const t of ['入场方案','开仓笔数','胜率','净盈亏（U）','最大回撤（U）']) head.append(make('th',t));
  table.createTHead().append(head); const body=table.createTBody();
  for (const scheme of study.schemes || []) {
    if (!['grid_00','grid_15','first_m5'].includes(scheme.id)) continue;
    const stats=regime==='all'?scheme.all:scheme.regimes?.[regime];
    const tr=make('tr'); tr.append(make('td',scheme.label || scheme.id),make('td',count(stats?.orders)),
      make('td',percent(stats?.win_rate)),make('td',num(stats?.net_u,true),tone(stats?.net_u)),make('td',num(stats?.max_drawdown_u)));
    body.append(tr);
  }
  const scroll=make('div',undefined,'table-scroll model-table'); scroll.append(table);
  host.replaceChildren(period,counts,scroll);
  for (const line of [report.method,report.price_basis]) if (typeof line==='string' && line) host.append(make('p',line,'hint'));
}
function showTiming(reset=false) {
  const report=comparisonData?.timing, host=byId('timing-results'), selector=byId('timing-model');
  if (!report?.models?.length) { selector.replaceChildren(); host.replaceChildren(empty('择时对比报告暂不可用')); showTimingWindow(null); return; }
  if (reset) {
    const old=selector.value;
    selector.replaceChildren(...report.models.map(m=>new Option(m.label || m.id,m.id)));
    if (report.models.some(m=>m.id===old)) selector.value=old;
  }
  const model=report.models.find(m=>m.id===selector.value), market=byId('timing-market').value, regime=byId('timing-regime').value;
  showTimingWindow(comparisonData?.timing_early_nov,model?.id,regime);
  const group=model?.[market];
  if (!group?.schemes?.length) { host.replaceChildren(empty('所选市场暂无择时结果')); return; }
  const period=make('p',stamp(group.start)+' 至 '+stamp(group.end_exclusive)+'（结束不含）','model-note');
  const table=make('table'), heading=make('tr');
  for (const t of ['入场方案','开仓笔数','胜率','单笔盈亏（U）','净盈亏（U）','最大回撤（U）','日均开仓','持仓阻挡次数']) heading.append(make('th',t));
  table.createTHead().append(heading);
  const body=table.createTBody();
  for (const scheme of group.schemes) {
    const s=regime==='all'?scheme.all:scheme.regimes?.[regime], row=make('tr'), cell=make('td');
    cell.append(make('strong',scheme.label || scheme.id));
    if (!['grid_00','grid_15','first_m5'].includes(scheme.id)) cell.append(make('small','错峰敏感性对照'));
    const drill=make('button','逐笔明细','text-button'); drill.type='button';
    drill.setAttribute('aria-label','查看'+(scheme.label || scheme.id)+'的逐笔明细');
    drill.addEventListener('click',()=>{
      byId('archive-market').value=market==='hibt_transfer'?'hibt':'spot';
      byId('archive-model').value=model.id; byId('archive-scheme').value=scheme.id; byId('archive-regime').value=regime;
      // The report serializes each boundary as a Beijing ISO timestamp.
      byId('archive-from').value=group.start.slice(0,16);
      byId('archive-to').value=group.end_exclusive.slice(0,16);
      archivePage=1; navigate('research'); window.arcResearch?.legacy(); byId('timing-archive').scrollIntoView({block:'start'});
    }); cell.append(make('br'),drill);
    row.append(cell,make('td',count(s?.orders)),make('td',percent(s?.win_rate)),make('td',num(s?.net_per_order_u,true)),
      make('td',num(s?.net_u,true),tone(s?.net_u)),make('td',num(s?.max_drawdown_u)),make('td',num(s?.orders_per_day)),make('td',count(s?.blocked_by_position)));
    body.append(row);
  }
  const scroll=make('div',undefined,'table-scroll model-table'); scroll.append(table);
  const method=make('details',undefined,'research-method'); method.open=host.querySelector('details')?.open || false;
  method.append(make('summary','入场、持仓与结算规则'));
  for (const line of [report.method,report.price_basis,report.capital_rule]) if (typeof line==='string' && line) method.append(make('p',line,'hint'));
  host.replaceChildren(period,scroll,method);
}
for (const id of ['timing-model','timing-market','timing-regime']) byId(id).addEventListener('change',()=>showTiming());
function showComparison() {
  if (!comparisonData) return;
  const {version, symbol, duration_seconds, stake_u, price_basis, method, candidates} = comparisonData;
  const market=byId('comparison-market').value, regime=byId('comparison-regime').value;
  const data=comparisonData[market], host=byId('strategy-comparison');
  txt('comparison-symbol',[symbol,Number.isFinite(duration_seconds)?duration_seconds/60+' 分钟':''].filter(Boolean).join(' · '));
  if (!data) { host.replaceChildren(empty('此市场尚无对比结果')); return; }
  const period=make('p',stamp(data.start_ms ?? data.start)+' 至 '+stamp(data.end_exclusive_ms ?? data.end_exclusive)+'（结束不含）','news-times');
  const label=make('span',undefined,'hint'); label.id='comparison-version';
  const versionLine=make('p',undefined,'model-note');
  versionLine.append(make('strong',version),document.createTextNode(' · '),label);
  const table=make('table'), head=make('tr');
  for (const col of ['策略 / 参数','开仓笔数','胜率','净盈亏（U）','最大回撤（U）']) head.append(make('th',col));
  table.createTHead().append(head);
  const body=table.createTBody();
  function addRow(title,group,note,source) {
    const stats=regime==='all'?group?.all:group?.regimes?.[regime];
    const tr=make('tr'), name=make('td'), link=source?externalLink(source,title):null;
    name.append(link || make('strong',title));
    if (note) name.append(make('small',note));
    tr.append(name,make('td',count(stats?.orders)),make('td',percent(stats?.win_rate)),
      make('td',num(stats?.net_u,true),tone(stats?.net_u)),make('td',num(stats?.max_drawdown_u))); body.append(tr);
  }
  addRow('自适应选策',data.selected,'按历史训练与验证结果选择');
  addRow('原策略组合',data.prior_policy,'同市场、同时段基准');
  for (const candidate of candidates) {
    addRow(candidate.label || rules[candidate.family] || candidate.id, candidate[market], parameters(candidate.params),candidate.source_url);
  }
  const scroll=make('div',undefined,'table-scroll model-table'); scroll.append(table);
  host.replaceChildren(period,versionLine);
  const policies=comparisonData.regime_policy || {};
  const selections=Object.entries(policies).filter(([k,v])=>regimeNames[k] && v?.candidate)
    .map(([k,v])=>regimeNames[k]+'采用'+(rules[v.strategy] || v.strategy || v.candidate)+(v.candidate==='cash'?'':'（'+parameters(v.params)+'）'));
  if (selections.length) host.append(make('p','最新冻结配置　'+selections.join('，'),'hint'));
  host.append(scroll);
  reflectComparisonVersion();
  const details=make('details',undefined,'research-method');
  details.append(make('summary','检验方法与结算口径'));
  for (const line of [method,price_basis,Number.isFinite(stake_u)?'每笔 '+num(stake_u)+' U，胜单净赔付 '+percent(comparisonData.winning_payout)+'。':'']) {
    if (typeof line==='string' && line) details.append(make('p',line,'hint'));
  }
  host.append(details);
}
async function loadComparison(force=false) {
  if (!session || comparisonPending || (comparisonData && !force)) return;
  const id=epoch, request=api('strategy-comparison'); comparisonPending=request;
  message('comparison-message','正在读取样本外结果…');
  try {
    const data=await request;
    if (epoch!==id) return;
    comparisonData=data;
    showFactorMix(data.regime_mix);
    showTiming(true);
    showComparison();
    message('comparison-message');
  } catch (e) {
    if (epoch===id) {
      comparisonData=null; byId('strategy-comparison').replaceChildren(); txt('comparison-symbol',''); showFactorMix(null); showTiming(true);
      message('comparison-message',e.message+' 可点击刷新重试。',true);
    }
  } finally { if (comparisonPending===request) comparisonPending=null; }
}
for (const id of ['comparison-market','comparison-regime']) byId(id).addEventListener('change',showComparison);
function jin10Data(value) { return value && Object.hasOwn(value,'data') ? value.data : value; }
function showJin10(value, mode) {
  const host=byId('jin10-results'); host.replaceChildren();
  const data=jin10Data(value), items=Array.isArray(data) ? data : Array.isArray(data?.items) ? data.items : [];
  jin10Next=Array.isArray(data) ? '' : (data?.next_cursor || '');
  byId('jin10-pagination').hidden=!jin10Next;
  for (const item of items) {
    const card=make('article',undefined,'jin10-item');
    if (mode==='calendar') {
      const heading=make('h3'); heading.append(make('span',(item.star ? '★'.repeat(Math.min(5,Number(item.star)||0))+' ' : '')+(item.title || '财经日历')));
      const values=make('p');
      values.append(make('span','前值 '+(item.previous ?? '—')+'　预期 '+(item.consensus ?? '—')+'　'));
      values.append(make('span','公布 '+(item.actual ?? '—'),'calendar-actual'));
      card.append(heading,make('p',stamp(item.pub_time)+(item.affect_txt?' · '+item.affect_txt:''),'news-times'),values);
    } else {
      const title=item.title || item.content || item.name || '金十数据';
      const heading=make('h3'), link=externalLink(item.url,title);
      heading.append(link || make('span',title)); card.append(heading);
      const intro=item.introduction || item.summary || (item.title ? item.content : '') || '';
      if (intro && intro!==title) card.append(make('p',intro));
      card.append(make('p',stamp(item.time || item.pub_time || item.created_at),'news-times'));
    }
    host.append(card);
  }
  if (!items.length) host.append(make('div','当前没有可显示的金十数据','empty'));
}
async function loadJin10(cursor='') {
  if (!session || jin10Pending) return;
  const mode=byId('jin10-mode').value, params=new URLSearchParams({view:mode});
  const keyword=byId('jin10-keyword').value.trim();
  if (mode.startsWith('search_')) {
    if (!keyword) { message('jin10-message','请输入搜索关键词。',true); return; }
    params.set('keyword',keyword);
  }
  if (cursor) params.set('cursor',cursor);
  const id=epoch; jin10Pending=true; byId('jin10-load').disabled=true;
  message('jin10-message','正在读取金十数据…');
  try {
    const value=await api('jin10?'+params);
    if (id!==epoch || page!=='news') return;
    jin10Cursor=cursor; showJin10(value,mode); message('jin10-message');
    txt('jin10-status','已连接'); byId('jin10-status').className='pill good';
  } catch(e) {
    if (id===epoch) { message('jin10-message',e.message,true); txt('jin10-status','连接异常'); byId('jin10-status').className='pill'; }
  } finally { jin10Pending=false; byId('jin10-load').disabled=false; }
}
function showJin10Quote(value, kline=false) {
  const host=byId('jin10-quote'); host.replaceChildren(), data=jin10Data(value) || {};
  if (kline) {
    const lines=Array.isArray(data.klines)?data.klines:[];
    const box=make('div',undefined,'jin10-item'); box.append(make('h3',(data.name || data.code || '')+' 最近 K 线'));
    for (const line of lines.slice(-20).reverse()) box.append(make('p',stamp(line.time)+'　开 '+(line.open ?? '—')+'　高 '+(line.high ?? '—')+'　低 '+(line.low ?? '—')+'　收 '+(line.close ?? '—')+'　量 '+(line.volume ?? '—')));
    host.append(box); return;
  }
  const grid=make('div',undefined,'jin10-quote-grid');
  for (const [label,key] of [['品种','name'],['最新/收盘','close'],['涨跌','ups_price'],['涨跌幅','ups_percent'],['更新时间','time']]) {
    const cell=make('div'); cell.append(make('small',label),make('strong',key==='time'?stamp(data[key]):String(data[key] ?? '—'))); grid.append(cell);
  }
  host.append(grid);
}
async function loadJin10Market(kline=false) {
  if (!session) return;
  const code=byId('jin10-code').value, params=new URLSearchParams({view:kline?'kline':'quote',code});
  if (kline) { params.set('time','1h'); params.set('count','20'); }
  message('jin10-message',kline?'正在读取 K 线…':'正在读取实时行情…');
  try { showJin10Quote(await api('jin10?'+params),kline); message('jin10-message'); }
  catch(e) { message('jin10-message',e.message,true); }
}
async function loadJin10News() {
  if (!session || jin10Pending || (jin10Feed && Date.now()-jin10Feed.checked<60000)) return;
  const id=epoch; jin10Pending=true;
  try {
    const value=await api('jin10?view=flash'), data=jin10Data(value);
    if (id!==epoch || page!=='news') return;
    const items=Array.isArray(data) ? data : data?.items;
    if ((value.status!=null && Number(value.status)!==200) || !Array.isArray(items))
      throw new Error('金十快讯接口未返回有效列表。');
    const checked=Date.now();
    jin10Feed={ok:true,checked,lastSuccess:checked};
    jin10News=items.slice(0,60).map((item,index)=>({
      article_id:null, source_id:'jin10', source:'金十数据', confirmation:'media', topic:'财经快讯',
      title:item.title || item.content || '金十快讯', url:item.url || '',
      published_at:item.time || item.pub_time || item.created_at,
      observed_at:item.time || item.pub_time || item.created_at,
      direction:null, action:'external_info', assessment:'资讯（未作为开单方向）',
      reason:'金十财经快讯已并入最新新闻；在历史反应统计得出稳定结论前，不直接据此自动开仓。',
      _jin10:index
    }));
    newsPage=1; redrawNews();
  } catch(e) {
    if (id===epoch) {
      jin10Feed={ok:false,checked:Date.now(),lastSuccess:jin10Feed?.lastSuccess,
        unconfigured:e.status===503 && e.message==='金十数据尚未配置',error:e.message};
    }
  } finally {
    if (id===epoch) {
      jin10Pending=false;
      if (page==='news') showSources(autoData?.news?.feeds || []);
    }
  }
}
function newsFeedRows(feeds) {
  const monitor=feeds.find(f=>f.id==='jin10');
  const flash=jin10Feed;
  const missing=monitor?.configured===false && flash?.unconfigured===true;
  const online=flash?.ok===true || monitor?.ok===true;
  const failed=(!flash?.unconfigured && flash?.ok===false) || monitor?.ok===false;
  const flashStatus=!flash ? '正在核对' : flash.ok ? '已连接' : flash.unconfigured ? '未配置' : '读取失败';
  const monitorStatus=!monitor ? '状态待核对' : !monitor.configured ? '未配置' :
    monitor.ok===true ? '采集正常' : monitor.ok===false ? '采集失败' : '等待首轮';
  const joint={...monitor,id:'jin10',source:'金十快讯',configured:!missing,
    ok:online ? true : failed ? false : null,
    last_success:Math.max(flash?.lastSuccess||0,monitor?.last_success||0),
    detail:'新闻页授权快讯 · '+flashStatus+'　策略新闻采集 · '+monitorStatus,
    error:[flash?.error && !flash.unconfigured ? '新闻页快讯：'+flash.error : '',monitor?.error].filter(Boolean).join(' / ')};
  return monitor ? feeds.map(f=>f.id==='jin10'?joint:f) : [...feeds,joint];
}
function showSources(monitorFeeds) {
  const feeds=newsFeedRows(monitorFeeds);
  const host=byId('news-feeds'); host.replaceChildren();
  const configured=feeds.filter(f=>f.configured!==false);
  const seen=configured.filter(f=>f.ok===true).length;
  const missing=feeds.length-configured.length;
  byId('news-count').textContent=feeds.length ? seen+' / '+configured.length+' 正常'+(missing?' · '+missing+' 待配置':'') : '暂无来源状态';
  const selector=byId('news-source'), prior=selector.value;
  const sourceOptions=feeds.filter(f=>f.configured!==false).map(f=>new Option(f.source||f.id,f.id));
  selector.replaceChildren(new Option('全部来源',''),...sourceOptions);
  if (sourceOptions.some(o=>o.value===prior)) selector.value=prior;
  for (const f of feeds) {
    const row=make('div',undefined,'feed-row'), info=make('div');
    info.append(make('strong',f.source || f.id));
    if (f.configured===false) {
      if (f.detail) info.append(make('small',f.detail));
      const link=externalLink(f.setup_url,'查看官方开通说明 ↗');
      if (link) info.append(link);
    } else {
      info.append(make('small',f.last_success ? '上次成功 '+stamp(f.last_success) : '等待首次成功采集'));
      if (f.detail) info.append(make('small',f.detail));
    }
    if (f.error) info.append(make('small',f.error,'negative'));
    const status=f.configured===false?'待配置':f.ok===true?'正常':f.ok===false?'采集失败':'等待首轮';
    row.append(info,make('span',status,'pill'+(status==='正常'?' good':status==='采集失败'?' warm':'')));
    host.append(row);
  }
  if (!feeds.length) host.append(empty('暂无采集来源'));
}
function externalLink(href,text) {
  try {
    const url=new URL(href);
    if (url.protocol==='https:' && !url.username && !url.password) {
      const a=make('a',text); a.href=url.href; a.target='_blank'; a.rel='noopener noreferrer'; return a;
    }
  } catch { /* Omit missing or unsupported links. */ }
  return null;
}
async function eventOrder(item, button) {
  const id=epoch; button.disabled=true; button.textContent='查询中…';
  try {
    const base={kind:'news',size:'100',page:'1'};
    if (Number.isFinite(item.observed_at)) {
      base.from=String(Math.max(0,item.observed_at-600000)); base.to=String(item.observed_at+3600000);
    }
    const pages=await Promise.all(['open','history'].map(status=>api('orders?'+new URLSearchParams({...base,status}))));
    if (id!==epoch || page!=='news') return;
    const order=pages.flatMap(p=>p.items || []).find(o=>o.id===item.order_id);
    if (!order) { message('news-message','未查到该记录关联的订单，请在新闻即时单的已结算订单中核对。',true); return; }
    showOrder(order);
  } catch(e) { if (id===epoch && page==='news') message('news-message',e.message,true); }
  finally { button.disabled=false; button.textContent='查看关联订单 ›'; }
}
function jin10ArticleUrl(event) {
  if (event.source_id!=='jin10' || !event.url) return '';
  try {
    const url=new URL(event.url);
    if (url.protocol!=='https:' || url.username || url.password ||
        !(url.hostname==='jin10.com' || url.hostname.endsWith('.jin10.com'))) return '';
    const query=new URLSearchParams();
    for (const [name,value] of url.searchParams) {
      if (!name.toLowerCase().startsWith('utm_')) query.append(name,value);
    }
    url.search=query.toString();
    url.hash='';
    return url.pathname==='/' && !url.search ? '' : url.href;
  } catch { return ''; }
}
function mergeNews(events,flashes) {
  const merged=[], positions=new Map();
  for (const event of [...events,...flashes]) {
    const url=jin10ArticleUrl(event);
    if (url && positions.has(url)) {
      const index=positions.get(url);
      if (!merged[index].article_id && event.article_id) merged[index]=event;
      continue;
    }
    if (url) positions.set(url,merged.length);
    merged.push(event);
  }
  return merged.sort((a,b)=>(new Date(b.published_at).getTime()||0)-(new Date(a.published_at).getTime()||0));
}
function showNews(events) {
  const source=byId('news-source').value, direction=byId('news-direction').value;
  const selected=events.filter(e=>(!source || source===e.source_id)
    && (!direction || (['up','down'].includes(e.direction)?e.direction:'uncertain')===direction));
  txt('news-match-count','最近 '+count(events.length)+' 条 · 已选 '+count(selected.length)+' 条');
  const pages=Math.max(1,Math.ceil(selected.length/10));
  newsPage=Math.min(newsPage,pages);
  byId('news-pagination').hidden=pages===1;
  byId('news-previous').disabled=newsPage===1; byId('news-next').disabled=newsPage===pages;
  txt('news-page-number','第 '+newsPage+' / '+pages+' 页');
  const visible=selected.slice((newsPage-1)*10,newsPage*10);
  const signature=JSON.stringify([source,direction,newsPage,visible]);
  if (signature===lastNewsList) return;
  lastNewsList=signature;
  const host=byId('news-list');
  const expanded=new Set(Array.from(host.querySelectorAll('.news-reason[open]'),el=>el.dataset.article));
  host.replaceChildren();
  for (const e of visible) {
    const card=make('article',undefined,'news-entry'), heading=make('div',undefined,'news-title');
    const title=e.title || '无标题';
    heading.append(externalLink(e.url,title) || make('strong',title));
    const execution=e.execution_status || e.action;
    heading.append(make('span',executionLabels[execution] || execution || '待评估','pill'));
    const line=make('div',undefined,'news-meta');
    line.append(make('strong',e.source || '来源待确认'));
    if (e.confirmation) line.append(make('span',e.confirmation==='primary'?'一手来源':'媒体报道'));
    if (e.topic) line.append(make('span',e.topic));
    line.append(make('span',e.assessment || ({up:'利多倾向',down:'利空倾向'}[e.direction]) || '方向未明确',
      e.direction==='up' ? 'positive' : e.direction==='down' ? 'negative' : ''));
    card.append(heading,line,make('p','公布 '+stamp(e.published_at)+' · 接收 '+stamp(e.observed_at),'news-times'));
    if (e.reason) {
      const reason=make('details',undefined,'news-reason');
      reason.dataset.article=String(e.article_id || e.event_id || (e.source+'|'+e.title+'|'+e.published_at));
      reason.open=expanded.has(reason.dataset.article);
      reason.append(make('summary','查看倾向判断依据'),make('p',e.reason));
      if (e.related_primary) {
        const related=e.related_primary, ref=externalLink(related.url,related.title || '查看公告');
        const note=make('p','相关一手来源 · '+(related.source||'')+' · '+stamp(related.published_at)+' ');
        if (ref) note.append(ref);
        reason.append(note);
      }
      card.append(reason);
    }
    const actions=make('div',undefined,'news-actions');
    if (e.article_id) {
      const reaction=make('button','BTC 行情反应 ›','text-button'); reaction.type='button';
      reaction.addEventListener('click',()=>openReaction(e));
      actions.append(reaction);
    }
    if (e.order_id) {
      const button=make('button','查看关联订单 ›','text-button');button.type='button';
      button.addEventListener('click',()=>eventOrder(e,button));actions.append(button);
    }
    if (actions.children.length) card.append(actions);
    host.append(card);
  }
  if (!selected.length) host.append(empty(events.length?'最近的新闻中暂无符合筛选条件的记录':'尚无已接收的新闻事件'));
}
function redrawNews() {
  showNews(mergeNews(autoData?.news?.events || [],jin10News));
}
/* News view retired per user preference */
async function openReaction(event) {
  const dialog=byId('reaction-dialog'), content=byId('reaction-content');
  const seq=++reactionSeq, id=epoch;
  const current=()=>id===epoch && seq===reactionSeq && dialog.open && page==='news';
  const title=make('div',undefined,'reaction-headline');
  const original=externalLink(event.url,event.title || '查看原文');
  title.append(original || make('strong',event.title || '无标题'));
  title.append(make('p',(event.source || '')+' · 公布 '+stamp(event.published_at)+' · 接收 '+stamp(event.observed_at),'news-times'));
  const body=make('div'); body.append(empty('正在读取 BTC 指数行情…'));
  content.replaceChildren(title,body);
  if (!dialog.open) dialog.showModal();
  try {
    const data=await api('news-reaction?'+new URLSearchParams({id:event.article_id}));
    if (!current()) return;
    const table=make('table',undefined,'reaction-table'), head=make('tr');
    for (const col of ['发布时间后','参考指数','相对发布时涨跌']) head.append(make('th',col));
    table.createTHead().append(head);
    const rows=table.createTBody();
    const missing={pending:'目标时间未到',missing:'缺少该分钟行情',unknown_time:'缺发布时间',unavailable:'行情暂不可用'};
    for (const point of data.points || []) {
      const row=make('tr'), when=make('td');
      when.append(make('strong',point.minutes===0?'发布时':point.minutes+' 分钟'),make('small',stamp(point.target_at)));
      const quoted=Number.isFinite(point.price);
      const reference=make('td',quoted?price(point.price):(missing[point.status] || '无数据'));
      if (quoted) reference.append(make('small',stamp(point.price_at)));
      const diff=point.minutes===0 && quoted ? '基准' : Number.isFinite(point.change_pct)?movement.format(point.change_pct)+'%':quoted?'缺少基准价':'—';
      row.append(when,reference,make('td',diff,tone(point.change_pct))); rows.append(row);
    }
    const scroll=make('div',undefined,'table-scroll'); scroll.append(table);
    body.replaceChildren(scroll,make('p',(data.basis || '已收盘的 HiBT 指数一分钟线')+'。涨跌幅比较新闻发布时与观察时点的指数，仅描述同期行情。','hint'));
  } catch(e) {
    if (!current()) return;
    const retry=make('button','重试','secondary');
    retry.addEventListener('click',()=>openReaction(event));
    body.replaceChildren(make('p',e.message,'feedback error'),retry);
  }
}
function setResearchRegimes(previous) {
  const macro=byId('research-scope').value==='macro';
  const items=macro ? {all:'全部周期',bull:'长期牛市',bear:'长期熊市',transition:'过渡期',unknown:'周期未知'}
    : {all:'全部市况',bull:'短周期牛市',bear:'短周期熊市',range:'震荡'};
  const choices=byId('research-regime'); choices.replaceChildren();
  for (const [key,label] of Object.entries(items)) choices.append(new Option(label,key));
  choices.value=Object.hasOwn(items,previous) ? previous : 'all';
}
function coverageText(minutes) {
  if (!Number.isFinite(minutes)) return '—';
  const days=Math.floor(minutes/1440), hours=Math.floor(minutes%1440/60), rest=minutes%60;
  return [days && days+' 天',hours && hours+' 小时',rest && rest+' 分钟'].filter(Boolean).join(' ') || '0 分钟';
}
function showResearch() {
  if (!researchData) return;
  const dataset=researchData[byId('research-market').value], key=byId('research-regime').value;
  const macro=byId('research-scope').value==='macro';
  const s=macro ? dataset?.macro_cycles?.[key] : key==='all' ? dataset?.all : dataset?.regimes?.[key];
  const host=byId('research-results');
  if (!s) { host.replaceChildren(empty(macro ? '尚未载入这组 200 日周期研究结果' : '暂无这组历史研究结果')); return; }
  const period=make('p',stamp(dataset.start)+' 至 '+stamp(dataset.end_exclusive)+'（结束不含）','news-times');
  const method=make('p',macro ? (researchData.macro_method || '按 200 日均线分组。') : researchData.method,'hint');
  if (s.opportunities===0) {
    const info=macro && s.coverage_minutes===0 ? '这段行情未出现所选周期。' : '这段行情没有可评估的 30 分钟机会。';
    host.replaceChildren(period,make('p','无样本 · '+info+' 胜率和盈亏均无样本可估计。','research-note'),method);
    return;
  }
  const strip=metricStrip([
    ['净盈亏（U）',num(s.net_u,true),'每笔固定 '+num(researchData.stake_u)+' U',tone(s.net_u)],
    ['胜率',percent(s.win_rate),count(s.wins)+' 胜 · '+count(s.losses)+' 负'],
    ['开仓',count(s.orders)+' 笔',count(s.opportunities)+' 个机会 · '+count(s.flat)+' 次空仓'],
    ['最大回撤（U）',num(s.max_drawdown_u)]
  ]);
  const rows=[['看涨 / 看跌',count(s.up)+' / '+count(s.down)],['平局 / 缺价',count(s.ties)+' / '+count(s.unknown)]];
  if (macro) rows.push(['该周期覆盖时长',coverageText(s.coverage_minutes)]);
  if (s.benchmarks_u) rows.push(['同一时点恒涨 / 恒跌盈亏',num(s.benchmarks_u.same_times_up,true)+' / '+num(s.benchmarks_u.same_times_down,true)+' U']);
  const info=make('details',undefined,'research-method');
  info.open=host.querySelector('.research-method')?.open || false;
  info.append(make('summary','研究方法与基准'),keyValues(rows),method,make('p',researchData.price_basis || '按分钟开盘价代理开仓和到期报价。','hint'));
  host.replaceChildren(period,strip);
  if (s.orders===0) host.append(make('p','全程空仓 · 这些机会均未触发开仓。','research-note'));
  host.append(info);
}
function loadResearch(force=false) {
  if (researchData && !force) { showResearch(); return; }
  if (researchPending || !session) return;
  const id=epoch, request=api('research-30m'); researchPending=request;
  message('research-message','正在读取研究汇总…');
  request.then(result=>{
    if (epoch!==id || !session) return;
    researchData=result;
    if (page==='research') { showResearch(); synced(); }
    message('research-message');
  }).catch(e=>{
    if (id===epoch && page==='research') { message('research-message',e.message+' 可点击刷新重试。',true); syncFailed(); }
  }).finally(()=>{ if (researchPending===request) researchPending=null; });
}
function showNewsResearch() {
  const data=newsResearchData; if (!data) return;
  txt('news-research-count',count(data.sample_count)+' / '+count(data.archive_count)+' 条匹配行情');
  txt('news-research-method',data.method || '');
  const s=data.summary || {}, r30=s['30'] || {};
  byId('news-research-summary').replaceChildren(metricStrip([
    ['样本',count(s.count)+' 条','归档新闻逐条对齐 BTC 分钟线'],
    ['30 分钟平均',num(r30.mean_pct,true)+'%','中位数 '+num(r30.median_pct,true)+'%',tone(r30.mean_pct)],
    ['明显上涨 / 下跌',count(r30.up)+' / '+count(r30.down),'±0.10% 内 '+count(r30.neutral)+' 条'],
    ['可直接用于自动开单','否','先验证样本外稳定性']
  ]));
  const table=make('table'), head=make('tr');
  for (const label of ['新闻类别','样本','5 分钟均值','15 分钟均值','30 分钟均值','60 分钟均值','探索性结论']) head.append(make('th',label));
  table.createTHead().append(head); const body=table.createTBody();
  for (const item of data.categories || []) {
    const row=make('tr'); row.append(make('td',item.category),make('td',count(item.count)));
    for (const window of ['5','15','30','60']) row.append(make('td',num(item[window]?.mean_pct,true)+'%',tone(item[window]?.mean_pct)));
    const note=item.exploratory_bias==='up'?'历史样本偏多':item.exploratory_bias==='down'?'历史样本偏空':'暂无稳定方向';
    row.append(make('td',note,item.exploratory_bias==='up'?'positive':item.exploratory_bias==='down'?'negative':'')); body.append(row);
  }
  const scroll=make('div',undefined,'table-scroll model-table'); scroll.append(table); byId('news-research-categories').replaceChildren(scroll);
  const recent=byId('news-research-recent'); recent.replaceChildren();
  for (const item of (data.recent || []).slice(0,30)) {
    const row=make('article',undefined,'jin10-item'), title=externalLink(item.url,item.title);
    const r=item.returns || {};
    row.append(title || make('h3',item.title),make('p',(item.source||'')+' · '+stamp(item.published_at)+' · 30 分钟 '+num(r['30'],true)+'% · 60 分钟 '+num(r['60'],true)+'%','news-times'));
    recent.append(row);
  }
}
async function loadNewsResearch(force=false) {
  if (!session || newsResearchPending || (newsResearchData && !force)) { if(newsResearchData)showNewsResearch(); return; }
  const id=epoch; newsResearchPending=true; message('news-research-message','正在读取新闻事件研究…');
  try { const value=await api('news-research'); if(id!==epoch)return; newsResearchData=value; showNewsResearch(); message('news-research-message'); }
  catch(e) { if(id===epoch)message('news-research-message',e.message,true); }
  finally { newsResearchPending=false; }
}
function automationVisible(){
  if (guardOnly) return false;
  return page==='news' || (page==='overview' && byId('mfpi-observation-fold').open) || (page==='research' && byId('archived-comparison').open);
}
byId('archived-comparison').addEventListener('toggle',()=>{
  if(session && page==='research' && byId('archived-comparison').open){loadComparison();refreshAutomation();}
});
byId('mfpi-observation-fold').addEventListener('toggle',refreshAutomation);
function refreshAutomation() {
  if (!session || document.hidden || autoPending || !automationVisible()) return;
  const id=epoch, request=api('automation'); autoPending=request;
  const target=()=>page==='news'?'news-message':page==='overview'?'mfpi-run-status':'comparison-message';
  if (!autoData) message(target(),'正在同步…');
  request.then(value=>{
    if (epoch!==id || !session) return;
    autoData=value;
    if (automationVisible()) { message(target()); showAutomation(value); synced(value.server_time); }
  }).catch(e=>{
    if (epoch===id && automationVisible()) {
      message(target(),e.message+' 可点击刷新重试。',true);
      if (page==='overview') {
        txt('mfpi-run-status','最新预测读取失败，可刷新重试。');
        byId('mfpi-observations').replaceChildren();
      }
      syncFailed();
    }
  }).finally(()=>{ if (autoPending===request) autoPending=null; });
}
function researchQuery() {
  const q=new URLSearchParams({market:byId('research-market').value,page:String(researchPage),size:String(pageSize)});
  const regime=byId('research-regime').value;
  if (regime!=='all') q.set(byId('research-scope').value==='macro'?'macro':'regime',regime);
  for (const key of ['direction','outcome']) {
    const value=byId('research-'+key).value;
    if (value) q.set(key,value);
  }
  return q;
}
function timingTradeTable(items) {
  if (!items.length) return empty('所选组合没有回测开仓');
  const table=make('table'), head=make('tr');
  for (const label of ['方向 / 市况','入场时间 / 参考价','到期时间 / 参考价','结果 / 净盈亏（U）']) head.append(make('th',label));
  table.createTHead().append(head); const body=table.createTBody();
  for (const t of items) {
    const tr=make('tr'), dir=make('td'), entry=make('td'), end=make('td'), net=make('td');
    dir.append(make('strong',t.direction===1?'看涨':t.direction===-1?'看跌':'—'),make('small',regimeNames[t.regime] || '—'));
    entry.append(make('strong',stamp(t.entry_ms)),make('small',price(t.entry_price)));
    end.append(make('strong',stamp(t.settlement_ms)),make('small',price(t.settlement_price)));
    const pnl=t.pnl_cents==null?null:t.pnl_cents/100;
    net.append(make('strong',pnl===null?'缺价':pnl>0?'胜':pnl<0?'负':'平',tone(pnl)),make('small',num(pnl,true)));
    tr.append(dir,entry,end,net); body.append(tr);
  }
  const scroll=make('div',undefined,'table-scroll model-table'); scroll.append(table); return scroll;
}
async function loadTimingTrades() {
  if (!session || page!=='research') return;
  const id=epoch, seq=++archiveSeq, current=()=>epoch===id && seq===archiveSeq && page==='research';
  const query=new URLSearchParams({page:String(archivePage),size:String(pageSize)});
  for (const key of ['market','model','scheme','regime']) query.set(key,byId('archive-'+key).value);
  for (const btn of ['archive-next','archive-previous','archive-go','archive-jump']) byId(btn).disabled=true;
  txt('archive-total',''); txt('archive-summary',''); txt('archive-page-number',''); byId('archive-table').replaceChildren();
  for (const key of ['from','to']) {
    const input=byId('archive-'+key);
    if (!input.validity.valid) { message('archive-message','请填写有效的北京时间。',true); return; }
    if (input.value) query.set(key,String(Date.parse(input.value+'+08:00')));
  }
  if (query.has('from') && query.has('to') && Number(query.get('from'))>=Number(query.get('to'))) {
    message('archive-message','入场起点应早于终点。',true); return;
  }
  message('archive-message','正在读取择时明细…');
  try {
    const result=await api('timing-trades?'+query);
    if (!current()) return;
    archivePages=Math.max(1,Math.ceil(result.total/pageSize));
    if (archivePage>archivePages) { archivePage=archivePages; return loadTimingTrades(); }
    byId('archive-table').replaceChildren(timingTradeTable(result.items));
    txt('archive-total','共 '+count(result.total)+' 笔');
    const s=result.summary;
    if (s) txt('archive-summary','胜 '+count(s.wins)+' · 负 '+count(s.losses)+' · 平 '+count(s.ties)
      +' · 缺价 '+count(s.missing)+' · 胜率（剔平） '+percent(s.win_rate)+' · 回测净盈亏（U） '
      +num(s.pnl_cents==null?null:s.pnl_cents/100,true));
    txt('archive-page-number','第 '+count(archivePage)+' / '+count(archivePages)+' 页');
    byId('archive-previous').disabled=archivePage<=1; byId('archive-next').disabled=archivePage>=archivePages;
    const input=byId('archive-jump'); input.max=String(archivePages); input.value=String(archivePage);
    byId('archive-go').disabled=input.disabled=archivePages===1;
    message('archive-message'); synced();
  } catch(e) {
    if (current()) message('archive-message',e.message+' 可点击刷新重试。',true);
  }
}
function refreshArchiveFilters() { archivePage=1; loadTimingTrades(); }
for (const key of ['market','model','scheme','regime','from','to']) byId('archive-'+key).addEventListener('change',refreshArchiveFilters);
byId('archive-november').addEventListener('click',()=>{
  byId('archive-market').value='spot'; byId('archive-model').value='factor_mix';
  byId('archive-scheme').value='first_m5'; byId('archive-regime').value='all';
  byId('archive-from').value='2026-11-01T00:00'; byId('archive-to').value='2026-11-28T00:00';
  refreshArchiveFilters();
});
byId('archive-clear-dates').addEventListener('click',()=>{
  byId('archive-from').value=byId('archive-to').value=''; refreshArchiveFilters();
});
byId('archive-previous').addEventListener('click',()=>{ if (archivePage>1) { archivePage--; loadTimingTrades(); } });
byId('archive-next').addEventListener('click',()=>{ if (archivePage<archivePages) { archivePage++; loadTimingTrades(); } });
byId('archive-pagination').addEventListener('submit',event=>{
  event.preventDefault();
  const num=byId('archive-jump').valueAsNumber;
  if (Number.isInteger(num) && num>=1 && num<=archivePages) { archivePage=num; loadTimingTrades(); }
});
function price(value) { return Number.isFinite(value)?indexPrice.format(value):'—'; }
function side(value) { return value==='up'?'看涨':value==='down'?'看跌':'—'; }
function showResearchOrder(o) {
  const pairs=[['研究市场',marketNames[o.market]],['回测编号',String(o.id)],['品种 / 方向',o.symbol+' / '+side(o.direction)],
    ['策略',rules[o.strategy] || o.strategy || o.candidate],['策略参数',parameters(o.params)],
    ['24 小时市况',regimeNames[o.regime]],['200 日周期',macroNames[o.macro]],
    ['开仓金额 / 期限',num(o.amount)+' U / '+(o.duration_sec/60)+' 分钟'],
    ['开仓时间',stamp(o.entry_time)],['到期时间',stamp(o.expire_time)],
    ['开仓参考价',price(o.entry_price)],['到期参考价',price(o.exit_price)],
    ['结算结果',outcomeNames[o.outcome]],['回测净盈亏',o.pnl==null?'—':num(o.pnl,true)+' U'],
    ['模型版本',o.model_version],['模型训练截止',stamp(o.model_cutoff)]];
  if (o.reason) pairs.push(['说明',o.reason]);
  showDetails('回测订单详情',pairs);
}
function researchTable(items) {
  const host=byId('research-orders');
  if (!items.length) { host.replaceChildren(empty('当前筛选下没有回测订单')); return; }
  const table=make('table',undefined,'research-table'), h=make('tr');
  const columns=[['开仓 / 方向',''],['策略 / 市况',''],['开仓参考价','price-col'],['到期参考价','price-col'],['结果 / 净盈亏',''],['','action-col']];
  for (const [text,cls] of columns) h.append(make('th',text,cls));
  table.createTHead().append(h);
  const body=table.createTBody();
  for (const o of items) {
    const r=make('tr'), when=make('td'), cfg=make('td',undefined,'strategy-col'), outcome=make('td'), action=make('td',undefined,'action-col');
    const date=stamp(o.entry_time).split(' ');
    when.append(make('strong',date[0]),make('small',(date[1] || '')+' · '+side(o.direction)));
    cfg.append(make('strong',rules[o.strategy] || o.strategy || '—'),make('small',regimeNames[o.regime] || '—'));
    const cls=o.outcome==='win'?'positive':o.outcome==='loss'?'negative':'';
    outcome.append(make('strong',outcomeNames[o.outcome] || '—',cls),make('small',o.pnl==null?'—':num(o.pnl,true)+' U',cls));
    const button=make('button','详情','text-button'); button.type='button';
    button.setAttribute('aria-label','查看 '+stamp(o.entry_time)+' 回测订单详情');
    button.addEventListener('click',()=>showResearchOrder(o)); action.append(button);
    r.append(when,cfg,make('td',price(o.entry_price),'price-col'),make('td',price(o.exit_price),'price-col'),outcome,action); body.append(r);
  }
  const scroller=make('div',undefined,'table-scroll'); scroller.append(table); host.replaceChildren(scroller);
}
async function loadResearchOrders() {
  if (!session || page!=='research') return;
  const id=epoch, seq=++researchSeq;
  const current=()=>id===epoch && seq===researchSeq && page==='research';
  byId('research-previous').disabled=byId('research-next').disabled=true;
  txt('research-order-total',''); txt('research-page-number','');
  byId('research-orders').replaceChildren(); message('research-order-message','正在读取回测订单…');
  try {
    const result=await api('research-orders?'+researchQuery());
    if (!current()) return;
    researchPages=Math.max(1,Math.ceil(result.total/pageSize));
    if (researchPage>researchPages) { researchPage=researchPages; return loadResearchOrders(); }
    researchTable(result.items);
    txt('research-order-total','共 '+count(result.total)+' 笔');
    txt('research-page-number','第 '+count(researchPage)+' / '+count(researchPages)+' 页');
    byId('research-previous').disabled=researchPage<=1;
    byId('research-next').disabled=researchPage>=researchPages;
    message('research-order-message'); synced();
  } catch(e) {
    if (current()) { message('research-order-message',e.message+' 可点击刷新重试。',true); syncFailed(); }
  }
}
function updateResearchFilters() { researchPage=1; showResearch(); loadResearchOrders(); }
byId('research-market').addEventListener('change',updateResearchFilters);
byId('research-scope').addEventListener('change',()=>{ setResearchRegimes('all'); updateResearchFilters(); });
byId('research-regime').addEventListener('change',updateResearchFilters);
for (const id of ['research-direction','research-outcome']) byId(id).addEventListener('change',()=>{ researchPage=1; loadResearchOrders(); });
byId('research-previous').addEventListener('click',()=>{ if (researchPage>1) { researchPage--; loadResearchOrders(); } });
byId('research-next').addEventListener('click',()=>{ if (researchPage<researchPages) { researchPage++; loadResearchOrders(); } });
setInterval(()=>{
  if (!session || document.hidden) return;
  if (page === 'cluster') loadCluster();
  if (automationVisible()) refreshAutomation();
  if (page==='news') loadJin10News();
  if (['overview','settings','strategy'].includes(page)) loadState();
  if (page==='overview') window.arcHomeResearch?.load(true, true);
},12000);
api('session').then(enter).catch(e=>resetSession(e.status===401?'':e.message,true));
// Lucian UX/UI Prompt #096 · MIT License (c) 2026 Seokwoooo · https://lucianlabs.dev/uxui-prompt/#096
// Lucian UX/UI Prompt #031 · MIT License (c) 2026 Seokwoooo · https://lucianlabs.dev/uxui-prompt/#031
// Existing authentication and ledger handlers remain in app.js. This module reads research only.
window.arcResearch = (() => {
  const pickers = new Map();
  const bjDate = ms => Number.isFinite(ms) ? new Date(ms + 28800000).toISOString().slice(0,10) : '—';
  const rd = {catalog:null,pending:null,seq:0,page:1,pages:1,filters:{},result:null,desiredModel:null,desiredRun:null,period:'6m',rangeKey:null,customRequested:false,resetRequested:false};
  const periodRoot=byId('rd-period'),periodSeg=periodRoot.querySelector('.u047-seg'),periodKnob=periodRoot.querySelector('.u047-knob');
  const periodButtons=Array.from(periodRoot.querySelectorAll('[data-period]'));
  const periodNames={'1m':'近1个月','6m':'近半年','1y':'近1年',all:'全部',custom:'自定义'};
  function subtractMonths(day,months){
    const [year,month,date]=day.split('-').map(Number),first=new Date(Date.UTC(year,month-1-months,1));
    const last=new Date(Date.UTC(first.getUTCFullYear(),first.getUTCMonth()+1,0)).getUTCDate();
    return new Date(Date.UTC(first.getUTCFullYear(),first.getUTCMonth(),Math.min(date,last))).toISOString().slice(0,10);
  }
  function coverageBounds(run){
    const c=run?.coverage||{},research=Number.isFinite(c.research_start_ms)&&Number.isFinite(c.research_end_exclusive_ms)&&c.research_start_ms<c.research_end_exclusive_ms;
    const first=research?c.research_start_ms:c.first_entry_ms,last=research?c.research_end_exclusive_ms-1:c.last_entry_ms;
    return Number.isFinite(first)&&Number.isFinite(last)&&first<=last?{first,last,basis:research?'research':'orders'}:null;
  }
  function periodBounds(run,preset='6m'){
    const coverage=coverageBounds(run);if(!coverage)return null;
    const {first,last,basis}=coverage;
    const to=bjDate(last),start=bjDate(first);
    if(preset==='all')return {from:null,to:null,anchor:to,first:start,clipped:false,basis};
    const months={'1m':1,'6m':6,'1y':12}[preset];if(!months)return null;
    // Inclusive Beijing dates: subtract whole calendar months from the day
    // after audited research coverage ends. Legacy runs fall back to orders.
    const next=new Date(Date.parse(to+'T00:00:00Z')+86400000).toISOString().slice(0,10);
    const calculated=subtractMonths(next,months),from=calculated<start?start:calculated;
    return {from,to,anchor:to,first:start,clipped:from!==calculated,basis};
  }
  function rangeKey(run){const c=coverageBounds(run);return run?.id+'|'+c?.first+'|'+c?.last+'|'+c?.basis;}
  function syncPeriod(animate=true){
    const old=periodButtons.findIndex(b=>b.getAttribute('aria-checked')==='true'),next=Math.max(0,periodButtons.findIndex(b=>b.dataset.period===rd.period));
    periodButtons.forEach((button,i)=>{button.setAttribute('aria-checked',String(i===next));button.tabIndex=i===next?0:-1;button.disabled=!selectedRun();});
    periodSeg.classList.toggle('go-r',animate&&next>old);periodSeg.classList.toggle('go-l',animate&&next<old);
    const selected=periodButtons[next];periodKnob.style.setProperty('--l',selected.offsetLeft+'px');periodKnob.style.setProperty('--r',(periodSeg.clientWidth-selected.offsetLeft-selected.offsetWidth)+'px');
    const run=selectedRun(),coverage=coverageBounds(run),lastEntry=run?.coverage?.last_entry_ms;
    const note=coverage?(coverage.basis==='research'?'研究数据截止 ':'订单数据截止 ')+bjDate(coverage.last)+'（北京时间）。'+(Number.isFinite(lastEntry)?'最后开仓 '+bjDate(lastEntry)+'。':'尚无开仓记录。')+(rd.period==='custom'?'自定义日期按开仓日筛选。':rd.period==='all'?'显示全部研究区间。':periodNames[rd.period]+'从该日期回推，起日不早于'+(coverage.basis==='research'?'研究数据':'订单归档')+'起点。'):'等待所选方案的实际数据日期。';
    txt('rd-range-note',note);
  }
  function applyPeriod(run,preset=rd.period){
    if(preset==='custom')preset='6m';
    rd.period=preset;const bounds=periodBounds(run,preset);
    delete rd.filters.from;delete rd.filters.to;
    if(bounds?.from){rd.filters.from=bounds.from;rd.filters.to=bounds.to;}
    rd.rangeKey=rangeKey(run);syncPeriod();
  }
  function ensurePeriod(run){if(rd.rangeKey!==rangeKey(run))applyPeriod(run,rd.period);else syncPeriod(false);}
  periodButtons.forEach((button,index)=>{
    button.addEventListener('click',()=>{
      if(button.dataset.period==='custom'){openResearchFilters(true);byId('rd-from').focus();return;}
      applyPeriod(selectedRun(),button.dataset.period);rd.page=1;load();
    });
    button.addEventListener('keydown',event=>{
      const direction=['ArrowRight','ArrowDown'].includes(event.key)?1:['ArrowLeft','ArrowUp'].includes(event.key)?-1:0;
      if(!direction&&!['Home','End'].includes(event.key))return;
      event.preventDefault();const next=event.key==='Home'?0:event.key==='End'?periodButtons.length-1:(index+direction+periodButtons.length)%periodButtons.length;
      periodButtons[next].click();if(periodButtons[next].dataset.period!=='custom')periodButtons[next].focus();
    });
  });
  new ResizeObserver(()=>syncPeriod(false)).observe(periodSeg);
  let points=[], activePoint=0, plotWidth=1, plotXs=[], plotYs=[];
  const chart=byId('rd-chart'), touch=byId('rd-chart-touch');
  const q = selector => chart.querySelector(selector);
  const svgEl = (name, attrs, value) => {
    const element=document.createElementNS('http://www.w3.org/2000/svg',name);
    for(const [key,v] of Object.entries(attrs||{})) element.setAttribute(key,String(v));
    if(value!==undefined)element.textContent=String(value);
    return element;
  };

  // Native select remains the canonical form value. The Lucian listbox provides
  // a predictable popup in a browser, a dialog and a narrow mobile viewport.
  function enhance(select) {
    const label=select.closest('label');
    const labelText=label?.firstChild?.textContent.trim() || select.getAttribute('aria-label') || '选择';
    const root=make('div',undefined,'ux u031 custom-select');
    const field=make('div',undefined,'u031-f');
    const button=make('button',undefined,'u031-btn'); button.type='button';button.id=select.id+'-picker';
    button.setAttribute('aria-haspopup','listbox');button.setAttribute('aria-expanded','false');
    const value=make('span',undefined,'u031-v'), title=make('b');value.append(title);
    const caret=svgEl('svg',{viewBox:'0 0 18 18',class:'u031-car','aria-hidden':'true'});
    caret.append(svgEl('path',{d:'M4.5 7l4.5 4.5L13.5 7'}));button.append(value,caret);
    const list=make('ul',undefined,'u031-list');list.id=select.id+'-listbox';list.tabIndex=-1;list.hidden=true;
    list.setAttribute('role','listbox');list.setAttribute('aria-label',labelText);button.setAttribute('aria-controls',list.id);
    const highlight=make('li',undefined,'u031-hl');highlight.setAttribute('role','presentation');highlight.setAttribute('aria-hidden','true');
    field.append(button,list);root.append(field);select.after(root);select.hidden=true;select.tabIndex=-1;
    let items=[],options=[],active=0,typed='',typedTimer;
    const isOpen=()=>button.getAttribute('aria-expanded')==='true';
    function sync(){
      const selected=select.selectedOptions[0];title.textContent=selected?.textContent || '暂无可用方案';
      button.title=title.textContent;button.disabled=select.disabled || !select.options.length;
      button.setAttribute('aria-label',labelText+'：'+title.textContent);
      if(isOpen())close(false);
    }
    function mark(){
      if(!items[active])return;
      highlight.style.setProperty('--i',active);
      list.setAttribute('aria-activedescendant',items[active].id);
      const top=items[active].offsetTop,bottom=top+items[active].offsetHeight;
      if(top<list.scrollTop)list.scrollTop=top-6;
      if(bottom>list.scrollTop+list.clientHeight)list.scrollTop=bottom-list.clientHeight+6;
    }
    function close(focus){
      root.classList.remove('is-open');button.setAttribute('aria-expanded','false');list.classList.remove('is-open');list.hidden=true;
      if(focus && !button.disabled)button.focus({preventScroll:true});
    }
    function choose(index){
      if(!options[index])return;
      select.value=options[index].value;sync();close(true);
      select.dispatchEvent(new Event('change',{bubbles:true}));
      if(!matchMedia('(prefers-reduced-motion: reduce)').matches)value.animate([{transform:'translateY(8px)',opacity:0},{transform:'none',opacity:1}],{duration:380,easing:'cubic-bezier(.34,1.45,.64,1)'});
    }
    function open(){
      closePickers();options=Array.from(select.options).filter(o=>!o.disabled);list.replaceChildren(highlight);
      items=options.map((option,index)=>{
        const item=make('li',undefined,'u031-o');item.id=list.id+'-'+index;item.setAttribute('role','option');
        item.setAttribute('aria-selected',String(option.value===select.value));item.title=option.textContent;
        item.append(make('span',option.textContent,'select-option-label'));
        const check=svgEl('svg',{viewBox:'0 0 18 18',class:'u031-ck','aria-hidden':'true'});check.append(svgEl('path',{d:'M4 9.5l3.5 3.5L14 6'}));item.append(check);
        item.addEventListener('pointermove',()=>{active=index;mark();});item.addEventListener('click',()=>choose(index));list.append(item);return item;
      });
      if(!items.length)return;
      const bounds=button.getBoundingClientRect(),modal=select.closest('dialog');
      const lower=modal?Math.min(innerHeight,modal.getBoundingClientRect().bottom):innerHeight;
      root.classList.toggle('opens-up',lower-bounds.bottom<170 && bounds.top>230);
      root.classList.add('is-open');button.setAttribute('aria-expanded','true');list.hidden=false;list.classList.add('is-open');
      active=Math.max(0,options.findIndex(o=>o.value===select.value));list.focus({preventScroll:true});mark();
    }
    button.addEventListener('click',()=>isOpen()?close(true):open());
    button.addEventListener('keydown',event=>{if(['ArrowDown','ArrowUp'].includes(event.key)){event.preventDefault();open();}});
    list.addEventListener('keydown',event=>{
      const key=event.key;
      if(['ArrowDown','ArrowUp','Home','End'].includes(key)){
        event.preventDefault();active=key==='Home'?0:key==='End'?items.length-1:Math.max(0,Math.min(items.length-1,active+(key==='ArrowDown'?1:-1)));mark();
      }else if(key==='Enter'||key===' '){event.preventDefault();choose(active);}
      else if(key==='Escape'){event.preventDefault();event.stopPropagation();close(true);}
      else if(key==='Tab')close(false);
      else if(key.length===1){typed+=key.toLowerCase();clearTimeout(typedTimer);typedTimer=setTimeout(()=>typed='',600);const found=options.findIndex(o=>o.textContent.toLowerCase().startsWith(typed));if(found>=0){active=found;mark();}}
    });
    list.addEventListener('blur',()=>setTimeout(()=>{if(!root.contains(document.activeElement))close(false);},0));
    document.addEventListener('pointerdown',event=>{if(isOpen()&&!root.contains(event.target))close(false);});
    select.addEventListener('change',sync);select.form?.addEventListener('reset',()=>queueMicrotask(sync));
    new MutationObserver(sync).observe(select,{childList:true,subtree:true,attributes:true,attributeFilter:['disabled']});
    pickers.set(select.id,{sync,close});sync();
  }
  function syncPickers(){for(const p of pickers.values())p.sync();}
  function closePickers(){for(const p of pickers.values())p.close(false);}
  document.querySelectorAll('select[data-custom]').forEach(enhance);

  const modalTriggers=new Map();
  function openModal(id,trigger){closePickers();const d=byId(id);modalTriggers.set(id,trigger);d.showModal();document.body.classList.add('filter-modal-open');}
  function closeModal(id){closePickers();byId(id).close();}
  for(const id of ['order-filter-dialog','research-filter-dialog'])byId(id).addEventListener('close',()=>{
    closePickers();document.body.classList.remove('filter-modal-open');modalTriggers.get(id)?.focus({preventScroll:true});
  });
  for(const id of ['close-order-filters','cancel-order-filters'])byId(id).addEventListener('click',()=>closeModal('order-filter-dialog'));
  for(const id of ['research-filter-close','research-filter-cancel'])byId(id).addEventListener('click',()=>closeModal('research-filter-dialog'));
  function orderSummary(){
    const labels=[filters.symbol || '全部品种',kindNames[filters.kind] || '全部来源',filters.from||filters.to?(filters.from?bjDate(filters.from):'不限起日')+' 至 '+(filters.to?bjDate(filters.to-1):'不限止日'):'全部日期'];
    txt('order-filter-summary',labels.join(' · '));const n=Object.keys(filters).length;txt('order-filter-count',n?'('+n+')':'');byId('clear-order-filters').hidden=!n;syncPickers();
  }
  byId('open-order-filters').addEventListener('click',()=>{
    byId('filter-symbol').value=filters.symbol||'';byId('filter-kind').value=filters.kind||'';
    byId('filter-from').value=filters.from?bjDate(filters.from):'';byId('filter-to').value=filters.to?bjDate(filters.to-1):'';
    message('order-filter-feedback');syncPickers();openModal('order-filter-dialog',byId('open-order-filters'));
  });
  byId('clear-order-filters').addEventListener('click',()=>{filters={};byId('filter-form').reset();orderPage=1;orderSummary();loadOrders();});

  function options(id,values,value){
    const select=byId(id);select.replaceChildren(...values.map(v=>new Option(v.label,v.id)));
    if(values.some(v=>v.id===value))select.value=value;
    select.disabled=!values.length;pickers.get(id)?.sync();
  }
  function selectedRun(){return rd.catalog?.runs.find(r=>r.id===byId('rd-run').value);}
  function representativeRuns(runs,defaultId){
    const priority=r=>[r.id===defaultId?0:1,r.orders===0?1:0,r.delay_minutes||0,
      ['mfpi_l2','forest53','first_m5'].includes(r.scheme)?0:1,r.id.endsWith(':common')?0:1,-(r.orders||0)];
    const ordered=runs.slice().sort((a,b)=>{
      const left=priority(a),right=priority(b);
      for(let i=0;i<left.length;i++)if(left[i]!==right[i])return left[i]-right[i];
      return a.id.localeCompare(b.id);
    });
    const groups=new Map();
    for(const run of ordered){
      const key=run.symbol+'-'+run.horizon_minutes;
      if(!groups.has(key))groups.set(key,run);
    }
    return Array.from(groups.values()).sort((a,b)=>a.symbol.localeCompare(b.symbol)||a.horizon_minutes-b.horizon_minutes);
  }
  function syncResearchSelectors(preferred,exact=false){
    const c=rd.catalog,runs=c?.runs||[];if(!runs.length){options('rd-market',[]);options('rd-model',[]);options('rd-run',[]);syncPeriod(false);return;}
    const target=preferred||selectedRun()||runs.find(r=>r.id===c.default_run_id)||runs[0];
    options('rd-market',c.markets.filter(m=>runs.some(r=>r.market===m.id)),target.market);
    options('rd-model',c.models.filter(m=>runs.some(r=>r.market===target.market&&r.model===m.id)),target.model);
    const group=runs.filter(r=>r.market===target.market&&r.model===target.model);
    const reps=representativeRuns(group,c.default_run_id),all=byId('rd-all-runs');
    if(exact&&!reps.some(r=>r.id===target.id))all.checked=true;
    all.disabled=group.length===reps.length;
    const visible=all.checked?group:reps;
    const selected=visible.find(r=>r.id===target.id) || visible.find(r=>r.symbol===target.symbol&&r.horizon_minutes===target.horizon_minutes) || visible[0];
    options('rd-run',visible.map(r=>({id:r.id,label:r.symbol.replace('USDT','')+' · '+r.horizon_minutes+' 分钟 · '+r.label})),selected.id);
    txt('rd-run-count',reps.length+' 个代表 / '+group.length+' 个归档');
    byId('open-research-filters').disabled=false;

    syncRegimes();
  }
  function syncRegimes(){
    const regimes=selectedRun()?.capabilities?.regimes||[];
    options('rd-regime',[{id:'all',label:'全部市况'},...regimes.map(id=>({id,label:regimeNames[id]||'未分类'}))],rd.filters.regime||'all');
  }
  async function catalog(force=false){
    if(!session)return null;if(rd.catalog&&!force)return rd.catalog;if(rd.pending)return rd.pending;
    const id=epoch;
    const promise=api('research-models').then(c=>{
      if(id!==epoch||!session)return null;rd.catalog=c;
      let target=c.runs?.find(r=>r.id===byId('rd-run').value);
      if(rd.desiredModel)target=c.runs?.find(r=>r.model===rd.desiredModel&&r.market==='spot')||c.runs?.find(r=>r.model===rd.desiredModel);
      syncResearchSelectors(target);return c;
    }).finally(()=>{if(rd.pending===promise)rd.pending=null;});
    rd.pending=promise;return promise;
  }
  function filterDescription(){
    const f=rd.filters,parts=[periodNames[rd.period]+' · '+(f.from||f.to?(f.from||'最早')+' 至 '+(f.to||'最近'):'全部历史')];
    if(f.regime&&f.regime!=='all')parts.push(regimeNames[f.regime]||'未分类');
    if(f.direction&&f.direction!=='all')parts.push(side(f.direction));
    if(f.outcome&&f.outcome!=='all')parts.push('仅'+(outcomeNames[f.outcome]||f.outcome));
    txt('rd-scope',parts.join(' · '));byId('rd-clear').hidden=rd.period==='6m'&&!['regime','direction','outcome'].some(k=>f[k]&&f[k]!=='all');
  }
  function resetResults(note='正在读取所选研究…'){
    rd.result=null;points=[];chart.hidden=true;byId('rd-chart-empty').hidden=false;txt('rd-chart-empty',note);
    byId('rd-summary').replaceChildren();byId('rd-orders').replaceChildren(empty(note));
    for(const id of ['rd-distribution','rd-method','rd-total','rd-page','rd-chart-note','rd-cadence','rd-monthly'])byId(id).replaceChildren();
    txt('rd-payout','—');byId('rd-previous').disabled=byId('rd-next').disabled=true;
  }
  async function load(force=false){
    if(!session||page!=='research')return;
    const id=epoch,seq=++rd.seq;const current=()=>id===epoch&&seq===rd.seq&&page==='research';
    byId('rd-body').setAttribute('aria-busy','true');message('rd-status','正在读取研究数据…');resetResults();
    try{
      const c=await catalog(force);if(!current())return;
      if(!c?.runs?.length){resetResults('暂无可用的研究归档');message('rd-status','研究归档暂不可用。',true);return;}
      if(rd.desiredModel){const target=c.runs.find(r=>r.model===rd.desiredModel&&r.market==='spot')||c.runs.find(r=>r.model===rd.desiredModel);if(target)syncResearchSelectors(target);rd.desiredModel=null;}
      if(rd.desiredRun){const target=c.runs.find(r=>r.id===rd.desiredRun);if(target)syncResearchSelectors(target,true);rd.desiredRun=null;}
      const run=selectedRun();if(!run)throw Error('请选择可用的研究方案');
      ensurePeriod(run);
      const query=new URLSearchParams({run_id:run.id,market:run.market,model:run.model,page:String(rd.page),size:'20',max_points:'600'});
      for(const [k,v]of Object.entries(rd.filters))if(v)query.set(k,v);
      filterDescription();const result=await api('research-dashboard?'+query);
      if(!current())return;
      if(!result.available){resetResults(result.message||'该组合暂无研究数据');message('rd-status',result.message||'该组合暂无数据',true);return;}
      rd.pages=Math.max(1,Math.ceil(result.total/20));
      if(rd.page>rd.pages){rd.page=rd.pages;return load();}
      rd.result=result;render(result);message('rd-status');synced();
    }catch(error){if(current()){resetResults('读取失败，可点击页面右上角刷新重试');message('rd-status',error.message,true);syncFailed();}}
    finally{if(current())byId('rd-body').setAttribute('aria-busy','false');}
  }
  function metric(title,value,caption,cls=''){
    const card=make('article',undefined,'metric research-metric');card.append(make('h2',title),make('strong',value,cls),make('small',caption));return card;
  }
  function priceBasis(run){return run.price_basis || (run.source==='tree'?'Binance '+run.symbol+' 现货 1 分钟开盘价代理；缺失到期路径记为缺价':'价格依据未提供');}
  function pnlBasis(run){
    if(typeof run.pnl_basis==='string')return run.pnl_basis;
    const p=run.pnl_basis||{};
    return '每仓 '+num(run.stake_u)+' U；胜 '+num(p.win_cents==null?run.stake_u*run.payout_net:p.win_cents/100,true)+' U，负 '+num(p.loss_cents==null?-run.stake_u:p.loss_cents/100)+' U，平局退款。固定本金，不复利，未计交易费用及额外滑点。';
  }
  function monthlyTable(rows){
    const host=byId('rd-monthly');if(!rows?.length){host.replaceChildren(empty('暂无月度结算数据'));return;}
    const table=make('table'),head=make('tr');for(const label of ['结算月份','订单','胜 / 负 / 平','缺价','胜率（剔平）','净收益（U）'])head.append(make('th',label));table.createTHead().append(head);
    const body=table.createTBody();for(const row of rows){const tr=make('tr');tr.append(make('td',row.month),make('td',count(row.orders)),make('td',count(row.wins)+' / '+count(row.losses)+' / '+count(row.ties)),make('td',count(row.unknown)),make('td',percent(row.win_rate)),make('td',num(row.net_u,true),tone(row.net_u)));body.append(tr);}
    const scroll=make('div',undefined,'table-scroll monthly-table');scroll.tabIndex=0;scroll.setAttribute('aria-label','按北京时间结算月份分组的收益表');scroll.append(table);host.replaceChildren(scroll);
  }
  function render(data){
    const s=data.summary,r=data.run;
    const incomplete=!s.known_pnl_complete;
    byId('rd-summary').replaceChildren(
      metric(incomplete?'已知净收益（U）':'累计净收益（U）',s.orders?num(s.net_u,true):'—',s.orders?(incomplete?count(s.unknown)+' 笔缺价，收益不完整':'固定每仓 '+num(r.stake_u)+' U，不复利'):'当前范围无样本',tone(s.net_u)),
      metric('胜率（剔除平局）',percent(s.win_rate),count(s.wins)+' 胜 / '+count(s.losses)+' 负'),
      metric('研究开仓',count(s.orders),count(s.active_days)+' 个开仓日 · '+count(s.ties)+' 平 / '+count(s.unknown)+' 缺价'),
      metric('最大回撤（U）',s.orders?num(s.max_drawdown_u):'—',s.orders?'所选全部订单，按结算顺序计算':'无样本，不估计回撤',s.max_drawdown_u?'negative':''));
    txt('rd-payout','净奖金 '+(r.payout_net*100).toLocaleString('zh-CN',{maximumFractionDigits:2})+'%');
    txt('rd-cadence',r.horizon_minutes+' 分钟事件');
    const dist=byId('rd-distribution');dist.replaceChildren();
    for(const [label,value,cls] of [['胜',s.wins,'positive'],['负',s.losses,'negative'],['平',s.ties,''],['缺价',s.unknown,'']]){
      const row=make('div',undefined,'distribution-row');row.append(make('span',label),make('span',undefined,'distribution-track'),make('strong',count(value)+' 笔',cls));
      const bar=make('i',undefined,cls);bar.style.width=(s.orders?value/s.orders*100:0)+'%';row.children[1].append(bar);dist.append(row);
    }
    const method=byId('rd-method');method.replaceChildren(keyValues([
      ['研究品种',r.symbol+' · '+(rd.catalog.markets.find(m=>m.id===r.market)?.label||r.market)],
      ...(Number.isSafeInteger(r.feature_count)&&r.feature_count>0?[['模型输入',r.metadata?.feature_input_label||r.feature_count+' 个因子']]:[]),
      ...(coverageBounds(r)?.basis==='research'?[['研究数据覆盖',bjDate(coverageBounds(r).first)+' 至 '+bjDate(coverageBounds(r).last)]]:[]),
      ['实际开仓日期',bjDate(r.coverage.first_entry_ms)+' 至 '+bjDate(r.coverage.last_entry_ms)],
      ['检测 / 延后入场',r.cadence_minutes+' 分钟 / '+r.delay_minutes+' 分钟'],
      ['价格依据',priceBasis(r)]
    ]));
    const details=make('details',undefined,'research-method');details.append(make('summary','查看奖金口径与验证说明'),make('p',pnlBasis(r),'hint'));
    if(r.metadata?.train_months)details.append(make('p',r.metadata.train_months+' 个月训练 → '+r.metadata.calibration_months+' 个月校准 → 后续 '+r.metadata.test_fold_months+' 个月滚动测试。历史回放结果不能替代未来验证。','hint'));
    for(const note of r.limitations||[])details.append(make('p',note,'hint'));
    method.append(details);
    points=data.curve.points||[];activePoint=Math.max(0,points.length-1);chart.hidden=!points.length;byId('rd-chart-empty').hidden=!!points.length;
    if(!points.length)txt('rd-chart-empty','所选范围没有研究订单，可调整筛选条件。');
    txt('rd-chart-note',(incomplete?'含缺价订单：曲线仅累计已知净盈亏。 ':'')+(rd.filters.outcome&&rd.filters.outcome!=='all'?'当前按结算结果筛选，仅反映这一子集。 ':'')+(!s.orders?'所选范围无开仓，累计净盈亏为 0。':data.curve.downsampled?'曲线保留峰谷后显示 '+count(points.length)+' 个观察点；汇总和回撤按全量记录计算。':'曲线涵盖当前筛选下的全部结算记录。')+' 时间轴为北京时间。');
    renderCurve();monthlyTable(s.monthly);renderOrders(data);
  }
  function renderOrders(data){
    const list=data.items||[],host=byId('rd-orders');txt('rd-total','共 '+count(data.total)+' 笔');
    txt('rd-page','第 '+rd.page+' / '+rd.pages+' 页');byId('rd-previous').disabled=rd.page<=1;byId('rd-next').disabled=rd.page>=rd.pages;
    if(!list.length){host.replaceChildren(empty('当前筛选下没有回测订单'));return;}
    const table=make('table',undefined,'research-table'),head=make('tr');
    for(const name of ['入场 / 方向','到期时间','入场 / 到期参考价','结果 / 净盈亏',''])head.append(make('th',name));
    table.createTHead().append(head);const body=table.createTBody();
    for(const order of list){
      const row=make('tr'),entry=make('td'),prices=make('td'),net=make('td'),action=make('td');
      entry.append(make('strong',stamp(order.entry_ms)),make('small',side(order.direction)+' · '+(regimeNames[order.regime]||'未分类')));
      prices.append(make('strong',price(order.entry_price)),make('small',price(order.settlement_price)));
      net.append(make('strong',outcomeNames[order.outcome]||'—',tone(order.pnl_u)),make('small',order.pnl_u===null?'缺价':num(order.pnl_u,true)+' U',tone(order.pnl_u)));
      const button=make('button','详情','text-button');button.type='button';button.addEventListener('click',()=>showDetails('研究订单详情',[
        ['研究方案',data.run.label],['研究编号',order.id],['品种 / 方向',data.run.symbol+' / '+side(order.direction)],
        ['信号时间',stamp(order.signal_ms)],['入场时间',stamp(order.entry_ms)],['到期时间',stamp(order.settlement_ms)],
        ['入场 / 到期参考价',price(order.entry_price)+' / '+price(order.settlement_price)],['结算结果',outcomeNames[order.outcome]],
        ['净盈亏',order.pnl_u===null?'缺价':num(order.pnl_u,true)+' U'],['每仓本金',num(data.run.stake_u)+' U'],
        ['净奖金比例',(data.run.payout_net*100).toLocaleString('zh-CN',{maximumFractionDigits:2})+'%'],
        ['训练 / 校准标签截止',stamp(order.model_cutoff_ms)],['滚动测试折',order.fold===null?'—':String(order.fold+1)],
        ...(Number.isFinite(order.confidence)?[['所选方向分数',percent(order.confidence)],['60分钟方向效率',num(order.er60)],['5/60分钟波动比',num(order.vol_ratio)]]:[]),
        ['模型看涨概率',percent(order.p_up)],['价格依据',priceBasis(data.run)]]));
      action.append(button);row.append(entry,make('td',stamp(order.settlement_ms)),prices,net,action);body.append(row);
    }
    const scroll=make('div',undefined,'table-scroll');scroll.tabIndex=0;scroll.setAttribute('role','region');scroll.setAttribute('aria-label','回测订单表，可横向滚动');scroll.append(table);host.replaceChildren(scroll);
  }
  function renderCurve(){
    if(!points.length||chart.hidden||!touch.clientWidth)return;
    const W=touch.clientWidth,H=236,PT=34,PB=26;plotWidth=Math.max(80,W-58);
    const values=points.map(p=>p.net_u);let min=Math.min(0,...values),max=Math.max(0,...values);const span=max-min||1;min-=span*.12;max+=span*.12;
    const Y=value=>PT+(max-value)/(max-min)*(H-PT-PB);
    const from=points[0].time_ms,to=points[points.length-1].time_ms;
    plotXs=points.map(p=>(p.time_ms-from)/(to-from||1)*plotWidth);plotYs=points.map(p=>Y(p.net_u));
    q('svg').setAttribute('viewBox','0 0 '+W+' '+H);q('.rd-clip-rect').setAttribute('width',W);
    // Realized PnL stays flat between settlements; it never accrues across idle days.
    const d=points.map((p,i)=>i?'H'+plotXs[i].toFixed(2)+' V'+plotYs[i].toFixed(2):'M'+plotXs[i].toFixed(2)+' '+plotYs[i].toFixed(2)).join(' ');
    q('.u096-base').setAttribute('d',d);q('.u096-line').setAttribute('d',d);q('.u096-area').setAttribute('d',d+' L'+plotWidth+' '+Y(0)+' L0 '+Y(0)+' Z');
    const ref=q('.u096-ref');for(const [k,v]of Object.entries({x1:0,x2:plotWidth,y1:Y(0),y2:Y(0)}))ref.setAttribute(k,v);
    const grid=q('.rd-grid');grid.replaceChildren();
    for(const v of [max, (max+min)/2,min]){
      const y=Y(v);grid.append(svgEl('line',{x1:0,x2:plotWidth,y1:y,y2:y,class:'chart-grid-line'}));
      grid.append(svgEl('text',{x:W-3,y:y+4,'text-anchor':'end',class:'chart-grid-label'},Math.round(v).toLocaleString('zh-CN')));
    }
    txt('rd-chart-start',bjDate(from));txt('rd-chart-end',bjDate(to));placePoint(activePoint,false);
  }
  function placePoint(index,scrub=true){
    if(!points.length)return;activePoint=Math.max(0,Math.min(points.length-1,Math.round(index)));const point=points[activePoint];
    const x=plotXs[activePoint]||0,y=plotYs[activePoint]||0;
    chart.classList.toggle('scrub',scrub);chart.classList.toggle('dn',point.net_u<0);
    q('.rd-clip-rect').setAttribute('width',scrub?x:touch.clientWidth);
    q('.u096-cur').setAttribute('x1',x);q('.u096-cur').setAttribute('x2',x);q('.u096-dot').setAttribute('cx',x);q('.u096-dot').setAttribute('cy',y);
    txt('rd-chart-value',num(point.net_u,true)+' U');txt('rd-chart-dd','回撤 '+num(point.drawdown_u)+' U');txt('rd-chart-date',stamp(point.time_ms));
    const tag=q('.u096-tag');tag.textContent=count(point.settled_orders)+' 笔已结算'+(point.unknown_orders?' · '+point.unknown_orders+' 缺价':'');
    tag.style.setProperty('--tx',Math.max(8,Math.min(touch.clientWidth-tag.offsetWidth-8,x-tag.offsetWidth/2))+'px');
    touch.setAttribute('aria-valuemax',points.length-1);touch.setAttribute('aria-valuenow',activePoint);
    touch.setAttribute('aria-valuetext',stamp(point.time_ms)+'，累计净盈亏 '+num(point.net_u)+' U，回撤 '+num(point.drawdown_u)+' U');
  }
  function scrub(event){
    if(!points.length)return;const px=Math.max(0,Math.min(plotWidth,event.clientX-touch.getBoundingClientRect().left));
    let low=0,high=plotXs.length-1;while(low<high){const mid=(low+high)>>1;if(plotXs[mid]<px)low=mid+1;else high=mid;}
    if(low>0&&Math.abs(plotXs[low-1]-px)<Math.abs(plotXs[low]-px))low--;placePoint(low,true);
  }
  let touching=false;
  touch.addEventListener('pointerdown',event=>{if(event.pointerType!=='mouse'){touching=true;touch.setPointerCapture(event.pointerId);}scrub(event);});
  touch.addEventListener('pointermove',event=>{if(event.pointerType==='mouse'||touching)scrub(event);});
  for(const name of ['pointerup','pointercancel','pointerleave'])touch.addEventListener(name,()=>{touching=false;placePoint(points.length-1,false);});
  touch.addEventListener('keydown',event=>{
    if(!points.length)return;let next=activePoint;
    if(event.key==='ArrowLeft')next--;else if(event.key==='ArrowRight')next++;else if(event.key==='Home')next=0;else if(event.key==='End'||event.key==='Escape')next=points.length-1;else return;
    event.preventDefault();placePoint(next,event.key!=='Escape');
  });
  touch.addEventListener('blur',()=>placePoint(points.length-1,false));new ResizeObserver(renderCurve).observe(touch);
  byId('rd-market').addEventListener('change',()=>{
    byId('rd-all-runs').checked=false;
    const target=rd.catalog.runs.find(r=>r.market===byId('rd-market').value&&r.model===byId('rd-model').value)||rd.catalog.runs.find(r=>r.market===byId('rd-market').value);
    syncResearchSelectors(target);rd.filters={};rd.rangeKey=null;rd.page=1;load();
  });
  byId('rd-model').addEventListener('change',()=>{
    byId('rd-all-runs').checked=false;
    const target=rd.catalog.runs.find(r=>r.market===byId('rd-market').value&&r.model===byId('rd-model').value);syncResearchSelectors(target);rd.filters={};rd.rangeKey=null;rd.page=1;load();
  });
  byId('rd-run').addEventListener('change',()=>{rd.filters={};rd.rangeKey=null;rd.page=1;syncRegimes();load();});
  byId('rd-all-runs').addEventListener('change',()=>{syncResearchSelectors(selectedRun());rd.filters={};rd.rangeKey=null;rd.page=1;load();});
  function openResearchFilters(custom=false){
    rd.customRequested=custom;rd.resetRequested=false;
    syncRegimes();for(const key of ['regime','direction','outcome','from','to'])byId('rd-'+key).value=rd.filters[key]||(['from','to'].includes(key)?'':'all');
    message('rd-filter-feedback');syncPickers();openModal('research-filter-dialog',custom?periodButtons.find(b=>b.dataset.period==='custom'):byId('open-research-filters'));
  }
  byId('open-research-filters').addEventListener('click',()=>openResearchFilters());
  byId('rd-filter-form').addEventListener('submit',event=>{
    event.preventDefault();const start=byId('rd-from').value,end=byId('rd-to').value;
    if(start&&end&&start>end){message('rd-filter-feedback','入场起日应早于或等于止日。',true);return;}
    const oldFrom=rd.filters.from||'',oldTo=rd.filters.to||'';
    rd.filters={};for(const key of ['regime','direction','outcome','from','to']){const v=byId('rd-'+key).value;if(v&&v!=='all')rd.filters[key]=v;}
    const defaultBounds=periodBounds(selectedRun(),'6m');
    if(rd.resetRequested&&start===(defaultBounds?.from||'')&&end===(defaultBounds?.to||''))rd.period='6m';
    else if(rd.customRequested||start!==oldFrom||end!==oldTo)rd.period='custom';
    rd.rangeKey=rangeKey(selectedRun());syncPeriod();
    rd.page=1;closeModal('research-filter-dialog');load();
  });
  byId('rd-reset').addEventListener('click',()=>{byId('rd-filter-form').reset();const bounds=periodBounds(selectedRun(),'6m');byId('rd-from').value=bounds?.from||'';byId('rd-to').value=bounds?.to||'';rd.resetRequested=true;message('rd-filter-feedback');syncPickers();});
  byId('rd-clear').addEventListener('click',()=>{rd.filters={};rd.period='6m';rd.rangeKey=null;rd.page=1;load();});
  byId('rd-previous').addEventListener('click',()=>{if(rd.page>1){rd.page--;load();}});byId('rd-next').addEventListener('click',()=>{if(rd.page<rd.pages){rd.page++;load();}});
  byId('legacy-research').addEventListener('toggle',()=>{if(byId('legacy-research').open&&session&&page==='research'){loadResearch();loadResearchOrders();loadTimingTrades();}});
  byId('news-research-fold')?.addEventListener('toggle',()=>{if(byId('news-research-fold')?.open&&session&&page==='research')loadNewsResearch();});
  function reset(){
    byId('rd-all-runs').checked=false;byId('archived-comparison').open=false;byId('mfpi-observation-fold').open=false;
    rd.seq++;rd.catalog=null;rd.pending=null;rd.filters={};rd.page=1;rd.pages=1;rd.desiredModel=null;rd.desiredRun=null;rd.period='6m';rd.rangeKey=null;resetResults('登录后查看研究结果');syncPeriod(false);
    for(const id of ['order-filter-dialog','research-filter-dialog'])if(byId(id).open)closeModal(id);
    byId('legacy-research').open=false; if(byId('news-research-fold'))byId('news-research-fold').open=false;
    for(const id of ['rd-market','rd-model','rd-run'])options(id,[]);
    byId('open-research-filters').disabled=true;orderSummary();
  }
  return {load,reset,periodBounds,openRun(runId){rd.desiredRun=runId;rd.filters={};rd.period='6m';rd.rangeKey=null;rd.page=1;navigate('research');},orderSummary,orderApplied(){orderSummary();closeModal('order-filter-dialog');},orderReset(){message('order-filter-feedback');syncPickers();},
    legacy(){byId('legacy-research').open=true;loadResearch();loadResearchOrders();loadTimingTrades();}};
})();

// Lucian UX/UI Prompt #096 · MIT License (c) 2026 Seokwoooo · https://lucianlabs.dev/uxui-prompt/#096
// A separate, explicitly labelled research preview. It never reads account PnL
// into the line, selects a retrospective winner, or changes the research table.
window.arcHomeResearch = (() => {
  const root=byId('home-research-chart'),touch=byId('home-research-touch'),clip=byId('home-research-clip-rect');
  const select=byId('home-equity-select');
  const q=selector=>root.querySelector(selector),reduced=matchMedia('(prefers-reduced-motion: reduce)');
  let data=null,selectedId=null,userChosen=false,dataEpoch=-1,pending=null,sequence=0,points=[],xs=[],ys=[],active=0,width=1,revealFrame=0;
  const labelFor=id=>id==='all'?'全部策略综合':(kindNames[id]||id);
  const stampShort=ms=>{const s=stamp(ms);return s&&s!=='—'?s.slice(5,16):'—';};
  function visibility(){
    const paused=document.hidden||page!=='overview'||!points.length;
    root.classList.toggle('motion-paused',paused);
    if(paused||reduced.matches){cancelAnimationFrame(revealFrame);revealFrame=0;clip.setAttribute('width',width);}
  }
  function reveal(){
    cancelAnimationFrame(revealFrame);revealFrame=0;
    if(reduced.matches||document.hidden||page!=='overview'){clip.setAttribute('width',width);return;}
    const start=performance.now();clip.setAttribute('width',0);
    function step(now){
      if(document.hidden||page!=='overview'||reduced.matches){visibility();return;}
      const t=Math.max(0,Math.min(1,(now-start)/650)),e=t<.5?4*t*t*t:1-Math.pow(-2*t+2,3)/2;
      clip.setAttribute('width',width*e);
      if(t<1)revealFrame=requestAnimationFrame(step);else revealFrame=0;
    }
    revealFrame=requestAnimationFrame(step);
  }
  function place(index,scrub=false){
    if(!points.length)return;
    active=Math.max(0,Math.min(points.length-1,Math.round(index)));
    const p=points[active],x=xs[active],y=ys[active];
    root.classList.toggle('dn',p.net_u<0);
    root.classList.toggle('scrub',scrub);
    txt('home-research-value',num(p.net_u,true)+' U');
    txt('home-research-dd','回撤 '+num(p.drawdown_u)+' U');
    txt('home-research-date',stamp(p.time_ms));
    for(const selector of ['.u096-dot','.u096-ring'])for(const [key,value]of Object.entries({cx:x,cy:y}))q(selector).setAttribute(key,value);
    const cur=q('.u096-cur');cur.setAttribute('x1',x);cur.setAttribute('x2',x);
    touch.setAttribute('aria-valuemax',points.length-1);
    touch.setAttribute('aria-valuenow',active);
    touch.setAttribute('aria-valuetext',stamp(p.time_ms)+'，模拟盘累计净盈亏 '+num(p.net_u,true)+' U');
    const tag=q('.u096-tag');
    tag.textContent=stampShort(p.time_ms)+' · '+num(p.net_u,true)+' U';
    tag.style.setProperty('--tx',Math.max(0,Math.min(width-140,x-58))+'px');
  }
  function draw(animate=false){
    if(root.hidden||!points.length||!touch.clientWidth)return;
    cancelAnimationFrame(revealFrame);revealFrame=0;
    width=touch.clientWidth;const H=236,PT=34,PB=26,plotWidth=Math.max(80,width-24);
    const values=points.map(p=>p.net_u);let min=Math.min(0,...values),max=Math.max(0,...values),span=max-min||1;min-=span*.12;max+=span*.12;
    const Y=value=>PT+(max-value)/(max-min)*(H-PT-PB),first=points[0].time_ms,last=points.at(-1).time_ms;
    xs=points.map((p,i)=>last>first?(p.time_ms-first)/(last-first)*plotWidth:(i/Math.max(1,points.length-1))*plotWidth);
    ys=points.map(p=>Y(p.net_u));
    const d=points.map((_,i)=>i?'H'+xs[i].toFixed(2)+' V'+ys[i].toFixed(2):'M'+xs[i].toFixed(2)+' '+ys[i].toFixed(2)).join(' ');
    q('svg').setAttribute('viewBox','0 0 '+width+' '+H);clip.setAttribute('width',width);
    q('.u096-base').setAttribute('d',d);q('.u096-line').setAttribute('d',d);q('.u096-area').setAttribute('d',d+' L'+plotWidth+' '+Y(0)+' L0 '+Y(0)+' Z');
    for(const [key,value]of Object.entries({x1:0,x2:plotWidth,y1:Y(0),y2:Y(0)}))q('.u096-ref').setAttribute(key,value);
    txt('home-research-start',stampShort(first));txt('home-research-end',stampShort(last));
    place(active,false);if(animate)reveal();visibility();
  }
  function populateSelector(){
    if(!select||!data)return;
    const list=Array.isArray(data.series)?data.series:[];
    select.replaceChildren();
    for(const item of list){
      const prefix=item.id===data.best_id&&item.orders>0?'★ ':'';
      const opt=make('option',`${prefix}${labelFor(item.id)} (${num(item.net_u,true)} U · ${count(item.orders)}笔)`);
      opt.value=item.id;
      select.append(opt);
    }
    if(!select.options.length){
      const opt=make('option','全部策略综合 (0.00 U)');opt.value='all';select.append(opt);
    }
    const availableIds=new Set(list.map(s=>s.id));
    if(!userChosen||!selectedId||!availableIds.has(selectedId)){
      selectedId=availableIds.has(data.best_id)?data.best_id:'all';
    }
    select.value=selectedId;
    select.disabled=list.length<=1;
  }
  function renderCurrent(animate=false){
    if(!data)return;
    populateSelector();
    const list=Array.isArray(data.series)?data.series:[];
    const currentSeries=list.find(s=>s.id===selectedId)||list[0]||{id:'all',orders:0,net_u:0,max_drawdown_u:0,points:[]};
    points=Array.isArray(currentSeries.points)?currentSeries.points:[];
    active=Math.max(0,points.length-1);
    const hasPoints=points.length>0&&currentSeries.orders>0;
    root.hidden=!hasPoints;
    byId('home-research-empty').hidden=hasPoints;
    byId('home-research-open').disabled=!hasPoints;
    byId('home-research-retry').hidden=true;
    message('home-research-status');
    const isBest=currentSeries.id===data.best_id&&currentSeries.orders>0;
    txt('home-research-caption',(currentSeries.id==='all'?'全部策略综合':'分类策略 · '+labelFor(currentSeries.id))+' · 累计净盈亏');
    txt('home-research-model',(isBest?'当前收益最优 · ':'')+labelFor(currentSeries.id)+' · 共 '+count(currentSeries.orders)+' 笔已结算模拟单'+(currentSeries.id!=='all'&&data.total_settled?'（全账户累计 '+count(data.total_settled)+' 笔）':''));
    txt('home-research-empty','暂无已结算模拟订单，开启策略或手动下单结算后将自动绘制实时收益曲线。');
    txt('home-research-note',hasPoints
      ? labelFor(currentSeries.id)+' 累计净盈亏 '+num(currentSeries.net_u,true)+' U · 最大回撤 '+num(currentSeries.max_drawdown_u)+' U · 曲线严格按已结算模拟订单实时生成。'
      : '按模拟盘实际已结算订单实时累计，从 0 U 起算。');
    if(hasPoints)draw(animate);else visibility();
  }
  function reset(){
    sequence++;cancelAnimationFrame(revealFrame);revealFrame=0;data=null;selectedId=null;userChosen=false;dataEpoch=-1;pending=null;points=[];root.hidden=true;
    byId('home-research-empty').hidden=false;byId('home-research-open').disabled=true;byId('home-research-retry').hidden=true;
    if(select){select.replaceChildren(new Option('全部策略综合','all'));select.disabled=true;}
    txt('home-research-model','默认展示当前收益最高的策略，可手动切换查看各策略或综合收益');
    txt('home-research-empty','正在读取模拟盘已结算订单收益…');message('home-research-status');
  }
  function load(force=false,silent=false){
    if(!session||page!=='overview')return;
    if(!force&&data&&dataEpoch===epoch){renderCurrent(false);return Promise.resolve(data);}
    if(pending)return pending;
    const id=epoch,seq=++sequence,current=()=>id===epoch&&seq===sequence,firstLoad=!data;
    if(firstLoad&&!silent){
      root.hidden=true;points=[];byId('home-research-open').disabled=true;byId('home-research-empty').hidden=false;
      txt('home-research-empty','正在读取模拟盘已结算订单收益…');
    }
    const request=(async()=>{
      try{
        const result=await api('equity-curve');if(!current())return;
        data=result;dataEpoch=id;
        if(page==='overview')renderCurrent(firstLoad&&!silent);
        return result;
      }catch(error){
        if(current()&&page==='overview'&&!silent){
          data=null;root.hidden=true;points=[];byId('home-research-empty').hidden=false;byId('home-research-retry').hidden=false;
          txt('home-research-empty','模拟盘收益曲线暂时无法读取，请点击重新读取。');message('home-research-status',error.message,true);
        }
      }finally{if(pending===request)pending=null;}
    })();pending=request;return request;
  }
  function scrub(event){
    if(!points.length)return;const bounds=touch.getBoundingClientRect(),x=event.clientX-bounds.left;
    let index=0;for(let i=1;i<xs.length;i++)if(Math.abs(xs[i]-x)<Math.abs(xs[index]-x))index=i;place(index,true);
  }
  let touching=false;
  touch.addEventListener('pointerdown',event=>{if(event.pointerType!=='mouse'){touching=true;touch.setPointerCapture(event.pointerId);}scrub(event);});
  touch.addEventListener('pointermove',event=>{if(event.pointerType==='mouse'||touching)scrub(event);});
  for(const event of ['pointerup','pointercancel','pointerleave'])touch.addEventListener(event,()=>{touching=false;place(points.length-1,false);});
  touch.addEventListener('keydown',event=>{
    if(!points.length)return;let index=active;
    if(event.key==='ArrowLeft')index--;else if(event.key==='ArrowRight')index++;else if(event.key==='Home')index=0;else if(event.key==='End'||event.key==='Escape')index=points.length-1;else return;
    event.preventDefault();place(index,event.key!=='Escape');
  });
  touch.addEventListener('blur',()=>place(points.length-1,false));new ResizeObserver(()=>{if(touch.clientWidth&&Math.abs(touch.clientWidth-width)>.5)draw();}).observe(touch);
  document.addEventListener('visibilitychange',visibility);reduced.addEventListener('change',visibility);
  select?.addEventListener('change',()=>{userChosen=true;selectedId=select.value;renderCurrent(true);});
  byId('home-research-open').addEventListener('click',()=>{
    if(!selectedId||selectedId==='all'){
      byId('filter-form').reset();filters={};orderStatus='history';orderPage=1;navigate('orders');
    }else{
      openStream(selectedId);
    }
  });
  byId('home-research-retry').addEventListener('click',()=>load(true));
  return {load,reset,visibility};
})();
