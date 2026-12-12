package cn.arcdesk.paper;

import android.content.Context;
import android.graphics.Canvas;
import android.graphics.Color;
import android.graphics.DashPathEffect;
import android.graphics.LinearGradient;
import android.graphics.Paint;
import android.graphics.Path;
import android.graphics.Shader;
import android.view.GestureDetector;
import android.view.HapticFeedbackConstants;
import android.view.MotionEvent;
import android.view.View;
import android.view.ViewConfiguration;
import android.view.accessibility.AccessibilityNodeInfo;

import org.json.JSONArray;
import org.json.JSONObject;

import java.math.BigDecimal;
import java.math.RoundingMode;
import java.text.SimpleDateFormat;
import java.util.Arrays;
import java.util.Date;
import java.util.Locale;
import java.util.TimeZone;
import java.util.TreeMap;

final class CandleView extends View {
    static final int UP = Color.rgb(16,188,93), DOWN = Color.rgb(238,64,61);
    private static final int INK = 0xFF64686A, GRID = 0xFFEAECED, CROSSHAIR = 0xFF283745;
    private static final int EXTREME = 0xFF667F9E, TIME_LINE = 0xFF378AB1;
    private static final int[] PALETTE = {0xFFFFD77A, 0xFF4BCFB8, 0xFFCC90FF};
    private static final int[] LEGEND_COLORS = {0xFF946B13, 0xFF207F75, 0xFF8952B2};
    private static final String[] DETAIL_LABELS = {"时间", "开盘", "最高", "最低", "收盘"};
    private static final int[] MA_SPANS = {5, 10, 30};
    private final Paint p = new Paint(Paint.ANTI_ALIAS_FLAG);
    private final float density;
    private final GestureDetector gestures;
    private final int touchSlop;
    private final DashPathEffect dash;
    private Bar[] bars = {};
    private String indicator = "MA", instrument = "BTCUSDT", empty = "正在获取指数 K 线…";
    private long periodMs = 60000L, selected = -1;
    private Study study = new Study("MA", bars, periodMs);
    private JSONArray positions = new JSONArray(), settled = new JSONArray();
    private boolean held, stale, limited, showOrders = true, timeLine;
    private boolean horizontalGesture, verticalGesture;
    private float touchX, touchY;
    private int back, first, last, visibleCount = 42;
    private float left, right, step, drag;

    CandleView(Context context) {
        super(context);
        density = getResources().getDisplayMetrics().density;
        dash = new DashPathEffect(new float[]{d(3), d(3)}, 0);
        touchSlop = ViewConfiguration.get(context).getScaledTouchSlop();
        setBackgroundColor(Color.WHITE);
        setFocusable(true);
        setContentDescription("指数 K 线图，时间为北京时间，长按查看价格与指标，左右滑动浏览历史，双击回到最新");
        gestures = new GestureDetector(context, new GestureDetector.SimpleOnGestureListener() {
            @Override public boolean onDown(MotionEvent e) { drag = 0; return true; }
            @Override public void onLongPress(MotionEvent e) {
                if (horizontalGesture || verticalGesture) return;
                held = true; pick(e.getX()); performHapticFeedback(HapticFeedbackConstants.LONG_PRESS);
            }
            @Override public boolean onDoubleTap(MotionEvent e) { back = 0; selected = -1; invalidate(); return true; }
            @Override public boolean onSingleTapConfirmed(MotionEvent e) {
                selected = -1; invalidate(); performClick(); return true;
            }
            @Override public boolean onScroll(MotionEvent start, MotionEvent end, float dx, float dy) {
                if (held) { pick(end.getX()); return true; }
                if (!horizontalGesture) return false;
                drag += dx;
                if (step > 0 && Math.abs(drag) >= step) {
                    int shift = (int)(drag / step);
                    back = Math.max(0, Math.min(Math.max(0,bars.length-visibleCount), back-shift));
                    drag -= shift * step; selected = -1; invalidate();
                }
                return true;
            }
        });
    }

    private static final class Bar {
        final long time;
        final double open, high, low, close;
        Bar(JSONObject b) {
            time=b.optLong("time"); open=b.optDouble("open"); high=b.optDouble("high");
            low=b.optDouble("low"); close=b.optDouble("close");
        }
        boolean valid() {
            return time>0 && Double.isFinite(open) && Double.isFinite(high) && Double.isFinite(low)
                    && Double.isFinite(close) && low>0 && low<=Math.min(open,close) && high>=Math.max(open,close);
        }
    }

