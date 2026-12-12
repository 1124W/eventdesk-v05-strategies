package cn.arcdesk.paper;

import static cn.arcdesk.paper.Ui.*;

import android.app.Activity;
import android.app.AlertDialog;
import android.app.DatePickerDialog;
import android.content.Context;
import android.content.SharedPreferences;
import android.graphics.Typeface;
import android.os.Bundle;
import android.os.Handler;
import android.os.Looper;
import android.os.SystemClock;
import android.text.InputType;
import android.view.Gravity;
import android.view.View;
import android.view.animation.DecelerateInterpolator;
import android.view.inputmethod.InputMethodManager;
import android.widget.*;
import java.io.IOException;
import java.time.Instant;
import java.time.LocalDate;
import java.time.ZoneId;
import java.util.ArrayList;
import java.util.Locale;
import java.util.UUID;
import java.util.concurrent.ExecutorService;
import java.util.concurrent.Executors;
import org.json.JSONArray;
import org.json.JSONObject;

public final class MainActivity extends Activity {
  private final Handler ui = new Handler(Looper.getMainLooper());
  private final ExecutorService net = Executors.newFixedThreadPool(4);
  private final ExecutorService writes = Executors.newSingleThreadExecutor();
  private Ui u;
  private ArcApi api;
  private SharedPreferences local;
  private FrameLayout root;
  private LinearLayout shell,
      pageBody,
      nav,
      holdBox,
      historyBox,
      historyControls,
      periods,
      coins,
      indicatorRow,
      filterRow;
  private TextView connection,
      onlinePill,
      price,
      marketAge,
      balance,
      stakeLabel,
      termLabel,
      rateLabel,
      up,
      down,
      historyCaption,
      accountBalance,
      lockedValue,
      equityValue,
      pnlValue,
      autoLabel,
      targetLabel,
      defaultLabel,
      accountSubtitle,
      positionCount;
  private EditText amount;
  private CandleView chart;
  private TextView historyPnl, historyCount, historyRate, historyBreakdown, markerNote;
  private static final ZoneId BEIJING = ZoneId.of("Asia/Shanghai");
  private String filter = "全部", indicator = "MA", markerRequest = "", markerDone = "";
  private HistorySource historySource = HistorySource.ALL;
  private TextView sourcePicker;
  private LocalDate chosenDate;
  private boolean markersOn = true, markersLimited = false, markersUnavailable = false;
  private JSONArray markerHistory = new JSONArray();
  private JSONObject state = new JSONObject();
  private JSONArray bars = new JSONArray();
  private final ArrayList<TextView> countdowns = new ArrayList<>();
  private int epoch,
      marketVersion,
      historyVersion,
      page = 0,
      historyPage = 1,
      histTotal = 0,
      duration = 1800;
  private long serverTime = 0, receivedElapsed = 0, lastChart = 0, lastHistory = 0;
  private boolean resumed = false,
      session = false,
      polling = false,
      chartBusy = false,
      historyBusy = false,
      mutating = false,
      changingPassword = false,
      disconnected = false,
      expandHold = false;
  private String symbol = "BTCUSDT",
      interval = "M1",
      stateMessage = "",
      holdSignature = "",
      cachedAmount = "",
      loginError = "";
  private static final String[] TYPES = {"M1", "M3", "M5", "M15", "M30", "H1"},
      TYPE_TEXT = {"1分", "3分", "5分", "15分", "30分", "1时"};
  private static final int[] DURATIONS = {60, 180, 300, 600, 900, 1800, 3600};
  private static final int PAGE_SIZE = 20;
  private final Runnable heartbeat =
      new Runnable() {
        public void run() {
          if (!resumed || !session || isFinishing()) return;
          tick();
          if (!polling) poll();
          if (page == 0 && !chartBusy && SystemClock.elapsedRealtime() - lastChart > 6500)
            fetchChart();
          if (page == 1 && !historyBusy && SystemClock.elapsedRealtime() - lastHistory > 5500)
            fetchHistory();
          ui.postDelayed(this, 1800);
        }
      };

  @Override
  public void onCreate(Bundle bundle) {
    super.onCreate(bundle);
    u = new Ui(this);
    local = getSharedPreferences("arc_ui", Context.MODE_PRIVATE);
    indicator = local.getString("indicator", "MA");
    markersOn = local.getBoolean("marks", true);
    getWindow()
        .getDecorView()
        .setSystemUiVisibility(
            View.SYSTEM_UI_FLAG_LIGHT_STATUS_BAR | View.SYSTEM_UI_FLAG_LIGHT_NAVIGATION_BAR);
    root = new FrameLayout(this);
    root.setBackgroundColor(BG);
    setContentView(root);
    root.setOnApplyWindowInsetsListener(
        (v, in) -> {
          v.setPadding(
              in.getSystemWindowInsetLeft(),
              in.getSystemWindowInsetTop(),
              in.getSystemWindowInsetRight(),
              in.getSystemWindowInsetBottom());
          return in;
        });
    root.requestApplyInsets();
    splash();
    try {
      api = new ArcApi(this);
    } catch (Exception e) {
      loginError = "连接配置无法初始化，请重新安装完整版本。";
    }
    ui.postDelayed(
        () -> {
          if (isFinishing() || isDestroyed()) return;
          if (api != null && !api.token.isEmpty()) enter();
          else login();
        },
        1050);
  }

  @Override
  protected void onResume() {
    super.onResume();
    resumed = true;
    if (session) startSync();
  }

  @Override
  protected void onPause() {
    resumed = false;
    ui.removeCallbacks(heartbeat);
    super.onPause();
  }

  @Override
  protected void onDestroy() {
    epoch++;
    ui.removeCallbacksAndMessages(null);
    net.shutdownNow();
    writes.shutdownNow();
    super.onDestroy();
  }

  @Override
  public void onBackPressed() {
    if (session && page != 0) {
      show(0);
    } else super.onBackPressed();
  }

  private void startSync() {
    ui.removeCallbacks(heartbeat);
    ui.post(heartbeat);
  }

  private void splash() {
    root.removeAllViews();
    LinearLayout stage = u.col();
    stage.setGravity(Gravity.CENTER);
    stage.setBackgroundColor(DARK);
    root.addView(stage, -1, -1);
    ImageView icon = new ImageView(this);
    icon.setImageResource(R.drawable.ic_arc);
    stage.addView(icon, u.d(84), u.d(84));
    u.gap(stage, 17);
    TextView word = u.txt("弧线模拟盘", 29, 0xFFFFFFFF, true);
    u.add(stage, word);
    u.gap(stage, 8);
    u.add(stage, u.txt("ARC   /   PAPER", 12, MINT, true));
    icon.setScaleX(.7f);
    icon.setScaleY(.7f);
    icon.setAlpha(0);
    icon.animate()
        .alpha(1f)
        .scaleX(1)
        .scaleY(1)
        .setDuration(620)
        .setInterpolator(new DecelerateInterpolator())
        .start();
    word.setAlpha(0);
    word.setTranslationY(u.d(10));
    word.animate().alpha(1).translationY(0).setStartDelay(160).setDuration(470).start();
  }

