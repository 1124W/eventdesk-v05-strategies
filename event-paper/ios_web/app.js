import {createAux} from './mobile-aux.js';
import {createMobileChart} from './mobile-chart.js';
const el=id=>document.getElementById(id),base='./api/',key='arc-ios-pending-order-1';
const amountFormat=new Intl.NumberFormat('zh-CN',{minimumFractionDigits:2,maximumFractionDigits:2});
const priceFormat=new Intl.NumberFormat('zh-CN',{maximumFractionDigits:6});
let state=null, logged=false, username='', route='trade', bars=[], stale=false, history=[], chartSeq=0, epoch=0;
let placing=false, draft=null, pending=null, timer=0, stateBusy=false, chartBusy=false, graph=null;
try{pending=JSON.parse(localStorage.getItem(key)||'null');}catch{}
function tell(message){el('notice').textContent=message;el('notice').hidden=false;clearTimeout(timer);timer=setTimeout(()=>el('notice').hidden=true,3500);}
const aux=createAux({root:el('aux'),api,getState:()=>state,getUsername:()=>username,refresh,navigate,logout,notify:tell});
async function api(path,opt={}){
  const method=opt.method||'GET', abort=new AbortController(),timeout=setTimeout(()=>abort.abort(),12500);
  try{
    const res=await fetch(base+path.replace(/^\/+/,'').replace(/^api\//,''),{method,credentials:'same-origin',cache:'no-store',signal:abort.signal,headers:opt.body?{'Content-Type':'application/json'}:{},body:opt.body?JSON.stringify(opt.body):undefined});
    const body=await res.json().catch(()=>null);
    if(!res.ok){const err=new Error(body?.error||('服务器返回 HTTP '+res.status));err.status=res.status;if(res.status===401 && logged) showLogin('登录已过期，请重新登录');throw err;}
    if(!body || typeof body!=='object'){const err=new Error('服务器未返回有效的账户数据，请重新打开弧线事件页面');err.status=res.status;throw err;}
    return body;
  }catch(e){if(e.status)throw e;if(e.name==='AbortError')throw new Error('服务器响应超时，请稍后重试');throw new Error('无法连接服务器，请检查网络连接');}finally{clearTimeout(timeout);}
}
function showLogin(note=''){
  epoch++;logged=false;state=null;aux.reset();history=[];bars=[];draft=null;graph?.reset();
  if(el('verify').open)el('verify').close();
  el('shell').hidden=true;el('boot').hidden=true;el('login').hidden=false;
  el('login-error').textContent=note;el('login').querySelector('input[type=password]').value='';
}
async function enter(s){logged=true;epoch++;state=s;el('boot').hidden=true;el('login').hidden=true;el('shell').hidden=false;
  el('amount').value=s.default_amount;render();navigate('trade');}
function navigate(next){
  if(!logged)return;route=next;
  document.querySelectorAll('nav [data-page]').forEach(btn=>btn.setAttribute('aria-current',btn.dataset.page===next?'page':'false'));
  el('trade').hidden=next!=='trade';if(next==='trade'){aux.hide();el('aux').hidden=true;queueMicrotask(()=>renderChart());loadChart();}else {aux.show(next);aux.update(state);}
  window.scrollTo(0,0);
}
async function logout(){await api('logout',{method:'POST',body:{}});showLogin();}
el('login').querySelector('form').addEventListener('submit',async e=>{
  e.preventDefault();const form=e.currentTarget, btn=form.querySelector('button');
  btn.disabled=true;el('login-error').textContent='正在登录…';
  try{const name=form.elements.username.value.trim();await api('login',{method:'POST',body:{username:name,password:form.elements.password.value}});
  username=name;form.elements.password.value='';await enter(await api('state'));}catch(err){el('login-error').textContent=err.message;}finally{btn.disabled=false;}
});
function render(){
  if(!state)return;
  const symbol=el('symbol').value,q=state.quotes[symbol],fresh=q?.online && navigator.onLine;
  el('net').textContent=fresh?'指数在线':'等待行情';el('price').textContent=q?.price?priceFormat.format(q.price):'—';
  el('available').textContent=amountFormat.format(state.balance);calc();
  document.querySelectorAll('[data-side]').forEach(b=>b.disabled=!fresh||!!pending||placing);
  el('retry').hidden=!pending;el('retry').disabled=placing;
  aux.update(state);
}
function calc(){
  const amount=Number(el('amount').value), duration=el('duration').value;
  const termRate=state?.payout_rates?.[duration] ?? ({600:.80,1800:.85})[duration];
  const rate=termRate ?? (el('symbol').value==='BTCUSDT'?.853:.85);
  // 和账本相同，按分和千分支付率计算，再将净收益四舍五入到分。
  const profitCents=Math.floor((Math.round(amount*100)*Math.round(rate*1000)+500)/1000);
  el('gain').textContent=el('amount').validity.valid&&amount>=5&&amount<=2000?amountFormat.format(profitCents/100):'—';
}
function renderChart(){
  if(route!=='trade'||!logged)return;
  if(!graph)graph=createMobileChart({canvas:el('chart'),detail:el('chart-info'),onOlder:loadOlder});
  graph.update({bars,symbol:el('symbol').value,period:el('period').value,indicator:el('indicator').value,mode:el('mode').value,orders:[...(state?.positions||[]),...history],stale});
}
async function refresh(){
  if(!logged||stateBusy)return;const gen=epoch;stateBusy=true;try{const s=await api('state');if(logged&&gen===epoch){state=s;render();}}
  catch(e){if(logged){el('net').textContent='连接中断';document.querySelectorAll('[data-side]').forEach(b=>b.disabled=true);}}finally{stateBusy=false;}
}
async function loadChart(reset=false){
  if(!logged||route!=='trade')return;
  if(chartBusy&&!reset)return;const n=++chartSeq,gen=epoch;chartBusy=true;
  const symbol=el('symbol').value,period=el('period').value;
  if(reset){bars=[];history=[];graph?.reset();renderChart();}
  try{
    const packet=await api('candles?symbol='+symbol+'&type='+period+'&limit=100');
    if(n!==chartSeq||gen!==epoch||!logged)return;
    const merged=new Map(bars.map(b=>[b.time,b]));(packet.bars||[]).forEach(b=>merged.set(b.time,b));
    bars=[...merged.values()].sort((a,b)=>a.time-b.time).slice(-600);stale=!!packet.stale;renderChart();
    const result=await api('orders?status=history&size=60&symbol='+symbol);
    if(n===chartSeq&&gen===epoch){history=result.items||[];renderChart();}
  }catch(e){if(n===chartSeq&&logged){stale=true;renderChart();el('chart-info').textContent=e.message;}}
  finally{if(n===chartSeq)chartBusy=false;}
}
async function loadOlder(oldest){
  const n=chartSeq,gen=epoch;if(!oldest||chartBusy||!logged)return;
  try{const packet=await api('candles?symbol='+el('symbol').value+'&type='+el('period').value+'&limit=90&start='+String(oldest-1));
  if(n!==chartSeq||epoch!==gen||!logged)return;
  const older=packet.bars.filter(b=>b.time<oldest);
  const m=new Map([...older,...bars].map(b=>[b.time,b]));bars=[...m.values()].sort((a,b)=>a.time-b.time);renderChart();
  }catch(e){tell(e.message);}
}
function openDraft(side){
  const value=Number(el('amount').value);
  if(!state||pending||placing)return;
  if(!el('amount').validity.valid||value<5||value>2000){tell('每单金额须在 5 至 2,000 U 之间，最多两位小数');return;}
  if(value>state.balance){tell('开仓金额超过可用余额');return;}
  draft={symbol:el('symbol').value,direction:side,amount:value,duration_sec:Number(el('duration').value),client_id:crypto.randomUUID()};
  el('confirm').textContent='确认提交';
  el('verification').textContent=draft.symbol+' · '+(side==='up'?'买涨':'买跌')+' · '+amountFormat.format(value)+' U · '+draft.duration_sec/60+' 分钟';
  el('verify').showModal();
}
function clearPending(){pending=null;try{localStorage.removeItem(key);}catch{}}
async function submitOrder(){
  if(placing||!pending||!logged)return;placing=true;render();
  try{const res=await api('orders',{method:'POST',body:pending});if(!res.order?.id)throw Error('请核对上次提交');clearPending();tell('订单已受理');await refresh();}
  catch(e){if([400,403,409,415].includes(e.status)){clearPending();tell(e.message);}else tell('提交状态待确认，可点「核对上次提交」以原编号重试');}
  finally{placing=false;if(logged)render();}
}
document.querySelectorAll('nav [data-page]').forEach(b=>b.addEventListener('click',()=>navigate(b.dataset.page)));
document.querySelectorAll('[data-side]').forEach(b=>b.addEventListener('click',()=>openDraft(b.dataset.side)));
document.querySelectorAll('[data-mult]').forEach(b=>b.addEventListener('click',()=>{el('amount').value=Math.min(2000,Math.max(5,Math.round(Number(el('amount').value)*Number(b.dataset.mult)*100)/100));calc();}));
el('confirm').onclick=()=>{
  if(placing||(!draft&&!pending))return;
  if(!pending){
    pending=draft;
    try{localStorage.setItem(key,JSON.stringify(pending));}
    catch{pending=null;tell('请允许本机保存请求编号后重试');return;}
  }
  draft=null;el('verify').close();submitOrder();
};
el('cancel').onclick=()=>{draft=null;el('verify').close();};
el('retry').onclick=()=>{
  if(!pending||placing)return;
  el('verification').textContent=pending.symbol+' · '+(pending.direction==='up'?'买涨':'买跌')+' · '+amountFormat.format(pending.amount)+' U · '+pending.duration_sec/60+' 分钟。将沿用上次的请求编号。已受理会返回原订单，上次未受理则按当前行情提交。';
  el('confirm').textContent='用原编号重试';el('verify').showModal();
};
el('amount').oninput=calc;el('duration').onchange=calc;
el('symbol').onchange=()=>{render();loadChart(true);};el('period').onchange=()=>loadChart(true);
el('mode').onchange=el('indicator').onchange=renderChart;
window.addEventListener('offline',()=>{if(logged)render();});window.addEventListener('online',()=>{refresh();loadChart();});
document.addEventListener('visibilitychange',()=>{if(!document.hidden){refresh();loadChart();}});
setInterval(()=>{if(!document.hidden)refresh();},4000);
setInterval(()=>{if(!document.hidden)loadChart();},20000);
if('serviceWorker' in navigator)navigator.serviceWorker.register('./sw.js',{updateViaCache:'none'}).catch(()=>{});
Promise.all([api('state'),new Promise(resolve=>setTimeout(resolve,400))]).then(([s])=>enter(s)).catch(e=>showLogin(e.status===401?'':e.message));
