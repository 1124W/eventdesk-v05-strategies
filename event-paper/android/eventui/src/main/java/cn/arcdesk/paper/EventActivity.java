package cn.arcdesk.paper;

import static cn.arcdesk.paper.Ui.*;

import android.app.Activity;
import android.app.AlertDialog;
import android.app.Dialog;
import android.content.Context;
import android.content.SharedPreferences;
import android.graphics.Canvas;
import android.graphics.Paint;
import android.graphics.Path;
import android.graphics.Typeface;
import android.graphics.drawable.ColorDrawable;
import android.graphics.drawable.GradientDrawable;
import android.os.Bundle;
import android.os.Handler;
import android.os.Looper;
import android.os.SystemClock;
import android.text.Editable;
import android.text.InputType;
import android.text.TextWatcher;
import android.view.Gravity;
import android.view.View;
import android.view.Window;
import android.view.WindowManager;
import android.view.animation.DecelerateInterpolator;
import android.view.inputmethod.InputMethodManager;
import android.widget.*;
import java.io.IOException;
import java.math.BigDecimal;
import java.math.RoundingMode;
import java.util.ArrayList;
import java.util.Locale;
import java.util.UUID;
import java.util.concurrent.ExecutorService;
import java.util.concurrent.Executors;
import org.json.JSONArray;
import org.json.JSONObject;

public final class EventActivity extends Activity {

  private final Handler ui = new Handler(Looper.getMainLooper());
  private final ExecutorService net = Executors.newFixedThreadPool(4),
      writes = Executors.newSingleThreadExecutor();
  private Ui u;
  private ArcApi api;
  private EventAux aux;
  private SharedPreferences local;
  private FrameLayout root;
  private LinearLayout shell, pageBody, nav, holdBox, coins, periods, indicatorRow, orderTabs;
  private TextView connection,
      onlinePill,
      price,
      marketAge,
      balance,
      termLabel,
      rateLabel,
      up,
      down,
      positionCount,
      markerNote,
      marketTitle;
  private EditText amount;
  private CandleView chart;
  private Dialog tradeSheet;
  private final ArrayList<TextView> countdowns = new ArrayList<>();
  private final java.util.HashMap<String, Double> priorPrice = new java.util.HashMap<>();
  private final java.util.HashMap<String, Integer> directionColor = new java.util.HashMap<>();
  private final java.util.HashMap<String, TextView> homePrices = new java.util.HashMap<>();
  private TextView homeBalance, homePositions, homeAuto;
  private JSONObject state = new JSONObject();
  private JSONArray bars = new JSONArray(),
      markerHistory = new JSONArray(),
      recentOrders = new JSONArray();
  private int epoch, marketVersion, page, duration = 1800;
  private long serverTime, receivedElapsed, lastChart, lastHistory;
  private boolean resumed,
      session,
      polling,
      chartBusy,
      mutating,
      changingPassword,
      disconnected,
      expandHold,
      timeLine,
      markersOn = true,
      markersLimited,
      markersUnavailable,
      showRecent,
      hideOthers,
      recentBusy;
  private String indicator = "MA",
      symbol = "BTCUSDT",
      interval = "M1",
      stateMessage = "",
      holdSignature = "",
      cachedAmount = "",
      loginError = "",
      markerRequest = "",
      markerDone = "",
      recentKey = "";
  private static final String[] SYMBOLS = {"BTCUSDT", "ETHUSDT"},
      TYPES = {"M1", "M1", "M3", "M5", "M15", "M30", "H1"},
      TYPE_TEXT = {"分时", "1分钟", "3分钟", "5分钟", "15分钟", "30分钟", "1小时"},
      INDICATORS = {"MA", "BOLL", "KDJ", "RSI", "WR"};
  private static final int[] DURATIONS = {60, 180, 300, 600, 900, 1800, 3600};
  private static final String ACCOUNT_UNIT_NOTE = "U 为账户记账单位，不支持充值或提现";
  private static final String AMOUNT_RANGE = "数量须为 5–2000 U，最多两位小数";
  private final Runnable heartbeat =
      new Runnable() {
        public void run() {
          if (!resumed || !session || isFinishing()) return;
          tick();
          if (!polling) poll();
          long clock = SystemClock.elapsedRealtime();
          if (page == 0 && !chartBusy && clock - lastChart > 6500) fetchChart();
          if (page == 1 && clock - lastHistory > 5500) {
            lastHistory = clock;
            aux.pollHistory();
          }
          if (page == 0 && showRecent) refreshRecent(false);
          ui.postDelayed(this, 1800);
        }
      };

  @Override
  public void onCreate(Bundle bundle) {
    super.onCreate(bundle);
    u = new Ui(this);
    aux = new EventAux(this);
    local = getSharedPreferences("event_ui", Context.MODE_PRIVATE);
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
    closeTradeSheet();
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
    stage.setBackgroundColor(CARD);
    root.addView(stage, -1, -1);
    ImageView icon = new ImageView(this);
    icon.setImageResource(R.drawable.ic_event);
    stage.addView(icon, u.d(74), u.d(74));
    u.gap(stage, 18);
    TextView title = u.txt("弧线事件", 28, INK, true);
    u.add(stage, title);
    u.gap(stage, 6);
    u.add(stage, u.txt("ARC EVENTS", 12, BLUE, true));
    icon.setAlpha(0f);
    icon.setScaleX(.78f);
    icon.setScaleY(.78f);
    icon.animate()
        .scaleX(1)
        .scaleY(1)
        .alpha(1)
        .setDuration(620)
        .setInterpolator(new DecelerateInterpolator())
        .start();
    title.setAlpha(0f);
    title.setTranslationY(u.d(9));
    title.animate().alpha(1).translationY(0).setStartDelay(120).setDuration(500).start();
  }

  private void login() {
    closeTradeSheet();
    session = false;
    epoch++;
    polling = chartBusy = recentBusy = mutating = changingPassword = false;
    amount = null;
    ui.removeCallbacks(heartbeat);
    aux.resetSession();
    markerHistory = new JSONArray();
    markerDone = markerRequest = "";
    markersLimited = markersUnavailable = false;
    root.removeAllViews();
    ScrollView scroll = new ScrollView(this);
    scroll.setFillViewport(true);
    root.addView(scroll, -1, -1);
    LinearLayout outer = u.col();
    scroll.addView(outer);
    u.pad(outer, 23, 32, 23, 24);
    outer.setGravity(Gravity.CENTER_VERTICAL);
    outer.setBackgroundColor(CARD);
    LinearLayout brand = u.row();
    ImageView icon = new ImageView(this);
    icon.setImageResource(R.drawable.ic_event);
    brand.addView(icon, u.d(48), u.d(48));
    u.gap(brand, 12);
    LinearLayout name = u.col();
    u.add(name, u.txt("弧线事件", 22, INK, true));
    u.gap(name, 4);
    u.add(name, u.txt("ARC EVENTS", 11, BLUE, true));
    u.add(brand, name);
    u.wide(outer, brand);
    u.gap(outer, 30);
    LinearLayout box = u.col();
    u.wide(outer, box);
    u.wide(box, u.txt("登录弧线账户", 23, INK, true));
    u.gap(box, 8);
    u.wide(box, u.txt("在不同设备上查看同一份持仓与订单。", 14, MUTED, false));
    u.gap(box, 23);
    u.wide(box, u.txt("用户名", 13, MUTED, true));
    u.gap(box, 7);
    EditText username = u.input("用户名", false);
    username.setText(api == null ? "admin" : api.username());
    u.wide(box, username);
    u.gap(box, 14);
    u.wide(box, u.txt("密码", 13, MUTED, true));
    u.gap(box, 7);
    EditText password = u.input("输入账户密码", false);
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
    TextView note = u.txt(ACCOUNT_UNIT_NOTE, 12, MUTED, false);
    note.setGravity(Gravity.CENTER);
    u.wide(outer, note);
  }

