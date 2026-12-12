package cn.arcdesk.paper;

import android.app.AlertDialog;
import android.app.DatePickerDialog;
import android.graphics.Color;
import android.graphics.Typeface;
import android.graphics.drawable.GradientDrawable;
import android.os.SystemClock;
import android.text.InputFilter;
import android.text.InputType;
import android.util.TypedValue;
import android.view.Gravity;
import android.view.View;
import android.widget.EditText;
import android.widget.HorizontalScrollView;
import android.widget.LinearLayout;
import android.widget.ScrollView;
import android.widget.Switch;
import android.widget.TextView;
import android.widget.Toast;
import java.math.BigDecimal;
import java.text.DecimalFormat;
import java.text.DecimalFormatSymbols;
import java.time.Instant;
import java.time.LocalDate;
import java.time.YearMonth;
import java.time.ZoneId;
import java.time.format.DateTimeFormatter;
import java.util.HashSet;
import java.util.Locale;
import java.util.Set;
import org.json.JSONArray;
import org.json.JSONException;
import org.json.JSONObject;

/** The history and points account views use the same server session as the event screen. */
final class EventAux {
  interface Callback {
    void done(JSONObject payload, String error);
  }

  private static final int INK = 0xFF181B20,
      MUTED = 0xFF737B87,
      RULE = 0xFFE9EBED,
      GREEN = 0xFF09835F,
      RED = 0xFFC74657,
      PALE = 0xFFF2F4F6,
      WHITE = Color.WHITE;
  private static final int ALL = 0, TODAY = 1, YESTERDAY = 2, MONTH = 3, CUSTOM = 4, PAGE_SIZE = 20;
  private static final String[] DATES = {"全部", "今天", "昨天", "近 30 天", "选日期"};
  private static final String[] SYMBOL_KEYS = {"", "BTCUSDT", "ETHUSDT"};
  private static final String[] SYMBOL_LABELS = {"全部品种", "BTCUSDT", "ETHUSDT"};
  private static final String FACTOR = "factor7_enabled";
  private static final ZoneId BEIJING = ZoneId.of("Asia/Shanghai");
  private static final DateTimeFormatter CLOCK =
      DateTimeFormatter.ofPattern("MM-dd HH:mm:ss", Locale.CHINA).withZone(BEIJING);
  private final EventActivity host;
  private final DecimalFormat points =
      new DecimalFormat("#,##0.##", new DecimalFormatSymbols(Locale.US));
  private JSONObject state = new JSONObject();
  private long stateTime, stateReceipt;
  private int dateRange = ALL, page = 1, version, mode;
  private int pageCount = 1;
  private LocalDate chosen;
  private boolean loading, editing;
  private String rowFingerprint = "";
  private String symbol = "";
  private HistorySource historySource = HistorySource.ALL;
  private TextView sourcePicker;
  private final Set<String> expandedOrders = new HashSet<>();
  private AlertDialog openDialog;
  private AlertDialog calendarDialog;
  private LinearLayout filters, symbols, list;
  private TextView pnl, count, stake, winrate, breakdown, caption, previous, next;
  private TextView profit, loss, detailAction;
  private GrossDetail gross;
  private TextView balance, locked, equity, accountPnl, sync, automatic, daily, amount, legacy;
  private Switch factorSwitch;

  EventAux(EventActivity host) {
    this.host = host;
  }

  void leave() {
    mode = 0;
    gross = null;
    version++;
    loading = false;
    rowFingerprint = "";
    expandedOrders.clear();
    if (calendarDialog != null) {
      calendarDialog.dismiss();
      calendarDialog = null;
    }
  }

  void resetSession() {
    leave();
    editing = false;
    state = new JSONObject();
    stateTime = stateReceipt = 0;
    page = pageCount = 1;
    dateRange = ALL;
    chosen = null;
    symbol = "";
    historySource = HistorySource.ALL;
    if (openDialog != null) {
      openDialog.dismiss();
      openDialog = null;
    }
  }

  private void showDialog(AlertDialog dialog) {
    openDialog = dialog;
    dialog.setOnDismissListener(
        d -> {
          if (openDialog == dialog) openDialog = null;
          if (calendarDialog == dialog) calendarDialog = null;
        });
    dialog.show();
  }

  void refresh(JSONObject value) {
    if (value == null || !value.has("server_time")) return;
    long stamp = value.optLong("server_time");
    if (stamp < stateTime) return;
    state = value;
    if (stamp > stateTime) {
      stateTime = stamp;
      stateReceipt = SystemClock.elapsedRealtime();
    }
    if (mode != 2) return;
    balance.setText(field(state, "balance"));
    locked.setText(field(state, "locked"));
    equity.setText(field(state, "equity"));
    accountPnl.setText(signed(state, "pnl"));
    accountPnl.setTextColor(tint(state.optDouble("pnl", 0)));
    boolean enabled = state.optBoolean("auto_enabled");
    automatic.setText(enabled ? "运行中 · 暂停  ›" : "已暂停 · 恢复  ›");
    refreshSwitch(factorSwitch, FACTOR);
    if (!state.has(FACTOR)) {
      legacy.setText("服务器更新后可设置七因子开关。");
      legacy.setVisibility(View.VISIBLE);
    } else if (state.optBoolean("legacy_regular_enabled")) {
      legacy.setText("当前使用原自动策略。首次启用七因子后将切换模式。");
      legacy.setVisibility(View.VISIBLE);
    } else {
      legacy.setVisibility(View.GONE);
    }
    daily.setText(state.optInt("target_daily") + " 笔 / 日  ›");
    amount.setText(field(state, "default_amount") + " U  ›");
    sync.setText("同步于 " + clock(stamp) + "  ·  北京时间");
  }