    // Studies restart at a missing interval. Each output uses only bars through its own timestamp.
    private static final class Study {
        final String[] labels;
        final double[][] values;
        final boolean oscillator;
        Study(String mode, Bar[] bars, long period) {
            switch(mode) {
                case "MA": labels=new String[]{"MA5","MA10","MA30"}; break;
                case "BOLL": labels=new String[]{"中轨","上轨","下轨"}; break;
                case "KDJ": labels=new String[]{"K","D","J"}; break;
                case "RSI": labels=new String[]{"RSI14"}; break;
                case "WR": labels=new String[]{"WR14"}; break;
                default: labels=new String[0];
            }
            oscillator=mode.equals("KDJ") || mode.equals("RSI") || mode.equals("WR");
            values=new double[labels.length][bars.length];
            for (double[] series : values) Arrays.fill(series,Double.NaN);
            int begin=0;
            double k=50, d=50, gain=0, loss=0;
            for (int i=0; i<bars.length; i++) {
                if (i==0 || bars[i].time-bars[i-1].time!=period) {
                    begin=i; k=50; d=50; gain=0; loss=0;
                }
                int count=i-begin+1;
                switch(mode) {
                    case "MA":
                        for (int n=0; n<MA_SPANS.length; n++)
                            if (count>=MA_SPANS[n]) values[n][i]=mean(bars,i,MA_SPANS[n]);
                        break;
                    case "BOLL":
                        if (count>=20) {
                            double mid=mean(bars,i,20), variance=0;
                            for (int n=i-19;n<=i;n++) { double diff=bars[n].close-mid; variance+=diff*diff; }
                            double width=2*Math.sqrt(variance/20);
                            values[0][i]=mid; values[1][i]=mid+width; values[2][i]=mid-width;
                        }
                        break;
                    case "KDJ":
                        if (count>=9) {
                            double rsv=rangePercent(bars,i,9);
                            k=(2*k+rsv)/3; d=(2*d+k)/3;
                            values[0][i]=k; values[1][i]=d; values[2][i]=3*k-2*d;
                        }
                        break;
                    case "RSI":
                        if (count>1) {
                            double change=bars[i].close-bars[i-1].close;
                            double up=Math.max(change,0), down=Math.max(-change,0);
                            if (count<=15) {
                                gain+=up; loss+=down;
                                if (count==15) { gain/=14; loss/=14; }
                            } else {
                                gain=(gain*13+up)/14; loss=(loss*13+down)/14;
                            }
                            if (count>=15) values[0][i]=gain+loss==0 ? 50 : 100*gain/(gain+loss);
                        }
                        break;
                    case "WR":
                        if (count>=14) values[0][i]=100-rangePercent(bars,i,14);
                        break;
                }
            }
        }
        private static double mean(Bar[] bars,int i,int span) {
            double sum=0; for (int j=i-span+1;j<=i;j++) sum+=bars[j].close;
            return sum/span;
        }
        private static double rangePercent(Bar[] bars,int i,int span) {
            double low=bars[i].low, high=bars[i].high;
            for (int j=i-span+1;j<i;j++) { low=Math.min(low,bars[j].low); high=Math.max(high,bars[j].high); }
            return high==low ? 50 : 100*(bars[i].close-low)/(high-low);
        }
    }

