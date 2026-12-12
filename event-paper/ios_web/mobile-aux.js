const DAY = 86400000;
const BEIJING = 8 * 3600000;
const PAGE_SIZE = 20;
const clock = new Intl.DateTimeFormat('zh-CN', {
  timeZone: 'Asia/Shanghai', month: '2-digit', day: '2-digit', hour: '2-digit',
  minute: '2-digit', second: '2-digit', hourCycle: 'h23'
});
const number = new Intl.NumberFormat('zh-CN', {maximumFractionDigits: 2});
const priceNumber = new Intl.NumberFormat('zh-CN', {maximumFractionDigits: 8});
const sourceName = {
  eth10_selective:'10min/30min极值',
  aqt_selective:'10min/30min极值·AQT重训',
  kit30m_s1_us:'S1极值回归·美盘尾盘',
  factor7:'七因子',
  kit30m_s1:'S1震荡极值回归',
  kit30m_s3_rev:'S3压缩假突破(ETH)',
  kit30m_s4:'S4双币极值共振',
  meeting_mfpi:'MFPI L2 模拟预测',
  resonance:'三指标共振',
  regular:'常规策略',
  factor7_replay:'七因子历史回放',
  news:'新闻即时单',
  manual:'手动开单',
  legacy_auto:'历史自动开单'
};
const PERPETUAL_KINDS = new Set([
  'eth10_selective', 'aqt_selective', 'kit30m_s1_us', 'kit30m_s1', 'kit30m_s3_rev', 'kit30m_s4'
]);
const PREFERRED_STRATEGIES = [
  {kind:'eth10_selective', key:'eth10_selective_enabled', name:'10min/30min 极值（原版75因子）', badge:'58.7%–64.0%', desc:'BTC & ETH · 10m/30m · LightGBM 75因子分位数（ETH 30m 63.97%）'},
  {kind:'aqt_selective', key:'aqt_selective_enabled', name:'10min/30min 极值 · AQT重训', badge:'2026重训 57.4%–60.3%', desc:'BTC & ETH · 10m/30m · 49因子纯永续1m五模型28天分位数（可与原版并排跑）'},
  {kind:'kit30m_s1_us', key:'kit30m_s1_us_enabled', name:'S1 震荡极值 · 美盘尾盘精选', badge:'尾盘 80% / ETH 59.4%', desc:'BTC & ETH · 30m · 北京 22:00–07:59 + ADX<20 震荡过冲反向回归'},
  {kind:'factor7', key:'factor7_enabled', name:'七因子 · 冻结版', badge:'BTC 57.9%', desc:'BTC · 30m · 5分钟K线牛熊震荡市况自适应路由'},
  {kind:'kit30m_s1', key:'kit30m_s1_enabled', name:'S1 震荡极值均值回归（全天）', badge:'ETH 56.9% / BTC 55.1%', desc:'BTC & ETH · 30m · 全天 ADX<20 + 48h |Z|>2.2 反向入场'},
  {kind:'kit30m_s3_rev', key:'kit30m_s3_rev_enabled', name:'S3 压缩假突破反向（ETH专项）', badge:'ETH 55.4%', desc:'仅 ETH · 30m · 布林带宽前20%极窄压缩后急拉/急跌反向回归'},
  {kind:'kit30m_s4', key:'kit30m_s4_enabled', name:'S4 双币同步极值共振', badge:'双币 54.4%', desc:'BTC & ETH · 30m · 双币同步 48h |Z|>2.0 同向过冲共振'}
];
const SECONDARY_STRATEGIES = [
  {kind:'meeting_mfpi', key:'meeting_mfpi_enabled', name:'MFPI L2 模拟预测', badge:'观察', desc:'BTC & ETH · 30m · 53项现货分钟线性模型 60% 穿越'},
  {kind:'resonance', key:'resonance_enabled', name:'三指标共振 (BOLL/CCI/MACD)', badge:'次选', desc:'BTC & ETH · 10m/30m · 三指标同向与双均线交叉确认'}
];
const statusName = {pending:'待入场',open:'持仓中',win:'胜',loss:'负',tie:'平局',void:'退回'};
const titles = {positions:'当前持仓',history:'历史记录',predictions:'优选策略与极值预测',account:'账户与风控'};
const periodName = {all:'全部时间',today:'今天',yesterday:'昨天',month:'近 30 天',custom:'选日期'};
const options = {
  target_daily:{label:'每日自动开仓上限', low:0, high:1000000000, unit:'笔 / 日（填 0 无上限）', integer:true, hint:'默认每天 200 笔；输入 0 表示不限制每日单量上限。'},
  max_drawdown_pct:{label:'风控回撤自动熔断百分比', low:0, high:99.9, unit:'%（填 0 关闭熔断）', integer:false, hint:'当净值较峰值回撤达到该百分比（0.1%–99.9%）时，自动停止全部策略开单。填 0 关闭。'},
  risk_capital:{label:'风控基准资金', low:0, high:1000000000, unit:'U（填 0 按总净值峰值）', integer:false, hint:'计算回撤百分比的分母本金。例如填写 2000 且回撤熔断设为 10%，累计回撤达 200 U 即自动停止熔断；填 0 按模拟总净值峰值计算。'},
  default_amount:{label:'手动开仓默认金额', low:5, high:2000, unit:'U', hint:'可输入 5 至 2,000 U，最多两位小数。'},
  balance:{label:'设置可用余额', low:0, high:100000000000, unit:'U', hint:'保存后所有设备共享新的模拟可用余额并重置回撤峰值基准。'}
};
function escapeHtml(value) {
  return String(value ?? '').replace(/[&<>"']/g, c=>({'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;',"'":'&#39;'}[c]));
}
function fmt(value, signed=false) {
  return Number.isFinite(value) ? (signed && value>0?'+':'')+number.format(value) : '—';
}
function price(value) { return Number.isFinite(value) ? priceNumber.format(value) : '—'; }
function stamp(value) { return Number.isFinite(value) && value>0 ? clock.format(value) : '—'; }
function tone(value) { return value>0?'ax-good':value<0?'ax-bad':''; }
function direction(o) { return o.direction==='up'?'看涨':'看跌'; }
function asset(o) {
  if(PERPETUAL_KINDS.has(o.kind)) return o.symbol+' 永续';
  if(o.kind==='meeting_mfpi' || o.kind==='factor7_replay') return o.symbol+' 现货';
  return o.symbol==='BTCUSDT'?'BTC 指数':o.symbol==='ETHUSDT'?'ETH 指数':o.symbol;
}
function origin(o) { return sourceName[o.kind] || (o.source==='auto'?'自动开单':'手动开单'); }
function dateKey(ms) { return new Date(ms+BEIJING).toISOString().slice(0,10); }
function dayStart(date) { return Date.parse(date+'T00:00:00+08:00'); }
function heading(title, action='') { return '<div class="ax-title"><h1>'+title+'</h1>'+action+'</div>'; }
function button(action,label,cls='ax-link') {
  return '<button type="button" data-action="'+action+'" class="'+cls+'">'+escapeHtml(label)+'</button>';
}
function pair(label,value,cls='') {
  return '<div class="ax-pair"><dt>'+escapeHtml(label)+'</dt><dd class="'+cls+'">'+escapeHtml(value)+'</dd></div>';
}
function tile(label,value,cls='') {
  return '<div class="ax-tile"><span>'+escapeHtml(label)+'</span><strong class="'+cls+'">'+escapeHtml(value)+'</strong></div>';
}
function setting(action,label,value) {
  return '<button type="button" class="ax-setting" data-action="'+action+'"><span>'+escapeHtml(label)+'</span><strong>'+escapeHtml(value)+'</strong><i aria-hidden="true">›</i></button>';
}
function orderRow(o) {
  const ended=!['pending','open'].includes(o.status);
  const value=ended ? fmt(o.pnl,true)+' U' : fmt(o.amount)+' U';
  return '<button type="button" data-order="'+escapeHtml(o.id)+'" class="ax-order"><span class="ax-order-symbol">'+
    '<strong>'+escapeHtml(asset(o))+'</strong><span class="ax-direction '+(o.direction==='up'?'ax-bull':'ax-bear')+'">'+direction(o)+'</span></span>'+
    '<strong class="ax-order-value '+(ended?tone(o.pnl):'')+'">'+value+'</strong><small>'+stamp(o.entry_time)+' · '+escapeHtml(origin(o))+'</small>'+
    '<small class="ax-status"'+(o.status==='open'?' data-expiry="'+Number(o.expire_time)+'"':'')+'>'+escapeHtml(statusName[o.status]||o.status)+'</small>'+
    (ended?'<small>入场 '+price(o.entry_price)+'</small><small>到期 '+price(o.exit_price)+'</small>':'')+'</button>';
}
function orderDetail(o) {
  const replay = o.kind === 'factor7_replay';
  const perpetual = PERPETUAL_KINDS.has(o.kind);
  const spot = o.kind === 'meeting_mfpi';
  const rows=[
    ['品种',asset(o)],['方向',direction(o)],['状态',statusName[o.status]||o.status],['来源',origin(o)],
    ['数量',fmt(o.amount)+' U'],['支付率',fmt(o.rate*100)+'%'],['期限',fmt(o.duration_sec/60)+' 分钟'],
    ['受理时间',stamp(o.created_at)],['入场时间',stamp(o.entry_time)],['到期时间',stamp(o.expire_time)],
    [perpetual?'入场永续基准价':spot?'入场现货价':replay?'入场参考价':'入场指数',price(o.entry_price)],
    [perpetual?'到期永续结算价':spot?'到期现货价':replay?'到期参考价':'到期指数',price(o.exit_price)],
    ['净盈亏',o.pnl==null?'—':fmt(o.pnl,true)+' U',tone(o.pnl)]
  ];
  if(o.entry_price_basis) rows.push(['入场取价依据',o.entry_price_basis]);
  if(o.entry_quote_time) rows.push(['入场报价时刻',stamp(o.entry_quote_time)+'.'+String(o.entry_quote_time%1000).padStart(3,'0')]);
  if(o.exit_price_basis) rows.push(['到期取价依据',o.exit_price_basis]);
  if(o.exit_quote_time) rows.push(['到期报价时刻',stamp(o.exit_quote_time)+'.'+String(o.exit_quote_time%1000).padStart(3,'0')]);
  if(o.status==='pending' && o.entry_time<=Date.now()) rows.push(['取价进度','正在核验入场价']);
  if(o.status==='open' && o.expire_time<=Date.now()) rows.push(['取价进度','已到期，正在核验结算价']);
  if(replay) rows.push(['参考价来源','币安现货 1 分钟 K 线开盘价']);
  if(perpetual) rows.push(['结算行情','币安 USDT 本位永续合约 '+fmt(o.duration_sec/60)+' 分钟周期结算，同价计亏。']);
  if(o.signal) {
    const s=o.signal;
    if(s.title)rows.push(['触发新闻',s.title],['发布时间',stamp(s.published_at)]);
    if(s.summary)rows.push(['开仓信号',s.summary]);
  }
  if(o.reason)rows.push(['结算说明',o.reason]);
  rows.push(['订单编号',o.id]);
  return '<dl class="ax-kv">'+rows.map(v=>pair(...v)).join('')+'</dl><p class="ax-note">时间为北京时间（UTC+8）。</p>';
}

export function createAux({root,api,getState,getUsername,refresh,navigate,logout,notify}) {
  root.classList.add('arc-aux');
  root.innerHTML='<div class="ax-main"></div><dialog class="ax-sheet" aria-labelledby="ax-dialog-title">'+
    '<div class="ax-sheet-body"><div class="ax-sheet-head"><h2 id="ax-dialog-title"></h2>'+button('close','关闭')+
    '</div><div class="ax-dialog-content"></div></div></dialog>';
  const main=root.querySelector('.ax-main'), modal=root.querySelector('dialog'), content=root.querySelector('.ax-dialog-content');
  let route='', state=null, receivedAt=0, historySeq=0, detailSeq=0, busy=false, sessionEpoch=0;
  let currentList=[],history=null,page=1,period='all',customDate='',symbol='',kind='',historyMark='';
  let openOrder=null,month='',detailMode='',gross=null,historyTimer=0,countTimer=0;
  let predModel='aqt_selective', equitySnap=null, equityBusy=false;
  const region=()=>main.querySelector('.ax-results');
  const msg=(text)=>{ if(notify) notify(text); };
  const liveNow=()=>state?.server_time ? state.server_time+Math.max(0,performance.now()-receivedAt) : Date.now();
  function closeModal() {
    if(modal.open)modal.close();
    detailSeq++; openOrder=null;detailMode='';busy=false;content.replaceChildren();
  }
  function sheet(title,html,mode) {
    closeModal(); detailMode=mode;
    modal.querySelector('h2').textContent=title;content.innerHTML=html;modal.showModal();
  }
  function updateClock() {
    for(const node of main.querySelectorAll('[data-expiry]')) {
      const sec=Math.max(0,Math.ceil((Number(node.dataset.expiry)-liveNow())/1000));
      node.textContent=sec ? '距到期 '+Math.floor(sec/60)+':'+String(sec%60).padStart(2,'0') : '等待结算';
    }
  }
  function drawdownAlertHtml() {
    if(!state?.drawdown_halted) return '';
    const reason = state.drawdown_halt_reason || ('账户回撤已达设定阈值 '+fmt(state.max_drawdown_pct)+'%，自动开单已停止。');
    return '<div class="ax-halt-alert"><strong>⚠ 风控回撤自动熔断已触发</strong>'+escapeHtml(reason)+
      '<button type="button" class="ax-halt-btn" data-action="reset-halt">解除熔断并恢复自动开单</button></div>';
  }
  function showPositions() {
    const list=state?.positions ?? [];currentList=list;
    main.innerHTML=heading(titles.positions,button('refresh','刷新'))+drawdownAlertHtml()+'<div class="ax-overview">'+
      tile('持仓占用（U）',fmt(state?.locked))+tile('待结算',state?list.length+' 笔':'—')+'</div>'+
      '<section class="ax-card"><div class="ax-subhead"><h2>持仓明细</h2>'+button('history','历史记录 ›')+'</div>'+
      (list.length?list.map(orderRow).join(''):'<p class="ax-empty">'+(state?'当前没有待结算订单':'正在同步持仓…')+'</p>')+'</section>';
    updateClock();
    if(openOrder && modal.open && detailMode==='order'){
      const fresh=list.find(x=>x.id===openOrder);
      if(fresh)content.innerHTML=orderDetail(fresh);
      else { closeModal();msg('该持仓已结束，可在历史记录中查看结算结果。'); }
    }
  }
  function renderStrategyRow(item, secondary=false) {
    const on = Boolean(state?.[item.key]);
    const active = on && Boolean(state?.auto_enabled);
    const stake = state?.strategy_amounts?.[item.kind];
    const toggleTxt = active ? '运行中' : (on ? '待总开关' : '已关闭');
    return '<div class="ax-strat-item"><div class="ax-strat-top"><div class="ax-strat-info"><strong>'+
      escapeHtml(item.name)+'<span class="ax-badge'+(secondary?' muted':'')+'">'+escapeHtml(item.badge)+'</span></strong>'+
      '<small>'+escapeHtml(item.desc)+'</small></div>'+
      '<button type="button" class="ax-toggle'+(on?' is-on':'')+'" data-toggle-switch="'+item.key+'">'+toggleTxt+'</button></div>'+
      '<div class="ax-strat-actions"><button type="button" class="ax-mini-btn" data-stake-kind="'+item.kind+'">每单 '+(Number.isFinite(stake)?fmt(stake):'—')+' U ✎</button>'+
      '<button type="button" class="ax-link" data-stream-kind="'+item.kind+'">已结算单 ›</button></div></div>';
  }
  function showPredictions() {
    const isAqt = predModel === 'aqt_selective';
    const items = (isAqt ? state?.aqt_predictions : state?.extreme_predictions) || [];
    const pct=v=>Number.isFinite(v)?(v*100).toFixed(2)+'%':'—';
    const actionLabels={
      order:'已开仓',already_opened:'本分钟已开仓',no_signal:'未触及阈值',ready:'评分就绪',
      infeasible:'回测无可行参数',position:'并发持仓已满',daily_cap:'已达当日上限',drawdown_halt:'已触发回撤熔断',
      gap_guard:'缺口保护暂停',balance:'可用余额不足',warming:'正在预热',data_unavailable:'行情暂缺',
      model_unavailable:'模型不可用',research_pending:'等待加载',missed_close:'已错过本分钟'
    };
    function card(sym,minutes) {
      const row=items.find(r=>r.symbol===sym && r.horizon_minutes===minutes);
      const stale=Number.isFinite(row?.slot) && liveNow()-row.slot>135000;
      const bias=stale?'已过期':row?.direction==='up'?'看涨':row?.direction==='down'?'看跌':Number.isFinite(row?.score)?'中性':'待评分';
      const cls=stale?'':row?.direction==='up'?'ax-good':row?.direction==='down'?'ax-bad':'';
      const action=stale?'等待新评分':actionLabels[row?.status] || '等待数据';
      const signal=stale || !Number.isFinite(row?.lower) || !Number.isFinite(row?.upper) || !Number.isFinite(row?.score)
        ? '—' : row.signal==='up'?'看涨':row.signal==='down'?'看跌':'未触发';
      return '<article class="ax-forecast"><div class="ax-subhead"><h3>'+minutes+' 分钟</h3><strong class="'+cls+'">'+bias+'</strong></div>'+
        '<dl class="ax-kv">'+pair('上涨得分',pct(row?.score))+pair('下阈值 / 上阈值',pct(row?.lower)+' / '+pct(row?.upper))+
        pair('阈值信号',signal)+pair('模拟状态',action)+'</dl><small>收盘 '+escapeHtml(stamp(row?.slot))+'</small></article>';
    }
    const masterOn = Boolean(state?.auto_enabled);
    const capDisplay = Number(state?.target_daily) === 0 ? '无上限' : fmt(state?.target_daily)+' 笔/日';
    const modelActive = isAqt ? state?.aqt_selective_active : state?.eth10_selective_active;
    main.innerHTML =
      heading(titles.predictions, button('refresh','刷新')) +
      drawdownAlertHtml() +
      '<section class="ax-card"><div class="ax-subhead"><h2>优选正期望策略（可多选并排跑）</h2>'+
      '<button type="button" class="ax-toggle'+(masterOn?' is-on':'')+'" data-action="auto">'+(masterOn?'总开关：开启':'总开关：暂停')+'</button></div>'+
      '<p class="ax-note" style="margin:0 0 8px">按实测胜率从高到低排序，原版极值与 AQT 2026重训版可同时开启并排对比。当前日限额：'+escapeHtml(capDisplay)+'。</p>'+
      PREFERRED_STRATEGIES.map(item=>renderStrategyRow(item,false)).join('')+
      '<details class="ax-fold" style="margin-top:8px"><summary>展开次选与观察策略（MFPI L2 / 三指标共振）</summary>'+
      SECONDARY_STRATEGIES.map(item=>renderStrategyRow(item,true)).join('')+'</details></section>'+
      '<section class="ax-card"><div class="ax-subhead"><h2>双极值模型实时分钟评分</h2>'+
      '<button type="button" class="ax-link" data-stream-kind="'+predModel+'">该策略订单 ›</button></div>'+
      '<div class="ax-seg"><button type="button" class="'+(isAqt?'is-on':'')+'" data-pred-model="aqt_selective">AQT 2026重训 (49因子)</button>'+
      '<button type="button" class="'+(!isAqt?'is-on':'')+'" data-pred-model="eth10_selective">原版极值 (75因子)</button></div>'+
      '<p class="ax-note" style="margin:0 0 10px">'+(isAqt?'49因子纯永续1m + 28天分位数 · ':'75因子永续微观结构 · ')+(modelActive?'模拟开仓运行中':'当前未开仓（仅更新评分）')+'</p>'+
      ['BTCUSDT','ETHUSDT'].map(sym=>'<div style="margin-top:10px"><h3 class="ax-asset">'+sym+'</h3><div class="ax-forecasts">'+
        card(sym,10)+card(sym,30)+'</div></div>').join('')+'</section>';
  }
  function range() {
    const today=dayStart(dateKey(liveNow()));
    if(period==='today')return [today,today+DAY];
    if(period==='yesterday')return [today-DAY,today];
    if(period==='month')return [today-29*DAY,today+DAY];
    if(period==='custom'){ const start=dayStart(customDate);return [start,start+DAY];}
    return [];
  }
  function query(bounds=range(),p=page,size=PAGE_SIZE) {
    const q=new URLSearchParams({status:'history',page:String(p),size:String(size)});
    if(symbol)q.set('symbol',symbol);
    if(kind)q.set('kind',kind);
    if(bounds.length){q.set('from',String(bounds[0]));q.set('to',String(bounds[1]));}
    return '/orders?'+q;
  }
  function select(name,label,items,value) {
    return '<label class="ax-select">'+escapeHtml(label)+'<select data-filter="'+name+'">'+Object.entries(items).map(([k,v])=>
      '<option value="'+k+'"'+(value===k?' selected':'')+'>'+escapeHtml(v)+'</option>').join('')+'</select></label>';
  }
  function historyShell() {
    main.innerHTML=heading(titles.history,button('calendar','盈亏日历'))+
      '<div class="ax-filterbar">'+select('period','时间',periodName,period)+
      select('symbol','品种',{'':'全部品种',BTCUSDT:'BTCUSDT',ETHUSDT:'ETHUSDT'},symbol)+
      select('kind','来源',{'':'全部来源',...sourceName},kind)+'</div>'+
      (period==='custom'?'<label class="ax-date">开仓日期（北京时间）<input type="date" data-filter="date" value="'+escapeHtml(customDate)+'"></label>':'')+
      '<div class="ax-results" aria-live="polite"></div>';
  }
  function drawHistory() {
    if(!history)return;
    const summary=history.summary, items=history.items,totalPages=Math.max(1,Math.ceil(history.total/PAGE_SIZE));
    currentList=items;
    const pnl=summary.pnl;
    const grossRows=gross ? tile('盈利总额（U）',fmt(gross.plus,true),'ax-good')+tile('亏损总额（U）',fmt(gross.minus,true),'ax-bad') : '';
    region().innerHTML='<section class="ax-card"><div class="ax-subhead"><h2>已实现盈亏（U）</h2>'+button('refresh','刷新')+'</div>'+
      '<div class="ax-balance '+tone(pnl)+'">'+fmt(pnl,true)+'</div><div class="ax-grid">'+tile('开仓次数',fmt(summary.count)+' 笔')+
      tile('开仓数量（U）',fmt(summary.total_stake))+tile('胜率',summary.win_rate==null?'—':fmt(summary.win_rate*100)+'%')+grossRows+'</div>'+
      '<div class="ax-breakdown">胜 '+fmt(summary.wins)+'　负 '+fmt(summary.losses)+'　平 '+fmt(summary.ties)+'　退回 '+fmt(summary.voids)+'</div>'+
      (!gross&&summary.count?button('gross','计算盈亏明细'):'')+'</section>'+
      '<section class="ax-card"><div class="ax-subhead"><h2>已平仓</h2><small>共 '+fmt(history.total)+' 笔</small></div>'+
      (items.length?items.map(orderRow).join(''):'<p class="ax-empty">该筛选范围内没有已平仓订单</p>')+
      (totalPages>1?'<div class="ax-pager"><button type="button" data-action="previous"'+(page<=1?' disabled':'')+'>上一页</button><small>'+page+' / '+totalPages+'</small><button type="button" data-action="next"'+(page>=totalPages?' disabled':'')+'>下一页</button></div>':'')+'</section>';
  }
  function sums(items) {
    let plus=0,minus=0;
    for(const order of items){const cents=Math.round((order.pnl??0)*100); if(cents>0)plus+=cents;else minus+=cents;}
    return {plus:plus/100,minus:minus/100};
  }
  async function loadHistory(silent=false) {
    if(route!=='history')return;
    const seq=++historySeq, countAtRequest=String(state?.history_count)+'/'+dateKey(liveNow());
    if(!silent){currentList=[];history=null;gross=null;region().innerHTML='<p class="ax-empty">正在同步记录…</p>';}
    try {
      const data=await api(query());
      if(route!=='history'||seq!==historySeq)return;
      if(page>1 && (page-1)*PAGE_SIZE>=data.total) {page=Math.max(1,Math.ceil(data.total/PAGE_SIZE));return loadHistory();}
      if(!history || JSON.stringify(history)!==JSON.stringify(data)) {
        if(detailMode!=='calendar')detailSeq++;
        history=data;gross=data.items.length===data.total?sums(data.items):null;drawHistory();
      }
      historyMark=countAtRequest;
    } catch(e){
      if(seq===historySeq && route==='history') {
        if(silent && history){msg(e.message||'历史记录暂未更新');return;}
        region().innerHTML='<p class="ax-error">'+escapeHtml(e.message||'历史记录暂不可用')+'</p>'+button('refresh','重新读取');
      }
    }
  }
  async function collect(bounds,valid) {
    let total=null,fingerprint='',running=0;
    const found=new Map();
    for(let p=1;;p++){
      const data=await api(query(bounds,p,100));
      if(!valid())return null;
      const check=JSON.stringify(data.summary);
      if(total===null){total=data.total;fingerprint=check;}
      if(total!==data.total||fingerprint!==check)throw new Error('期间出现新的结算记录，请刷新后重新读取。');
      for(const order of data.items){found.set(order.id,order);running++;}
      if(running>=total||!data.items.length)break;
    }
    if(found.size!==total)throw new Error('期间的结算记录发生变化，请重新读取。');
    return [...found.values()];
  }
  async function loadGross() {
    const seq=++detailSeq,target=main.querySelector('[data-action="gross"]');
    if(!target)return;target.disabled=true;target.textContent='正在读取…';
    try{
      const items=await collect(range(),()=>route==='history'&&seq===detailSeq);
      if(items){gross=sums(items);drawHistory();}
    }catch(e){if(route==='history'&&seq===detailSeq){msg(e.message);target.disabled=false;target.textContent='重新计算明细';}}
  }
  async function calendar(key) {
    month=key;
    sheet('盈亏日历','<div class="ax-month">'+button('month-prev','上月')+'<strong>'+escapeHtml(month)+'</strong>'+button('month-next','下月')+
      '</div><p class="ax-note">按北京时间开仓日期统计，沿用当前品种和来源筛选。</p><div class="ax-days" aria-live="polite">正在读取…</div>','calendar');
    const seq=++detailSeq;
    const start=dayStart(month+'-01');
    const next=new Date(start+BEIJING);next.setUTCMonth(next.getUTCMonth()+1);
    try{
      const items=await collect([start,next.getTime()-BEIJING],()=>seq===detailSeq && detailMode==='calendar');
      if(!items)return;
      const byDay=new Map();
      for(const o of items){const k=dateKey(o.entry_time);byDay.set(k,(byDay.get(k)??0)+Math.round((o.pnl??0)*100));}
      const days=content.querySelector('.ax-days'), offset=(new Date(start+BEIJING).getUTCDay()+6)%7;
      let html=['一','二','三','四','五','六','日'].map(s=>'<small>'+s+'</small>').join('')+'<span></span>'.repeat(offset);
      for(let t=start;t<next.getTime()-BEIJING;t+=DAY){
        const date=dateKey(t),n=byDay.get(date);
        html+='<button type="button" data-day="'+date+'" aria-label="'+date+'"><strong>'+Number(date.slice(-2))+'</strong><small class="'+tone(n)+'">'+(n==null?'—':fmt(n/100,true))+'</small></button>';
      }
      days.innerHTML=html;
      days.insertAdjacentHTML('afterend','<p class="ax-note">当月已实现盈亏　<strong>'+fmt([...byDay.values()].reduce((s,n)=>s+n,0)/100,true)+' U</strong></p>');
    }catch(e){if(seq===detailSeq&&detailMode==='calendar')content.querySelector('.ax-days').textContent=e.message;}
  }
  async function loadEquitySummary() {
    if(equityBusy) return;
    equityBusy = true;
    const ep = sessionEpoch;
    try {
      const res = await api('equity-curve');
      if(ep === sessionEpoch && res?.series) {
        equitySnap = res;
        if(route === 'account') showAccount();
      }
    } catch {}
    finally { equityBusy = false; }
  }
  function renderEquitySection() {
    if(!equitySnap?.series?.length) {
      return '<section class="ax-card"><div class="ax-subhead"><h2>各策略实时模拟收益对比</h2></div><p class="ax-note">正在读取策略收益排行…</p></section>';
    }
    const bestId = equitySnap.best_id;
    const rows = equitySnap.series.map(item => {
      const label = item.id === 'all' ? '全部策略综合' : (sourceName[item.id] || item.id);
      const star = (item.id === bestId && item.orders > 0) ? '★ ' : '';
      return '<button type="button" class="ax-eq-row" data-stream-kind="'+(item.id==='all'?'':escapeHtml(item.id))+'">'+
        '<div><strong>'+escapeHtml(star+label)+'</strong><small>已结算 '+fmt(item.orders)+' 笔 · 最大回撤 '+fmt(item.max_drawdown_u)+' U</small></div>'+
        '<strong class="'+tone(item.net_u)+'">'+fmt(item.net_u,true)+' U ›</strong></button>';
    }).join('');
    return '<section class="ax-card"><div class="ax-subhead"><h2>各策略实时模拟收益对比</h2><small>点击查看订单</small></div>'+rows+'</section>';
  }
  function showAccount(){
    const s=state||{},strategy=s.strategy||{};
    const capTxt = !state ? '—' : (Number(s.target_daily) === 0 ? '无上限' : fmt(s.target_daily)+' 笔');
    const ddPct = Number(s.max_drawdown_pct || 0);
    const curDd = Number(s.current_drawdown_pct || 0);
    const riskCap = Number(s.risk_capital || 0);
    main.innerHTML=heading(titles.account,button('refresh','刷新'))+drawdownAlertHtml()+
      '<section class="ax-card"><div class="ax-subhead"><h2>可用余额（U）</h2></div>'+
      '<div class="ax-balance">'+fmt(s.balance)+'</div><div class="ax-grid">'+tile('持仓占用（U）',fmt(s.locked))+tile('总额（U）',fmt(s.equity))+
      tile('累计盈亏（U）',fmt(s.pnl,true),tone(s.pnl))+'</div></section>'+
      renderEquitySection()+
      '<section class="ax-card"><div class="ax-subhead"><h2>自动开单与回撤熔断风控</h2></div>'+
      setting('auto','自动开单总开关',state?(s.auto_enabled?'已开启':'已暂停'):'—')+
      setting('target_daily','每日开仓上限',capTxt)+
      setting('max_drawdown_pct','回撤自动熔断阈值',state?(ddPct>0?fmt(ddPct)+'%':'未启用（点击设置）'):'—')+
      setting('risk_capital','风控基准本金',state?(riskCap>0?fmt(riskCap)+' U':'按账户总净值峰值'):'—')+
      setting('default_amount','手动开仓默认金额',state?fmt(s.default_amount)+' U':'—')+
      '<dl class="ax-kv">'+
      pair('今日自动开仓',strategy.today_orders==null?'—':fmt(strategy.today_orders)+' / '+(Number(strategy.daily_cap)===0?'无上限':fmt(strategy.daily_cap)+' 笔'))+
      pair('当前峰值 / 实时回撤',state?(fmt(s.peak_equity ?? s.equity)+' U / '+curDd.toFixed(2)+'%'):'—',curDd>0?'ax-bad':'')+
      '</dl>'+
      '<p class="ax-note">每日默认 200 单，设 0 即无单量上限；达到设定回撤百分比时自动停止模拟与实盘跟单。</p></section>'+
      '<section class="ax-card"><div class="ax-subhead"><h2>账户维护</h2></div><dl class="ax-kv">'+pair('登录账户',getUsername?.()||'admin')+
      '</dl>'+setting('balance','设置模拟可用余额','修改')+setting('password','登录密码','修改')+
      '<p class="ax-note">U 为模拟记账单位。同步于 '+stamp(s.server_time)+'（北京时间）。</p></section>'+
      button('logout','退出当前设备','ax-signout');
  }
  function editStake(targetKind) {
    if(!state) return;
    const cur = state.strategy_amounts?.[targetKind] ?? 20;
    const label = sourceName[targetKind] || targetKind;
    const form = '<p class="ax-note">可输入 5 至 2,000 U，最多两位小数，保存后新开仓即按此本金执行。</p>'+
      '<label class="ax-field">'+escapeHtml(label)+' 每单金额（U）<input name="stake" type="text" inputmode="decimal" required value="'+Number(cur)+'"></label>';
    sheet('修改策略本金','<form data-edit-stake="'+escapeHtml(targetKind)+'">'+form+'<p class="ax-error" role="alert"></p><button class="ax-save" type="submit">保存金额</button></form>','edit');
  }
  function edit(action) {
    if(!state && action!=='logout'){msg('账户正在同步，请稍后再试。');return;}
    let form='',label='保存';
    if(options[action]){
      const spec=options[action];
      const curVal = Number(state[action] ?? 0);
      form='<p class="ax-note">'+spec.hint+'</p><label class="ax-field">'+spec.label+'（'+spec.unit+'）<input name="value" type="text" inputmode="'+(spec.integer?'numeric':'decimal')+'" required value="'+curVal+'"></label>';
    }else if(action==='auto'){
      const active=state.auto_enabled;
      label=active?'暂停自动开单':'启用自动开单';
      const capStr = Number(state.target_daily)===0 ? '无上限' : fmt(state.target_daily)+' 笔';
      form='<input type="hidden" name="enabled" value="'+!active+'"><p class="ax-description">'+(active?'暂停后，已开仓订单继续按到期时间结算。':'启用后按您在「策略」页开启的各项策略自动运行，当前每日上限：'+capStr+'。')+'</p>';
    }else if(action==='password'){
      label='保存新密码';
      form='<label class="ax-field">当前密码<input type="password" name="old" autocomplete="current-password" required maxlength="128"></label>'+
        '<label class="ax-field">新密码<input type="password" name="next" autocomplete="new-password" minlength="6" maxlength="128" required></label>'+
        '<label class="ax-field">确认新密码<input type="password" name="again" autocomplete="new-password" required></label><p class="ax-note">修改后，其他设备需使用新密码登录。</p>';
    }else if(action==='logout'){
      label='退出当前设备';
      form='<p class="ax-description">共享账户与服务器策略将继续运行。</p>';
    }else return;
    const title=options[action]?.label||(action==='auto'?label:action==='password'?'更改登录密码':'退出当前设备？');
    sheet(title,'<form data-edit="'+action+'">'+form+'<p class="ax-error" role="alert"></p><button class="ax-save" type="submit">'+label+'</button></form>','edit');
  }
  async function patchSettingsQuick(body, okText) {
    if(busy) return;
    busy = true;
    const session = sessionEpoch;
    try {
      const result = await api('/settings', {method:'PATCH', body});
      if(session !== sessionEpoch) return;
      if(result?.server_time) update(result);
      if(okText) msg(okText);
      if(refresh) Promise.resolve(refresh()).catch(()=>{});
    } catch(e) {
      if(session === sessionEpoch) msg(e.message || '设置保存失败');
    } finally {
      if(session === sessionEpoch) busy = false;
    }
  }
  async function save(event) {
    const stakeForm = event.target.closest('form[data-edit-stake]');
    if(stakeForm) {
      event.preventDefault(); if(busy) return;
      const k = stakeForm.dataset.editStake, fb = stakeForm.querySelector('.ax-error');
      const raw = String(new FormData(stakeForm).get('stake') || '').trim(), n = Number(raw);
      if(!/^\d+(?:\.\d{1,2})?$/.test(raw) || !Number.isFinite(n) || n < 5 || n > 2000) {
        fb.textContent = '请填写 5 到 2,000 之间的金额，最多两位小数。'; return;
      }
      busy = true; fb.textContent = ''; stakeForm.querySelector('button[type=submit]').disabled = true;
      const session = sessionEpoch;
      try {
        const res = await api('/settings', {method:'PATCH', body:{strategy_amounts:{[k]:n}}});
        if(session !== sessionEpoch) return;
        if(res?.server_time) update(res);
        closeModal(); msg('已更新策略每单金额为 '+n+' U');
      } catch(e) {
        if(session === sessionEpoch && modal.open) fb.textContent = e.message || '保存失败';
      } finally {
        if(session === sessionEpoch) { busy = false; if(stakeForm.isConnected) stakeForm.querySelector('button[type=submit]').disabled = false; }
      }
      return;
    }
    const form=event.target.closest('form[data-edit]');if(!form)return;
    event.preventDefault();if(busy)return;
    const action=form.dataset.edit, feedback=form.querySelector('.ax-error'), data=new FormData(form);
    const session=sessionEpoch;let path='/settings',body,method='PATCH';
    try {
      if(options[action]) {
        const spec=options[action],raw=String(data.get('value')||'').trim(),n=Number(raw);
        if(!(spec.integer?/^\d+$/:/^\d+(?:\.\d{1,2})?$/).test(raw)||!Number.isFinite(n)||n<spec.low||n>spec.high) {
          throw new Error('请填写 '+fmt(spec.low)+' 到 '+fmt(spec.high)+' 之间的'+(spec.integer?'整数。':'数值，最多两位小数。'));
        }
        if(action==='max_drawdown_pct' && n>0 && n<0.1) throw new Error('回撤熔断百分比请填 0（关闭）或 0.1 至 99.9。');
        if(action==='risk_capital' && n>0 && n<5) throw new Error('风控基准本金请填 0（按总净值）或不少于 5 U。');
        body={[action]:n};
      }else if(action==='auto'){
        body={auto_enabled:data.get('enabled')==='true'};
        if(body.auto_enabled && state?.drawdown_halted) body.reset_drawdown_halt = true;
      }
      else if(action==='password'){
        const next=data.get('next');
        if(next!==data.get('again'))throw new Error('两次输入的新密码不一致。');
        path='/password';method='POST';body={old_password:data.get('old'),new_password:next};
      }
      busy=true;feedback.textContent='';form.querySelector('button[type=submit]').disabled=true;
      if(action==='logout'){await logout();if(session===sessionEpoch)closeModal();return;}
      const result=await api(path,{method,body});
      if(session!==sessionEpoch)return;
      if(result?.server_time)update(result);
      closeModal();msg(action==='password'?'登录密码已更新':'设置已保存');
      if(refresh)Promise.resolve(refresh()).catch(()=>{});
    }catch(e){
      if(session===sessionEpoch && modal.open && form.isConnected)feedback.textContent=e.message||'请求失败，请检查账户当前状态。';
    }finally{if(session===sessionEpoch){busy=false;if(form.isConnected)form.querySelector('button[type=submit]').disabled=false;}}
  }
  root.addEventListener('submit',save);
  modal.addEventListener('cancel',e=>{e.preventDefault();if(!busy)closeModal();});
  root.addEventListener('click',event=>{
    const target=event.target.closest('button');if(!target||target.disabled||busy)return;
    if(target.dataset.order){
      const item=currentList.find(x=>x.id===target.dataset.order);
      if(item){sheet('订单详情',orderDetail(item),'order');openOrder=item.id;}
      return;
    }
    if(target.dataset.predModel){
      predModel = target.dataset.predModel;
      showPredictions();
      return;
    }
    if(target.dataset.toggleSwitch){
      const swKey = target.dataset.toggleSwitch;
      const nextVal = !Boolean(state?.[swKey]);
      patchSettingsQuick({[swKey]: nextVal}, nextVal ? '策略已开启' : '策略已关闭');
      return;
    }
    if(target.dataset.stakeKind){
      editStake(target.dataset.stakeKind);
      return;
    }
    if(target.dataset.streamKind !== undefined){
      kind = target.dataset.streamKind;
      symbol = '';
      period = 'all';
      page = 1;
      navigate('history');
      return;
    }
    if(target.dataset.day){
      customDate=target.dataset.day;period='custom';page=1;closeModal();historyShell();loadHistory();return;
    }
    const action=target.dataset.action;
    if(action==='close'){closeModal();return;}
    if(action==='reset-halt'){
      patchSettingsQuick({reset_drawdown_halt:true, auto_enabled:true}, '已解除回撤熔断并恢复自动开单');
      return;
    }
    if(action==='history'){navigate('history');return;}
    if(action==='extreme-history'){kind='eth10_selective';symbol='';period='all';page=1;navigate('history');return;}
    if(action==='refresh'){
      if(route==='history') loadHistory();
      else {
        if(route==='account') loadEquitySummary();
        if(refresh) Promise.resolve(refresh()).catch(e=>msg(e.message));
      }
      return;
    }
    if(action==='previous'||action==='next'){page+=action==='next'?1:-1;loadHistory();return;}
    if(action==='calendar'){calendar((period==='custom'?customDate:dateKey(liveNow())).slice(0,7));return;}
    if(action==='month-prev'||action==='month-next'){
      const cursor=new Date(month+'-01T00:00:00Z');
      cursor.setUTCMonth(cursor.getUTCMonth()+(action==='month-prev'?-1:1));
      calendar(cursor.toISOString().slice(0,7));return;
    }
    if(action==='gross'){loadGross();return;}
    edit(action);
  });
  root.addEventListener('change',event=>{
    const key=event.target.dataset.filter;if(!key)return;
    if(key==='period'){period=event.target.value;if(period==='custom'&&!customDate)customDate=dateKey(liveNow());}
    if(key==='symbol')symbol=event.target.value;
    if(key==='kind')kind=event.target.value;
    if(key==='date'){if(!event.target.value)return;customDate=event.target.value;}
    detailSeq++;page=1;historyShell();loadHistory();
  });
  function hide(){
    historySeq++;route='';currentList=[];history=null;historyMark='';
    clearTimeout(historyTimer);clearInterval(countTimer);closeModal();root.hidden=true;
  }
  function show(next){
    if(!titles[next])return;
    hide();route=next;root.hidden=false;state=getState?.()||state;
    if(next==='positions'){showPositions();countTimer=setInterval(updateClock,1000);}
    if(next==='account'){showAccount();loadEquitySummary();}
    if(next==='predictions')showPredictions();
    if(next==='history'){historyShell();loadHistory();}
  }
  function update(s) {
    if(!s||!Number.isFinite(s.server_time)||s.server_time<(state?.server_time||0))return;
    const prevCount = state?.history_count;
    state=s;receivedAt=performance.now();
    if(s.order_sources && Object.entries(s.order_sources).some(([key,label])=>sourceName[key]!==label)){
      Object.assign(sourceName,s.order_sources);
      const filter=main.querySelector('[data-filter="kind"]');
      if(filter){
        filter.replaceChildren(new Option('全部来源',''),...Object.entries(sourceName).map(([key,label])=>new Option(label,key)));
        filter.value=kind;
      }
    }
    if(route==='account'){
      if(s.history_count !== prevCount) loadEquitySummary();
      const active=main.contains(document.activeElement)?document.activeElement.dataset.action:null;
      showAccount();
      if(active)main.querySelector('[data-action="'+active+'"]')?.focus({preventScroll:true});
    }
    if(route==='positions')showPositions();
    if(route==='predictions')showPredictions();
    if(route==='history' && history && historyMark!==String(s.history_count)+'/'+dateKey(liveNow())){
      historyMark=String(s.history_count)+'/'+dateKey(liveNow());
      clearTimeout(historyTimer);historyTimer=setTimeout(()=>loadHistory(true),250);
    }
  }
  function reset(){
    sessionEpoch++;hide();state=null;equitySnap=null;receivedAt=0;period='all';symbol=kind=customDate='';page=1;
    main.replaceChildren();
  }
  return {show,hide,update,reset};
}