  void buildHistory(LinearLayout parent) {
    leave();
    mode = 1;
    LinearLayout body = white(parent);
    LinearLayout summaryTitle = row();
    full(body, summaryTitle);
    weight(summaryTitle, text("累计盈亏（U）", 13, MUTED, true));
    summaryTitle.addView(action("盈亏日历", this::openCalendar));
    pnl = text("—", 35, INK, true);
    full(body, pnl);
    spacer(body, 11);
    HorizontalScrollView strip = new HorizontalScrollView(host);
    strip.setHorizontalScrollBarEnabled(false);
    filters = new LinearLayout(host);
    strip.addView(filters);
    full(body, strip);
    symbols = row();
    full(body, symbols);
    sourcePicker = action(historySource.label, () -> historySource.select(host, selected -> {
      historySource = selected;
      restartHistory();
    }));
    full(body, sourcePicker);
    paintFilters();
    spacer(body, 10);
    count = info(body, "开仓次数");
    stake = info(body, "开仓数量（U）");
    winrate = info(body, "胜率");
    profit = info(body, "盈利总额（U）");
    loss = info(body, "亏损总额（U）");
    detailAction =
        action(
            "计算明细",
            () -> {
              if (gross == null) pollHistory();
              else gross.calculate();
            });
    detailAction.setVisibility(View.GONE);
    full(body, detailAction);
    breakdown = text("—", 12, MUTED, false);
    full(body, breakdown);
    spacer(body, 12);
    separator(body);
    LinearLayout title = row();
    full(body, title);
    weight(title, text("已平仓", 17, INK, true));
    TextView syncNow = action("刷新", this::pollHistory);
    title.addView(syncNow);
    caption = text("正在同步…", 12, MUTED, false);
    full(body, caption);
    list = column();
    full(body, list);
    LinearLayout pagination = row();
    full(body, pagination);
    previous = action("上一页", () -> movePage(-1));
    next = action("下一页", () -> movePage(1));
    weight(pagination, previous);
    weight(pagination, next);
    buttons();
    loadHistory();
  }

  private void paintFilters() {
    sourcePicker.setText(historySource.label + "  ▾");
    filters.removeAllViews();
    for (int i = 0; i < DATES.length; i++) {
      final int key = i;
      String title =
          i == CUSTOM && chosen != null && dateRange == CUSTOM ? chosen.toString() : DATES[i];
      filterChip(
          filters,
          title,
          i == dateRange,
          () -> {
            if (key == CUSTOM) pickDate();
            else if (key != dateRange) filter(key, null);
          });
    }
    symbols.removeAllViews();
    for (int i = 0; i < SYMBOL_KEYS.length; i++) {
      String key = SYMBOL_KEYS[i];
      filterChip(
          symbols,
          SYMBOL_LABELS[i],
          key.equals(symbol),
          () -> {
            if (key.equals(symbol)) return;
            symbol = key;
            restartHistory();
          });
    }
  }

  private void filterChip(LinearLayout parent, String label, boolean selected, Runnable action) {
    TextView tab = text(label, 13, selected ? INK : MUTED, selected);
    tab.setGravity(Gravity.CENTER);
    tab.setSelected(selected);
    tab.setPadding(dp(12), 0, dp(12), 0);
    tab.setMinHeight(dp(38));
    if (selected) tab.setBackground(shape(PALE, 7));
    else clickable(tab);
    LinearLayout.LayoutParams lp = new LinearLayout.LayoutParams(-2, -2);
    lp.rightMargin = dp(3);
    parent.addView(tab, lp);
    tab.setOnClickListener(v -> action.run());
  }

  private LocalDate today() {
    long now =
        stateTime > 0
            ? stateTime + (SystemClock.elapsedRealtime() - stateReceipt)
            : System.currentTimeMillis();
    return Instant.ofEpochMilli(now).atZone(BEIJING).toLocalDate();
  }

  private static final class HistoryScope {
    final String symbol;
    final HistorySource source;
    final long from, to;
    final String query;

    HistoryScope(String symbol, HistorySource source, long from, long to) {
      this.symbol = symbol;
      this.source = source;
      this.from = from;
      this.to = to;
      query =
          (to == Long.MAX_VALUE ? "" : "&from=" + from + "&to=" + to)
              + (symbol.isEmpty() ? "" : "&symbol=" + symbol) + source.query();
    }
  }

  private static final class ClosedTotals {
    final HistoryScope scope;
    final Set<String> ids = new HashSet<>();
    final int[] counts;
    final long[] dailyCents;
    int reportedCount = -1;
    int wins, losses, ties, voids;
    long cents, gain, loss, stake;
    String signature;

    ClosedTotals(HistoryScope scope, YearMonth month, String signature) {
      this.scope = scope;
      this.signature = signature;
      counts = new int[month == null ? 0 : month.lengthOfMonth() + 1];
      dailyCents = new long[counts.length];
    }

    private static long cents(JSONObject obj, String key) throws JSONException {
      return new BigDecimal(String.valueOf(obj.get(key))).movePointRight(2).longValueExact();
    }

    static String signature(
        int count, int wins, int losses, int ties, int voids, long pnl, long stake) {
      return count + "/" + wins + "/" + losses + "/" + ties + "/" + voids + "/" + pnl + "/" + stake;
    }

    static String signature(JSONObject summary) throws JSONException {
      return signature(
          summary.getInt("count"),
          summary.getInt("wins"),
          summary.getInt("losses"),
          summary.getInt("ties"),
          summary.getInt("voids"),
          cents(summary, "pnl"),
          cents(summary, "total_stake"));
    }