  private void login() {
    session = false;
    epoch++;
    polling = chartBusy = historyBusy = mutating = changingPassword = false;
    amount = null;
    ui.removeCallbacks(heartbeat);
    root.removeAllViews();
    ScrollView scroll = new ScrollView(this);
    scroll.setFillViewport(true);
    root.addView(scroll, -1, -1);
    LinearLayout outer = u.col();
    scroll.addView(outer);
    u.pad(outer, 23, 32, 23, 24);
    outer.setGravity(Gravity.CENTER_VERTICAL);
    LinearLayout brand = u.row();
    ImageView icon = new ImageView(this);
    icon.setImageResource(R.drawable.ic_arc);
    brand.addView(icon, u.d(48), u.d(48));
    u.gap(brand, 12);
    LinearLayout name = u.col();
    u.add(name, u.txt("弧线模拟盘", 22, INK, true));
    u.gap(name, 4);
    u.add(name, u.txt("ARC   /   PAPER", 11, BLUE, true));
    u.add(brand, name);
    u.wide(outer, brand);
    u.gap(outer, 30);
    LinearLayout box = u.card(outer);
    u.wide(box, u.txt("登录模拟账户", 23, INK, true));
    u.gap(box, 8);
    u.wide(box, u.txt("登录后同步模拟余额、持仓与订单。", 14, MUTED, false));
    u.gap(box, 23);
    u.wide(box, u.txt("用户名", 13, MUTED, true));
    u.gap(box, 7);
    EditText username = u.input("用户名", false);
    username.setText(api == null ? "admin" : api.username());
    u.wide(box, username);
    u.gap(box, 14);
    u.wide(box, u.txt("密码", 13, MUTED, true));
    u.gap(box, 7);
    EditText password = u.input("输入模拟账户密码", false);
    password.setInputType(InputType.TYPE_CLASS_TEXT | InputType.TYPE_TEXT_VARIATION_PASSWORD);
    password.setTypeface(Typeface.DEFAULT);
    u.wide(box, password);
    u.gap(box, 12);
    TextView err = u.txt(loginError, 13, RED, false);
    u.wide(box, err);
    u.gap(box, 8);
    TextView go = u.button("登录", CARD, BLUE, () -> {});
    u.wide(box, go);
    go.setOnClickListener(
        v -> {
          if (api == null) return;
          String user = username.getText().toString().trim(), pw = password.getText().toString();
          if (user.isEmpty() || pw.isEmpty()) {
            err.setText("请输入用户名和密码。");
            return;
          }
          go.setEnabled(false);
          go.setText("正在登录…");
          err.setText("");
          hideKeyboard();
          int gen = epoch;
          writes.execute(
              () -> {
                try {
                  JSONObject j =
                      api.call("POST", "/api/login", obj("username", user, "password", pw));
                  api.remember(j.getString("token"), user);
                  ui.post(
                      () -> {
                        if (gen == epoch && !isDestroyed()) {
                          password.setText("");
                          loginError = "";
                          enter();
                        }
                      });
                } catch (Exception e) {
                  ui.post(
                      () -> {
                        if (gen != epoch || isDestroyed()) return;
                        go.setEnabled(true);
                        go.setText("登录");
                        err.setText(error(e));
                      });
                }
              });
        });
    password.setImeOptions(android.view.inputmethod.EditorInfo.IME_ACTION_GO);
    password.setOnEditorActionListener(
        (v, a, e) -> {
          if (a == android.view.inputmethod.EditorInfo.IME_ACTION_GO) {
            go.performClick();
            return true;
          }
          return false;
        });
    u.gap(outer, 17);
    TextView note = u.txt("仅模拟交易 · 使用虚拟 USDT", 12, MUTED, false);
    note.setGravity(Gravity.CENTER);
    u.wide(outer, note);
  }

  private void enter() {
    epoch++;
    session = true;
    polling = chartBusy = historyBusy = mutating = false;
    state = new JSONObject();
    bars = new JSONArray();
    duration = 1800;
    lastChart = lastHistory = 0;
    cachedAmount = "";
    stateMessage = "正在同步模拟账户…";
    serverTime = 0;
    disconnected = false;
    historyPage = 1;
    show(0);
    if (resumed) startSync();
  }

  private static JSONObject obj(Object... kv) {
    JSONObject j = new JSONObject();
    try {
      for (int i = 0; i < kv.length; i += 2) j.put((String) kv[i], kv[i + 1]);
    } catch (Exception e) {
      throw new IllegalArgumentException(e);
    }
    return j;
  }

  private static String error(Exception e) {
    if (e instanceof ArcApi.Failure) return e.getMessage();
    if (e instanceof javax.net.ssl.SSLException) return "无法建立可信的加密连接，请检查设备日期和网络。";
    if (e instanceof java.net.UnknownHostException) return "无法解析服务器域名，请检查网络或 DNS 后重试。";
    if (e instanceof java.net.SocketTimeoutException) return "服务器响应超时，请稍后重试。";
    if (e instanceof java.net.ConnectException) return "无法连接弧线服务，请稍后重试。";
    if (e instanceof IOException) return "连接服务器失败，请检查网络后重试。";
    return "服务返回的数据暂时无法读取。";
  }

  private boolean current(int gen) {
    return !isDestroyed() && !isFinishing() && session && epoch == gen;
  }

  private void rejected(Exception e) {
    if (!changingPassword && e instanceof ArcApi.Failure && ((ArcApi.Failure) e).status == 401) {
      api.forget();
      loginError = "登录已过期，请重新登录。";
      login();
    }
  }

  private void toast(String x) {
    Toast.makeText(this, x, Toast.LENGTH_SHORT).show();
  }

  private void hideKeyboard() {
    InputMethodManager k = (InputMethodManager) getSystemService(INPUT_METHOD_SERVICE);
    if (k != null) k.hideSoftInputFromWindow(root.getWindowToken(), 0);
  }

  private void poll() {
    if (!session || polling) return;
    int gen = epoch;
    polling = true;
    net.execute(
        () -> {
          try {
            JSONObject s = api.call("GET", "/api/state", null);
            ui.post(
                () -> {
                  if (!current(gen)) return;
                  polling = false;
                  applyState(s);
                });
          } catch (Exception e) {
            ui.post(
                () -> {
                  if (!current(gen)) return;
                  polling = false;
                  disconnected = true;
                  stateMessage = error(e);
                  applyViews();
                  rejected(e);
                });
          }
        });
  }

  private void applyState(JSONObject s) {
    long t = s.optLong("server_time", -1);
    if (t < serverTime) return;
    String oldAmount = compact(state.optDouble("default_amount", 250)),
        newAmount = compact(s.optDouble("default_amount", 250));
    if (!oldAmount.equals(newAmount)) {
      if (amount != null && !amount.hasFocus() && amount.getText().toString().equals(oldAmount))
        amount.setText(newAmount);
      if (cachedAmount.isEmpty() || cachedAmount.equals(oldAmount)) cachedAmount = newAmount;
    }
    state = s;
    serverTime = t;
    receivedElapsed = SystemClock.elapsedRealtime();
    disconnected = false;
    stateMessage = "";
    applyViews();
  }

  private long now() {
    return serverTime > 0
        ? serverTime + SystemClock.elapsedRealtime() - receivedElapsed
        : System.currentTimeMillis();
  }