    void data(JSONArray values) {
        TreeMap<Long,Bar> ordered=new TreeMap<>();
        if (values!=null) for(int i=0;i<values.length();i++) {
            JSONObject source=values.optJSONObject(i); if(source==null) continue;
            Bar b=new Bar(source); if(b.valid()) ordered.put(b.time,b);
        }
        bars=ordered.values().toArray(new Bar[0]); study=new Study(indicator,bars,periodMs);
        back=Math.min(back,Math.max(0,bars.length-visibleCount));
        if (bars.length==0) empty="暂无行情数据";
        invalidate();
    }
    void clear(String message) {
        bars=new Bar[0]; study=new Study(indicator,bars,periodMs);
        back=0; selected=-1; stale=false; empty=message; invalidate();
    }
    void cached(boolean old) { stale=old; invalidate(); }
    void setTimeLine(boolean enabled) {
        if (timeLine==enabled) return;
        timeLine=enabled;
        selected=-1;
        back=0;
        setContentDescription(enabled
                ? "指数分时图，一分钟收盘价，时间为北京时间，长按查看价格，左右滑动浏览历史，双击回到最新"
                : "指数 K 线图，时间为北京时间，长按查看价格与指标，左右滑动浏览历史，双击回到最新");
        invalidate();
    }
    void configure(String symbol,String period,boolean averages,boolean markers) {
        configure(symbol,period,averages?"MA":"NONE",markers);
    }
    void configure(String symbol,String period,String mode,boolean markers) {
        long interval;
        switch(period) {
            case "M3": interval=180000; break; case "M5": interval=300000; break;
            case "M15": interval=900000; break; case "M30": interval=1800000; break;
            case "H1": interval=3600000; break; default: interval=60000;
        }
        if (!symbol.equals(instrument) || interval!=periodMs) { back=0; selected=-1; }
        if (!indicator.equals(mode) || interval!=periodMs) study=new Study(mode,bars,interval);
        instrument=symbol; periodMs=interval; indicator=mode; showOrders=markers; invalidate();
    }
    void markers(JSONArray opened,JSONArray history,boolean truncated) {
        positions=opened==null?new JSONArray():opened; settled=history==null?new JSONArray():history;
        limited=truncated; invalidate();
    }
    private void pick(float x) {
        if (bars.length==0 || step<=0 || last>=bars.length) return;
        int i=Math.max(first,Math.min(last,first+(int)((x-left)/step))); selected=bars[i].time; invalidate();
    }
    @Override public boolean performClick() { super.performClick(); return true; }
    @Override public void onInitializeAccessibilityNodeInfo(AccessibilityNodeInfo info) {
        super.onInitializeAccessibilityNodeInfo(info);
        if (bars.length==0) return;
        Bar detail=bars[bars.length-1];
        for (Bar b:bars) if (b.time==selected) {detail=b; break;}
        info.setContentDescription(getContentDescription()+"。"+time(detail.time,"MM月dd日 HH:mm")
                +"，开盘 "+price(detail.open)+"，最高 "+price(detail.high)
                +"，最低 "+price(detail.low)+"，收盘 "+price(detail.close));
    }
    @Override public boolean onTouchEvent(MotionEvent e) {
        int action=e.getActionMasked();
        if (action==MotionEvent.ACTION_DOWN) {
            held=false; horizontalGesture=false; verticalGesture=false;
            touchX=e.getX(); touchY=e.getY();
            getParent().requestDisallowInterceptTouchEvent(true);
        } else if (action==MotionEvent.ACTION_MOVE && !held && !horizontalGesture && !verticalGesture) {
            float dx=Math.abs(e.getX()-touchX), dy=Math.abs(e.getY()-touchY);
            if (Math.max(dx,dy)>touchSlop) {
                if (dy>dx) {
                    verticalGesture=true;
                    MotionEvent cancel=MotionEvent.obtain(e);
                    cancel.setAction(MotionEvent.ACTION_CANCEL);
                    gestures.onTouchEvent(cancel);
                    cancel.recycle();
                    getParent().requestDisallowInterceptTouchEvent(false);
                } else horizontalGesture=true;
            }
        }
        if (!verticalGesture) gestures.onTouchEvent(e);
        if (action==MotionEvent.ACTION_MOVE && held) pick(e.getX());
        if (action==MotionEvent.ACTION_CANCEL || action==MotionEvent.ACTION_UP) {
            held=false; getParent().requestDisallowInterceptTouchEvent(false);
        }
        return true;
    }
    private float d(float value) { return value*density; }
    static String time(long millis,String pattern) {
        SimpleDateFormat f=new SimpleDateFormat(pattern,Locale.SIMPLIFIED_CHINESE);
        f.setTimeZone(TimeZone.getTimeZone("Asia/Shanghai")); return f.format(new Date(millis));
    }
    static String price(double value) {
        return Double.isFinite(value)?String.format(Locale.US,"%,.2f",BigDecimal.valueOf(value).setScale(2,RoundingMode.DOWN)):"—";
    }
    private void text(Canvas c,String str,float x,float y,int color,float size) {
        p.setStyle(Paint.Style.FILL); p.setColor(color); p.setTextSize(d(size)); c.drawText(str,x,y,p);
    }
    private float x(int i) { return left+(i-first+.5f)*step; }
    private float y(double v,double lo,double hi,float top,float bottom) {
        return (float)(top+(hi-v)/(hi-lo)*(bottom-top));
    }
    @Override protected void onDraw(Canvas c) {
        super.onDraw(c);
        int w=getWidth(),h=getHeight();
        if (bars.length==0) { text(c,empty,d(8),h/2f,INK,12); return; }
        if (timeLine && periodMs!=60000L) {
            text(c,"正在获取 1 分钟行情…",d(8),h/2f,INK,12);
            return;
        }
        p.setTextSize(d(10));
        double axisReference = bars[Math.max(0, bars.length-1-back)].high;
        float axisWidth = Math.max(d(44), p.measureText(price(axisReference)) + d(11));
        left=d(3); right=w-axisWidth;
        float top=d(22), markerSpace=showOrders?d(13):0;
        float plotEnd=h-d(18)-markerSpace;
        float subTop=plotEnd-Math.min(d(38),(plotEnd-top)*.28f);
        boolean oscillator=!timeLine && study.oscillator;
        float bottom=oscillator?subTop-d(5):plotEnd;
        if (right<=left || bottom-top<d(12)) return;
        visibleCount=Math.min(bars.length,Math.max(10,Math.min(90,(int)((right-left)/d(6)))));
        last=bars.length-1-Math.min(back,bars.length-visibleCount); first=last-visibleCount+1;
        float tail=last==bars.length-1?Math.min(d(18),(right-left)*.08f):0;
        step=(right-left-tail)/visibleCount;
        double hi=timeLine?bars[first].close:bars[first].high,lo=timeLine?bars[first].close:bars[first].low;
        int highest=first,lowest=first,selection=-1;
        for(int i=first;i<=last;i++) {
            lo=Math.min(lo,timeLine?bars[i].close:bars[i].low);
            hi=Math.max(hi,timeLine?bars[i].close:bars[i].high);
            if (bars[i].high>bars[highest].high) highest=i;
            if (bars[i].low<bars[lowest].low) lowest=i;
            if (bars[i].time==selected) selection=i;
            if (!timeLine && !oscillator) for(double[] series:study.values) if(Double.isFinite(series[i])) {
                lo=Math.min(lo,series[i]); hi=Math.max(hi,series[i]);
            }
        }
        double pad=Math.max((hi-lo)*.075,Math.max(.0001,hi*.000003));
        hi+=pad; lo-=pad;
        p.setColor(GRID);
        p.setStrokeWidth(d(.65f));
        for (int j=0;j<=4;j++) {
            float gridX=left+(right-left)*j/4;
            c.drawLine(gridX,top,gridX,plotEnd,p);
        }
        for(int j=0;j<4;j++) {
            float y=top+(bottom-top)*j/3;
            p.setColor(GRID);
            c.drawLine(left,y,w-d(2),y,p);
            String label=price(hi-(hi-lo)*j/3);
            p.setTextSize(d(10));
            text(c,label,w-d(3)-p.measureText(label),y-d(2),INK,10);
        }
        if (timeLine) {
            drawTimeLine(c,top,bottom,lo,hi);
        } else {
            for(int i=first;i<=last;i++) {
                Bar b=bars[i]; float x=x(i), yo=y(b.open,lo,hi,top,bottom), yc=y(b.close,lo,hi,top,bottom);
                p.setColor(b.close>=b.open?UP:DOWN); p.setStrokeWidth(d(.85f));
                c.drawLine(x,y(b.high,lo,hi,top,bottom),x,y(b.low,lo,hi,top,bottom),p);
                float half=Math.max(d(.75f),step*.34f);
                c.drawRect(x-half,Math.min(yo,yc),x+half,Math.max(Math.min(yo,yc)+d(1),Math.max(yo,yc)),p);
            }
            if (oscillator) drawOscillator(c,subTop,plotEnd); else lines(c,top,bottom,lo,hi);
            drawExtreme(c,highest,bars[highest].high,top,bottom,lo,hi);
            if (bars[lowest].low!=bars[highest].high) drawExtreme(c,lowest,bars[lowest].low,top,bottom,lo,hi);
        }
        if (showOrders) { drawOpen(c,top,bottom,lo,hi); drawSettled(c,plotEnd); }
        if (last==bars.length-1) drawLatestPrice(c,top,bottom,lo,hi);
        drawLegend(c,selection<0?last:selection,w);
        String startTime=time(bars[first].time,"HH:mm"), endTime=time(bars[last].time,"HH:mm");
        text(c,startTime,left,h-d(3),INK,10);
        float timeWidth=p.measureText(startTime);
        if (right-left>timeWidth*4 && first!=last) {
            text(c,time(bars[(first+last)/2].time,"HH:mm"),(left+right-timeWidth)/2,h-d(3),INK,10);
        }
        if (right-left>timeWidth*2 && first!=last) {
            text(c,endTime,right-p.measureText(endTime),h-d(3),INK,10);
        }
        if (selection>=0) drawSelection(c,selection,top,bottom,plotEnd,lo,hi);
    }

