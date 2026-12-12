package cn.arcdesk.paper;

import android.app.AlertDialog;
import android.content.Context;
import java.util.function.Consumer;
import org.json.JSONObject;

enum HistorySource {
  ALL("", "全部来源"),
  EXTREME("eth10_selective", "10min/30min极值"),
  RESONANCE("resonance", "三指标共振"),
  MFPI("meeting_mfpi", "MFPI L2 模拟预测"),
  FACTOR("factor7", "七因子"),
  REPLAY("factor7_replay", "七因子历史回放"),
  REGULAR("regular", "常规策略"),
  NEWS("news", "新闻即时单"),
  MANUAL("manual", "手动开单"),
  LEGACY("legacy_auto", "历史自动开单");

  final String key;
  final String label;

  HistorySource(String key, String label) {
    this.key = key;
    this.label = label;
  }

  String query() {
    return this == ALL ? "" : "&kind=" + key;
  }

  static HistorySource fromOrder(JSONObject order) {
    String kind = order.optString("kind");
    for (HistorySource source : values()) {
      if (source != ALL && source.key.equals(kind)) return source;
    }
    if ("replay".equals(order.optString("source"))) return REPLAY;
    return "auto".equals(order.optString("source")) ? LEGACY : MANUAL;
  }

  String priceLabel() {
    if (this == EXTREME) return "币安永续分钟收盘价";
    if (this == MFPI || this == REPLAY) return "参考价";
    if (this == RESONANCE) return "分钟开盘价";
    return "指数";
  }

  void select(Context context, Consumer<HistorySource> selected) {
    HistorySource[] options = values();
    String[] labels = new String[options.length];
    for (int i = 0; i < options.length; i++) labels[i] = options[i].label;
    new AlertDialog.Builder(context).setTitle("来源").setSingleChoiceItems(labels, ordinal(), (dialog, i) -> {
      dialog.dismiss();
      if (options[i] != this) selected.accept(options[i]);
    }).setNegativeButton("取消", null).show();
  }
}