  private void show(int item) {
    if (page == 0 && amount != null) cachedAmount = amount.getText().toString();
    page = item;
    holdSignature = "";
    countdowns.clear();
    amount = null;
    chart = null;
    historyBox = null;
    historyPage = Math.max(1, historyPage);
    marketVersion++;
    historyVersion++;
    chartBusy = historyBusy = false;
    markerRequest = "";
    markerNote = null;
    root.removeAllViews();
    shell = u.col();
    shell.setBackgroundColor(BG);
    root.addView(shell, -1, -1);
    LinearLayout top = u.row();
    u.pad(top, 15, 9, 15, 8);
    top.setBackgroundColor(CARD);
    ImageView mark = new ImageView(this);
    mark.setImageResource(R.drawable.ic_arc);
    top.addView(mark, u.d(31), u.d(31));
    u.gap(top, 9);
    u.weight(top, u.txt(item == 0 ? "事件合约" : item == 1 ? "历史记录" : "模拟账户", 20, INK, true));
    onlinePill = u.txt("模拟盘", 12, BLUE, true);
    onlinePill.setBackground(u.bg(BLUE_LIGHT, 20, 0));
    u.pad(onlinePill, 10, 5, 10, 5);
    u.add(top, onlinePill);
    u.wide(shell, top);
    connection = u.txt("", 12, AMBER, false);
    connection.setBackgroundColor(0xFFFFF1D7);
    u.pad(connection, 15, 7, 15, 7);
    connection.setOnClickListener(v -> poll());
    u.wide(shell, connection);
    ScrollView sc = new ScrollView(this);
    sc.setFillViewport(false);
    sc.setVerticalScrollBarEnabled(false);
    shell.addView(sc, new LinearLayout.LayoutParams(-1, 0, 1));
    pageBody = u.col();
    u.pad(pageBody, 10, 9, 10, 13);
    sc.addView(pageBody);
    nav = u.row();
    nav.setBackgroundColor(CARD);
    u.line(shell);
    u.wide(shell, nav);
    String[] tabs = {"事件合约", "历史记录", "账户设置"};
    for (int i = 0; i < tabs.length; i++) {
      final int index = i;
      TextView b =
          u.button(
              tabs[i],
              i == item ? BLUE : MUTED,
              i == item ? BLUE_LIGHT : CARD,
              () -> {
                if (page != index) {
                  hideKeyboard();
                  show(index);
                }
              });
      u.weight(nav, b);
    }
    if (item == 0) eventPage();
    else if (item == 1) history();
    else settings();
    applyViews();
  }

  private void eventPage() {
    LinearLayout market = u.card(pageBody);
    coins = u.row();
    u.wide(market, coins);
    coinTabs();
    u.gap(market, 10);
    LinearLayout head = u.row();
    price = u.txt("—", 27, INK, true);
    u.weight(head, price);
    marketAge = u.txt("指数行情", 11, MUTED, false);
    marketAge.setGravity(Gravity.RIGHT | Gravity.CENTER_VERTICAL);
    u.add(head, marketAge);
    u.wide(market, head);
    u.gap(market, 11);
    periods = u.row();
    u.wide(market, periods);
    periodTabs();
    chart = new CandleView(this);
    market.addView(chart, new LinearLayout.LayoutParams(-1, u.d(207)));
    chart.data(bars);
    if (bars.length() == 0) chart.clear("正在获取指数 K 线…");
    indicatorRow = u.row();
    HorizontalScrollView indScroll = new HorizontalScrollView(this);
    indScroll.setHorizontalScrollBarEnabled(false);
    indScroll.addView(indicatorRow);
    u.wide(market, indScroll);
    markerNote = u.txt("", 10, MUTED, false);
    u.wide(market, markerNote);
    indicatorControls();
    paintMarks();
    fetchChart();
    u.gap(pageBody, 8);
    LinearLayout ticket = u.card(pageBody);
    LinearLayout title = u.row();
    u.weight(title, u.txt("模拟下单", 18, INK, true));
    rateLabel = u.txt("", 12, MUTED, false);
    u.add(title, rateLabel);
    u.wide(ticket, title);
    u.gap(ticket, 13);
    LinearLayout labels = u.row();
    u.weight(labels, u.txt("合约期限", 12, MUTED, true));
    u.gap(labels, 8);
    u.weight(labels, u.txt("每仓数量（USDT）", 12, MUTED, true));
    u.wide(ticket, labels);
    u.gap(ticket, 5);
    LinearLayout inputs = u.row();
    termLabel = u.button(termText(duration) + "  ▾", INK, BG, this::chooseDuration);
    u.weight(inputs, termLabel);
    u.gap(inputs, 8);
    amount = u.input("250", true);
    amount.setText(
        cachedAmount.isEmpty() ? compact(state.optDouble("default_amount", 250)) : cachedAmount);
    u.weight(inputs, amount);
    u.wide(ticket, inputs);
    u.gap(ticket, 10);
    balance = u.txt("", 13, MUTED, false);
    u.wide(ticket, balance);
    u.gap(ticket, 10);
    LinearLayout pair = u.row();
    up = u.button("↗  买涨", CARD, GREEN, () -> confirm("up"));
    down = u.button("↘  买跌", CARD, RED, () -> confirm("down"));
    u.weight(pair, up);
    u.gap(pair, 8);
    u.weight(pair, down);
    u.wide(ticket, pair);
    if (!local.getString("order_" + api.username(), "").isEmpty()) {
      u.gap(ticket, 6);
      u.wide(ticket, u.button("核对上次提交", BLUE, BLUE_LIGHT, this::retryOrder));
    }
    u.gap(pageBody, 8);
    LinearLayout hold = u.card(pageBody);
    LinearLayout hh = u.row();
    positionCount = u.txt("当前持仓", 17, INK, true);
    u.weight(hh, positionCount);
    u.add(hh, u.button("历史记录 ›", BLUE, CARD, () -> show(1)));
    u.wide(hold, hh);
    holdBox = u.col();
    u.wide(hold, holdBox);
  }

  private void coinTabs() {
    coins.removeAllViews();
    for (String s : new String[] {"BTCUSDT", "ETHUSDT"}) {
      TextView b =
          u.chip(
              s.replace("USDT", " / USDT"),
              symbol.equals(s),
              () -> {
                if (symbol.equals(s)) return;
                symbol = s;
                newMarket();
                coinTabs();
              });
      u.add(coins, b);
      u.gap(coins, 7);
    }
  }

  private void periodTabs() {
    periods.removeAllViews();
    for (int i = 0; i < TYPES.length; i++) {
      final String type = TYPES[i];
      TextView b =
          u.chip(
              TYPE_TEXT[i],
              interval.equals(type),
              () -> {
                if (interval.equals(type)) return;
                interval = type;
                newMarket();
                periodTabs();
              });
      u.weight(periods, b);
      if (i < TYPES.length - 1) u.gap(periods, 4);
    }
  }

  private void indicatorControls() {
    indicatorRow.removeAllViews();
    for (String i : new String[] {"MA", "BOLL", "KDJ", "RSI", "WR"}) {
      TextView b = u.txt(i, 11, i.equals(indicator) ? BLUE : MUTED, i.equals(indicator));
      u.pad(b, 9, 8, 9, 8);
      b.setMinHeight(u.d(34));
      u.clickable(
          b,
          i.equals(indicator) ? BLUE_LIGHT : CARD,
          6,
          0,
          () -> {
            indicator = i.equals(indicator) ? "NONE" : i;
            local.edit().putString("indicator", indicator).apply();
            indicatorControls();
            paintMarks();
          });
      u.add(indicatorRow, b);
    }
    TextView marks = u.txt(markersOn ? "标记 ✓" : "标记", 11, markersOn ? BLUE : MUTED, markersOn);
    u.pad(marks, 8, 8, 8, 8);
    marks.setMinHeight(u.d(34));
    u.clickable(
        marks,
        markersOn ? BLUE_LIGHT : CARD,
        6,
        0,
        () -> {
          markersOn = !markersOn;
          local.edit().putBoolean("marks", markersOn).apply();
          indicatorControls();
          paintMarks();
          fetchMarkers();
        });
    u.add(indicatorRow, marks);
  }

