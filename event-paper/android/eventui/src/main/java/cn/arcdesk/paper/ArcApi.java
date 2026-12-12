package cn.arcdesk.paper;

import android.content.Context;
import android.content.SharedPreferences;
import android.security.keystore.KeyGenParameterSpec;
import android.security.keystore.KeyProperties;
import android.util.Base64;
import java.io.ByteArrayOutputStream;
import java.io.IOException;
import java.io.InputStream;
import java.io.OutputStream;
import java.net.URL;
import java.nio.charset.StandardCharsets;
import java.security.KeyStore;
import javax.crypto.Cipher;
import javax.crypto.KeyGenerator;
import javax.crypto.SecretKey;
import javax.crypto.spec.GCMParameterSpec;
import javax.net.ssl.HttpsURLConnection;
import org.json.JSONObject;

final class ArcApi {
  static final class Failure extends IOException {
    final int status;

    Failure(int status, String message) {
      super(message);
      this.status = status;
    }
  }

  final String origin;
  private final SharedPreferences prefs;
  volatile String token = "";

  ArcApi(Context context) throws Exception {
    String base = context.getString(R.string.server_url);
    if (!"https".equalsIgnoreCase(new URL(base).getProtocol()))
      throw new IOException("服务地址须使用 HTTPS");
    origin = base.endsWith("/") ? base.substring(0, base.length() - 1) : base;
    prefs = context.getSharedPreferences("session", Context.MODE_PRIVATE);
    try {
      String stored = prefs.getString("sealed", "");
      if (!stored.isEmpty()) {
        String[] chunks = stored.split("\\.", 2);
        Cipher aes = Cipher.getInstance("AES/GCM/NoPadding");
        aes.init(
            Cipher.DECRYPT_MODE,
            secret(),
            new GCMParameterSpec(128, Base64.decode(chunks[0], Base64.NO_WRAP)));
        token =
            new String(
                aes.doFinal(Base64.decode(chunks[1], Base64.NO_WRAP)), StandardCharsets.UTF_8);
      }
    } catch (Exception e) {
      forget();
    }
  }

  private SecretKey secret() throws Exception {
    KeyStore store = KeyStore.getInstance("AndroidKeyStore");
    store.load(null);
    String alias = "arc-device-session";
    if (store.containsAlias(alias)) return (SecretKey) store.getKey(alias, null);
    KeyGenerator key = KeyGenerator.getInstance("AES", "AndroidKeyStore");
    key.init(
        new KeyGenParameterSpec.Builder(
                alias, KeyProperties.PURPOSE_ENCRYPT | KeyProperties.PURPOSE_DECRYPT)
            .setBlockModes(KeyProperties.BLOCK_MODE_GCM)
            .setEncryptionPaddings(KeyProperties.ENCRYPTION_PADDING_NONE)
            .build());
    return key.generateKey();
  }

  void remember(String value, String username) throws Exception {
    Cipher aes = Cipher.getInstance("AES/GCM/NoPadding");
    aes.init(Cipher.ENCRYPT_MODE, secret());
    String box =
        Base64.encodeToString(aes.getIV(), Base64.NO_WRAP)
            + "."
            + Base64.encodeToString(
                aes.doFinal(value.getBytes(StandardCharsets.UTF_8)), Base64.NO_WRAP);
    if (!prefs.edit().putString("sealed", box).putString("user", username).commit())
      throw new IOException("登录会话未能保存");
    token = value;
  }

  void forget() {
    token = "";
    prefs.edit().remove("sealed").apply();
  }

  String username() {
    return prefs.getString("user", "admin");
  }

  JSONObject call(String method, String path, JSONObject body) throws Exception {
    HttpsURLConnection request = (HttpsURLConnection) new URL(origin + path).openConnection();
    try {
      request.setInstanceFollowRedirects(false);
      request.setRequestMethod(method);
      request.setConnectTimeout(7000);
      request.setReadTimeout(9000);
      request.setRequestProperty("Accept", "application/json");
      String access = token;
      if (!access.isEmpty()) request.setRequestProperty("Authorization", "Bearer " + access);
      if (body != null) {
        byte[] bytes = body.toString().getBytes(StandardCharsets.UTF_8);
        request.setDoOutput(true);
        request.setFixedLengthStreamingMode(bytes.length);
        request.setRequestProperty("Content-Type", "application/json; charset=utf-8");
        try (OutputStream out = request.getOutputStream()) {
          out.write(bytes);
        }
      }
      int code = request.getResponseCode();
      InputStream stream =
          code >= 200 && code < 300 ? request.getInputStream() : request.getErrorStream();
      JSONObject json = new JSONObject();
      if (stream != null) {
        try (InputStream in = stream;
            ByteArrayOutputStream out = new ByteArrayOutputStream()) {
          byte[] block = new byte[8192];
          int n;
          while ((n = in.read(block)) != -1) {
            if (out.size() + n > 2_000_000) throw new IOException("服务返回数据过大");
            out.write(block, 0, n);
          }
          String raw = out.toString("UTF-8");
          if (!raw.isEmpty()) {
            try {
              json = new JSONObject(raw);
            } catch (Exception e) {
              throw new Failure(code, "服务返回了无效响应（" + code + "）");
            }
          }
        }
      }
      if (code < 200 || code >= 300)
        throw new Failure(code, json.optString("error", "请求失败（" + code + "）"));
      return json;
    } finally {
      request.disconnect();
    }
  }
}
