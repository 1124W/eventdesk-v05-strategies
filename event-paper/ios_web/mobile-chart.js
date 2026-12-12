const minute = 60000;
const periods = {M1:1,M3:3,M5:5,M15:15,M30:30,H1:60};
const hues = ['#ca881a','#4c78cf','#9d64b5'];
const priceFormat = new Intl.NumberFormat('zh-CN',{maximumFractionDigits:3});
const timeFormat = new Intl.DateTimeFormat('zh-CN',{timeZone:'Asia/Shanghai',hour:'2-digit',minute:'2-digit',hourCycle:'h23'});
const fullTime = new Intl.DateTimeFormat('zh-CN',{timeZone:'Asia/Shanghai',month:'2-digit',day:'2-digit',hour:'2-digit',minute:'2-digit',hourCycle:'h23'});
const clamp=(n,lo,hi)=>Math.max(lo,Math.min(hi,n));
const labels={MA:['MA5','MA10','MA30'],EMA:['EMA5','EMA10','EMA30'],BOLL:['中轨','上轨','下轨'],KDJ:['K','D','J'],RSI:['RSI14'],WR:['WR14']};

function studies(bars, period, name) {
  const keys=labels[name]||[], lines=keys.map(()=>Array(bars.length).fill(NaN));
  let start=0,k=50,d=50,gain=0,loss=0;
  function mean(end,count){let sum=0;for(let j=end+1-count;j<=end;j++)sum+=bars[j].close;return sum/count;}
  function range(end,count){
    let hi=-Infinity,lo=Infinity;
    for(let j=end+1-count;j<=end;j++){hi=Math.max(hi,bars[j].high);lo=Math.min(lo,bars[j].low);}
    return hi===lo?50:100*(bars[end].close-lo)/(hi-lo);
  }
  for(let i=0;i<bars.length;i++){
    if(i===0||bars[i].time-bars[i-1].time!==period){start=i;k=d=50;gain=loss=0;}
    const n=i-start+1;
    if(name==='MA'||name==='EMA'){
      [5,10,30].forEach((span,s)=>{
        if(n<span)return;
        lines[s][i]=name==='EMA'&&n>span?lines[s][i-1]+2/(span+1)*(bars[i].close-lines[s][i-1]):mean(i,span);
      });
    }else if(name==='BOLL'&&n>=20){
      const mid=mean(i,20);let v=0;
      for(let j=i-19;j<=i;j++)v+=(bars[j].close-mid)**2;
      const width=2*Math.sqrt(v/20);
      lines[0][i]=mid;lines[1][i]=mid+width;lines[2][i]=mid-width;
    }else if(name==='KDJ'&&n>=9){
      k=(2*k+range(i,9))/3;d=(2*d+k)/3;lines[0][i]=k;lines[1][i]=d;lines[2][i]=3*k-2*d;
    }else if(name==='WR'&&n>=14)lines[0][i]=100-range(i,14);
    else if(name==='RSI'&&n>1){
      const v=bars[i].close-bars[i-1].close,up=Math.max(0,v),down=Math.max(0,-v);
      if(n<=15){gain+=up;loss+=down;if(n===15){gain/=14;loss/=14;}}
      else{gain=(13*gain+up)/14;loss=(13*loss+down)/14;}
      if(n>=15)lines[0][i]=gain+loss ? 100*gain/(gain+loss):50;
    }
  }
  return lines;
}
export function createMobileChart({canvas, detail, onOlder}) {
  const ctx=canvas.getContext('2d'), events=new AbortController(), opts={signal:events.signal};
  let candles=[], lines=[], cfg={symbol:'BTCUSDT',period:'M1',mode:'candle',indicator:'MA',orders:[]};
  let skip=0,selected=0,press=null,longTimer=0,frame=0,priorTap=0;
  let geometry={left:2,width:300,count:42,start:0,end:0,step:6};
  let requestedBefore=0;
  function requestDraw(){if(!frame)frame=requestAnimationFrame(()=>{frame=0;draw();});}
  function resetGesture(){clearTimeout(longTimer);press=null;}
  function setDetail(text){if(detail && detail.textContent!==text)detail.textContent=text;}
  function draw(){
    const rect=canvas.getBoundingClientRect();
    if(rect.width<2||rect.height<2)return;
    const w=rect.width,h=rect.height,ratio=Math.min(3,window.devicePixelRatio||1);
    if(canvas.width!==Math.round(w*ratio)||canvas.height!==Math.round(h*ratio)){canvas.width=Math.round(w*ratio);canvas.height=Math.round(h*ratio);}
    ctx.setTransform(ratio,0,0,ratio,0,0);ctx.clearRect(0,0,w,h);ctx.font='10px -apple-system, BlinkMacSystemFont, sans-serif';
    ctx.lineWidth=1;ctx.textBaseline='middle';ctx.textAlign='left';ctx.setLineDash([]);
    if(!candles.length){
      ctx.fillStyle='#747e79';ctx.textAlign='center';ctx.fillText(cfg.message||'暂无指数行情',w/2,h/2);setDetail('');return;
    }
    const side=60, left=3, width=Math.max(30,w-side-left), top=16;
    const oscillator=['KDJ','RSI','WR'].includes(cfg.indicator),indicatorHeight=oscillator?Math.min(60,h*.23):0;
    const bottom=h-20-indicatorHeight, oscTop=bottom+12,oscBottom=h-19;
    const count=Math.min(candles.length,clamp(Math.floor(width/6),24,88));
    skip=clamp(skip,0,Math.max(0,candles.length-count));
    const end=candles.length-skip,start=Math.max(0,end-count),step=width/count;
    geometry={left,width,count,start,end,step};
    const x=(idx)=>left+(idx-start+.5)*step;
    const visible=candles.slice(start,end),isLine=cfg.mode==='line'||cfg.mode==='timeline'||cfg.mode==='分时';
    let low=Infinity,high=-Infinity;
    for(const b of visible){low=Math.min(low,isLine?b.close:b.low);high=Math.max(high,isLine?b.close:b.high);}
    if(!oscillator&&!isLine)for(const values of lines)for(let i=start;i<end;i++)if(Number.isFinite(values[i])){low=Math.min(low,values[i]);high=Math.max(high,values[i]);}
    const pad=Math.max((high-low)*.07,Math.abs(high)*.000045,.001);low-=pad;high+=pad;
    const y=(num)=>bottom-(num-low)/(high-low)*(bottom-top);
    function line(x1,y1,x2,y2,color){
      ctx.beginPath();ctx.strokeStyle=color;ctx.moveTo(x1,y1);ctx.lineTo(x2,y2);ctx.stroke();
    }
    for(let t=0;t<=4;t++){
      const v=high-(high-low)*t/4, yy=y(v);line(left,yy,left+width,yy,'#e5ece7');
      ctx.fillStyle='#747e79';ctx.fillText(priceFormat.format(v),width+left+5,yy);
    }
    function trace(points, transform, color) {
      ctx.strokeStyle=color;ctx.lineWidth=1.25;ctx.beginPath();let previous=-1;
      for(let i=start;i<end;i++){const value=points[i];if(!Number.isFinite(value)){previous=-1;continue;}
        const px=x(i),py=transform(value);
        if(previous<0 || candles[i].time-candles[previous].time!==cfg.interval)ctx.moveTo(px,py);else ctx.lineTo(px,py);
        previous=i;
      }
      ctx.stroke();ctx.lineWidth=1;
    }
    if(isLine){trace(candles.map(b=>b.close),y,'#19896b');}
    else{
      for(let i=start;i<end;i++){
        const b=candles[i],color=b.close>=b.open?'#149972':'#e15a64',xx=x(i);
        line(xx,y(b.high),xx,y(b.low),color);const bw=Math.max(1.4,step*.61);
        ctx.fillStyle=color;ctx.fillRect(xx-bw/2,Math.min(y(b.close),y(b.open)),bw,Math.max(1,Math.abs(y(b.close)-y(b.open))));
      }
    }
    if(oscillator) {
      let min=0,max=100;
      for(const values of lines)for(let i=start;i<end;i++)if(Number.isFinite(values[i])){min=Math.min(min,values[i]);max=Math.max(max,values[i]);}
      const yy=v=>oscBottom-(v-min)/(max-min)*(oscBottom-oscTop);
      line(left,oscTop,left+width,oscTop,'#dce6df');lines.forEach((l,n)=>trace(l,yy,hues[n]));
      ctx.fillStyle='#748078';ctx.fillText(cfg.indicator,left+width+5,(oscTop+oscBottom)/2);
    } else if(!isLine)lines.forEach((l,n)=>trace(l,y,hues[n]));
    for(const order of cfg.orders||[]){
      if(order.symbol && order.symbol!==cfg.symbol)continue;
      const t=order.entry_time;if(!Number.isFinite(t))continue;
      const idx=visible.findIndex(b=>b.time<=t && t<b.time+cfg.interval);if(idx<0)continue;
      const px=x(start+idx), up=order.direction==='up', yy=clamp(y(up?visible[idx].low:visible[idx].high)+(up?6:-6),top+5,bottom-5);
      ctx.fillStyle=up?'#008656':'#d64c59';ctx.beginPath();ctx.moveTo(px,yy+(up?-3:3));ctx.lineTo(px-3,yy+(up?3:-3));ctx.lineTo(px+3,yy+(up?3:-3));ctx.closePath();ctx.fill();
    }
    ctx.fillStyle='#748078';
    [start,Math.floor((start+end-1)/2),end-1].forEach((idx,n)=>{
      ctx.textAlign=n===0?'left':n===1?'center':'right';ctx.fillText(timeFormat.format(candles[idx].time),n===0?left:n===1?left+width*.5:left+width,h-8);
    });
    ctx.textAlign='left';
    const idx=selected?candles.findIndex(b=>b.time===selected):-1;
    if(idx>=start&&idx<end){
      const b=candles[idx];ctx.setLineDash([3,3]);line(x(idx),top,x(idx),oscillator?oscBottom:bottom,'#698579');line(left,y(b.close),left+width,y(b.close),'#698579');ctx.setLineDash([]);
      setDetail(fullTime.format(b.time)+'　开 '+priceFormat.format(b.open)+'　高 '+priceFormat.format(b.high)+'　低 '+priceFormat.format(b.low)+'　收 '+priceFormat.format(b.close));
    }else{
      selected=0;const last=end-1;
      const content=(isLine?[]:(labels[cfg.indicator]||[])).map((name,i)=>name+' '+(Number.isFinite(lines[i]?.[last])?priceFormat.format(lines[i][last]):'—')).join('　');
      setDetail((cfg.stale?'缓存行情　':'')+content);
    }
  }
  function selectAt(clientX){
    if(!candles.length)return;
    const g=geometry,xx=clientX-canvas.getBoundingClientRect().left-g.left;
    const i=clamp(g.start+Math.floor(xx/g.step),g.start,g.end-1);
    selected=candles[i]?.time||0;requestDraw();
  }
  canvas.style.touchAction='pan-y';canvas.setAttribute('tabindex','0');
  canvas.setAttribute('aria-label','BTC 与 ETH 指数图，长按查价，左右滑动浏览，双击返回最新');
  canvas.addEventListener('pointerdown',e=>{
    if(!e.isPrimary)return;
    resetGesture();press={id:e.pointerId,x:e.clientX,y:e.clientY,skip,drag:false,held:false};
    longTimer=setTimeout(()=>{if(press){press.held=true;selectAt(press.x);}},360);
  },opts);
  canvas.addEventListener('pointermove',e=>{
    if(!press||press.id!==e.pointerId)return;
    const dx=e.clientX-press.x,dy=e.clientY-press.y;
    if(press.held){selectAt(e.clientX);return;}
    if(!press.drag&&Math.abs(dy)>9&&Math.abs(dy)>Math.abs(dx)){resetGesture();return;}
    if(Math.abs(dx)>6){
      clearTimeout(longTimer);press.drag=true;selected=0;
      canvas.setPointerCapture?.(e.pointerId);
      skip=clamp(press.skip+Math.round(dx/geometry.step),0,Math.max(0,candles.length-geometry.count));requestDraw();
      if(dx>0&&skip>=candles.length-geometry.count&&onOlder&&candles.length&&requestedBefore!==candles[0].time){
        requestedBefore=candles[0].time;Promise.resolve(onOlder(requestedBefore)).catch(()=>{requestedBefore=0;});
      }
    }
  },opts);
  canvas.addEventListener('pointerup',e=>{
    if(!press||press.id!==e.pointerId)return;
    if(!press.held&&!press.drag){
      if(performance.now()-priorTap<280){selected=0;skip=0;priorTap=0;requestDraw();}
      else {priorTap=performance.now();selectAt(e.clientX);}
    }
    resetGesture();
  },opts);
  canvas.addEventListener('pointercancel',resetGesture,opts);
  canvas.addEventListener('keydown',e=>{
    if(!['ArrowLeft','ArrowRight','End'].includes(e.key)||!candles.length)return;
    e.preventDefault();
    if(e.key==='End'){selected=0;skip=0;}
    else{
      const idx=selected?candles.findIndex(b=>b.time===selected):geometry.end-1;
      const next=clamp(idx+(e.key==='ArrowLeft'?-1:1),0,candles.length-1);selected=candles[next].time;
      if(next<geometry.start)skip++;else if(next>=geometry.end)skip--;
    }
    requestDraw();
  },opts);
  const observer=new ResizeObserver(requestDraw);observer.observe(canvas);
  function update(next={}) {
    const same=(!next.symbol||cfg.symbol===next.symbol)&&(!next.period||cfg.period===next.period);
    if(!same){skip=0;selected=0;requestedBefore=0;}
    cfg={...cfg,...next};cfg.interval=(periods[cfg.period]||1)*minute;
    if(next.bars){
      const map=new Map();
      for(const b of next.bars){
        if(Number.isFinite(b.time)&&[b.open,b.high,b.low,b.close].every(n=>Number.isFinite(n)&&n>0)&&b.low<=Math.min(b.open,b.close)&&b.high>=Math.max(b.open,b.close))map.set(b.time,b);
      }
      const oldLast=candles.at(-1)?.time;candles=[...map.values()].sort((a,b)=>a.time-b.time);
      if(skip&&same&&oldLast!=null){const oldIndex=candles.findIndex(b=>b.time===oldLast);if(oldIndex>=0)skip+=candles.length-1-oldIndex;}
    }
    lines=studies(candles,cfg.interval,cfg.indicator);requestDraw();
  }
  function reset(){skip=0;selected=0;requestedBefore=0;requestDraw();}
  function destroy(){resetGesture();events.abort();observer.disconnect();cancelAnimationFrame(frame);}
  return {update,reset,destroy};
}