    private void drawTimeLine(Canvas c,float top,float bottom,double lo,double hi) {
        LinearGradient wash=new LinearGradient(0,top,0,bottom,0x454CA3C6,0x064CA3C6,Shader.TileMode.CLAMP);
        int begin=first;
        while (begin<=last) {
            int end=begin;
            Path line=new Path();
            line.moveTo(x(begin),y(bars[begin].close,lo,hi,top,bottom));
            while (end<last && bars[end+1].time-bars[end].time==periodMs) {
                end++;
                line.lineTo(x(end),y(bars[end].close,lo,hi,top,bottom));
            }
            if (begin==end) {
                p.setColor(TIME_LINE);
                c.drawCircle(x(begin),y(bars[begin].close,lo,hi,top,bottom),d(1.7f),p);
            } else {
                Path area=new Path(line);
                area.lineTo(x(end),bottom); area.lineTo(x(begin),bottom); area.close();
                p.setStyle(Paint.Style.FILL); p.setColor(Color.WHITE); p.setShader(wash);
                c.drawPath(area,p);
                p.setShader(null); p.setStyle(Paint.Style.STROKE);
                p.setStrokeWidth(d(1.6f)); p.setColor(TIME_LINE);
                c.drawPath(line,p); p.setStyle(Paint.Style.FILL);
            }
            begin=end+1;
        }
    }

