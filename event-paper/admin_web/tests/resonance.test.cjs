const assert = require('node:assert/strict');
const path = require('node:path');
const test = require('node:test');
const {chromium} = require('playwright');

const defaults = {
  BollLen: 20, BollK: 2, CciLen: 14, MacdFast: 12, MacdSlow: 26, MacdSignal: 9,
  MaShort: 20, MaLong: 60, EnableLong: true, EnableShort: true, Lots: 250
};
const report = {
  as_of_utc: '2026-12-07T00:00:00Z', default_params: {...defaults, CciLen: 10}, params: defaults,
  rows: [30, 180, 365].flatMap(days => [10, 30].map(minutes => ({
    window_days: days, exchange: 'hibt', symbol: 'BTCUSDT', duration_minutes: minutes,
    coverage_pct: days === 30 ? 100 : 12.5, complete: days === 30,
    available_start_utc: '2026-11-16T00:00:00Z', trades: days + minutes,
    win_rate_pct: 50, net_units: -1.5, max_drawdown_units: 7
  })))
};

async function setup(t, initialState = {}) {
  const browser = await chromium.launch({executablePath: process.env.CHROMIUM_PATH});
  t.after(() => browser.close());
  const page = await browser.newPage();
  page.setDefaultTimeout(5000);
  const state = {
    auto_enabled: false, modes_configured: false, default_amount: 250, target_daily: 10,
    factor7_enabled: true, meeting_mfpi_enabled: true,
    eth10_selective_enabled: false, eth10_selective_last: {status: 'research_pending'},
    resonance_enabled: false, resonance_params: {...defaults}, ...initialState
  };
  const observation = {writes: [], orderQueries: [], failReport: false, reportRequests: 0};
  const assets = path.join(__dirname, '../static');
  await page.route('**/*', async route => {
    const req = route.request(), url = new URL(req.url());
    if (url.origin !== 'https://admin.test') return route.abort();
    const name = url.pathname.slice('/admin/'.length);
    if (['', 'app.js', 'styles.css'].includes(name)) return route.fulfill({path: path.join(assets, name || 'index.html')});
    if (req.method() !== 'GET') {
      assert.equal(name, 'api/settings');
      assert.equal(req.method(), 'PATCH');
      assert.equal(req.headers()['x-csrf-token'], 'test-csrf');
      const patch = req.postDataJSON();
      observation.writes.push(patch);
      if (observation.waitForPatch) await observation.waitForPatch;
      if (patch.resonance_params) Object.assign(state.resonance_params, patch.resonance_params);
      else Object.assign(state, patch);
      return route.fulfill({json: state});
    }
    if (name === 'api/session') return route.fulfill({json: {username: 'test', csrf: 'test-csrf'}});
    if (name === 'api/state') return route.fulfill({json: state});
    if (name === 'api/resonance-backtest') {
      observation.reportRequests++;
      return observation.failReport
        ? route.fulfill({status: 503, json: {error: '共振策略回测报告暂不可用'}})
        : route.fulfill({json: report});
    }
    if (name === 'api/extreme-backtest') return route.fulfill({json: observation.extremeReport || {status: 'PENDING'}});
    if (name === 'api/orders') {
      observation.orderQueries.push(url.searchParams);
      return route.fulfill({json: {total: 1, items: [{id: 'sample', symbol: 'BTCUSDT',
        duration_sec: 600, direction: 'up', source: 'auto', kind: url.searchParams.get('kind') || 'resonance', status: 'win'}]}});
    }
    return route.fulfill({json: {}});
  });
  await page.goto('https://admin.test/admin/#strategy');
  await page.locator('#factor7_enabled:enabled').waitFor({state: 'attached'});
  return {page, observation};
}

test('新开关仅变更共振模式，保存期间锁定，原开关可独立切换', async t => {
  const {page, observation} = await setup(t);
  const toggle = page.locator('#resonance_enabled');
  await page.locator('#secondary-strategy-fold > summary').click();
  assert.equal(await toggle.isChecked(), false);
  let finishPatch;
  observation.waitForPatch = new Promise(resolve => {finishPatch = resolve;});
  const pending = page.waitForRequest(req => req.method() === 'PATCH');
  await page.locator('label:has(#resonance_enabled)').click();
  await pending;
  assert.equal(await toggle.isDisabled(), true);
  assert.equal(await page.locator('#factor7_enabled').isDisabled(), true);
  finishPatch();
  await page.locator('#resonance_enabled:enabled:checked').waitFor({state: 'attached'});
  assert.match(await page.locator('#resonance-mode-feedback').innerText(), /总开关当前已暂停/);
  assert.match(await page.locator('#resonance-live-status').textContent(), /等待账户总开关/);
  assert.equal(await page.locator('#factor7_enabled').isChecked(), true);
  assert.equal(await page.locator('#meeting_mfpi_enabled').isChecked(), true);
  assert.equal(await page.locator('#app_follow_enabled, #ceyi_follow_enabled').count(), 0);
  await page.locator('label:has(#factor7_enabled)').click();
  await page.locator('#factor7_enabled:enabled:not(:checked)').waitFor({state: 'attached'});
  assert.equal(await toggle.isChecked(), true);
  await page.locator('label:has(#resonance_enabled)').click();
  await page.locator('#resonance_enabled:enabled:not(:checked)').waitFor({state: 'attached'});
  assert.deepEqual(observation.writes, [{resonance_enabled: true}, {factor7_enabled: false}, {resonance_enabled: false}]);
});