    boolean accept(JSONObject response, int page, int size) throws JSONException {
      if (response.getInt("page") != page || response.getInt("size") != size) return false;
      int total = response.getInt("total");
      JSONObject summary = response.getJSONObject("summary");
      if (total < 0 || summary.getInt("count") != total) return false;
      String current = signature(summary);
      if (signature == null && page == 1) signature = current;
      if (!current.equals(signature)) return false;
      reportedCount = total;
      JSONArray items = response.getJSONArray("items");
      long offset = (page - 1L) * size;
      if (ids.size() != offset || items.length() != Math.min(size, total - offset)) return false;
      for (int i = 0; i < items.length(); i++) {
        JSONObject order = items.getJSONObject(i);
        switch (order.getString("status")) {
          case "win":
            wins++;
            break;
          case "loss":
            losses++;
            break;
          case "tie":
            ties++;
            break;
          case "void":
            voids++;
            break;
          default:
            return false;
        }
        if (!scope.symbol.isEmpty() && !scope.symbol.equals(order.getString("symbol")))
          return false;
        if (scope.source != HistorySource.ALL && scope.source != HistorySource.fromOrder(order))
          return false;
        long entry = order.getLong("entry_time");
        String id = order.getString("id");
        if (entry < scope.from || entry >= scope.to || id.isEmpty() || !ids.add(id)) return false;
        long value = cents(order, "pnl");
        if (value > 0) gain = Math.addExact(gain, value);
        if (value < 0) loss = Math.subtractExact(loss, value);
        stake = Math.addExact(stake, cents(order, "amount"));
        if (counts.length != 0) {
          int day = Instant.ofEpochMilli(entry).atZone(BEIJING).getDayOfMonth();
          counts[day]++;
          dailyCents[day] = Math.addExact(dailyCents[day], value);
        }
        cents = Math.addExact(cents, value);
      }
      return true;
    }

    boolean complete() {
      return ids.size() == reportedCount
          && gain - loss == cents
          && signature(ids.size(), wins, losses, ties, voids, cents, stake).equals(signature);
    }
  }

  private void openCalendar() {
    if (mode == 1 && calendarDialog == null) new PnlCalendar().show();
  }

  private final class PnlCalendar {
    final String market = symbol;
    final HistorySource source = historySource;
    final LinearLayout box = column();
    final TextView heading = text("", 16, INK, true);
    final TextView total = text("", 15, INK, true);
    final TextView message = text("", 12, MUTED, false);
    final LinearLayout grid = column();
    final TextView forward = action("下月 ›", () -> move(1));
    AlertDialog dialog;
    YearMonth month = YearMonth.from(dateRange == CUSTOM && chosen != null ? chosen : today());
    int sequence;

    void show() {
      if (month.isAfter(YearMonth.from(today()))) month = YearMonth.from(today());
      if (month.isBefore(YearMonth.of(1970, 1))) month = YearMonth.of(1970, 1);
      ScrollView scroll = new ScrollView(host);
      scroll.addView(box);
      box.setPadding(dp(12), dp(3), dp(12), dp(8));
      LinearLayout months = row();
      full(box, months);
      months.addView(action("‹ 上月", () -> move(-1)));
      heading.setGravity(Gravity.CENTER);
      weight(months, heading);
      months.addView(forward);
      full(box, total);
      full(box, message);
      spacer(box, 7);
      LinearLayout days = row();
      full(box, days);
      for (String label : new String[] {"一", "二", "三", "四", "五", "六", "日"}) {
        TextView day = text(label, 12, MUTED, false);
        day.setGravity(Gravity.CENTER);
        weight(days, day);
      }
      full(box, grid);
      dialog =
          new AlertDialog.Builder(host)
              .setTitle("盈亏日历")
              .setView(scroll)
              .setNegativeButton("关闭", null)
              .setNeutralButton("清除日期筛选", (d, w) -> filter(ALL, null))
              .setPositiveButton("刷新", null)
              .create();
      calendarDialog = dialog;
      showDialog(dialog);
      dialog.getButton(AlertDialog.BUTTON_POSITIVE).setOnClickListener(v -> load());
      load();
    }

    void move(int delta) {
      YearMonth next = month.plusMonths(delta);
      if (next.isBefore(YearMonth.of(1970, 1)) || next.isAfter(YearMonth.from(today()))) return;
      month = next;
      load();
    }

    void load() {
      int request = ++sequence;
      heading.setText(month.getYear() + " 年 " + month.getMonthValue() + " 月");
      boolean hasNext = month.isBefore(YearMonth.from(today()));
      forward.setEnabled(hasNext);
      forward.setAlpha(hasNext ? 1f : .4f);
      String marketLabel =
          market.isEmpty() ? "全部品种" : market;
      total.setText(marketLabel + "  ·  " + source.label + "  ·  正在读取本月记录…");
      total.setTextColor(INK);
      message.setText("按开仓日期统计已结束记录，时间为北京时间。");
      paint(null);
      long from = Math.max(0L, month.atDay(1).atStartOfDay(BEIJING).toInstant().toEpochMilli());
      long to = month.plusMonths(1).atDay(1).atStartOfDay(BEIJING).toInstant().toEpochMilli();
      HistoryScope scope = new HistoryScope(market, source, from, to);
      String url = "/api/orders?status=history&size=100" + scope.query;
      page(request, url, 1, new ClosedTotals(scope, month, null));
    }

    void page(int request, String url, int index, ClosedTotals result) {
      host.requestAux(
          "GET",
          url + "&page=" + index,
          null,
          (response, error) -> {
            if (request != sequence || mode != 1 || calendarDialog != dialog || !dialog.isShowing())
              return;
            if (error != null || response == null) {
              failed(error == null ? "服务暂未返回记录" : EventActivity.clean(error));
              return;
            }
            try {
              if (!result.accept(response, index, 100)) {
                failed("订单记录已变化，请刷新");
                return;
              }
            } catch (JSONException | NumberFormatException | ArithmeticException malformed) {
              failed("本月订单未能完整核对，请刷新");
              return;
            }
            if (result.ids.size() < result.reportedCount) {
              message.setText("已读取 " + result.ids.size() + " / " + result.reportedCount + " 笔");
              page(request, url, index + 1, result);
              return;
            }
            if (!result.complete()) {
              failed("逐笔金额与区间汇总不一致，请刷新");
              return;
            }
            total.setText("月已实现盈亏   " + monthMoney(result.cents) + " U");
            total.setTextColor(tint(result.cents));
            message.setText(
                (market.isEmpty() ? "全部品种" : market)
                    + "  ·  "
                    + source.label + "  ·  " + result.reportedCount
                    + " 笔  ·  按北京时间开仓日");
            paint(result);
          });
    }

    void failed(String why) {
      total.setText("月度盈亏待核对");
      total.setTextColor(INK);
      message.setText(why);
    }

