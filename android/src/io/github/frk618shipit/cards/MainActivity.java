package io.github.frk618shipit.cards;

import android.Manifest;
import android.app.Activity;
import android.content.ActivityNotFoundException;
import android.content.ClipData;
import android.content.ClipboardManager;
import android.content.ContentValues;
import android.content.Context;
import android.content.Intent;
import android.content.pm.PackageManager;
import android.net.Uri;
import android.os.Bundle;
import android.provider.ContactsContract;
import android.provider.ContactsContract.CommonDataKinds;
import android.util.Base64;
import android.webkit.JavascriptInterface;
import android.webkit.PermissionRequest;
import android.webkit.RenderProcessGoneDetail;
import android.webkit.ValueCallback;
import android.webkit.WebChromeClient;
import android.webkit.WebResourceRequest;
import android.webkit.WebResourceResponse;
import android.webkit.WebSettings;
import android.webkit.WebView;
import android.webkit.WebViewClient;
import android.widget.Toast;

import org.json.JSONArray;
import org.json.JSONException;
import org.json.JSONObject;

import java.io.ByteArrayInputStream;
import java.io.File;
import java.io.FileInputStream;
import java.io.FileOutputStream;
import java.io.IOException;
import java.io.InputStream;
import java.io.OutputStream;
import java.util.ArrayList;
import java.util.HashMap;
import java.util.Map;

/**
 * 名片庫的 Android 外殼:以 WebView 顯示包在 App 裡的網頁(assets/www),
 * 並補上網頁做不到的事:相機權限、選照片、存檔、加入聯絡人、返回鍵。
 */
public class MainActivity extends Activity {
    // 本機內容掛在這個保留網域下(不會連到網路),讓網頁有固定的 https 來源,才能使用相機與資料庫
    static final String HOST = "appassets.androidplatform.net";
    static final String HOME = "https://" + HOST + "/index.html";
    static final int PICK_FILE = 1, SAVE_FILE = 2, ASK_CAMERA = 3;

    WebView web;
    private ValueCallback<Uri[]> picking;
    private PermissionRequest cameraRequest;
    private final Bridge bridge = new Bridge();

    @Override
    protected void onCreate(Bundle state) {
        super.onCreate(state);
        createWebView();
    }

    private void createWebView() {
        web = new WebView(this);
        WebSettings s = web.getSettings();
        s.setJavaScriptEnabled(true);
        s.setDomStorageEnabled(true);
        s.setDatabaseEnabled(true);
        s.setMediaPlaybackRequiresUserGesture(false); // 相機預覽要能自動播放
        s.setAllowFileAccess(false);
        s.setAllowContentAccess(true); // 讀取使用者選的照片
        web.setWebViewClient(new Client());
        web.setWebChromeClient(new Chrome());
        web.addJavascriptInterface(bridge, "CardAndroid");
        setContentView(web);
        web.loadUrl(HOME);
    }

    /* ---------- 載入 App 內的檔案;其他網址交給手機 ---------- */
    static String mimeOf(String path) {
        if (path.endsWith(".html")) return "text/html";
        if (path.endsWith(".js") || path.endsWith(".mjs")) return "text/javascript";
        if (path.endsWith(".wasm")) return "application/wasm";
        return "application/octet-stream";
    }

    class Client extends WebViewClient {
        @Override
        public WebResourceResponse shouldInterceptRequest(WebView v, WebResourceRequest req) {
            Uri u = req.getUrl();
            if (!HOST.equals(u.getHost())) return null;
            String path = u.getPath() == null || u.getPath().equals("/") ? "/index.html" : u.getPath();
            Map<String, String> headers = new HashMap<String, String>();
            headers.put("Cache-Control", "no-cache");
            headers.put("Access-Control-Allow-Origin", "https://" + HOST);
            try {
                InputStream in = getAssets().open("www" + path);
                return new WebResourceResponse(mimeOf(path), mimeOf(path).startsWith("text/") ? "utf-8" : null, 200, "OK", headers, in);
            } catch (IOException e) {
                return new WebResourceResponse("text/plain", "utf-8", 404, "Not Found", headers, new ByteArrayInputStream(new byte[0]));
            }
        }

        @Override
        public boolean shouldOverrideUrlLoading(WebView v, WebResourceRequest req) {
            Uri u = req.getUrl();
            if (HOST.equals(u.getHost())) return false;
            openOutside(u);
            return true;
        }

        @Override
        public boolean onRenderProcessGone(WebView v, RenderProcessGoneDetail d) {
            // 記憶體不足時系統可能結束網頁程序:重新建立畫面,名片都在資料庫裡
            if (v == web) { picking = null; cameraRequest = null; v.destroy(); createWebView(); }
            return true;
        }
    }