  private void paintMarks() {
    if (chart == null || page != 0) return;
    chart.configure(symbol, interval, indicator, markersOn);
    chart.markers(state.optJSONArray("positions"), markerHistory, markersLimited);
    if (markerNote != null) {
      markerNote.setVisibility(markersOn ? View.VISIBLE : View.GONE);
      String suffix = markersUnavailable ? " · 结算标记暂不可用" : markersLimited ? " · 区间近200笔" : "";
      markerNote.setText("虚线：持仓开仓价   结算点：绿胜 / 红负 / 灰平" + suffix);
    }
  }

  private void fetchMarkers() {
    if (page != 0 || !markersOn || bars.length() == 0 || !session) return;
    long from = bars.optJSONObject(0).optLong("time") - 3600000L,
        to = bars.optJSONObject(bars.length() - 1).optLong("time") + periodMillis();
    String key =
        symbol + ":" + interval + ":" + from + ":" + to + ":" + state.optInt("history_count");
    if (key.equals(markerDone) || key.equals(markerRequest)) return;
    int gen = epoch, version = marketVersion;
    String sym = symbol;
    markerRequest = key;
    String path =
        "/api/orders?status=history&size=100&symbol=" + sym + "&from=" + from + "&to=" + to;
    net.execute(
        () -> {
          try {
            JSONObject first = api.call("GET", path + "&page=1", null);
            JSONArray all = first.getJSONArray("items");
            int total = first.optInt("total");
            if (total > 100) {
              JSONArray more = api.call("GET", path + "&page=2", null).getJSONArray("items");
              for (int i = 0; i < more.length(); i++) all.put(more.getJSONObject(i));
            }
            ui.post(
                () -> {
                  if (!current(gen) || version != marketVersion || !key.equals(markerRequest))
                    return;
                  markerRequest = "";
                  markerDone = key;
                  markerHistory = all;
                  markersLimited = total > all.length();
                  markersUnavailable = false;
                  paintMarks();
                });
          } catch (Exception e) {
            ui.post(
                () -> {
                  if (!current(gen) || version != marketVersion || !key.equals(markerRequest))
                    return;
                  markerRequest = "";
                  markersUnavailable = true;
                  paintMarks();
                  rejected(e);
                });
          }
        });
  }

  private long periodMillis() {
    switch (interval) {
      case "M3":
        return 180000;
      case "M5":
        return 300000;
      case "M15":
        return 900000;
      case "M30":
        return 1800000;
      case "H1":
        return 3600000;
      default:
        return 60000;
    }
  }

  private void newMarket() {
    marketVersion++;
    chartBusy = false;
    bars = new JSONArray();
    markerHistory = new JSONArray();
    markersLimited = markersUnavailable = false;
    markerDone = markerRequest = "";
    if (chart != null) chart.clear("正在切换行情…");
    lastChart = 0;
    applyViews();
    fetchChart();
  }

  private void fetchChart() {
    if (!session || page != 0 || chart == null || chartBusy) return;
    int gen = epoch, version = marketVersion;
    String path = "/api/candles?symbol=" + symbol + "&type=" + interval + "&limit=140";
    chartBusy = true;
    lastChart = SystemClock.elapsedRealtime();
    net.execute(
        () -> {
          try {
            JSONObject response = api.call("GET", path, null);
            JSONArray next = response.getJSONArray("bars");
            ui.post(
                () -> {
                  if (!current(gen) || version != marketVersion || page != 0) return;
                  chartBusy = false;
                  bars = next;
                  chart.data(next);
                  chart.cached(response.optBoolean("stale", false));
                  paintMarks();
                  fetchMarkers();
                });
          } catch (Exception e) {
            ui.post(
                () -> {
                  if (!current(gen) || version != marketVersion) return;
                  chartBusy = false;
                  if (chart != null) {
                    if (bars.length() == 0) chart.clear("行情暂不可用，稍后自动重试");
                    else chart.cached(true);
                  }
                  rejected(e);
                });
          }
        });
  }

  private static String termText(int sec) {
    return sec >= 3600 ? sec / 3600 + " 小时" : sec / 60 + " 分钟";
  }

  private static String compact(double n) {
    return n == Math.rint(n)
        ? String.format(Locale.US, "%.0f", n)
        : String.format(Locale.US, "%.2f", n);
  }

  private static String money(double n) {
    return Double.isFinite(n) ? String.format(Locale.US, "%,.2f", n) : "—";
  }

  private static String value(JSONObject j, String k) {
    return j == null || j.isNull(k) ? "—" : money(j.optDouble(k));
  }

  private void chooseDuration() {
    String[] labels = new String[DURATIONS.length];
    int chosen = 0;
    for (int i = 0; i < labels.length; i++) {
      labels[i] = termText(DURATIONS[i]);
      if (DURATIONS[i] == duration) chosen = i;
    }
    new AlertDialog.Builder(this)
        .setTitle("选择合约期限")
        .setSingleChoiceItems(
            labels,
            chosen,
            (dlg, i) -> {
              duration = DURATIONS[i];
              termLabel.setText(termText(duration) + "  ▾");
              applyViews();
              dlg.dismiss();
            })
        .setNegativeButton("取消", null)
        .show();
  }

  private JSONObject quote() {
    JSONObject qs = state.optJSONObject("quotes");
    return qs == null ? null : qs.optJSONObject(symbol);
  }

  private double payoutRate(String market, int seconds) {
    JSONObject rates = state.optJSONObject("payout_rates");
    double fallback = market.equals("BTCUSDT") ? .853 : .85;
    if (seconds == 600) fallback = .80;
    if (seconds == 1800) fallback = .85;
    return rates == null ? fallback : rates.optDouble(String.valueOf(seconds), fallback);
  }

  private boolean fresh() {
    JSONObject q = quote();
    return !disconnected
        && q != null
        && q.optBoolean("online", false)
        && !q.isNull("price")
        && q.optLong("time") > 0
        && Math.abs(now() - q.optLong("time")) < 10000;
  }

  private void applyViews() {
    if (!session || connection == null) return;
    String msg = disconnected ? stateMessage : serverTime <= 0 ? "正在同步服务器账户…" : "";
    if (msg.isEmpty() && page == 0 && !fresh()) msg = "指数报价待更新，暂停新单";
    connection.setText(msg);
    connection.setVisibility(msg.isEmpty() ? View.GONE : View.VISIBLE);
    onlinePill.setText(disconnected ? "模拟盘 · 离线" : "模拟盘");
    if (page == 0 && price != null) {
      JSONObject q = quote();
      price.setText(q == null ? "—" : CandleView.price(q.optDouble("price")));
      marketAge.setText(
          q == null || q.isNull("time")
              ? "等待指数"
              : "指数价 · USDT\n" + CandleView.time(q.optLong("time"), "HH:mm:ss"));
      rateLabel.setText(String.format(Locale.US, "支付率 %.1f%%", payoutRate(symbol, duration) * 100));
      balance.setText("可用模拟余额  " + value(state, "balance") + " USDT");
      boolean enabled = fresh() && !mutating && serverTime > 0;
      up.setEnabled(enabled);
      down.setEnabled(enabled);
      up.setAlpha(enabled ? 1f : .55f);
      down.setAlpha(enabled ? 1f : .55f);
      renderPositions();
      paintMarks();
    } else if (page == 2 && accountBalance != null) {
      accountBalance.setText(value(state, "balance"));
      lockedValue.setText(value(state, "locked"));
      equityValue.setText(value(state, "equity"));
      pnlValue.setText(value(state, "pnl"));
      autoLabel.setText(state.optBoolean("auto_enabled") ? "已开启  ›" : "已暂停  ›");
      targetLabel.setText(state.optInt("target_daily", 22) + " 笔 / 日  ›");
      defaultLabel.setText(compact(state.optDouble("default_amount", 250)) + " USDT  ›");
      accountSubtitle.setText(
          serverTime > 0 ? "已同步  " + CandleView.time(serverTime, "HH:mm:ss") + " 北京时间" : "同步中…");
    }
    tick();
  }