  private void enter() {
    epoch++;
    session = true;
    polling = chartBusy = recentBusy = mutating = false;
    state = new JSONObject();
    bars = new JSONArray();
    duration = 1800;
    lastChart = lastHistory = 0;
    cachedAmount = "";
    stateMessage = "正在同步账户…";
    serverTime = 0;
    disconnected = false;
    showRecent = false;
    recentOrders = new JSONArray();
    recentKey = "";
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

  static String clean(String message) {
    if (message == null) return "";
    return message
        .replace("模拟币", "记账 U")
        .replace("模拟余额", "余额（U）")
        .replace("模拟金额", "金额（U）")
        .replace("虚拟资金", "账户记账金额")
        .replace("模拟", "")
        .replace("虚拟", "")
        .replace("演练", "")
        .replace("退款", "退回账户")
        .replace("积分", "记账 U")
        .replace("USDT余额", "余额（U）");
  }

  private static String error(Exception e) {
    if (e instanceof ArcApi.Failure) return clean(e.getMessage());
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
    double previousRate = payoutRate(symbol);
    state = s;
    if (page == 0 && coins != null && previousRate != payoutRate(symbol)) {
      coinTabs();
      refreshTradeLabels();
    }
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
    closeTradeSheet();
    if (page == 0 && amount != null) cachedAmount = amount.getText().toString();
    aux.leave();
    page = item;
    marketVersion++;
    chartBusy = false;
    markerRequest = "";
    holdSignature = "";
    amount = null;
    chart = null;
    markerNote = null;
    countdowns.clear();
    homePrices.clear();
    holdBox = null;
    root.removeAllViews();
    shell = u.col();
    shell.setBackgroundColor(CARD);
    root.addView(shell, -1, -1);
    LinearLayout bar = u.row();
    u.pad(bar, 14, 6, 14, 6);
    bar.setMinimumHeight(u.d(44));
    if (page == 0 || page == 3) {
      ImageView logo = new ImageView(this);
      logo.setImageResource(R.drawable.ic_event);
      bar.addView(logo, u.d(24), u.d(24));
      u.gap(bar, 7);
      u.add(bar, u.txt("弧线事件", 15, INK, true));
    } else {
      TextView back = u.txt("‹", 28, INK, false);
      back.setContentDescription("返回事件合约");
      u.pad(back, 4, 0, 11, 0);
      back.setOnClickListener(v -> show(0));
      u.add(bar, back);
    }
    String title = page == 0 ? "事件合约" : page == 1 ? "事件合约历史记录" : page == 2 ? "我的账户" : "首页";
    TextView center = u.txt(title, page == 1 ? 17 : 15, INK, true);
    center.setGravity(Gravity.CENTER);
    u.weight(bar, center);
    onlinePill = u.txt("同步中", 11, MUTED, false);
    u.add(bar, onlinePill);
    u.wide(shell, bar);
    u.line(shell);
    connection = u.txt("", 12, AMBER, false);
    connection.setBackgroundColor(0xFFFFF4DE);
    u.pad(connection, 14, 6, 14, 6);
    connection.setOnClickListener(v -> poll());
    u.wide(shell, connection);
    ScrollView scroll = new ScrollView(this);
    scroll.setFillViewport(false);
    scroll.setVerticalScrollBarEnabled(false);
    shell.addView(scroll, new LinearLayout.LayoutParams(-1, 0, 1));
    pageBody = u.col();
    pageBody.setBackgroundColor(CARD);
    pageBody.setFocusableInTouchMode(true);
    scroll.addView(pageBody);
    pageBody.requestFocus();
    u.line(shell);
    nav = u.row();
    u.pad(nav, 0, 3, 0, 3);
    u.wide(shell, nav);
    int[] targets = {3, 0, 1, 2};
    String[] labels = {"首页", "事件", "记录", "账户"};
    for (int i = 0; i < targets.length; i++) {
      int dest = targets[i];
      boolean selected = dest == page;
      LinearLayout tab = u.col();
      tab.setGravity(Gravity.CENTER);
      tab.setMinimumHeight(u.d(43));
      tab.setContentDescription(labels[i] + (selected ? "，已选" : ""));
      NavIcon icon = new NavIcon(this, i, selected);
      tab.addView(icon, u.d(20), u.d(20));
      u.gap(tab, 2);
      u.add(tab, u.txt(labels[i], 10, selected ? INK : MUTED, selected));
      u.clickable(
          tab,
          CARD,
          0,
          0,
          () -> {
            if (page != dest) {
              hideKeyboard();
              show(dest);
            }
          });
      u.weight(nav, tab);
    }
    if (item == 0) eventPage();
    else if (item == 1) {
      lastHistory = SystemClock.elapsedRealtime();
      aux.buildHistory(pageBody);
    } else if (item == 2) {
      aux.buildAccount(pageBody);
    } else buildHome();
    applyViews();
  }

  private void eventPage() {
    LinearLayout strip = u.col();
    u.pad(strip, 13, 9, 0, 8);
    u.wide(pageBody, strip);
    HorizontalScrollView scrollCoins = new HorizontalScrollView(this);
    scrollCoins.setHorizontalScrollBarEnabled(false);
    coins = u.row();
    scrollCoins.addView(coins);
    u.wide(strip, scrollCoins);
    coinTabs();
    LinearLayout market = u.col();
    u.wide(pageBody, market);
    LinearLayout header = u.row();
    u.pad(header, 14, 0, 14, 0);
    header.setMinimumHeight(u.d(40));
    marketTitle = u.txt(symbol + "  ▾", 21, INK, true);
    marketTitle.setSingleLine();
    u.clickable(marketTitle, CARD, 0, 0, this::chooseSymbol);
    u.weight(header, marketTitle);
    price = u.txt("—", 21, INK, true);
    price.setSingleLine();
    price.setGravity(Gravity.END | Gravity.CENTER_VERTICAL);
    u.add(header, price);
    u.wide(market, header);
    LinearLayout meta = u.row();
    u.pad(meta, 14, 0, 14, 6);
    u.weight(meta, u.txt("指数行情", 11, MUTED, false));
    marketAge = u.txt("USDT", 10, MUTED, false);
    u.add(meta, marketAge);
    u.wide(market, meta);
    u.line(market);
    LinearLayout toolbar = u.row();
    u.pad(toolbar, 5, 0, 4, 0);
    HorizontalScrollView periodScroll = new HorizontalScrollView(this);
    periodScroll.setHorizontalScrollBarEnabled(false);
    periodScroll.setFillViewport(true);
    periods = u.row();
    periodScroll.addView(periods);
    u.weight(toolbar, periodScroll);
    ChartSettingsIcon settings = new ChartSettingsIcon(this);
    settings.setContentDescription("图表设置");
    u.clickable(settings, CARD, 8, 0, this::chartSettings);
    toolbar.addView(settings, u.d(40), u.d(42));
    u.wide(market, toolbar);
    periodTabs();
    u.line(market);
    chart = new CandleView(this);
    int available = getResources().getConfiguration().screenHeightDp;
    int chartHeight = available < 640 ? 160 : available < 760 ? 184 : 214;
    market.addView(chart, new LinearLayout.LayoutParams(-1, u.d(chartHeight)));
    chart.data(bars);
    if (bars.length() == 0) chart.clear("正在获取指数 K 线…");
    indicatorRow = u.row();
    u.pad(indicatorRow, 7, 0, 6, 0);
    u.wide(market, indicatorRow);
    indicatorControls();
    markerNote = u.txt("", 10, MUTED, false);
    u.pad(markerNote, 14, 1, 12, 4);
    u.wide(market, markerNote);
    paintMarks();
    fetchChart();
    separator(pageBody);
    LinearLayout ticket = u.col();
    u.pad(ticket, 14, 11, 14, 12);
    u.wide(pageBody, ticket);
    LinearLayout labels = u.row();
    u.weight(labels, u.txt("时间", 12, MUTED, false));
    u.gap(labels, 10);
    labels.addView(u.txt("数量（U）", 12, MUTED, false), new LinearLayout.LayoutParams(0, -2, 2.35f));
    u.wide(ticket, labels);
    u.gap(ticket, 4);
    LinearLayout inputs = u.row();
    termLabel = u.button(termText(duration) + "  ▾", INK, 0xFFF3F4F4, this::chooseDuration);
    termLabel.setSingleLine();
    termLabel.setContentDescription("选择合约期限，当前" + termText(duration));
    u.weight(inputs, termLabel);
    u.gap(inputs, 10);
    LinearLayout amountControls = u.row();
    amountControls.setBackground(u.bg(0xFFF3F4F4, 10, 0));
    u.pad(amountControls, 0, 0, 5, 0);
    amount = u.input("每仓数量", true);
    amount.setBackgroundColor(android.graphics.Color.TRANSPARENT);
    u.pad(amount, 9, 4, 0, 4);
    amount.setMinHeight(u.d(44));
    amount.setText(
        cachedAmount.isEmpty() ? compact(state.optDouble("default_amount", 250)) : cachedAmount);
    u.weight(amountControls, amount);
    for (boolean half : new boolean[] {true, false}) {
      TextView adjust = u.txt(half ? "1/2" : "2x", 13, INK, true);
      adjust.setGravity(Gravity.CENTER);
      adjust.setContentDescription(half ? "数量减半" : "数量加倍");
      u.clickable(adjust, CARD, 5, 0, () -> adjustAmount(half));
      u.gap(amountControls, 4);
      amountControls.addView(adjust, u.d(36), u.d(34));
    }
    inputs.addView(amountControls, new LinearLayout.LayoutParams(0, -2, 2.35f));
    u.wide(ticket, inputs);
    u.gap(ticket, 7);
    LinearLayout account = u.row();
    u.weight(account, u.txt("可用", 12, MUTED, false));
    balance = u.txt("— U", 13, INK, true);
    u.add(account, balance);
    u.wide(ticket, account);
    u.gap(ticket, 4);
    LinearLayout payout = u.row();
    u.weight(payout, u.txt("买涨 / 买跌奖金", 12, MUTED, false));
    rateLabel = u.txt("— / —", 12, INK, false);
    u.add(payout, rateLabel);
    u.wide(ticket, payout);
    amount.addTextChangedListener(new TextWatcher() {
      @Override public void beforeTextChanged(CharSequence s, int start, int count, int after) {}
      @Override public void onTextChanged(CharSequence s, int start, int before, int count) {
        refreshBonus();
      }
      @Override public void afterTextChanged(Editable s) {}
    });
    refreshBonus();
    u.gap(ticket, 9);
    LinearLayout actions = u.row();
    up = tradeAction(actions, true);
    u.gap(actions, 9);
    down = tradeAction(actions, false);
    u.wide(ticket, actions);
    if (!local.getString("order_" + api.username(), "").isEmpty()) {
      u.gap(ticket, 5);
      u.wide(ticket, u.button("核对上次提交", BLUE, BLUE_LIGHT, this::retryOrder));
    }
    separator(pageBody);
    LinearLayout hold = u.col();
    u.pad(hold, 14, 2, 14, 8);
    u.wide(pageBody, hold);
    orderTabs = u.row();
    u.wide(hold, orderTabs);
    holdBox = u.col();
    u.wide(hold, holdBox);
    paintOrderTabs();
    if (showRecent) refreshRecent(true);
  }

  private void separator(LinearLayout parent) {
    View line = new View(this);
    line.setBackgroundColor(0xFFF5F6F6);
    parent.addView(line, new LinearLayout.LayoutParams(-1, u.d(5)));
  }

  private TextView tradeAction(LinearLayout row, boolean bull) {
    TextView action = u.txt("", 15, CARD, true);
    action.setGravity(Gravity.CENTER);
    action.setMinHeight(u.d(49));
    setTradeActionText(action, bull);
    u.clickable(action, bull ? GREEN : RED, 8, 0, () -> confirm(bull ? "up" : "down"));
    u.weight(row, action);
    return action;
  }

  private double payoutRate(String market) {
    JSONObject rates = state.optJSONObject("payout_rates");
    double fallback = market.equals("BTCUSDT") ? .853 : .85;
    if (duration == 600) fallback = .80;
    if (duration == 1800) fallback = .85;
    return rates == null ? fallback : rates.optDouble(String.valueOf(duration), fallback);
  }

  private String payoutText(String market) {
    return String.format(Locale.US, "%.1f%%", payoutRate(market) * 100);
  }

  private BigDecimal orderAmount() {
    String raw = amount.getText().toString().trim();
    if (!raw.matches("[0-9]{1,7}(\\.[0-9]{1,2})?")) return null;
    BigDecimal stake = new BigDecimal(raw);
    return stake.compareTo(BigDecimal.valueOf(5)) >= 0 && stake.compareTo(BigDecimal.valueOf(2000)) <= 0
        ? stake : null;
  }

  private BigDecimal winBonus(String market, BigDecimal stake) {
    return stake.multiply(BigDecimal.valueOf(payoutRate(market))).setScale(2, RoundingMode.HALF_UP);
  }

  private void refreshBonus() {
    if (amount == null || rateLabel == null) return;
    BigDecimal stake = orderAmount();
    if (stake == null) {
      rateLabel.setText("— / —");
      return;
    }
    String formatted = String.format(Locale.US, "%,.2f", winBonus(symbol, stake));
    rateLabel.setText(formatted + " / " + formatted + " U");
  }

  private void adjustAmount(boolean half) {
    BigDecimal stake = orderAmount();
    if (stake == null) {
      amount.setError(AMOUNT_RANGE);
      amount.requestFocus();
      return;
    }
    BigDecimal factor = BigDecimal.valueOf(half ? .5 : 2);
    BigDecimal next = stake.multiply(factor).setScale(2, RoundingMode.HALF_UP)
        .max(BigDecimal.valueOf(5)).min(BigDecimal.valueOf(2000));
    amount.setText(next.stripTrailingZeros().toPlainString());
    amount.setSelection(amount.length());
  }

  private void setTradeActionText(TextView action, boolean bull) {
    String title = bull ? "↗  买涨" : "↘  买跌";
    android.text.SpannableString s =
        new android.text.SpannableString(title + "\n支付率 " + payoutText(symbol));
    s.setSpan(
        new android.text.style.RelativeSizeSpan(.72f),
        title.length() + 1,
        s.length(),
        android.text.Spanned.SPAN_EXCLUSIVE_EXCLUSIVE);
    action.setText(s);
  }

  private void chooseSymbol() {
    new AlertDialog.Builder(this)
        .setTitle("选择品种")
        .setItems(SYMBOLS, (d, i) -> selectMarket(SYMBOLS[i]))
        .setNegativeButton("取消", null)
        .show();
  }

  private void selectMarket(String selected) {
    if (symbol.equals(selected)) return;
    symbol = selected;
    newMarket();
    coinTabs();
    holdSignature = "";
    recentKey = "";
    if (showRecent) refreshRecent(true);
    refreshTradeLabels();
    renderPositions();
  }

  private void refreshTradeLabels() {
    if (up == null || down == null) return;
    setTradeActionText(up, true);
    setTradeActionText(down, false);
    refreshBonus();
  }

  private void paintOrderTabs() {
    if (orderTabs == null) return;
    orderTabs.removeAllViews();
    for (boolean ended : new boolean[] {false, true}) {
      LinearLayout cell = u.col();
      cell.setGravity(Gravity.CENTER);
      TextView v =
          u.txt(ended ? "已平仓" : "当前持仓", 14, showRecent == ended ? INK : MUTED, showRecent == ended);
      u.pad(v, 2, 11, 2, 8);
      u.add(cell, v);
      View rule = new View(this);
      rule.setBackgroundColor(showRecent == ended ? INK : CARD);
      cell.addView(rule, u.d(22), u.d(2));
      u.add(orderTabs, cell);
      u.gap(orderTabs, 14);
      cell.setOnClickListener(
          x -> {
            showRecent = ended;
            holdSignature = "";
            paintOrderTabs();
            renderPositions();
            if (ended) refreshRecent(true);
          });
    }
    u.weight(orderTabs, u.txt("", 11, MUTED, false));
    TextView filter = u.txt(hideOthers ? "仅当前 ✓" : "全部品种", 11, MUTED, false);
    u.pad(filter, 3, 8, 4, 8);
    u.add(orderTabs, filter);
    filter.setOnClickListener(
        v -> {
          hideOthers = !hideOthers;
          paintOrderTabs();
          holdSignature = "";
          renderPositions();
          if (showRecent) refreshRecent(true);
        });
    NavIcon hist = new NavIcon(this, 2, false);
    hist.setContentDescription("事件合约历史记录");
    orderTabs.addView(hist, u.d(28), u.d(31));
    hist.setOnClickListener(v -> show(1));
  }

  private void refreshRecent(boolean force) {
    if (!showRecent || page != 0 || recentBusy) return;
    String key = state.optInt("history_count") + ":" + (hideOthers ? symbol : "*");
    if (!force && key.equals(recentKey)) return;
    int gen = epoch, version = marketVersion;
    String path =
        "/api/orders?status=history&page=1&size=6" + (hideOthers ? "&symbol=" + symbol : "");
    recentBusy = true;
    net.execute(
        () -> {
          try {
            JSONArray rows = api.call("GET", path, null).getJSONArray("items");
            ui.post(
                () -> {
                  if (!current(gen)) return;
                  recentBusy = false;
                  if (page != 0 || version != marketVersion) return;
                  recentKey = key;
                  recentOrders = rows;
                  holdSignature = "";
                  renderPositions();
                });
          } catch (Exception e) {
            ui.post(
                () -> {
                  if (!current(gen)) return;
                  recentBusy = false;
                  if (page == 0 && showRecent) {
                    recentKey = "";
                    holdSignature = "";
                    renderPositions();
                  }
                  rejected(e);
                });
          }
        });
  }

  private void coinTabs() {
    coins.removeAllViews();
    for (String s : SYMBOLS) {
      boolean chosen = s.equals(symbol);
      LinearLayout tile = u.row();
      u.pad(tile, 10, 4, 10, 4);
      if (s.equals("ETHUSDT")) {
        tile.addView(new EtherIcon(this), u.d(22), u.d(22));
      } else {
        TextView badge = u.txt("₿", 14, CARD, true);
        badge.setGravity(Gravity.CENTER);
        badge.setBackground(u.bg(0xFFF39B35, 16, 0));
        tile.addView(badge, u.d(22), u.d(22));
      }
      u.gap(tile, 7);
      LinearLayout details = u.col();
      u.add(details, u.txt(s, 13, INK, true));
      u.gap(details, 2);
      u.add(details, u.txt(payoutText(s) + " 支付率", 11, GREEN, false));
      u.add(tile, details);
      u.clickable(
          tile, chosen ? 0xFFF4FADD : CARD, 9, chosen ? 0xFFB3DA44 : LINE, () -> selectMarket(s));
      tile.setMinimumWidth(u.d(116));
      tile.setMinimumHeight(u.d(44));
      tile.setContentDescription(s + " 支付率 " + payoutText(s) + (chosen ? "，已选" : ""));
      u.add(coins, tile);
      u.gap(coins, 8);
    }
  }

  private void periodTabs() {
    periods.removeAllViews();
    for (int i = 0; i < TYPES.length; i++) {
      String type = TYPES[i];
      boolean lineTab = i == 0;
      boolean selected = type.equals(interval) && lineTab == timeLine;
      TextView b = u.txt(TYPE_TEXT[i], 12, selected ? INK : MUTED, selected);
      b.setSingleLine();
      b.setGravity(Gravity.CENTER);
      b.setMinHeight(u.d(42));
      u.pad(b, 4, 0, 4, 0);
      b.setContentDescription(TYPE_TEXT[i] + (selected ? "，已选" : ""));
      u.clickable(
          b,
          CARD,
          0,
          0,
          () -> {
            if (lineTab == timeLine && interval.equals(type)) return;
            boolean loadBars = !interval.equals(type);
            timeLine = lineTab;
            interval = type;
            if (loadBars) newMarket();
            periodTabs();
            indicatorControls();
            paintMarks();
          });
      periods.addView(b, new LinearLayout.LayoutParams(-2, -2, 1));
    }
  }

  private void indicatorControls() {
    indicatorRow.removeAllViews();
    indicatorRow.setVisibility(timeLine ? View.GONE : View.VISIBLE);
    if (timeLine) return;
    for (String i : INDICATORS) {
      boolean selected = i.equals(indicator);
      TextView b = u.txt(i, 11, selected ? INK : MUTED, selected);
      b.setGravity(Gravity.CENTER);
      b.setMinHeight(u.d(31));
      u.clickable(
          b,
          CARD,
          0,
          0,
          () -> {
            indicator = i.equals(indicator) ? "NONE" : i;
            local.edit().putString("indicator", indicator).apply();
            indicatorControls();
            paintMarks();
          });
      u.weight(indicatorRow, b);
    }
  }

  private void chartSettings() {
    LinearLayout content = u.col();
    u.pad(content, 20, 10, 20, 4);
    u.wide(content, u.txt(timeLine ? "K 线指标（切回 K 线后显示）" : "K 线指标", 13, MUTED, true));
    RadioGroup choices = new RadioGroup(this);
    for (String mode : new String[] {"NONE", "MA", "BOLL", "KDJ", "RSI", "WR"}) {
      RadioButton button = new RadioButton(this);
      button.setId(View.generateViewId());
      button.setTag(mode);
      button.setText(mode.equals("NONE") ? "不显示指标" : mode);
      button.setMinHeight(u.d(40));
      choices.addView(button);
      if (mode.equals(indicator)) choices.check(button.getId());
    }
    u.wide(content, choices);
    u.line(content);
    CheckBox marks = new CheckBox(this);
    marks.setText("显示持仓和结算标记");
    marks.setChecked(markersOn);
    marks.setMinHeight(u.d(48));
    u.wide(content, marks);
    ScrollView scroll = new ScrollView(this);
    scroll.addView(content);
    new AlertDialog.Builder(this)
        .setTitle("图表设置")
        .setView(scroll)
        .setNegativeButton("取消", null)
        .setPositiveButton("应用", (d, which) -> {
          View checked = choices.findViewById(choices.getCheckedRadioButtonId());
          if (checked != null) indicator = (String) checked.getTag();
          markersOn = marks.isChecked();
          local.edit().putString("indicator", indicator).putBoolean("marks", markersOn).apply();
          indicatorControls();
          paintMarks();
          fetchMarkers();
        })
        .show();
  }

  private void paintMarks() {
    if (chart == null || page != 0) return;
    chart.setTimeLine(timeLine);
    chart.configure(symbol, interval, indicator, markersOn);
    chart.markers(state.optJSONArray("positions"), markerHistory, markersLimited);
    if (markerNote != null) {
      markerNote.setVisibility(markersOn || timeLine ? View.VISIBLE : View.GONE);
      String suffix = markersUnavailable ? " · 结算标记暂不可用" : markersLimited ? " · 区间近200笔" : "";
      String modeNote = timeLine ? "分时线取每分钟收盘价（北京时间）" : "";
      String orderNote = markersOn ? "虚线：持仓开仓价   结算点：绿胜 / 红负 / 灰平" + suffix : "";
      markerNote.setText(timeLine && markersOn ? modeNote + "\n" + orderNote : modeNote + orderNote);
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
    if (marketTitle != null) marketTitle.setText(symbol + "  ▾");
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
    LinearLayout sheet = newTradeSheet("选择时间", "取消选择期限");
    for (int seconds : DURATIONS) {
      boolean selected = seconds == duration;
      LinearLayout choice = u.row();
      choice.setMinimumHeight(u.d(46));
      u.pad(choice, 12, 2, 12, 2);
      u.weight(choice, u.txt(termText(seconds), 15, selected ? BLUE : INK, selected));
      if (selected) u.add(choice, u.txt("✓", 17, BLUE, true));
      choice.setSelected(selected);
      choice.setContentDescription(termText(seconds) + (selected ? "，当前期限" : "，选择期限"));
      u.clickable(choice, selected ? BLUE_LIGHT : CARD, 8, 0, () -> {
        duration = seconds;
        termLabel.setText(termText(seconds) + "  ▾");
        termLabel.setContentDescription("选择合约期限，当前" + termText(seconds));
        coinTabs();
        refreshTradeLabels();
        closeTradeSheet();
      });
      u.wide(sheet, choice);
    }
    showTradeSheet();
  }

  private void closeTradeSheet() {
    if (tradeSheet != null) tradeSheet.dismiss();
    tradeSheet = null;
  }

  private LinearLayout newTradeSheet(String title, String cancelDescription) {
    hideKeyboard();
    closeTradeSheet();
    Dialog dialog = new Dialog(this, android.R.style.Theme_Material_Light_Dialog_NoActionBar);
    tradeSheet = dialog;
    dialog.setTitle(title);
    dialog.setCanceledOnTouchOutside(true);
    dialog.setOnDismissListener(d -> {
      if (tradeSheet == dialog) tradeSheet = null;
    });
    int radius = u.d(18);
    GradientDrawable surface = u.bg(CARD, 0, 0);
    surface.setCornerRadii(new float[] {radius, radius, radius, radius, 0, 0, 0, 0});
    ScrollView scroll = new ScrollView(this) {
      @Override protected void onMeasure(int widthSpec, int heightSpec) {
        int maxHeight = Math.max(1, root.getHeight() - root.getPaddingTop() - root.getPaddingBottom());
        if (MeasureSpec.getMode(heightSpec) != MeasureSpec.UNSPECIFIED)
          maxHeight = Math.min(maxHeight, MeasureSpec.getSize(heightSpec));
        super.onMeasure(widthSpec, MeasureSpec.makeMeasureSpec(maxHeight, MeasureSpec.AT_MOST));
      }
    };
    scroll.setBackground(surface);
    scroll.setClipToOutline(true);
    scroll.setOnApplyWindowInsetsListener((view, insets) -> {
      view.setPadding(insets.getSystemWindowInsetLeft(), 0,
          insets.getSystemWindowInsetRight(), insets.getSystemWindowInsetBottom());
      return insets;
    });
    LinearLayout sheet = u.col();
    u.pad(sheet, 18, 5, 18, 14);
    scroll.addView(sheet);
    LinearLayout heading = u.row();
    u.weight(heading, u.txt(title, 19, INK, true));
    TextView cancel = u.txt("取消", 14, MUTED, false);
    cancel.setMinHeight(u.d(48));
    u.pad(cancel, 12, 0, 2, 0);
    cancel.setContentDescription(cancelDescription);
    u.clickable(cancel, CARD, 8, 0, this::closeTradeSheet);
    u.add(heading, cancel);
    u.wide(sheet, heading);
    u.line(sheet);
    u.gap(sheet, 6);
    dialog.setContentView(scroll);
    Window window = dialog.getWindow();
    window.setBackgroundDrawable(new ColorDrawable(android.graphics.Color.TRANSPARENT));
    window.setGravity(Gravity.BOTTOM | Gravity.CENTER_HORIZONTAL);
    window.addFlags(WindowManager.LayoutParams.FLAG_DIM_BEHIND);
    window.setDimAmount(.40f);
    return sheet;
  }

  private void showTradeSheet() {
    Dialog dialog = tradeSheet;
    dialog.show();
    int availableWidth = root.getWidth() - root.getPaddingLeft() - root.getPaddingRight();
    dialog.getWindow().setLayout(Math.min(availableWidth, u.d(520)),
        WindowManager.LayoutParams.WRAP_CONTENT);
    dialog.getWindow().getDecorView().requestApplyInsets();
  }

  private void sheetField(LinearLayout sheet, String label, String value, int color) {
    LinearLayout row = u.row();
    row.setMinimumHeight(u.d(36));
    u.weight(row, u.txt(label, 14, MUTED, false));
    TextView reading = u.txt(value, 15, color, true);
    reading.setGravity(Gravity.END | Gravity.CENTER_VERTICAL);
    u.add(row, reading);
    u.wide(sheet, row);
  }

  private JSONObject quote() {
    JSONObject qs = state.optJSONObject("quotes");
    return qs == null ? null : qs.optJSONObject(symbol);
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
    String msg = disconnected ? stateMessage : serverTime <= 0 ? "正在同步账户…" : "";
    if (msg.isEmpty() && page == 0 && !fresh()) msg = "指数报价待更新，暂停新单";
    connection.setText(msg);
    connection.setVisibility(msg.isEmpty() ? View.GONE : View.VISIBLE);
    onlinePill.setText(disconnected ? "离线" : serverTime <= 0 ? "同步中" : "已同步");
    onlinePill.setTextColor(disconnected ? AMBER : MUTED);
    JSONObject quotes = state.optJSONObject("quotes");
    if (quotes != null) {
      for (String s : new String[] {"BTCUSDT", "ETHUSDT"}) {
        JSONObject q = quotes.optJSONObject(s);
        if (q != null && !q.isNull("price")) {
          double v = q.optDouble("price");
          Double previous = priorPrice.put(s, v);
          if (previous != null && previous.doubleValue() != v)
            directionColor.put(s, v > previous ? GREEN : RED);
        }
      }
    }
    if (page == 0 && price != null) {
      JSONObject q = quote();
      price.setText(q == null ? "—" : CandleView.price(q.optDouble("price")));
      price.setTextColor(directionColor.containsKey(symbol) ? directionColor.get(symbol) : INK);
      marketAge.setText(
          q == null || q.isNull("time")
              ? "USDT"
              : "USDT · " + CandleView.time(q.optLong("time"), "HH:mm:ss"));
      balance.setText(value(state, "balance") + " U");
      boolean enabled = fresh() && !mutating && serverTime > 0;
      up.setEnabled(enabled);
      down.setEnabled(enabled);
      up.setAlpha(enabled ? 1f : .55f);
      down.setAlpha(enabled ? 1f : .55f);
      renderPositions();
      paintMarks();
    } else if (page == 1 || page == 2) aux.refresh(state);
    else if (page == 3) {
      homeBalance.setText(value(state, "balance") + " U");
      JSONArray held = state.optJSONArray("positions");
      homePositions.setText((held == null ? 0 : held.length()) + " 笔持仓");
      homeAuto.setText(EventAux.modeSummary(state));
      for (String s : new String[] {"BTCUSDT", "ETHUSDT"}) {
        JSONObject q = quotes == null ? null : quotes.optJSONObject(s);
        TextView p = homePrices.get(s);
        if (p != null) {
          p.setText(q == null ? "—" : CandleView.price(q.optDouble("price")));
          p.setTextColor(directionColor.containsKey(s) ? directionColor.get(s) : INK);
        }
      }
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
    JSONArray source = showRecent ? recentOrders : state.optJSONArray("positions");
    if (source == null) source = new JSONArray();
    String signature =
        source.toString()
            + showRecent
            + expandHold
            + hideOthers
            + symbol
            + (serverTime > 0)
            + recentKey
            + recentBusy;
    if (signature.equals(holdSignature)) return;
    holdSignature = signature;
    holdBox.removeAllViews();
    countdowns.clear();
    int shown = 0, found = 0;
    for (int i = 0; i < source.length(); i++) {
      JSONObject o = source.optJSONObject(i);
      if (o == null || (hideOthers && !symbol.equals(o.optString("symbol")))) continue;
      found++;
      if (expandHold || shown < 12) {
        orderRow(holdBox, o, !showRecent);
        shown++;
      }
    }
    if (found == 0) {
      String msg =
          serverTime <= 0
              ? "正在同步…"
              : showRecent && recentBusy
                  ? "正在读取记录…"
                  : showRecent && recentKey.isEmpty()
                      ? "暂未取得记录，点此重试"
                      : showRecent ? "暂无已平仓记录" : "暂无当前持仓";
      TextView empty = u.txt(msg, 13, MUTED, false);
      empty.setGravity(Gravity.CENTER);
      u.pad(empty, 0, 18, 0, 18);
      u.wide(holdBox, empty);
      if (showRecent) empty.setOnClickListener(v -> refreshRecent(true));
    }
    if (shown < found) {
      u.wide(
          holdBox,
          u.button(
              "展开其余 " + (found - shown) + " 笔",
              BLUE,
              CARD,
              () -> {
                expandHold = true;
                renderPositions();
              }));
    }
    if (showRecent && found > 0) u.wide(holdBox, u.button("查看全部历史记录 ›", BLUE, CARD, () -> show(1)));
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
        return "平局退回本金";
      case "void":
        return "撤销退回本金";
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
    String status = o.optString("status"), src = EventAux.origin(o);
    LinearLayout head = u.row();
    u.weight(head, u.txt(o.optString("symbol").replace("USDT", " / USDT"), 15, INK, true));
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
                + (EventAux.isReplay(o) ? " 回放" : " 提交") + "　 ·　入场" + EventAux.quoteType(o) + " "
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
    String reason = clean(o.optString("reason", ""));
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
            + EventAux.origin(o)
            + "\n数量　"
            + value(o, "amount")
            + " U\n支付率　"
            + String.format(Locale.US, "%.1f%%", o.optDouble("rate") * 100)
            + "\n合约期限　"
            + termText(o.optInt("duration_sec"))
            + (EventAux.isReplay(o) ? "\n\n回放时间　" : "\n\n提交　")
            + dateField(o, "created_at")
            + "\n入场　"
            + dateField(o, "entry_time")
            + "\n到期　"
            + dateField(o, "expire_time")
            + "\n开仓" + EventAux.quoteType(o) + "　"
            + fullPrice(o, "entry_price")
            + "\n到期" + EventAux.quoteType(o) + "　"
            + fullPrice(o, "exit_price")
            + "\n账户盈亏　"
            + value(o, "pnl")
            + " U"
            + (reason.isEmpty() ? "" : "\n备注　" + reason)
            + "\n\n北京时间";
    new AlertDialog.Builder(this)
        .setTitle("订单详情")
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
    BigDecimal stake = orderAmount();
    if (stake == null) {
      amount.setError(AMOUNT_RANGE);
      amount.requestFocus();
      return;
    }
    if (stake.doubleValue() > state.optDouble("balance", 0)) {
      toast("可用余额（U）不足");
      return;
    }
    boolean isUp = dir.equals("up");
    String market = symbol;
    int ttl = duration;
    String direction = isUp ? "买涨" : "买跌";
    String formattedStake = String.format(Locale.US, "%,.2f U", stake);
    String formattedBonus = String.format(Locale.US, "%,.2f U", winBonus(market, stake));
    int sideColor = isUp ? GREEN : RED;
    LinearLayout sheet = newTradeSheet("确认开仓", "取消本次开仓");
    sheetField(sheet, "品种", market, INK);
    sheetField(sheet, "方向", direction, sideColor);
    sheetField(sheet, "期限", termText(ttl), INK);
    sheetField(sheet, "开仓数量", formattedStake, INK);
    sheetField(sheet, "胜单净奖金", formattedBonus, INK);
    u.gap(sheet, 7);
    u.line(sheet);
    u.gap(sheet, 9);
    u.wide(sheet, u.txt("以提交后下一秒指数为准，到期按指数结算。", 12, MUTED, false));
    u.gap(sheet, 12);
    int gen = epoch;
    String key = "order_" + api.username();
    Dialog dialog = tradeSheet;
    TextView submitOrder = u.button("确认" + direction, CARD, sideColor, () -> {
      if (!current(gen) || dialog != tradeSheet || mutating) return;
      if (local.contains(key)) {
        closeTradeSheet();
        retryOrder();
        return;
      }
      if (!fresh()) {
        toast("指数报价待更新，暂停新单");
        return;
      }
      if (stake.doubleValue() > state.optDouble("balance", 0)) {
        toast("可用余额（U）不足");
        return;
      }
      JSONObject payload = obj("symbol", market, "direction", dir, "amount", stake.doubleValue(),
          "duration_sec", ttl, "client_id", UUID.randomUUID().toString());
      if (!local.edit().putString(key, payload.toString()).commit()) {
        toast("本机无法保存请求，请稍后重试");
        return;
      }
      closeTradeSheet();
      submit(payload, key);
    });
    submitOrder.setContentDescription("确认开仓，" + market + "，" + direction + "，"
        + termText(ttl) + "，数量 " + formattedStake + "，胜单净奖金 " + formattedBonus);
    u.wide(sheet, submitOrder);
    showTradeSheet();
  }

  private void retryOrder() {
    String key = "order_" + api.username();
    try {
      JSONObject order = new JSONObject(local.getString(key, ""));
      new AlertDialog.Builder(this)
          .setTitle("核对上次开仓")
          .setMessage(
              order.optString("symbol")
                  + "　"
                  + ("up".equals(order.optString("direction")) ? "买涨" : "买跌")
                  + "　"
                  + value(order, "amount")
                  + " U\n使用原请求编号查询或完成该笔订单。")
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
                  toast("已提交订单 · " + statusLabel(accepted.optString("status")));
                  if (page == 0) show(0);
                  poll();
                });
          } catch (Exception e) {
            if (e instanceof ArcApi.Failure) {
              int status = ((ArcApi.Failure) e).status;
              // The ledger explicitly rejected this order before reserving any points.
              boolean quoteRejected =
                  status == 503 && "指数报价暂未更新，恢复后可开仓".equals(e.getMessage());
              if (quoteRejected || (status >= 400 && status < 500 && status != 401 && status != 408))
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
                      .setMessage(error(e) + (local.contains(key) ? "\n可从下单区域核对上次提交。" : ""))
                      .setPositiveButton("知道了", null)
                      .show();
                  poll();
                });
          }
        });
  }

  private void buildHome() {
    LinearLayout top = u.col();
    u.pad(top, 18, 22, 18, 19);
    u.wide(pageBody, top);
    u.wide(top, u.txt("可用余额", 14, MUTED, false));
    u.gap(top, 5);
    homeBalance = u.txt("— U", 30, INK, true);
    u.wide(top, homeBalance);
    u.gap(top, 8);
    LinearLayout account = u.row();
    homePositions = u.txt("— 笔持仓", 13, MUTED, false);
    u.weight(account, homePositions);
    homeAuto = u.txt("正在同步", 12, BLUE, false);
    u.add(account, homeAuto);
    u.wide(top, account);
    separator(pageBody);
    LinearLayout list = u.col();
    u.pad(list, 16, 16, 16, 10);
    u.wide(pageBody, list);
    u.wide(list, u.txt("事件行情", 18, INK, true));
    u.gap(list, 8);
    for (String s : new String[] {"BTCUSDT", "ETHUSDT"}) {
      LinearLayout row = u.row();
      u.pad(row, 0, 12, 0, 12);
      LinearLayout text = u.col();
      u.wide(text, u.txt(s, 16, INK, true));
      u.gap(text, 3);
      u.wide(text, u.txt("指数价格 · USDT", 11, MUTED, false));
      u.weight(row, text);
      TextView p = u.txt("—", 18, INK, true);
      homePrices.put(s, p);
      u.add(row, p);
      u.gap(row, 7);
      u.add(row, u.txt("›", 19, MUTED, false));
      u.wide(list, row);
      row.setOnClickListener(
          v -> {
            if (!s.equals(symbol)) {
              symbol = s;
              bars = new JSONArray();
              markerHistory = new JSONArray();
              markerDone = "";
            }
            show(0);
          });
      u.line(list);
    }
    u.gap(list, 12);
    u.wide(list, u.button("进入事件合约", CARD, INK, () -> show(0)));
    u.gap(list, 12);
    TextView note = u.txt(ACCOUNT_UNIT_NOTE, 12, MUTED, false);
    note.setGravity(Gravity.CENTER);
    u.wide(list, note);
  }

  String usernameForAux() {
    return api == null ? "" : api.username();
  }

  void refreshAccountFromAux() {
    if (session) poll();
  }

  void exitAuxToTrade() {
    if (session) show(0);
  }

  void logoutFromAux() {
    if (mutating) {
      toast("请稍候再试");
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
                  if (current(gen)) {
                    api.forget();
                    loginError = "";
                    login();
                  }
                });
          }
        });
  }

  void requestAux(String method, String path, JSONObject body, EventAux.Callback cb) {
    if (!session) {
      cb.done(null, "请先登录");
      return;
    }
    boolean password = path.equals("/api/password"),
        settings = path.equals("/api/settings"),
        write = !"GET".equals(method);
    if (write && mutating) {
      cb.done(null, "正在保存，请稍后再试");
      return;
    }
    if (write) {
      mutating = true;
      if (password) changingPassword = true;
    }
    int gen = epoch;
    (write ? writes : net)
        .execute(
            () -> {
              try {
                JSONObject reply = api.call(method, path, body);
                if (password) api.remember(reply.getString("token"), api.username());
                ui.post(
                    () -> {
                      if (!current(gen)) return;
                      if (write) mutating = false;
                      if (password) {
                        changingPassword = false;
                        epoch++;
                        polling = chartBusy = recentBusy = false;
                        markerRequest = "";
                        startSync();
                      }
                      if (settings) {
                        if (body != null && body.has("default_amount")) {
                          cachedAmount = compact(body.optDouble("default_amount"));
                          if (amount != null) amount.setText(cachedAmount);
                        }
                        applyState(reply);
                      }
                      cb.done(reply, null);
                    });
              } catch (Exception e) {
                ui.post(
                    () -> {
                      if (!current(gen)) return;
                      if (write) mutating = false;
                      if (password) changingPassword = false;
                      cb.done(null, error(e));
                      rejected(e);
                    });
              }
            });
  }

  private static final class EtherIcon extends View {
    private final Paint paint = new Paint(Paint.ANTI_ALIAS_FLAG);
    private final Path face = new Path();

    EtherIcon(Context context) {
      super(context);
    }

    private void triangle(Canvas canvas, int color, float ax, float ay, float bx, float by,
        float cx, float cy) {
      face.rewind();
      face.moveTo(ax, ay);
      face.lineTo(bx, by);
      face.lineTo(cx, cy);
      face.close();
      paint.setColor(color);
      canvas.drawPath(face, paint);
    }

    @Override protected void onDraw(Canvas canvas) {
      int save = canvas.save();
      canvas.scale(getWidth() / 24f, getHeight() / 24f);
      triangle(canvas, 0xFF777A80, 12, 0, 4.5f, 12, 12, 9);
      triangle(canvas, 0xFF25282C, 12, 0, 12, 9, 19.5f, 12);
      triangle(canvas, 0xFF45484D, 4.5f, 12, 12, 9, 12, 16.5f);
      triangle(canvas, 0xFF15171A, 12, 9, 19.5f, 12, 12, 16.5f);
      triangle(canvas, 0xFF777A80, 4.5f, 13.8f, 12, 18.3f, 12, 24);
      triangle(canvas, 0xFF303236, 19.5f, 13.8f, 12, 18.3f, 12, 24);
      canvas.restoreToCount(save);
    }
  }

  private static final class ChartSettingsIcon extends View {
    private final Paint paint = new Paint(Paint.ANTI_ALIAS_FLAG);
    private final Path gear = new Path();

    ChartSettingsIcon(Context context) {
      super(context);
      paint.setColor(MUTED);
      gear.setFillType(Path.FillType.EVEN_ODD);
      for (int tooth = 0; tooth < 8; tooth++) {
        for (int edge = 0; edge < 4; edge++) {
          double angle = Math.PI * (tooth + (edge - .5) / 4) / 4;
          float radius = edge == 1 || edge == 2 ? 9.4f : 7.7f;
          float x = (float) (radius * Math.cos(angle)), y = (float) (radius * Math.sin(angle));
          if (tooth == 0 && edge == 0) gear.moveTo(x, y);
          else gear.lineTo(x, y);
        }
      }
      gear.close();
      gear.addCircle(0, 0, 3.5f, Path.Direction.CW);
    }

    @Override protected void onDraw(Canvas canvas) {
      int save = canvas.save();
      float scale = getResources().getDisplayMetrics().density;
      canvas.translate(getWidth() / 2f, getHeight() / 2f);
      canvas.scale(scale, scale);
      canvas.drawPath(gear, paint);
      canvas.restoreToCount(save);
    }
  }

  private final class NavIcon extends View {
    private final int kind, color;
    private final Paint pen = new Paint(Paint.ANTI_ALIAS_FLAG);

    NavIcon(Context ctx, int id, boolean selected) {
      super(ctx);
      kind = id;
      color = selected ? INK : 0xFF8B8E90;
    }

    @Override
    protected void onDraw(Canvas cv) {
      super.onDraw(cv);
      float size = Math.min(getWidth(), getHeight()), z = size / 24f;
      int save = cv.save();
      cv.translate((getWidth() - size) / 2, (getHeight() - size) / 2);
      cv.scale(z, z);
      pen.setColor(color);
      pen.setStrokeWidth(1.7f);
      pen.setStrokeCap(Paint.Cap.ROUND);
      pen.setStrokeJoin(Paint.Join.ROUND);
      pen.setStyle(Paint.Style.STROKE);
      Path p = new Path();
      if (kind == 0) {
        p.moveTo(2, 10);
        p.lineTo(12, 2.5f);
        p.lineTo(22, 10);
        p.moveTo(5, 9);
        p.lineTo(5, 21);
        p.lineTo(10, 21);
        p.lineTo(10, 15);
        p.lineTo(14, 15);
        p.lineTo(14, 21);
        p.lineTo(19, 21);
        p.lineTo(19, 9);
        cv.drawPath(p, pen);
      } else if (kind == 1) {
        cv.drawRoundRect(2.5f, 3, 21.5f, 21, 4, 4, pen);
        p.moveTo(5.5f, 15);
        p.lineTo(10, 11);
        p.lineTo(13, 13);
        p.lineTo(18, 8);
        cv.drawPath(p, pen);
      } else if (kind == 2) {
        cv.drawRoundRect(5, 2.5f, 18.5f, 21, 1.5f, 1.5f, pen);
        cv.drawLine(8, 7, 15.5f, 7, pen);
        cv.drawLine(8, 11, 15.5f, 11, pen);
        cv.drawLine(8, 15, 12, 15, pen);
      } else {
        cv.drawCircle(12, 7.5f, 4, pen);
        p.moveTo(4, 21);
        p.cubicTo(4, 12, 20, 12, 20, 21);
        cv.drawPath(p, pen);
      }
      cv.restoreToCount(save);
    }
  }
}