    void paint(ClosedTotals result) {
      grid.removeAllViews();
      int offset = month.atDay(1).getDayOfWeek().getValue() - 1, days = month.lengthOfMonth();
      for (int start = 0; start < offset + days; start += 7) {
        LinearLayout week = row();
        full(grid, week);
        for (int col = 0; col < 7; col++) {
          int day = start + col - offset + 1;
          if (day < 1 || day > days) {
            week.addView(new View(host), new LinearLayout.LayoutParams(0, dp(49), 1));
            continue;
          }
          LocalDate date = month.atDay(day);
          LinearLayout cell = column();
          cell.setGravity(Gravity.CENTER);
          boolean selected = dateRange == CUSTOM && date.equals(chosen);
          int color = INK;
          if (selected) cell.setBackground(shape(0xFFE0F2EA, 6));
          else if (result != null && result.counts[day] > 0) {
            cell.setBackground(
                shape(
                    result.dailyCents[day] > 0
                        ? 0xFFEAF5EF
                        : result.dailyCents[day] < 0 ? 0xFFF9EEEE : PALE,
                    5));
          } else clickable(cell);
          if (result != null && result.counts[day] > 0) color = tint(result.dailyCents[day]);
          LinearLayout.LayoutParams lp = new LinearLayout.LayoutParams(0, dp(47), 1);
          lp.setMargins(dp(1), dp(1), dp(1), dp(1));
          week.addView(cell, lp);
          TextView dateText =
              text(
                  String.valueOf(day),
                  14,
                  selected ? GREEN : INK,
                  selected || date.equals(today()));
          dateText.setGravity(Gravity.CENTER);
          full(cell, dateText);
          String label = "", description = date.toString();
          if (result != null) {
            if (result.counts[day] == 0) {
              label = "—";
              description += "，无已结束记录";
            } else {
              label = dayMoney(result.dailyCents[day]);
              description +=
                  "，"
                      + result.counts[day]
                      + " 笔，已实现盈亏 "
                      + monthMoney(result.dailyCents[day])
                      + " U";
            }
          }
          TextView amount = text(label, 10, color, false);
          amount.setGravity(Gravity.CENTER);
          amount.setSingleLine(true);
          amount.setAutoSizeTextTypeUniformWithConfiguration(8, 10, 1, TypedValue.COMPLEX_UNIT_SP);
          full(cell, amount);
          cell.setSelected(selected);
          cell.setFocusable(true);
          cell.setContentDescription(description);
          cell.setOnClickListener(
              v -> {
                dialog.dismiss();
                filter(CUSTOM, date);
              });
        }
      }
    }
  }

  private String monthMoney(long cents) {
    return (cents > 0 ? "+" : "") + points.format(BigDecimal.valueOf(cents, 2));
  }

  private String dayMoney(long cents) {
    if (cents <= -1_000_000 || cents >= 1_000_000) {
      return (cents > 0 ? "+" : "") + points.format(BigDecimal.valueOf(cents, 6)) + "万";
    }
    return monthMoney(cents);
  }

  private void pickDate() {
    LocalDate cur = chosen != null ? chosen : today();
    DatePickerDialog dialog =
        new DatePickerDialog(
            host,
            (p, y, m, d) -> filter(CUSTOM, LocalDate.of(y, m + 1, d)),
            cur.getYear(),
            cur.getMonthValue() - 1,
            cur.getDayOfMonth());
    showDialog(dialog);
  }

  private void filter(int key, LocalDate day) {
    dateRange = key;
    chosen = day;
    restartHistory();
  }

  private void restartHistory() {
    page = 1;
    pageCount = 1;
    version++;
    loading = false;
    rowFingerprint = "";
    expandedOrders.clear();
    clearHistory();
    paintFilters();
    loadHistory();
  }

  private void clearHistory() {
    list.removeAllViews();
    clearGross();
    pnl.setText("—");
    count.setText("—");
    stake.setText("—");
    winrate.setText("—");
    breakdown.setText("—");
    caption.setText("正在同步…");
  }

  private HistoryScope selectedScope() {
    if (dateRange == ALL) return new HistoryScope(symbol, historySource, 0, Long.MAX_VALUE);
    LocalDate current = today();
    LocalDate start = current, end = current.plusDays(1);
    if (dateRange == YESTERDAY) {
      start = current.minusDays(1);
      end = current;
    } else if (dateRange == MONTH) start = current.minusDays(29);
    else if (dateRange == CUSTOM && chosen != null) {
      start = chosen;
      end = start.plusDays(1);
    }
    return new HistoryScope(
        symbol,
        historySource,
        start.atStartOfDay(BEIJING).toInstant().toEpochMilli(),
        end.atStartOfDay(BEIJING).toInstant().toEpochMilli());
  }

  void pollHistory() {
    if (mode == 1) loadHistory();
  }

  private void movePage(int change) {
    if (loading || page + change < 1 || page + change > pageCount) return;
    page += change;
    rowFingerprint = "";
    expandedOrders.clear();
    list.removeAllViews();
    caption.setText("正在同步…");
    loadHistory();
  }

  private void buttons() {
    previous.setEnabled(!loading && page > 1);
    next.setEnabled(!loading && page < pageCount);
    previous.setAlpha(previous.isEnabled() ? 1f : .42f);
    next.setAlpha(next.isEnabled() ? 1f : .42f);
  }