    private void drawExtreme(Canvas c,int index,double value,float top,float bottom,double lo,double hi) {
        float start=x(index), level=y(value,lo,hi,top,bottom);
        String label=price(value);
        p.setTextSize(d(10));
        float width=p.measureText(label), connector=d(12), gap=d(3);
        boolean labelOnRight=start<=(left+right)/2;
        float labelX=labelOnRight?start+connector+gap:start-connector-gap-width;
        labelX=Math.max(left,Math.min(right-width,labelX));
        float finish=labelOnRight?labelX-gap:labelX+width+gap;
        p.setColor(EXTREME); p.setStrokeWidth(d(.65f));
        c.drawLine(start,level,finish,level,p);
        text(c,label,labelX,Math.max(top+d(7),Math.min(bottom,level+d(3))),EXTREME,10);
    }

    private void drawLatestPrice(Canvas c,float top,float bottom,double lo,double hi) {
        Bar b=bars[last];
        float level=y(b.close,lo,hi,top,bottom);
        String label=price(b.close);
        p.setTextSize(d(10));
        float boxRight=getWidth()-d(2),boxLeft=boxRight-p.measureText(label)-d(8);
        int color=timeLine?TIME_LINE:(b.close>=b.open?UP:DOWN);
        p.setColor(color); p.setStrokeWidth(d(.9f)); p.setPathEffect(dash);
        c.drawLine(x(last),level,boxLeft,level,p);
        p.setPathEffect(null);
        float boxTop=Math.max(top-d(7),Math.min(bottom-d(7),level-d(7)));
        c.drawRoundRect(boxLeft,boxTop,boxRight,boxTop+d(14),d(2),d(2),p);
        text(c,label,boxLeft+d(4),boxTop+d(10.5f),Color.WHITE,10);
    }