  private void tick() {
    for (TextView v : countdowns) {
      Object key = v.getTag();
      if (key instanceof Long) {
        long seconds = Math.max(0, ((Long) key - now() + 999) / 1000);
        v.setText(
            seconds > 0
                ? String.format(Locale.US, "%02d:%02d", seconds / 60, seconds % 60)
                : "待结算");
      }
    }
  }

  private void renderPositions() {
    if (holdBox == null) return;
    JSONArray positions = state.optJSONArray("positions");
    if (positions == null) positions = new JSONArray();
    String signature = positions.toString() + expandHold + (serverTime > 0);
    if (signature.equals(holdSignature)) return;
    holdSignature = signature;
    holdBox.removeAllViews();
    countdowns.clear();
    positionCount.setText("当前持仓  " + positions.length());
    if (positions.length() == 0) {
      TextView empty = u.txt(serverTime > 0 ? "暂无未结算的模拟仓位" : "正在同步持仓…", 13, MUTED, false);
      u.pad(empty, 0, 12, 0, 8);
      u.wide(holdBox, empty);
      return;
    }
    int limit = expandHold ? positions.length() : Math.min(12, positions.length());
    for (int i = 0; i < limit; i++) {
      JSONObject order = positions.optJSONObject(i);
      if (order != null) orderRow(holdBox, order, true);
    }
    if (limit < positions.length())
      u.wide(
          holdBox,
          u.button(
              "展开其余 " + (positions.length() - limit) + " 笔",
              BLUE,
              BLUE_LIGHT,
              () -> {
                expandHold = true;
                renderPositions();
              }));
  }

  private static String statusLabel(String status) {
    switch (status) {
      case "pending":
        return "待成交";
      case "open":
        return "持仓中";
      case "win":
        return "盈利";
      case "loss":
        return "亏损";
      case "tie":
        return "平局退款";
      case "void":
        return "撤销退款";
      default:
        return status;
    }
  }

  private void orderRow(LinearLayout box, JSONObject o, boolean live) {
    u.line(box);
    LinearLayout block = u.col();
    u.pad(block, 1, 12, 1, 12);
    u.wide(box, block);
    boolean buyUp = "up".equals(o.optString("direction"));
    HistorySource source = HistorySource.fromOrder(o);
    String status = o.optString("status"), src = source.label;
    LinearLayout head = u.row();
    String pair = o.optString("symbol").replace("USDT", " / USDT");
    u.weight(head, u.txt(source == HistorySource.EXTREME ? pair + " 永续" : pair, 15, INK, true));
    TextView right;
    if (live && "open".equals(status) && !o.isNull("expire_time")) {
      right = u.txt("持仓中", 14, BLUE, true);
      right.setTag(o.optLong("expire_time"));
      countdowns.add(right);
    } else
      right =
          u.txt(
              statusLabel(status),
              14,
              "win".equals(status) ? GREEN : "loss".equals(status) ? RED : MUTED,
              true);
    u.add(head, right);
    u.wide(block, head);
    u.gap(block, 6);
    LinearLayout second = u.row();
    u.add(second, u.txt((buyUp ? "↗ 买涨" : "↘ 买跌"), 13, buyUp ? GREEN : RED, true));
    u.gap(second, 7);
    u.weight(
        second,
        u.txt(
            src
                + " · "
                + termText(o.optInt("duration_sec"))
                + " · "
                + compact(o.optDouble("amount"))
                + " U",
            12,
            MUTED,
            false));
    if (!live && !o.isNull("pnl")) {
      double profit = o.optDouble("pnl");
      u.add(
          second,
          u.txt(
              (profit > 0 ? "+" : "") + money(profit) + " U",
              13,
              profit > 0 ? GREEN : profit < 0 ? RED : MUTED,
              true));
    }
    u.wide(block, second);
    u.gap(block, 5);
    u.wide(
        block,
        u.txt(
            CandleView.time(o.optLong("created_at"), "MM-dd HH:mm:ss")
                + " 提交　 ·　入场" + source.priceLabel() + " "
                + value(o, "entry_price"),
            11,
            MUTED,
            false));
    block.setOnClickListener(v -> orderDetail(o));
    block.setFocusable(true);
  }

  private static String dateField(JSONObject o, String k) {
    long t = o.optLong(k, 0);
    return t > 0 ? CandleView.time(t, "MM-dd HH:mm:ss") : "—";
  }

  private static String fullPrice(JSONObject o, String k) {
    return o.isNull(k)
        ? "—"
        : java.math.BigDecimal.valueOf(o.optDouble(k)).stripTrailingZeros().toPlainString();
  }

  private void orderDetail(JSONObject o) {
    String reason = o.optString("reason", "");
    if ("null".equals(reason)) reason = "";
    String msg =
        o.optString("symbol")
            + "　"
            + ("up".equals(o.optString("direction")) ? "买涨" : "买跌")
            + "　"
            + statusLabel(o.optString("status"))
            + "\n\n订单编号　"
            + o.optString("id")
            + "\n来源　"
            + HistorySource.fromOrder(o).label
            + "\n数量　"
            + value(o, "amount")
            + " USDT\n支付率　"
            + String.format(Locale.US, "%.1f%%", o.optDouble("rate") * 100)
            + "\n合约期限　"
            + termText(o.optInt("duration_sec"))
            + "\n\n提交　"
            + dateField(o, "created_at")
            + "\n入场　"
            + dateField(o, "entry_time")
            + "\n到期　"
            + dateField(o, "expire_time")
            + "\n开仓" + HistorySource.fromOrder(o).priceLabel() + "　"
            + fullPrice(o, "entry_price")
            + "\n到期" + HistorySource.fromOrder(o).priceLabel() + "　"
            + fullPrice(o, "exit_price")
            + "\n模拟盈亏　"
            + value(o, "pnl")
            + " USDT"
            + (reason.isEmpty() ? "" : "\n备注　" + reason)
            + "\n\n北京时间";
    new AlertDialog.Builder(this)
        .setTitle("模拟订单详情")
        .setMessage(msg)
        .setPositiveButton("完成", null)
        .show();
  }