    /** 撥號、寄信、地圖、網站 */
    void openOutside(Uri u) {
        String scheme = u.getScheme() == null ? "" : u.getScheme().toLowerCase();
        Intent i;
        if (scheme.equals("tel")) i = new Intent(Intent.ACTION_DIAL, u); // 只開撥號畫面,由使用者按下撥出
        else if (scheme.equals("mailto")) i = new Intent(Intent.ACTION_SENDTO, u);
        else if (scheme.equals("https") || scheme.equals("http")) i = new Intent(Intent.ACTION_VIEW, u);
        else return;
        start(i, -1);
    }

    private boolean start(Intent i, int code) {
        try {
            if (code < 0) startActivity(i); else startActivityForResult(i, code);
            return true;
        } catch (ActivityNotFoundException e) {
            Toast.makeText(this, "這支手機沒有可以處理的 App", Toast.LENGTH_LONG).show();
            return false;
        }
    }

    /* ---------- 相機權限與選檔案 ---------- */
    class Chrome extends WebChromeClient {
        @Override
        public void onPermissionRequest(final PermissionRequest r) {
            boolean ours = r.getOrigin() != null && HOST.equals(r.getOrigin().getHost());
            boolean video = r.getResources().length == 1 && PermissionRequest.RESOURCE_VIDEO_CAPTURE.equals(r.getResources()[0]);
            if (!ours || !video) { r.deny(); return; }
            if (checkSelfPermission(Manifest.permission.CAMERA) == PackageManager.PERMISSION_GRANTED) {
                r.grant(new String[]{PermissionRequest.RESOURCE_VIDEO_CAPTURE});
            } else {
                cameraRequest = r;
                requestPermissions(new String[]{Manifest.permission.CAMERA}, ASK_CAMERA);
            }
        }

        @Override
        public boolean onShowFileChooser(WebView v, ValueCallback<Uri[]> cb, FileChooserParams p) {
            if (picking != null) picking.onReceiveValue(null);
            picking = cb;
            boolean image = p.getAcceptTypes().length > 0 && p.getAcceptTypes()[0].startsWith("image/");
            Intent i = new Intent(Intent.ACTION_GET_CONTENT).addCategory(Intent.CATEGORY_OPENABLE).setType(image ? "image/*" : "*/*");
            i.putExtra(Intent.EXTRA_ALLOW_MULTIPLE, p.getMode() == FileChooserParams.MODE_OPEN_MULTIPLE);
            if (!start(i, PICK_FILE)) picking = null;
            return picking != null;
        }
    }

    @Override
    public void onRequestPermissionsResult(int code, String[] perms, int[] results) {
        if (code != ASK_CAMERA || cameraRequest == null) return;
        PermissionRequest r = cameraRequest;
        cameraRequest = null;
        if (results.length > 0 && results[0] == PackageManager.PERMISSION_GRANTED) r.grant(new String[]{PermissionRequest.RESOURCE_VIDEO_CAPTURE});
        else r.deny();
    }

    static Uri[] pickedUris(int result, Intent data) {
        if (result != RESULT_OK || data == null) return null;
        ClipData c = data.getClipData();
        if (c != null && c.getItemCount() > 0) {
            Uri[] out = new Uri[c.getItemCount()];
            for (int i = 0; i < out.length; i++) out[i] = c.getItemAt(i).getUri();
            return out;
        }
        return data.getData() == null ? null : new Uri[]{data.getData()};
    }

    @Override
    protected void onActivityResult(int code, int result, final Intent data) {
        if (code == PICK_FILE) {
            if (picking != null) picking.onReceiveValue(pickedUris(result, data));
            picking = null;
        } else if (code == SAVE_FILE) {
            final File tmp = bridge.tmp();
            if (result != RESULT_OK || data == null || data.getData() == null) { tmp.delete(); saved("cancel"); return; }
            final Uri to = data.getData();
            new Thread(new Runnable() {
                @Override public void run() {
                    String r = "ok";
                    try { copy(tmp, to); } catch (Exception e) { r = "fail"; }
                    tmp.delete();
                    saved(r);
                }
            }).start();
        }
    }

    private void copy(File from, Uri to) throws IOException {
        InputStream in = new FileInputStream(from);
        try {
            OutputStream out = getContentResolver().openOutputStream(to, "wt");
            if (out == null) throw new IOException("cannot open");
            try {
                byte[] b = new byte[65536];
                for (int n; (n = in.read(b)) > 0; ) out.write(b, 0, n);
            } finally { out.close(); }
        } finally { in.close(); }
    }

    private void saved(final String result) { js("CardApp.saved('" + result + "')", null); }

    private void js(final String code, final ValueCallback<String> cb) {
        runOnUiThread(new Runnable() { @Override public void run() { if (web != null) web.evaluateJavascript("self.CardApp&&" + code, cb); } });
    }

    /* ---------- 返回鍵:先關掉網頁裡開著的東西,沒有才離開 ---------- */
    @Override
    public void onBackPressed() {
        js("CardApp.back()", new ValueCallback<String>() {
            @Override public void onReceiveValue(String handled) { if (!"true".equals(handled)) moveTaskToBack(true); }
        });
    }