test('旧后端未提供共振配置时禁用新控件，保留可用老控件', async t => {
  const {page, observation} = await setup(t, {resonance_enabled: null, resonance_params: null});
  assert.equal(await page.locator('#resonance_enabled').isDisabled(), true);
  assert.equal(await page.locator('#factor7_enabled').isDisabled(), false);
  assert.equal(await page.locator('#resonance-fields input:disabled').count(), Object.keys(defaults).length);
  assert.equal(await page.locator('#resonance-save').isDisabled(), true);
  assert.deepEqual(observation.writes, []);
});

test('完整参数保存后重新加载仍可见，历史研究同步提示回测参数差异', async t => {
  const {page, observation} = await setup(t);
  const article = page.locator('#view-settings');
  await page.locator('nav [data-page="research"]').click();
  await page.locator('#resonance-backtest summary').click();
  const benchmark = page.locator('#resonance-report-params');
  await benchmark.filter({hasText: '回测参数'}).waitFor();
  assert.doesNotMatch(await benchmark.innerText(), /与此报告不同/);
  await page.locator('nav [data-page="settings"]').click();
  await article.getByText('三指标共振参数', {exact: true}).click();
  const stake = article.locator('input[name="Lots"]');
  assert.equal(await stake.isEditable(), false);
  assert.equal(await stake.inputValue(), '250');
  const changed = {
    BollLen: 23, BollK: 2.4, CciLen: 16, MacdFast: 10, MacdSlow: 30, MacdSignal: 8,
    MaShort: 17, MaLong: 61, EnableLong: false, EnableShort: true
  };
  for (const [key, value] of Object.entries(changed)) {
    const input = article.locator(`input[name="${key}"]`);
    if (typeof value === 'boolean') await input.setChecked(value);
    else await input.fill(String(value));
  }
  await article.getByRole('button', {name: '保存参数'}).click();
  await page.locator('#resonance-config-message').filter({hasText: '已保存'}).waitFor();
  await page.locator('nav [data-page="research"]').click();
  await benchmark.filter({hasText: '与此报告不同'}).waitFor();
  await page.locator('nav [data-page="settings"]').click();
  assert.deepEqual(observation.writes, [{resonance_params: changed}]);
  await page.reload();
  await page.locator('#resonance-fields input:enabled').first().waitFor({state: 'attached'});
  for (const [key, value] of Object.entries(changed)) {
    const input = article.locator(`input[name="${key}"]`);
    assert.equal(typeof value === 'boolean' ? await input.isChecked() : Number(await input.inputValue()), value);
  }

});

test('报告失败后可重试；30、180、365 天的覆盖率与双期限按所选区间展示', async t => {
  const {page, observation} = await setup(t, {resonance_params: {...defaults, CciLen: 16},
    auto_enabled: true, resonance_enabled: true, resonance_active: true,
    resonance_last: {BTCUSDT: {slot: 1796601600000, status: 'no_signal'}}});
  assert.match(await page.locator('#resonance-live-status').textContent(), /BTCUSDT.*无共振交叉/);
  await page.locator('nav [data-page="research"]').click();
  const box = page.locator('#resonance-backtest'), summary = box.locator('summary');
  const feedback = page.locator('#resonance-report-message');
  observation.failReport = true;
  await summary.click();
  await feedback.filter({hasText: '报告暂不可用'}).waitFor();
  assert.equal(await page.locator('#resonance-results tbody tr').count(), 0);
  assert.equal(await feedback.evaluate(el => el.classList.contains('error')), true);
  await summary.click();
  observation.failReport = false;
  await summary.click();
  const rows = page.locator('#resonance-results tbody tr');
  for (const days of [30, 180, 365]) {
    await page.locator('#resonance-window').selectOption(String(days));
    await rows.first().getByText(String(days + 10), {exact: true}).waitFor();
    assert.equal(await rows.count(), 2);
    for (const [i, duration] of [10, 30].entries()) {
      const cells = await rows.nth(i).locator('td').allTextContents();
      assert.deepEqual(cells, ['HiBT 指数', 'BTCUSDT', `${duration} 分钟`,
        days === 30 ? '100.00%' : '12.50%', String(days + duration), '50.00%', '-1.50', '7.00']);
    }
  }
  assert.equal(await feedback.evaluate(el => el.classList.contains('error')), false);
  assert.match(await feedback.innerText(), /部分窗口只覆盖已有行情/);
  assert.match(await page.locator('#resonance-report-params').innerText(), /每单 250 U.*当前交易参数与此报告不同/);
  assert.equal(observation.reportRequests, 2);
  assert.deepEqual(observation.writes, []);
});