  private void loadHistory() {
    if (loading || mode != 1) return;
    loading = true;
    buttons();
    int request = ++version;
    HistoryScope scope = selectedScope();
    if (gross != null && !gross.scope.query.equals(scope.query)) clearGross();
    host.requestAux(
        "GET",
        "/api/orders?status=history&page=" + page + "&size=" + PAGE_SIZE + scope.query,
        null,
        (data, error) -> {
          if (request != version || mode != 1) return;
          loading = false;
          buttons();
          if (error != null || data == null) {
            caption.setText(error != null ? "同步失败 · " + EventActivity.clean(error) : "暂未收到历史记录");
            return;
          }
          JSONArray orders = data.optJSONArray("items");
          JSONObject summary = data.optJSONObject("summary");
          if (orders == null || summary == null) {
            clearGross();
            caption.setText("历史记录不完整，请刷新");
            return;
          }
          int total = data.optInt("total");
          pageCount = Math.max(1, (total + PAGE_SIZE - 1) / PAGE_SIZE);
          if (page > pageCount) {
            page = pageCount;
            loadHistory();
            return;
          }
          showSummary(summary);
          updateGross(scope, data, summary);
          caption.setText("按开仓时间 · 共 " + total + " 笔 · 第 " + page + " / " + pageCount + " 页");
          buttons();
          String fingerprint = orders.toString();
          if (fingerprint.equals(rowFingerprint)) return;
          rowFingerprint = fingerprint;
          list.removeAllViews();
          if (orders.length() == 0) {
            TextView empty = text("这个时段尚无已平仓记录", 14, MUTED, false);
            empty.setGravity(Gravity.CENTER);
            empty.setMinHeight(dp(88));
            full(list, empty);
          }
          Set<String> pageIds = new HashSet<>();
          for (int i = 0; i < orders.length(); i++) {
            JSONObject order = orders.optJSONObject(i);
            if (order != null) {
              pageIds.add(order.optString("id"));
              record(list, order);
            }
          }
          expandedOrders.retainAll(pageIds);
        });
  }

  private void clearGross() {
    gross = null;
    profit.setText("—");
    loss.setText("—");
    detailAction.setVisibility(View.GONE);
  }

  private void updateGross(HistoryScope scope, JSONObject data, JSONObject summary) {
    try {
      String signature = ClosedTotals.signature(summary);
      if (summary.getInt("count") != data.getInt("total") || data.getInt("total") < 0)
        throw new JSONException("count");
      if (gross == null
          || !gross.scope.query.equals(scope.query)
          || !gross.signature.equals(signature)) {
        clearGross();
        gross = new GrossDetail(scope, signature);
        gross.button("计算明细", true);
      }
      if (page == 1 && data.getInt("total") <= PAGE_SIZE) {
        ClosedTotals result = new ClosedTotals(scope, null, signature);
        if (result.accept(data, 1, PAGE_SIZE) && result.complete()) {
          gross.display(result);
        } else {
          gross.failed();
        }
      }
    } catch (JSONException | NumberFormatException | ArithmeticException malformed) {
      clearGross();
      detailAction.setText("重新读取明细");
      detailAction.setVisibility(View.VISIBLE);
      detailAction.setEnabled(true);
    }
  }

  private final class GrossDetail {
    final HistoryScope scope;
    final String signature;
    boolean loading;

    GrossDetail(HistoryScope scope, String signature) {
      this.scope = scope;
      this.signature = signature;
    }

    void button(String label, boolean enabled) {
      detailAction.setText(label);
      detailAction.setVisibility(View.VISIBLE);
      detailAction.setEnabled(enabled);
    }

    void calculate() {
      if (loading) return;
      loading = true;
      button("正在核对明细…", false);
      read(1, new ClosedTotals(scope, null, signature));
    }

    void read(int page, ClosedTotals result) {
      host.requestAux(
          "GET",
          "/api/orders?status=history&size=100&page=" + page + scope.query,
          null,
          (data, error) -> {
            if (gross != this || mode != 1) return;
            try {
              if (error != null || data == null || !result.accept(data, page, 100)) {
                failed();
              } else if (result.ids.size() < result.reportedCount) {
                button("正在核对 " + result.ids.size() + " / " + result.reportedCount + " 笔", false);
                read(page + 1, result);
              } else if (result.complete()) {
                display(result);
              } else {
                failed();
              }
            } catch (JSONException | NumberFormatException | ArithmeticException malformed) {
              failed();
            }
          });
    }

    void failed() {
      loading = false;
      profit.setText("—");
      loss.setText("—");
      button("明细未核对完整 · 重试", true);
    }

    void display(ClosedTotals result) {
      loading = false;
      profit.setText(points.format(BigDecimal.valueOf(result.gain, 2)));
      profit.setTextColor(tint(result.gain));
      loss.setText(points.format(BigDecimal.valueOf(result.loss, 2)));
      loss.setTextColor(tint(-result.loss));
      detailAction.setVisibility(View.GONE);
    }
  }

  private void showSummary(JSONObject summary) {
    pnl.setText(signed(summary, "pnl"));
    pnl.setTextColor(tint(summary.optDouble("pnl", 0)));
    count.setText(summary.optInt("count") + " 笔");
    stake.setText(field(summary, "total_stake") + " U");
    winrate.setText(
        summary.isNull("win_rate")
            ? "—"
            : String.format(Locale.US, "%.2f%%", 100 * summary.optDouble("win_rate")));
    breakdown.setText(
        "胜 "
            + summary.optInt("wins")
            + "　负 "
            + summary.optInt("losses")
            + "　平 "
            + summary.optInt("ties")
            + "　退回 "
            + summary.optInt("voids")
            + "\n胜率按有胜负的订单统计。");
  }

  private void record(LinearLayout parent, JSONObject order) {
    separator(parent);
    LinearLayout card = column();
    card.setPadding(0, dp(12), 0, dp(11));
    full(parent, card);
    clickable(card);
    card.setFocusable(true);
    LinearLayout title = row();
    full(card, title);
    String pair = instrument(order);
    boolean up = "up".equals(order.optString("direction"));
    weight(title, text(pair + "  " + (up ? "看涨" : "看跌"), 16, up ? GREEN : RED, true));
    double pointsValue = order.optDouble("pnl", 0);
    title.addView(text(signed(order, "pnl") + " U", 15, tint(pointsValue), true));
    spacer(card, 5);
    LinearLayout first = row();
    full(card, first);
    weight(first, text(field(order, "amount") + " U  ·  " + duration(order), 13, INK, false));
    first.addView(text(verdict(order.optString("status")), 12, MUTED, false));
    TextView time =
        text(
            "开仓 " + clock(order.optLong("entry_time")) + "   ·   " + origin(order),
            12,
            MUTED,
            false);
    String id = order.optString("id");
    boolean expanded = expandedOrders.contains(id);
    LinearLayout infoRow = row();
    full(card, infoRow);
    weight(infoRow, time);
    TextView indicator = text(expanded ? "收起 ▴" : "展开 ▾", 12, MUTED, false);
    infoRow.addView(indicator);
    LinearLayout details = column();
    details.setPadding(dp(10), dp(6), dp(10), 0);
    details.setBackground(shape(PALE, 6));
    full(card, details);
    full(details, text("到期  " + clock(order.optLong("expire_time")), 12, INK, false));
    full(details, text("开仓" + quoteType(order) + "  " + index(order, "entry_price"), 12, INK, false));
    full(details, text("到期" + quoteType(order) + "  " + index(order, "exit_price"), 12, INK, false));
    full(details, action("查看完整详情  ›", () -> detail(order)));
    details.setVisibility(expanded ? View.VISIBLE : View.GONE);
    card.setOnClickListener(
        v -> {
          boolean open = !expandedOrders.remove(id);
          if (open) expandedOrders.add(id);
          indicator.setText(open ? "收起 ▴" : "展开 ▾");
          details.setVisibility(open ? View.VISIBLE : View.GONE);
        });
  }

