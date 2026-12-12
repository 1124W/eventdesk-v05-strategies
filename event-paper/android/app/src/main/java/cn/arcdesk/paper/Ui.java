package cn.arcdesk.paper;

import android.content.Context;
import android.content.res.ColorStateList;
import android.graphics.Typeface;
import android.graphics.drawable.GradientDrawable;
import android.graphics.drawable.RippleDrawable;
import android.text.InputType;
import android.view.Gravity;
import android.view.View;
import android.widget.*;

final class Ui {
  static final int BG = 0xFFF4F6FA,
      CARD = 0xFFFFFFFF,
      INK = 0xFF172339,
      MUTED = 0xFF5D6C82,
      LINE = 0xFFDBE2ED,
      BLUE = 0xFF2B51B4,
      BLUE_LIGHT = 0xFFE9EFFD,
      DARK = 0xFF173572,
      MINT = 0xFF97E7CB,
      GREEN = 0xFF087E60,
      RED = 0xFFC74958,
      AMBER = 0xFF995900;
  final Context c;

  Ui(Context c) {
    this.c = c;
  }

  int d(float n) {
    return Math.round(n * c.getResources().getDisplayMetrics().density);
  }

  void pad(View v, int l, int t, int r, int b) {
    v.setPadding(d(l), d(t), d(r), d(b));
  }

  LinearLayout col() {
    LinearLayout l = new LinearLayout(c);
    l.setOrientation(LinearLayout.VERTICAL);
    return l;
  }

  LinearLayout row() {
    LinearLayout l = new LinearLayout(c);
    l.setGravity(Gravity.CENTER_VERTICAL);
    return l;
  }

  TextView txt(String s, int sp, int color, boolean bold) {
    TextView x = new TextView(c);
    x.setText(s);
    x.setTextSize(sp);
    x.setTextColor(color);
    x.setTypeface(Typeface.create("sans-serif", bold ? Typeface.BOLD : Typeface.NORMAL));
    x.setIncludeFontPadding(false);
    x.setGravity(Gravity.CENTER_VERTICAL);
    return x;
  }

  void wide(LinearLayout l, View v) {
    l.addView(v, new LinearLayout.LayoutParams(-1, -2));
  }

  void line(LinearLayout l) {
    View v = new View(c);
    v.setBackgroundColor(LINE);
    l.addView(v, new LinearLayout.LayoutParams(-1, Math.max(1, d(.7f))));
  }

  void gap(LinearLayout l, int n) {
    View v = new View(c);
    l.addView(
        v,
        l.getOrientation() == LinearLayout.VERTICAL
            ? new LinearLayout.LayoutParams(1, d(n))
            : new LinearLayout.LayoutParams(d(n), 1));
  }

  void weight(LinearLayout l, View v) {
    l.addView(v, new LinearLayout.LayoutParams(0, -2, 1));
  }

  void add(LinearLayout l, View v) {
    l.addView(v, new LinearLayout.LayoutParams(-2, -2));
  }

  GradientDrawable bg(int fill, int rad, int border) {
    GradientDrawable b = new GradientDrawable();
    b.setColor(fill);
    b.setCornerRadius(d(rad));
    if (border != 0) b.setStroke(d(1), border);
    return b;
  }

  void clickable(View v, int fill, int rad, int border, Runnable action) {
    v.setBackground(
        new RippleDrawable(ColorStateList.valueOf(0x221A3560), bg(fill, rad, border), null));
    v.setOnClickListener(w -> action.run());
    v.setFocusable(true);
  }

  TextView button(String title, int color, int fill, Runnable action) {
    TextView x = txt(title, 14, color, true);
    x.setGravity(Gravity.CENTER);
    x.setMinHeight(d(44));
    pad(x, 8, 7, 8, 7);
    clickable(x, fill, 11, 0, action);
    return x;
  }

  TextView chip(String title, boolean chosen, Runnable onTap) {
    TextView x = txt(title, 13, chosen ? BLUE : MUTED, chosen);
    x.setGravity(Gravity.CENTER);
    x.setMinHeight(d(36));
    pad(x, 10, 7, 10, 7);
    clickable(x, chosen ? BLUE_LIGHT : 0xFFF5F7FA, 10, 0, onTap);
    return x;
  }

  EditText input(String hint, boolean numeric) {
    EditText x = new EditText(c);
    x.setSingleLine(true);
    x.setTextSize(16);
    x.setTextColor(INK);
    x.setHintTextColor(MUTED);
    x.setHint(hint);
    x.setMinHeight(d(47));
    x.setBackground(bg(0xFFF6F8FC, 11, LINE));
    x.setInputType(
        numeric
            ? InputType.TYPE_CLASS_NUMBER | InputType.TYPE_NUMBER_FLAG_DECIMAL
            : InputType.TYPE_CLASS_TEXT);
    pad(x, 13, 6, 12, 6);
    return x;
  }

  LinearLayout card(LinearLayout parent) {
    LinearLayout v = col();
    v.setBackground(bg(CARD, 17, 0));
    pad(v, 15, 14, 15, 14);
    wide(parent, v);
    return v;
  }
}