test('极值报告支持四组合、联合回测、键盘读数与来源筛选', async t => {
  const {page, observation} = await setup(t, {extreme_predictions:[{symbol:'BTCUSDT',horizon_minutes:30,score:.71,direction:'up',signal:null,status:'no_signal'}]});
  const panel=page.locator('article[aria-labelledby="eth10-title"]');
  await panel.locator('#eth10-report').filter({hasText:'等待该组合'}).waitFor();
  await panel.locator('label:has(#eth10_selective_enabled)').click();
  await page.locator('#eth10_selective_enabled:enabled:checked').waitFor({state:'attached'});
  assert.deepEqual(observation.writes,[{eth10_selective_enabled:true}]);
  const holdout={trades:33,trades_per_day:.21,win_rate:.59,wilson95:[.4,.7],net_ev_per_stake:.062,net_pnl_stakes:2,max_drawdown_stakes:1};
  const curve=[{date_utc:'2026-01-01',equity:-1,drawdown:1,trades:1,wins:0},{date_utc:'2026-01-02',equity:2,drawdown:0,trades:8,wins:5}];
  observation.extremeReport={cut:'2026-01-01',end_exclusive:'2026-06-11',lanes:['ETHUSDT','BTCUSDT'].flatMap(symbol=>[10,30].map(horizon_minutes=>({
    symbol,horizon_minutes,status:symbol==='ETHUSDT'&&horizon_minutes===10?'INFEASIBLE':'EVALUATED',rule:{lookback_days:28,alpha_each_tail:.003},
    holdout,curve,payout:horizon_minutes===10?.8:.85}))),joint:{holdout:{...holdout,trades:35},curve}};
  await panel.locator('#extreme-symbol').selectOption('ETHUSDT');
  await panel.locator('#extreme-horizon').selectOption('10');
  await page.locator('#refresh').click();
  await panel.locator('#eth10-report').filter({hasText:'INFEASIBLE'}).waitFor();
  await panel.locator('#extreme-symbol').selectOption('BTCUSDT');
  await panel.locator('#extreme-horizon').selectOption('30');
  assert.match(await panel.locator('#eth10-live-status').innerText(), /0.7100.*倾向看涨.*无极值信号/);
  assert.match(await panel.locator('#extreme-metrics').innerText(), /Wilson 95% 区间/);
  assert.match(await panel.locator('#extreme-metrics').innerText(), /0[.]0620/);
  const range=panel.locator('#extreme-day');await range.focus();await range.press('Home');
  assert.match(await panel.locator('#extreme-point').innerText(), /2026-01-01.*回撤 1.00 U/);
  await range.press('End');
  assert.match(await panel.locator('#extreme-point').innerText(), /2026-01-02.*当日 8 笔/);
  assert.equal(await panel.locator('#extreme-lines path').count(),2);
  await panel.locator('#extreme-symbol').selectOption('joint');
  assert.match(await panel.locator('#extreme-metrics').innerText(), /35 笔/);
  assert.equal(await panel.locator('#extreme-horizon').isDisabled(),true);
  await page.setViewportSize({width:390,height:844});
  assert.equal(await page.evaluate(()=>document.documentElement.scrollWidth<=390),true);
  await panel.locator('[data-stream="eth10_selective"]').click();
  await page.locator('#order-list').getByText('10min/30min极值',{exact:true}).waitFor();
  assert.equal(observation.orderQueries.at(-1).get('kind'),'eth10_selective');
});

test('管理台金额输入边界为 5 至 2,000 U', async t => {
  const {page} = await setup(t);
  const field = page.locator('#setting-amount');
  assert.equal(await field.inputValue(), '250');
  for (const [amount, valid] of [['4.99',false], ['5',true], ['250',true], ['2000',true], ['2000.01',false]]) {
    assert.equal(await field.evaluate((node,value)=>{node.value=value;return node.checkValidity();},amount),valid);
  }
});