  private void confirm(String dir) {
    if (!fresh() || mutating) {
      toast("等到指数同步后再试");
      return;
    }
    if (!local.getString("order_" + api.username(), "").isEmpty()) {
      retryOrder();
      return;
    }
    String raw = amount.getText().toString().trim();
    double stake;
    try {
      if (!raw.matches("[0-9]{1,7}(\\.[0-9]{1,2})?")) throw new NumberFormatException();
      stake = Double.parseDouble(raw);
      if (stake < 5 || stake > 2000) throw new NumberFormatException();
    } catch (NumberFormatException e) {
      amount.setError("范围 5–2000 U，最多两位小数");
      amount.requestFocus();
      return;
    }
    if (stake > state.optDouble("balance", 0)) {
      toast("可用模拟余额不足");
      return;
    }
    hideKeyboard();
    boolean isUp = dir.equals("up");
    String market = symbol;
    int ttl = duration;
    double payout = payoutRate(market, ttl);
    long stakeCents = Math.round(stake * 100);
    long profitCents = (stakeCents * Math.round(payout * 1000) + 500) / 1000;
    new AlertDialog.Builder(this)
        .setTitle("确认模拟" + (isUp ? "买涨" : "买跌"))
        .setMessage(
            market
                + "  ·  "
                + termText(ttl)
                + "\n\n开仓数量　"
                + money(stake)
                + " USDT\n胜单盈余　"
                + money(profitCents / 100.0)
                + " USDT\n\n以提交后下一秒指数为准，到期按指数结算。")
        .setNegativeButton("取消", null)
        .setPositiveButton(
            "确认开仓",
            (dlg, w) -> {
              JSONObject payload =
                  obj(
                      "symbol",
                      market,
                      "direction",
                      dir,
                      "amount",
                      stake,
                      "duration_sec",
                      ttl,
                      "client_id",
                      UUID.randomUUID().toString());
              String key = "order_" + api.username();
              if (!local.edit().putString(key, payload.toString()).commit()) {
                toast("本机无法保存请求，请稍后重试");
                return;
              }
              submit(payload, key);
            })
        .show();
  }

  private void retryOrder() {
    String key = "order_" + api.username();
    try {
      JSONObject order = new JSONObject(local.getString(key, ""));
      new AlertDialog.Builder(this)
          .setTitle("核对上次模拟开仓")
          .setMessage(
              order.optString("symbol")
                  + "　"
                  + ("up".equals(order.optString("direction")) ? "买涨" : "买跌")
                  + "　"
                  + value(order, "amount")
                  + " USDT\n使用原请求编号查询或完成该笔订单。")
          .setNegativeButton("稍后", null)
          .setPositiveButton("核对并重试", (d, w) -> submit(order, key))
          .show();
    } catch (Exception e) {
      local.edit().remove(key).apply();
      toast("请求记录不可读");
    }
  }

  private void submit(JSONObject order, String key) {
    if (mutating) return;
    mutating = true;
    applyViews();
    int gen = epoch;
    writes.execute(
        () -> {
          try {
            JSONObject result = api.call("POST", "/api/orders", order);
            JSONObject accepted = result.getJSONObject("order");
            local.edit().remove(key).commit();
            ui.post(
                () -> {
                  if (!current(gen)) return;
                  mutating = false;
                  toast("已提交模拟订单 · " + statusLabel(accepted.optString("status")));
                  if (page == 0) show(0);
                  poll();
                });
          } catch (Exception e) {
            if (e instanceof ArcApi.Failure) {
              int status = ((ArcApi.Failure) e).status;
              if (status >= 400 && status < 500 && status != 401 && status != 408)
                local.edit().remove(key).commit();
            }
            ui.post(
                () -> {
                  if (!current(gen)) return;
                  mutating = false;
                  if (page == 0) show(0);
                  applyViews();
                  if (e instanceof ArcApi.Failure && ((ArcApi.Failure) e).status == 401) {
                    rejected(e);
                    return;
                  }
                  new AlertDialog.Builder(this)
                      .setTitle("订单提示")
                      .setMessage(error(e) + (local.contains(key) ? "\n可从模拟下单区域核对上次提交。" : ""))
                      .setPositiveButton("知道了", null)
                      .show();
                  poll();
                });
          }
        });
  }

  private void history() {
    LinearLayout report = u.col();
    report.setBackground(u.bg(DARK, 17, 0));
    u.pad(report, 16, 14, 16, 14);
    u.wide(pageBody, report);
    LinearLayout top = u.row();
    u.weight(top, u.txt("区间累计模拟盈亏", 14, 0xFFCFDCF7, true));
    u.add(top, u.txt("USDT", 12, MINT, true));
    u.wide(report, top);
    u.gap(report, 5);
    historyPnl = u.txt("—", 28, CARD, true);
    u.wide(report, historyPnl);
    u.gap(report, 12);
    LinearLayout stats = u.row();
    historyCount = metric(stats, "已结束");
    historyRate = metric(stats, "有效胜率");
    u.wide(report, stats);
    u.gap(report, 8);
    historyBreakdown = u.txt("正在同步统计…", 11, 0xFFC8D7FC, false);
    u.wide(report, historyBreakdown);
    u.gap(pageBody, 8);
    LinearLayout box = u.card(pageBody);
    LinearLayout header = u.row();
    u.weight(header, u.txt("历史委托", 18, INK, true));
    u.add(
        header,
        u.button(
            "刷新",
            BLUE,
            BLUE_LIGHT,
            () -> {
              if (!historyBusy) fetchHistory();
            }));
    u.wide(box, header);
    u.gap(box, 6);
    HorizontalScrollView filters = new HorizontalScrollView(this);
    filters.setHorizontalScrollBarEnabled(false);
    filterRow = u.row();
    filters.addView(filterRow);
    u.wide(box, filters);
    sourcePicker = u.button(historySource.label, BLUE, BLUE_LIGHT,
        () -> historySource.select(this, selected -> {
          historySource = selected;
          changeFilter(filter, chosenDate);
        }));
    u.wide(box, sourcePicker);
    renderFilters();
    u.gap(box, 8);
    historyCaption = u.txt("正在同步…", 13, MUTED, false);
    u.wide(box, historyCaption);
    historyBox = u.col();
    u.wide(box, historyBox);
    historyControls = u.row();
    u.wide(box, historyControls);
    fetchHistory();
  }

  private void renderFilters() {
    sourcePicker.setText(historySource.label + "  ▾");
    filterRow.removeAllViews();
    for (String key : new String[] {"全部", "今天", "昨天", "近30天", "指定日期"}) {
      String label =
          key.equals("指定日期") && chosenDate != null && key.equals(filter)
              ? chosenDate.toString()
              : key;
      u.add(
          filterRow,
          u.chip(
              label,
              key.equals(filter),
              () -> {
                if (key.equals("指定日期")) pickDate();
                else changeFilter(key, null);
              }));
      u.gap(filterRow, 5);
    }
  }

  private LocalDate today() {
    return Instant.ofEpochMilli(now()).atZone(BEIJING).toLocalDate();
  }

  private void pickDate() {
    LocalDate day = chosenDate == null ? today() : chosenDate;
    DatePickerDialog dialog =
        new DatePickerDialog(
            this,
            (picker, y, m, d) -> changeFilter("指定日期", LocalDate.of(y, m + 1, d)),
            day.getYear(),
            day.getMonthValue() - 1,
            day.getDayOfMonth());
    dialog.setTitle("选择开仓日期（北京时间）");
    dialog.show();
  }

  private void changeFilter(String tag, LocalDate day) {
    filter = tag;
    if (day != null) chosenDate = day;
    historyVersion++;
    historyBusy = false;
    historyPage = 1;
    historyBox.removeAllViews();
    historyControls.removeAllViews();
    historyCaption.setText("正在同步…");
    historyPnl.setText("—");
    historyRate.setText("—");
    historyCount.setText("—");
    historyBreakdown.setText("正在同步统计…");
    renderFilters();
    fetchHistory();
  }