    @Override protected void onPause() { super.onPause(); if (web != null) web.onPause(); }
    @Override protected void onResume() { super.onResume(); if (web != null) web.onResume(); }
    @Override protected void onDestroy() { if (web != null) { web.destroy(); web = null; } super.onDestroy(); }

    /* ---------- 給網頁呼叫的功能(只有 App 內的網頁會載入在這個 WebView) ---------- */
    class Bridge {
        private FileOutputStream out;
        private String name, mime;

        File tmp() { return new File(getCacheDir(), "export.tmp"); }

        /** 存檔分段傳入(完整備份含照片,可能有幾十 MB) */
        @JavascriptInterface
        public boolean saveBegin(String fileName, String type) {
            try { if (out != null) out.close(); out = new FileOutputStream(tmp()); name = fileName; mime = type; return true; } catch (IOException e) { return false; }
        }

        @JavascriptInterface
        public boolean saveChunk(String base64) {
            try { out.write(Base64.decode(base64, Base64.DEFAULT)); return true; } catch (Exception e) { return false; }
        }

        @JavascriptInterface
        public void saveEnd() {
            try { out.close(); } catch (Exception e) { saved("fail"); return; }
            out = null;
            final Intent i = new Intent(Intent.ACTION_CREATE_DOCUMENT).addCategory(Intent.CATEGORY_OPENABLE).setType(mime).putExtra(Intent.EXTRA_TITLE, name);
            runOnUiThread(new Runnable() { @Override public void run() { start(i, SAVE_FILE); } });
        }

        /** 開啟手機的「新增聯絡人」畫面並填好資料;由使用者確認後儲存,不需要通訊錄權限 */
        @JavascriptInterface
        public void addContact(String json) {
            try {
                final Intent i = contactIntent(new JSONObject(json));
                runOnUiThread(new Runnable() { @Override public void run() { start(i, -1); } });
            } catch (JSONException e) { /* 網頁傳來的一定是 JSON */ }
        }

        @JavascriptInterface
        public void copy(final String text) {
            runOnUiThread(new Runnable() { @Override public void run() {
                ((ClipboardManager) getSystemService(Context.CLIPBOARD_SERVICE)).setPrimaryClip(ClipData.newPlainText("名片", text));
            } });
        }
    }

    static Intent contactIntent(JSONObject c) throws JSONException {
        Intent i = new Intent(ContactsContract.Intents.Insert.ACTION, ContactsContract.Contacts.CONTENT_URI);
        put(i, ContactsContract.Intents.Insert.NAME, c.optString("name"));
        put(i, ContactsContract.Intents.Insert.COMPANY, c.optString("company"));
        put(i, ContactsContract.Intents.Insert.JOB_TITLE, c.optString("title"));
        put(i, ContactsContract.Intents.Insert.NOTES, c.optString("notes"));
        if (c.optString("address").length() > 0) {
            put(i, ContactsContract.Intents.Insert.POSTAL, c.optString("address"));
            i.putExtra(ContactsContract.Intents.Insert.POSTAL_TYPE, CommonDataKinds.StructuredPostal.TYPE_WORK);
        }
        ArrayList<ContentValues> rows = new ArrayList<ContentValues>();
        JSONArray phones = c.optJSONArray("phones");
        for (int k = 0; phones != null && k < phones.length(); k++) {
            JSONObject p = phones.getJSONObject(k);
            String t = p.optString("type");
            int type = t.equals("mobile") ? CommonDataKinds.Phone.TYPE_MOBILE : t.equals("fax") ? CommonDataKinds.Phone.TYPE_FAX_WORK : CommonDataKinds.Phone.TYPE_WORK;
            rows.add(row(CommonDataKinds.Phone.CONTENT_ITEM_TYPE, CommonDataKinds.Phone.NUMBER, p.optString("number"), CommonDataKinds.Phone.TYPE, type));
        }
        JSONArray mails = c.optJSONArray("emails");
        for (int k = 0; mails != null && k < mails.length(); k++)
            rows.add(row(CommonDataKinds.Email.CONTENT_ITEM_TYPE, CommonDataKinds.Email.ADDRESS, mails.getString(k), CommonDataKinds.Email.TYPE, CommonDataKinds.Email.TYPE_WORK));
        if (c.optString("website").length() > 0)
            rows.add(row(CommonDataKinds.Website.CONTENT_ITEM_TYPE, CommonDataKinds.Website.URL, c.optString("website"), CommonDataKinds.Website.TYPE, CommonDataKinds.Website.TYPE_WORK));
        i.putParcelableArrayListExtra(ContactsContract.Intents.Insert.DATA, rows);
        return i;
    }

    private static void put(Intent i, String key, String v) { if (v != null && v.length() > 0) i.putExtra(key, v); }

    private static ContentValues row(String mime, String col, String val, String typeCol, int type) {
        ContentValues v = new ContentValues();
        v.put(ContactsContract.Data.MIMETYPE, mime);
        v.put(col, val);
        v.put(typeCol, type);
        return v;
    }
}