    private void drawLegend(Canvas c,int index,float width) {
        float x=left;
        if (timeLine) {
            text(c,"分时  "+price(bars[index].close),x,d(13),TIME_LINE,10);
            x+=p.measureText("分时  "+price(bars[index].close))+d(7);
        }
        for(int k=0;!timeLine && k<study.labels.length;k++) {
            double v=study.values[k][index];
            String val=study.oscillator?(Double.isFinite(v)?String.format(Locale.US,"%.1f",v):"—"):price(v);
            String label=study.labels[k]+": "+val;
            p.setTextSize(d(9)); float size=p.measureText(label);
            if(x+size>width-d(2)) break;
            text(c,label,x,d(13),LEGEND_COLORS[k],9); x+=size+d(7);
        }
        if(!timeLine && study.labels.length==0) { text(c,"指数 K 线",x,d(13),INK,10); x+=d(46); }
        String state=stale?"缓存行情":back>0?"历史":"";
        if(!state.isEmpty() && x+d(40)<width) text(c,state,x,d(13),0xFF99601F,9);
    }
    private void lines(Canvas c,float top,float bottom,double lo,double hi) {
        int save=c.save(); c.clipRect(left,top,right,bottom);
        for(int k=0;k<study.values.length;k++) {
            Path path=new Path(); boolean started=false;
            for(int i=first;i<=last;i++) {
                double v=study.values[k][i]; if(!Double.isFinite(v)){started=false;continue;}
                float x=x(i), y=y(v,lo,hi,top,bottom); if(!started)path.moveTo(x,y);else path.lineTo(x,y);
                started=true;
            }
            p.setStyle(Paint.Style.STROKE); p.setStrokeWidth(d(1.15f)); p.setColor(PALETTE[k]); c.drawPath(path,p);
        }
        p.setStyle(Paint.Style.FILL); c.restoreToCount(save);
    }
    private void drawOscillator(Canvas c,float top,float bottom) {
        double lo=0,hi=100;
        for(double[] series:study.values) for(int i=first;i<=last;i++) if(Double.isFinite(series[i])) {
            lo=Math.min(lo,series[i]); hi=Math.max(hi,series[i]);
        }
        for(int value:new int[]{20,80}) {
            float y=y(value,lo,hi,top,bottom); p.setColor(GRID); p.setStrokeWidth(d(.7f)); c.drawLine(left,y,right,y,p);
            text(c,String.valueOf(value),right+d(3),y+d(3),INK,8);
        }
        lines(c,top,bottom,lo,hi);
    }
    private int minuteContaining(long t) {
        int l=first,r=last;
        while(l<=r) {
            int m=(l+r)>>>1;
            if(t<bars[m].time)r=m-1;else if(t>=bars[m].time+periodMs)l=m+1;else return m;
        }
        return -1;
    }
    private void drawOpen(Canvas c,float top,float bottom,double lo,double hi) {
        int drawn=0;
        for(int j=0;j<positions.length()&&drawn<4;j++) {
            JSONObject o=positions.optJSONObject(j);
            if(o==null || !instrument.equals(o.optString("symbol")) || !"open".equals(o.optString("status"))) continue;
            double v=o.optDouble("entry_price"); long t=o.optLong("entry_time");
            if(!Double.isFinite(v) || v<lo || v>hi || t>=bars[last].time+periodMs)continue;
            int idx=minuteContaining(t); if(idx<0 && t>=bars[first].time)continue;
            float start=idx<0?left+d(4):x(idx), y=y(v,lo,hi,top,bottom);
            boolean up="up".equals(o.optString("direction")); int col=up?UP:DOWN;
            p.setColor(col); p.setStrokeWidth(d(1)); p.setPathEffect(dash);
            c.drawLine(start,y,right,y,p); p.setPathEffect(null);
            float sign=up?-1:1;
            Path arrow=new Path(); arrow.moveTo(start,y+sign*d(4)); arrow.lineTo(start-d(3),y-sign*d(2));
            arrow.lineTo(start+d(3),y-sign*d(2)); arrow.close(); c.drawPath(arrow,p); drawn++;
        }
    }
    private void drawSettled(Canvas c,float plotEnd) {
        int[] mask=new int[last-first+1];
        for(int j=0;j<settled.length();j++) {
            JSONObject o=settled.optJSONObject(j); if(o==null || !instrument.equals(o.optString("symbol")))continue;
            int i=minuteContaining(o.optLong("expire_time")); if(i<0)continue;
            switch(o.optString("status")) {
                case "win": mask[i-first]|=1; break;
                case "loss": mask[i-first]|=2; break;
                case "tie": mask[i-first]|=4; break;
            }
        }
        for(int i=first;i<=last;i++) {
            int bits=mask[i-first]; float x=x(i);
            if((bits&1)!=0){p.setColor(UP);c.drawCircle(x,plotEnd+d(3),d(2),p);}
            if((bits&2)!=0){p.setColor(DOWN);c.drawCircle(x,plotEnd+d(7),d(2),p);}
            if((bits&4)!=0){p.setColor(INK);c.drawCircle(x,plotEnd+d(11),d(1.7f),p);}
        }
        String markerLabel=limited?"胜/负/平 · 部分":"胜/负/平";
        p.setTextSize(d(8));
        text(c,markerLabel,getWidth()-d(3)-p.measureText(markerLabel),plotEnd+d(9),INK,8);
    }
    private void drawSelection(Canvas c,int index,float top,float bottom,float end,double lo,double hi) {
        Bar b=bars[index];
        float cursorX=x(index), cursorY=y(b.close,lo,hi,top,bottom);
        p.setColor(0x245E75AD);
        c.drawRect(cursorX-d(2.2f),top,cursorX+d(2.2f),end,p);
        p.setColor(0xFF9DAAC1); p.setStrokeWidth(d(.8f));
        c.drawLine(cursorX,top,cursorX,end,p);
        c.drawLine(left,cursorY,getWidth(),cursorY,p);
        p.setColor(0x565F79B6);
        c.drawCircle(cursorX,cursorY,d(6),p);
        p.setColor(Color.WHITE); c.drawCircle(cursorX,cursorY,d(1.8f),p);

        String selectedPrice=price(b.close), selectedTime=time(b.time,"yyyy-MM-dd HH:mm");
        p.setTextSize(d(10));
        float priceWidth=p.measureText(selectedPrice)+d(8);
        float priceBoxY=Math.max(top,Math.min(bottom-d(16),cursorY-d(8)));
        p.setColor(CROSSHAIR);
        Path labelTag=new Path();
        labelTag.moveTo(0,priceBoxY); labelTag.lineTo(priceWidth,priceBoxY);
        labelTag.lineTo(priceWidth+d(5),priceBoxY+d(8)); labelTag.lineTo(priceWidth,priceBoxY+d(16));
        labelTag.lineTo(0,priceBoxY+d(16)); labelTag.close();
        c.drawPath(labelTag,p);
        text(c,selectedPrice,d(4),priceBoxY+d(11.5f),Color.WHITE,10);
        float timeWidth=p.measureText(selectedTime)+d(10);
        float timeBoxX=Math.max(left,Math.min(right-timeWidth,cursorX-timeWidth/2));
        p.setColor(0xFF626D7C);
        c.drawRoundRect(timeBoxX,getHeight()-d(16),timeBoxX+timeWidth,getHeight(),d(3),d(3),p);
        text(c,selectedTime,timeBoxX+d(5),getHeight()-d(4),Color.WHITE,10);

        String[] values={time(b.time,"yyyy-MM-dd HH:mm"),price(b.open),price(b.high),price(b.low),selectedPrice};
        float fontSize=12;
        p.setTextSize(d(fontSize));
        float valueWidth=0;
        for (String value:values) valueWidth=Math.max(valueWidth,p.measureText(value));
        float contentWidth=p.measureText("开盘")+d(12)+valueWidth;
        float available=right-left-d(8);
        if (available<=d(16)) return;
        float boxWidth=Math.min(available,contentWidth+d(16));
        fontSize*=Math.min(1,(boxWidth-d(16))/contentWidth);
        float boxX=cursorX<(left+right)/2?right-d(3)-boxWidth:left+d(3);
        float boxY=top+d(3);
        float rowHeight=Math.min(d(20),Math.max(0,(end-boxY-d(10))/DETAIL_LABELS.length));
        if (rowHeight<d(5)) return;
        fontSize=Math.min(fontSize,rowHeight/density*.76f);
        float boxHeight=DETAIL_LABELS.length*rowHeight+d(8);
        p.setColor(0xFFE3E6E7);
        c.drawRoundRect(boxX,boxY,boxX+boxWidth,boxY+boxHeight,d(5),d(5),p);
        p.setColor(0xFFF2F4F5);
        c.drawRoundRect(boxX+d(.7f),boxY+d(.7f),boxX+boxWidth-d(.7f),boxY+boxHeight-d(.7f),d(5),d(5),p);
        p.setTextSize(d(fontSize));
        float baseline=boxY+d(4)+(rowHeight-p.ascent()-p.descent())/2;
        for (int i=0;i<DETAIL_LABELS.length;i++) {
            text(c,DETAIL_LABELS[i],boxX+d(8),baseline,INK,fontSize);
            text(c,values[i],boxX+boxWidth-d(8)-p.measureText(values[i]),baseline,0xFF1F1F1F,fontSize);
            baseline+=rowHeight;
        }
    }
}