  private void detail(JSONObject order) {
    String note =
        order.isNull("reason") ? "" : EventActivity.clean(order.optString("reason")).trim();
    StringBuilder s = new StringBuilder();
    s.append(instrument(order))
        .append("　")
        .append("up".equals(order.optString("direction")) ? "看涨" : "看跌")
        .append("　")
        .append(verdict(order.optString("status")))
        .append("\n\n订单编号　")
        .append(order.optString("id"))
        .append("\n来源　")
        .append(origin(order))
        .append("\n开仓数量（U）　")
        .append(field(order, "amount"))
        .append("\n期限　")
        .append(duration(order))
        .append("\n支付率　")
        .append(String.format(Locale.US, "%.1f%%", 100 * order.optDouble("rate", 0)))
        .append("\n盈亏（U）　")
        .append(signed(order, "pnl"))
        .append(isReplay(order) ? "\n\n回放时间　" : "\n\n提交时间　")
        .append(clock(order.optLong("created_at")))
        .append("\n入场时间　")
        .append(clock(order.optLong("entry_time")))
        .append("\n入场").append(quoteType(order)).append("　")
        .append(index(order, "entry_price"))
        .append("\n到期时间　")
        .append(clock(order.optLong("expire_time")))
        .append("\n到期").append(quoteType(order)).append("　")
        .append(index(order, "exit_price"));
    if (!note.isEmpty()) s.append("\n\n").append(note);
    s.append("\n\n时间均为北京时间。");
    showDialog(
        new AlertDialog.Builder(host)
            .setTitle("订单详情")
            .setMessage(s)
            .setPositiveButton("完成", null)
            .create());
  }

  void buildAccount(LinearLayout parent) {
    leave();
    mode = 2;
    LinearLayout body = white(parent);
    section(body, "可用余额（U）");
    balance = text("—", 36, INK, true);
    full(body, balance);
    sync = text("正在同步…", 12, MUTED, false);
    full(body, sync);
    spacer(body, 12);
    locked = info(body, "持仓占用（U）");
    equity = info(body, "总额（U）");
    accountPnl = info(body, "累计盈亏（U）");
    spacer(body, 12);
    separator(body);
    section(body, "自动开单模式");
    legacy = text("", 13, MUTED, false);
    full(body, legacy);
    legacy.setVisibility(View.GONE);
    factorSwitch = modeSwitch(body, FACTOR, "七因子自动开单", "服务器根据七因子信号自动模拟开仓。");
    automatic = setting(body, "自动开单总控", this::toggleAuto);
    daily = setting(body, "每日开仓上限", () -> number("每日开仓上限", "target_daily", "笔 / 日", 1, 144, true));
    amount =
        setting(body, "手动默认金额", () -> number("手动默认金额", "default_amount", "U", 5, 2000, false));
    section(body, "账户设置");
    setting(body, "登录账户", null).setText(host.usernameForAux());
    setting(body, "设置可用余额", () -> number("设置可用余额", "balance", "U", 0, 100_000_000_000L, false))
        .setText("修改  ›");
    setting(body, "更改密码", this::password).setText("修改  ›");
    TextView notice = text("U 为账户记账单位，不支持充值或提现。", 12, MUTED, false);
    notice.setPadding(0, dp(12), 0, dp(12));
    full(body, notice);
    TextView logout =
        action(
            "退出当前设备",
            () -> {
              if (editing) {
                toast("请稍候，设置正在保存");
                return;
              }
              showDialog(
                  new AlertDialog.Builder(host)
                      .setTitle("退出当前设备？")
                      .setMessage("服务器上的记录将保留。")
                      .setNegativeButton("取消", null)
                      .setPositiveButton("退出", (d, w) -> host.logoutFromAux())
                      .create());
            });
    logout.setTextColor(RED);
    full(body, logout);
    if (stateTime > 0) refresh(state);
  }

  private TextView setting(LinearLayout body, String label, Runnable run) {
    separator(body);
    LinearLayout line = row();
    line.setMinimumHeight(dp(53));
    full(body, line);
    weight(line, text(label, 15, INK, false));
    TextView value = text("—", 14, MUTED, false);
    line.addView(value);
    if (run != null) {
      clickable(line);
      line.setFocusable(true);
      line.setOnClickListener(v -> run.run());
    }
    return value;
  }

  private boolean canEdit() {
    if (editing) {
      toast("请稍候，设置正在保存");
      return false;
    }
    if (stateTime == 0) {
      toast("正在同步账户，请稍后再试");
      return false;
    }
    return true;
  }

  private Switch modeSwitch(LinearLayout body, String key, String label, String detail) {
    separator(body);
    LinearLayout line = row();
    line.setPadding(0, dp(10), 0, dp(10));
    full(body, line);
    LinearLayout copy = column();
    weight(line, copy);
    full(copy, text(label, 15, INK, true));
    full(copy, text(detail, 12, MUTED, false));
    Switch control = new Switch(host);
    control.setContentDescription(label);
    control.setEnabled(false);
    line.addView(control);
    control.setOnClickListener(v -> {
      control.setChecked(state.optBoolean(key));
      toggleMode(key, label);
    });
    clickable(line);
    line.setOnClickListener(v -> toggleMode(key, label));
    return control;
  }