  private String rangeQuery() {
    if (filter.equals("全部")) return "";
    LocalDate current = today(), first = current, last = current.plusDays(1);
    if (filter.equals("昨天")) {
      first = current.minusDays(1);
      last = current;
    } else if (filter.equals("近30天")) first = current.minusDays(29);
    else if (filter.equals("指定日期") && chosenDate != null) {
      first = chosenDate;
      last = chosenDate.plusDays(1);
    }
    return "&from="
        + first.atStartOfDay(BEIJING).toInstant().toEpochMilli()
        + "&to="
        + last.atStartOfDay(BEIJING).toInstant().toEpochMilli();
  }

  private void renderSummary(JSONObject s) {
    if (s == null) {
      historyPnl.setText("—");
      historyCount.setText("—");
      historyRate.setText("—");
      historyBreakdown.setText("服务端暂无区间统计");
      return;
    }
    double pnl = s.optDouble("pnl");
    historyPnl.setText((pnl > 0 ? "+" : "") + money(pnl));
    historyCount.setText(s.optInt("count") + " 笔");
    historyRate.setText(
        s.isNull("win_rate")
            ? "—"
            : String.format(Locale.US, "%.2f%%", s.optDouble("win_rate") * 100));
    historyBreakdown.setText(
        "胜 "
            + s.optInt("wins")
            + "　负 "
            + s.optInt("losses")
            + "　平 "
            + s.optInt("ties")
            + "　退 "
            + s.optInt("voids")
            + "　 ·　胜率仅计胜负");
  }

  private void fetchHistory() {
    if (!session || page != 1 || historyBusy) return;
    historyBusy = true;
    lastHistory = SystemClock.elapsedRealtime();
    int gen = epoch, version = historyVersion, p = historyPage;
    String url = "/api/orders?status=history&page=" + p + "&size=" + PAGE_SIZE + rangeQuery() + historySource.query();
    net.execute(
        () -> {
          try {
            JSONObject j = api.call("GET", url, null);
            ui.post(
                () -> {
                  if (!current(gen) || version != historyVersion || page != 1) return;
                  historyBusy = false;
                  histTotal = j.optInt("total");
                  int max = Math.max(1, (histTotal + PAGE_SIZE - 1) / PAGE_SIZE);
                  if (historyPage > max) {
                    historyPage = max;
                    fetchHistory();
                    return;
                  }
                  renderSummary(j.optJSONObject("summary"));
                  JSONArray items = j.optJSONArray("items");
                  historyBox.removeAllViews();
                  if (items != null)
                    for (int i = 0; i < items.length(); i++) {
                      JSONObject o = items.optJSONObject(i);
                      if (o != null) orderRow(historyBox, o, false);
                    }
                  if (items == null || items.length() == 0) {
                    TextView e = u.txt("该时段暂无已结束的模拟订单。", 14, MUTED, false);
                    u.pad(e, 0, 18, 0, 12);
                    u.wide(historyBox, e);
                  }
                  historyCaption.setText(
                      "按开仓时间 · 共 " + histTotal + " 笔 · " + historyPage + " / " + max + " 页");
                  historyControls.removeAllViews();
                  if (max > 1) {
                    TextView prev =
                        u.button(
                            "‹ 上一页",
                            BLUE,
                            BG,
                            () -> {
                              if (!historyBusy && historyPage > 1) {
                                historyPage--;
                                fetchHistory();
                              }
                            });
                    TextView next =
                        u.button(
                            "下一页 ›",
                            BLUE,
                            BG,
                            () -> {
                              if (!historyBusy && historyPage < max) {
                                historyPage++;
                                fetchHistory();
                              }
                            });
                    prev.setEnabled(historyPage > 1);
                    prev.setAlpha(historyPage > 1 ? 1f : .4f);
                    next.setEnabled(historyPage < max);
                    next.setAlpha(historyPage < max ? 1f : .4f);
                    u.weight(historyControls, prev);
                    u.gap(historyControls, 7);
                    u.weight(historyControls, next);
                  }
                });
          } catch (Exception e) {
            ui.post(
                () -> {
                  if (!current(gen) || version != historyVersion) return;
                  historyBusy = false;
                  historyCaption.setText(error(e));
                  rejected(e);
                });
          }
        });
  }

  private TextView metric(LinearLayout row, String title) {
    LinearLayout c = u.col();
    u.wide(c, u.txt(title, 11, 0xFFC8D7FC, false));
    u.gap(c, 6);
    TextView val = u.txt("—", 14, CARD, true);
    u.wide(c, val);
    u.weight(row, c);
    return val;
  }

  private TextView setting(LinearLayout card, String name, Runnable fn) {
    LinearLayout r = u.row();
    u.pad(r, 0, 14, 0, 14);
    u.weight(r, u.txt(name, 14, INK, true));
    TextView val = u.txt("—", 13, BLUE, true);
    u.add(r, val);
    u.wide(card, r);
    r.setOnClickListener(w -> fn.run());
    r.setFocusable(true);
    return val;
  }

  private void settings() {
    LinearLayout acct = u.col();
    acct.setBackground(u.bg(DARK, 17, 0));
    u.pad(acct, 16, 18, 16, 16);
    u.wide(pageBody, acct);
    LinearLayout title = u.row();
    u.weight(title, u.txt("可用模拟余额  /  USDT", 13, 0xFFCFDCF7, true));
    u.add(title, u.txt(api.username(), 13, MINT, true));
    u.wide(acct, title);
    u.gap(acct, 9);
    accountBalance = u.txt("—", 31, CARD, true);
    u.wide(acct, accountBalance);
    u.gap(acct, 17);
    LinearLayout metrics = u.row();
    lockedValue = metric(metrics, "冻结金额");
    equityValue = metric(metrics, "账户权益");
    pnlValue = metric(metrics, "累计模拟盈亏");
    u.wide(acct, metrics);
    u.gap(acct, 13);
    accountSubtitle = u.txt("同步中…", 11, 0xFFC8D7FC, false);
    u.wide(acct, accountSubtitle);
    u.gap(pageBody, 9);
    LinearLayout auto = u.card(pageBody);
    u.wide(auto, u.txt("24 小时信号策略", 17, INK, true));
    u.gap(auto, 5);
    u.wide(auto, u.txt("服务器全天监测 BTC 指数，按信号方向自动开仓。关闭应用后，已启用的策略继续运行。", 13, MUTED, false));
    u.gap(auto, 6);
    autoLabel = setting(auto, "自动开单", this::toggleAuto);
    u.line(auto);
    targetLabel = setting(auto, "每日开仓上限", this::targetDialog);
    u.line(auto);
    defaultLabel =
        setting(
            auto, "手动默认金额", () -> editNumber("手动默认金额（USDT）", "default_amount", 5, 2000, false));
    u.gap(pageBody, 9);
    LinearLayout account = u.card(pageBody);
    u.wide(account, u.txt("账户管理", 17, INK, true));
    TextView bal =
        setting(
            account,
            "设置可用模拟余额",
            () -> editNumber("可用模拟余额（USDT）", "balance", 0, 1_000_000_000, false));
    bal.setText("修改  ›");
    u.line(account);
    TextView rule =
        setting(
            account,
            "结算细则",
            () ->
                new AlertDialog.Builder(this)
                    .setTitle("事件合约结算")
                    .setMessage(
                        "使用对应 U"
                            + " 本位合约的公开指数价。下单后延迟一秒成交，到期按指数涨跌判胜负，平局退本金。系统按服务端留存的指数报价结算；遇到无法核实的报价，按模拟盘缺价政策退款。\n\n"
                            + "成交与到期时间以服务器为准，界面按北京时间显示。")
                    .setPositiveButton("完成", null)
                    .show());
    rule.setText("查看  ›");
    u.line(account);
    TextView security = setting(account, "修改登录密码", this::changePassword);
    security.setText("修改  ›");
    u.gap(pageBody, 9);
    u.wide(pageBody, u.button("退出登录", RED, CARD, this::logout));
  }