  private void refreshSwitch(Switch control, String key) {
    control.setEnabled(state.has(key) && !state.isNull(key));
    control.setChecked(state.optBoolean(key));
  }

  private void toggleMode(String key, String label) {
    if (!canEdit()) return;
    if (!state.has(key) || state.isNull(key)) {
      toast("服务器更新后可设置该模式");
      return;
    }
    boolean enable = !state.optBoolean(key);
    String message = enable
        ? "服务器将按七因子信号自动开仓。"
        : "将停止此模式的新开仓，已有持仓继续按期结算。";
    if (enable && !state.optBoolean("auto_enabled")) message += "自动开单总控将同时恢复。";
    if (enable && !state.optBoolean("modes_configured")) message += "首次启用新模式后，原常规自动策略将停止使用。";
    showDialog(new AlertDialog.Builder(host)
        .setTitle((enable ? "启用" : "关闭") + label + "？")
        .setMessage(message)
        .setNegativeButton("取消", null)
        .setPositiveButton(enable ? "启用" : "关闭", (d, w) -> save(key, enable))
        .create());
  }

  private void toggleAuto() {
    if (!canEdit()) return;
    boolean active = state.optBoolean("auto_enabled");
    showDialog(
        new AlertDialog.Builder(host)
            .setTitle(active ? "暂停全部自动开单？" : "恢复自动开单总控？")
            .setMessage(active ? "服务器将暂停所有自动开单。各模式的选择会保留，已有持仓继续按期结算。"
                : "服务器将按账户当前启用的策略处理新信号。")
            .setNegativeButton("取消", null)
            .setPositiveButton(active ? "暂停" : "启用", (d, w) -> save("auto_enabled", !active))
            .create());
  }

  private void number(String title, String key, String unit, long min, long max, boolean integer) {
    if (!canEdit()) return;
    LinearLayout fieldBox = column();
    fieldBox.setPadding(dp(22), dp(6), dp(22), 0);
    EditText e = new EditText(host);
    e.setSingleLine(true);
    e.setInputType(
        InputType.TYPE_CLASS_NUMBER | (integer ? 0 : InputType.TYPE_NUMBER_FLAG_DECIMAL));
    e.setHint(unit);
    e.setText(index(state, key));
    e.selectAll();
    full(fieldBox, e);
    String help =
        integer
            ? "可设为每日 1 至 144 笔。实际开仓数取决于当天的信号。"
            : ("balance".equals(key) ? "设置后各设备显示相同可用余额（U）；已有持仓继续结算。" : "用于新订单，最多保留两位小数。");
    full(fieldBox, text(help, 12, MUTED, false));
    AlertDialog dialog =
        new AlertDialog.Builder(host)
            .setTitle(title)
            .setView(fieldBox)
            .setNegativeButton("取消", null)
            .setPositiveButton("保存", null)
            .create();
    showDialog(dialog);
    dialog
        .getButton(AlertDialog.BUTTON_POSITIVE)
        .setOnClickListener(
            v -> {
              try {
                BigDecimal n = new BigDecimal(e.getText().toString().trim());
                if (n.compareTo(BigDecimal.valueOf(min)) < 0
                    || n.compareTo(BigDecimal.valueOf(max)) > 0
                    || n.stripTrailingZeros().scale() > (integer ? 0 : 2))
                  throw new NumberFormatException();
                Object value = integer ? (Object) n.intValueExact() : n.toPlainString();
                dialog.dismiss();
                save(key, value);
              } catch (NumberFormatException | ArithmeticException ex) {
                e.setError("请填写 " + min + " 到 " + max + " 范围内的" + (integer ? "整数" : "数量，最多两位小数"));
              }
            });
  }

  private void save(String key, Object value) {
    if (!canEdit()) return;
    editing = true;
    JSONObject args = new JSONObject();
    try {
      args.put(key, value);
    } catch (JSONException invalid) {
      editing = false;
      toast("设置值无效");
      return;
    }
    host.requestAux(
        "POST",
        "/api/settings",
        args,
        (reply, error) -> {
          editing = false;
          if (error != null || reply == null) {
            toast(error != null ? EventActivity.clean(error) : "设置未保存");
            return;
          }
          refresh(reply);
          toast("设置已同步");
        });
  }

  private EditText passwordField(LinearLayout parent, String hint, int max) {
    EditText field = new EditText(host);
    field.setSingleLine(true);
    field.setInputType(InputType.TYPE_CLASS_TEXT | InputType.TYPE_TEXT_VARIATION_PASSWORD);
    field.setTypeface(Typeface.DEFAULT);
    field.setHint(hint);
    field.setFilters(new InputFilter[] {new InputFilter.LengthFilter(max)});
    full(parent, field);
    return field;
  }

  private void password() {
    if (!canEdit()) return;
    LinearLayout form = column();
    form.setPadding(dp(20), dp(6), dp(20), 0);
    EditText old = passwordField(form, "当前密码", 256),
        next = passwordField(form, "新密码（6 至 128 位）", 128),
        confirm = passwordField(form, "再次输入新密码", 128);
    TextView note = text("修改后其他设备需重新登录。", 12, MUTED, false);
    full(form, note);
    AlertDialog dialog =
        new AlertDialog.Builder(host)
            .setTitle("更改密码")
            .setView(form)
            .setNegativeButton("取消", null)
            .setPositiveButton("确认修改", null)
            .create();
    showDialog(dialog);
    dialog
        .getButton(AlertDialog.BUTTON_POSITIVE)
        .setOnClickListener(
            v -> {
              String before = old.getText().toString(), after = next.getText().toString();
              if (before.isEmpty()) {
                old.setError("请输入当前密码");
                return;
              }
              if (after.codePointCount(0, after.length()) < 6) {
                next.setError("新密码至少 6 位");
                return;
              }
              if (!after.contentEquals(confirm.getText())) {
                confirm.setError("两次密码不一致");
                return;
              }
              if (editing) return;
              JSONObject args = new JSONObject();
              try {
                args.put("old_password", before);
                args.put("new_password", after);
              } catch (JSONException invalid) {
                return;
              }
              editing = true;
              dialog.setCancelable(false);
              dialog.getButton(-1).setEnabled(false);
              dialog.getButton(-2).setEnabled(false);
              host.requestAux(
                  "POST",
                  "/api/password",
                  args,
                  (reply, error) -> {
                    editing = false;
                    if (host.isFinishing() || host.isDestroyed()) return;
                    if (error == null && reply != null) {
                      if (dialog.isShowing()) dialog.dismiss();
                      toast("登录密码已更新");
                      return;
                    }
                    if (!dialog.isShowing()) return;
                    dialog.setCancelable(true);
                    dialog.getButton(-1).setEnabled(true);
                    dialog.getButton(-2).setEnabled(true);
                    note.setTextColor(RED);
                    note.setText(error == null ? "密码未更新" : EventActivity.clean(error));
                  });
            });
  }

  private LinearLayout white(LinearLayout parent) {
    LinearLayout body = column();
    body.setBackgroundColor(WHITE);
    body.setPadding(dp(16), 0, dp(16), dp(20));
    full(parent, body);
    return body;
  }

  private TextView info(LinearLayout parent, String label) {
    LinearLayout r = row();
    r.setMinimumHeight(dp(34));
    full(parent, r);
    weight(r, text(label, 14, MUTED, false));
    TextView v = text("—", 14, INK, true);
    r.addView(v);
    return v;
  }

  private TextView action(String caption, Runnable run) {
    TextView v = text(caption, 14, INK, true);
    v.setMinHeight(dp(46));
    v.setGravity(Gravity.CENTER);
    clickable(v);
    v.setFocusable(true);
    v.setOnClickListener(view -> run.run());
    return v;
  }

  private void section(LinearLayout body, String text) {
    TextView v = text(text, 13, MUTED, true);
    v.setPadding(0, dp(15), 0, dp(7));
    full(body, v);
  }

  private void clickable(View v) {
    TypedValue val = new TypedValue();
    if (host.getTheme().resolveAttribute(android.R.attr.selectableItemBackground, val, true))
      v.setBackgroundResource(val.resourceId);
  }

  private LinearLayout column() {
    LinearLayout l = new LinearLayout(host);
    l.setOrientation(LinearLayout.VERTICAL);
    return l;
  }

  private LinearLayout row() {
    LinearLayout l = new LinearLayout(host);
    l.setOrientation(LinearLayout.HORIZONTAL);
    l.setGravity(Gravity.CENTER_VERTICAL);
    return l;
  }

  private TextView text(String s, int size, int color, boolean bold) {
    TextView t = new TextView(host);
    t.setText(s);
    t.setTextSize(size);
    t.setTextColor(color);
    t.setGravity(Gravity.CENTER_VERTICAL);
    if (bold) t.setTypeface(Typeface.DEFAULT, Typeface.BOLD);
    return t;
  }

  private void full(LinearLayout l, View v) {
    l.addView(v, new LinearLayout.LayoutParams(-1, -2));
  }

  private void weight(LinearLayout l, View v) {
    l.addView(v, new LinearLayout.LayoutParams(0, -2, 1));
  }

  private int dp(int n) {
    return Math.round(host.getResources().getDisplayMetrics().density * n);
  }

  private void spacer(LinearLayout parent, int height) {
    parent.addView(new View(host), new LinearLayout.LayoutParams(1, dp(height)));
  }

  private void separator(LinearLayout parent) {
    View v = new View(host);
    v.setBackgroundColor(RULE);
    parent.addView(v, new LinearLayout.LayoutParams(-1, Math.max(1, dp(1))));
  }

  private GradientDrawable shape(int color, int radius) {
    GradientDrawable d = new GradientDrawable();
    d.setColor(color);
    d.setCornerRadius(dp(radius));
    return d;
  }

  private void toast(String msg) {
    Toast.makeText(host, msg, Toast.LENGTH_SHORT).show();
  }

  private String field(JSONObject o, String key) {
    return o.isNull(key) ? "—" : points.format(o.optDouble(key, 0));
  }

  private String signed(JSONObject o, String key) {
    return o.isNull(key) ? "—" : (o.optDouble(key, 0) > 0 ? "+" : "") + field(o, key);
  }

  private static int tint(double v) {
    return v > 0 ? GREEN : v < 0 ? RED : INK;
  }

  private static String clock(long t) {
    return t > 0 ? CLOCK.format(Instant.ofEpochMilli(t)) : "—";
  }

  private static String index(JSONObject o, String key) {
    return o.isNull(key)
        ? "—"
        : BigDecimal.valueOf(o.optDouble(key)).stripTrailingZeros().toPlainString();
  }

  private static String instrument(JSONObject o) {
    String s = o.optString("symbol");
    HistorySource source = HistorySource.fromOrder(o);
    if (source == HistorySource.EXTREME) return s + " 永续";
    if (isReplay(o) || source == HistorySource.MFPI) return s;
    return s.startsWith("BTC") ? "BTC 指数" : s.startsWith("ETH") ? "ETH 指数" : "指数";
  }

  static boolean isReplay(JSONObject o) {
    return "factor7_replay".equals(o.optString("kind")) || "replay".equals(o.optString("source"));
  }

  static String quoteType(JSONObject o) {
    return HistorySource.fromOrder(o).priceLabel();
  }

  static String origin(JSONObject o) {
    return HistorySource.fromOrder(o).label;
  }

  static String modeSummary(JSONObject state) {
    if (!state.has("auto_enabled")) return "正在同步";
    if (!state.optBoolean("auto_enabled")) return "自动开单已暂停";
    return "自动开单已启用";
  }

  private static String duration(JSONObject o) {
    int n = o.optInt("duration_sec");
    return n % 60 == 0 ? n / 60 + " 分钟" : n + " 秒";
  }

  private static String verdict(String status) {
    switch (status) {
      case "win":
        return "胜";
      case "loss":
        return "负";
      case "tie":
        return "平局";
      case "void":
        return "数量已退回";
      default:
        return "待核对";
    }
  }
}