  private void toggleAuto() {
    if (!canEdit()) return;
    boolean on = state.optBoolean("auto_enabled");
    new AlertDialog.Builder(this)
        .setTitle(on ? "暂停自动开单？" : "启用自动开单？")
        .setMessage(on ? "后台将暂停新增仓位，已有仓位仍按原期限结算。"
            : "服务器将全天监测 BTC，出现交易信号时按每仓数量开仓。达到每日上限后，当天停止新增自动订单。")
        .setNegativeButton("取消", null)
        .setPositiveButton(on ? "暂停" : "启用", (d, w) -> save(obj("auto_enabled", !on)))
        .show();
  }

  private void targetDialog() {
    if (!canEdit()) return;
    new AlertDialog.Builder(this)
        .setTitle("每日开仓上限")
        .setItems(
            new String[] {"最多 22 笔 / 日", "最多 68 笔 / 日", "自定义 · 1 至 144 笔"},
            (d, index) -> {
              if (index < 2) save(obj("target_daily", index == 0 ? 22 : 68));
              else editNumber("每日开仓上限", "target_daily", 1, 144, true);
            })
        .setNegativeButton("取消", null)
        .show();
  }

  private boolean canEdit() {
    if (mutating || serverTime == 0 || disconnected) {
      toast(mutating ? "正在保存，请稍候" : "请先恢复账户连接");
      return false;
    }
    return true;
  }

  private void editNumber(String label, String key, double min, double max, boolean whole) {
    if (!canEdit()) return;
    EditText input = u.input(label, true);
    input.setSelectAllOnFocus(true);
    input.setText(compact(state.optDouble(key, min)));
    LinearLayout frame = u.col();
    u.pad(frame, 20, 10, 20, 0);
    u.wide(frame, input);
    if (key.equals("balance")) {
      u.gap(frame, 8);
      u.wide(frame, u.txt("修改会同步到所有设备，已冻结的模拟仓位单独保留。", 12, MUTED, false));
    }
    AlertDialog dlg =
        new AlertDialog.Builder(this)
            .setTitle(label)
            .setView(frame)
            .setNegativeButton("取消", null)
            .setPositiveButton("保存", null)
            .create();
    dlg.show();
    dlg.getButton(-1)
        .setOnClickListener(
            v -> {
              try {
                String raw = input.getText().toString().trim();
                if (!raw.matches(whole ? "[0-9]+" : "[0-9]+(\\.[0-9]{1,2})?"))
                  throw new NumberFormatException();
                double n = Double.parseDouble(raw);
                if (!Double.isFinite(n) || n < min || n > max) throw new NumberFormatException();
                JSONObject patch = whole ? obj(key, (int) n) : obj(key, n);
                dlg.dismiss();
                save(patch);
              } catch (NumberFormatException e) {
                input.setError(
                    "请输入 "
                        + compact(min)
                        + " 至 "
                        + compact(max)
                        + " "
                        + (whole ? "的整数" : "之间的金额，最多两位小数"));
              }
            });
  }

  private void save(JSONObject patch) {
    if (!canEdit()) return;
    mutating = true;
    int gen = epoch;
    writes.execute(
        () -> {
          try {
            JSONObject s = api.call("PATCH", "/api/settings", patch);
            ui.post(
                () -> {
                  if (!current(gen)) return;
                  mutating = false;
                  if (patch.has("default_amount")) {
                    cachedAmount = compact(patch.optDouble("default_amount"));
                    if (amount != null) amount.setText(cachedAmount);
                  }
                  applyState(s);
                  toast("设置已同步");
                  poll();
                });
          } catch (Exception e) {
            ui.post(
                () -> {
                  if (!current(gen)) return;
                  mutating = false;
                  toast(error(e));
                  rejected(e);
                  poll();
                });
          }
        });
  }

  private EditText passwordField(String label) {
    EditText v = u.input(label, false);
    v.setInputType(InputType.TYPE_CLASS_TEXT | InputType.TYPE_TEXT_VARIATION_PASSWORD);
    v.setTypeface(Typeface.DEFAULT);
    return v;
  }

  private void changePassword() {
    if (!canEdit()) return;
    LinearLayout form = u.col();
    u.pad(form, 20, 10, 20, 0);
    EditText old = passwordField("当前密码"),
        next = passwordField("新密码，6 至 128 位"),
        confirm = passwordField("再次输入新密码");
    u.wide(form, old);
    u.gap(form, 8);
    u.wide(form, next);
    u.gap(form, 8);
    u.wide(form, confirm);
    u.gap(form, 8);
    TextView feedback = u.txt("更新后，其他设备需要重新登录。", 12, MUTED, false);
    u.wide(form, feedback);
    AlertDialog dlg =
        new AlertDialog.Builder(this)
            .setTitle("修改登录密码")
            .setView(form)
            .setNegativeButton("取消", null)
            .setPositiveButton("更新", null)
            .create();
    dlg.show();
    dlg.getButton(-1)
        .setOnClickListener(
            v -> {
              String before = old.getText().toString(), after = next.getText().toString();
              if (before.isEmpty()) {
                old.setError("请输入当前密码");
                return;
              }
              if (after.length() < 6 || after.length() > 128) {
                next.setError("长度须为 6 至 128 位");
                return;
              }
              if (!after.equals(confirm.getText().toString())) {
                confirm.setError("两次新密码不同");
                return;
              }
              if (mutating) return;
              mutating = changingPassword = true;
              dlg.setCancelable(false);
              dlg.getButton(-1).setEnabled(false);
              dlg.getButton(-2).setEnabled(false);
              int gen = epoch;
              writes.execute(
                  () -> {
                    try {
                      JSONObject result =
                          api.call(
                              "POST",
                              "/api/password",
                              obj("old_password", before, "new_password", after));
                      api.remember(result.getString("token"), api.username());
                      ui.post(
                          () -> {
                            if (!current(gen)) return;
                            changingPassword = mutating = false;
                            dlg.dismiss();
                            enter();
                            show(2);
                            toast("密码已更新");
                          });
                    } catch (Exception e) {
                      ui.post(
                          () -> {
                            if (!current(gen)) return;
                            changingPassword = mutating = false;
                            dlg.setCancelable(true);
                            dlg.getButton(-1).setEnabled(true);
                            dlg.getButton(-2).setEnabled(true);
                            if (e instanceof ArcApi.Failure && ((ArcApi.Failure) e).status == 401) {
                              dlg.dismiss();
                              rejected(e);
                              return;
                            }
                            feedback.setTextColor(RED);
                            feedback.setText(error(e));
                          });
                    }
                  });
            });
  }

  private void logout() {
    new AlertDialog.Builder(this)
        .setTitle("退出当前设备？")
        .setMessage("其他已登录设备和服务端自动开单保持运行。")
        .setNegativeButton("取消", null)
        .setPositiveButton(
            "退出",
            (d, w) -> {
              if (mutating) {
                toast("请等当前请求完成");
                return;
              }
              mutating = true;
              int gen = epoch;
              writes.execute(
                  () -> {
                    try {
                      api.call("POST", "/api/logout", obj());
                    } catch (Exception ignored) {
                    } finally {
                      ui.post(
                          () -> {
                            if (!current(gen)) return;
                            api.forget();
                            loginError = "";
                            login();
                          });
                    }
                  });
            })
        .show();
  }
}
