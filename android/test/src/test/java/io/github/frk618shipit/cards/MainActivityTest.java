package io.github.frk618shipit.cards;

import static org.junit.Assert.*;
import static org.robolectric.Shadows.shadowOf;

import android.app.Activity;
import android.content.*;
import android.content.pm.PackageManager;
import android.net.Uri;
import android.provider.ContactsContract;
import android.provider.ContactsContract.CommonDataKinds;
import android.webkit.*;
import java.io.*;
import java.lang.reflect.Proxy;
import java.util.*;
import org.json.JSONObject;
import org.junit.*;
import org.junit.runner.RunWith;
import org.robolectric.*;
import org.robolectric.annotation.Config;
import org.robolectric.shadows.ShadowActivity;

@RunWith(RobolectricTestRunner.class)
@Config(sdk = 34)
public class MainActivityTest {
    MainActivity a;

    @Before public void launch() { a = Robolectric.setupActivity(MainActivity.class); }

    static WebResourceRequest req(final String url) {
        return (WebResourceRequest) Proxy.newProxyInstance(MainActivityTest.class.getClassLoader(), new Class[]{WebResourceRequest.class},
            (p, m, x) -> m.getName().equals("getUrl") ? Uri.parse(url) : m.getReturnType() == boolean.class ? false : null);
    }
    WebResourceResponse get(String path) { return shadowOf(a.web).getWebViewClient().shouldInterceptRequest(a.web, req(path)); }
    boolean goes(String url) { return shadowOf(a.web).getWebViewClient().shouldOverrideUrlLoading(a.web, req(url)); }
    static class Cam extends PermissionRequest {
        final Uri origin; final String[] res; String[] granted; boolean denied;
        Cam(String o, String... r) { origin = Uri.parse(o); res = r; }
        public Uri getOrigin() { return origin; } public String[] getResources() { return res; }
        public void grant(String[] r) { granted = r; } public void deny() { denied = true; }
    }

    @Test public void startsWithTheBundledPageAndBridge() {
        assertEquals(MainActivity.HOME, shadowOf(a.web).getLastLoadedUrl());
        assertNotNull(shadowOf(a.web).getJavascriptInterface("CardAndroid"));
        assertTrue(a.web.getSettings().getDomStorageEnabled());
        assertFalse(a.web.getSettings().getAllowFileAccess());
        assertEquals("名片庫", a.getApplicationInfo().loadLabel(a.getPackageManager()).toString());
    }

    @Test public void servesPageAndModelsFromTheApkOnly() throws Exception {
        WebResourceResponse r = get("https://" + MainActivity.HOST + "/");
        assertEquals("text/html", r.getMimeType());
        assertTrue(new String(r.getData().readAllBytes(), "UTF-8").contains("<title>名片庫</title>"));
        assertEquals(16534782, get("https://" + MainActivity.HOST + "/engine/rec.onnx").getData().readAllBytes().length);
        assertEquals("application/wasm", get("https://" + MainActivity.HOST + "/engine/ort-wasm-simd-threaded.wasm").getMimeType());
        assertEquals("text/javascript", get("https://" + MainActivity.HOST + "/engine/ort-wasm-simd-threaded.mjs").getMimeType());
        assertEquals(404, get("https://" + MainActivity.HOST + "/nope").getStatusCode());
        assertNull(get("https://example.com/index.html"));
    }

    @Test public void linksOpenInTheRightApp() {
        assertFalse(goes(MainActivity.HOME));
        String[][] cases = {{"tel:0912345678,215", Intent.ACTION_DIAL}, {"mailto:a@b.tw", Intent.ACTION_SENDTO}, {"https://www.google.com/maps/search/?api=1&query=x", Intent.ACTION_VIEW}};
        for (String[] c : cases) {
            assertTrue(goes(c[0]));
            Intent i = shadowOf(a).getNextStartedActivity();
            assertEquals(c[1], i.getAction()); assertEquals(c[0], i.getDataString());
        }
        assertTrue(goes("intent://evil#Intent;scheme=x;end")); assertTrue(goes("javascript:alert(1)")); assertTrue(goes("file:///etc/hosts"));
        assertNull(shadowOf(a).getNextStartedActivity());
    }

    @Test public void cameraAsksPermissionAndOnlyForOurPage() {
        String video = PermissionRequest.RESOURCE_VIDEO_CAPTURE; WebChromeClient c = shadowOf(a.web).getWebChromeClient();
        Cam foreign = new Cam("https://example.com", video); c.onPermissionRequest(foreign); assertTrue(foreign.denied);
        Cam mic = new Cam("https://" + MainActivity.HOST, video, PermissionRequest.RESOURCE_AUDIO_CAPTURE); c.onPermissionRequest(mic); assertTrue(mic.denied);
        Cam no = new Cam("https://" + MainActivity.HOST, video); c.onPermissionRequest(no);
        assertNull(no.granted); assertFalse(no.denied);
        a.onRequestPermissionsResult(MainActivity.ASK_CAMERA, new String[]{"android.permission.CAMERA"}, new int[]{PackageManager.PERMISSION_DENIED}); assertTrue(no.denied);
        launch(); c = shadowOf(a.web).getWebChromeClient(); // 真機上系統會自己清掉上一個詢問
        Cam yes = new Cam("https://" + MainActivity.HOST, video); c.onPermissionRequest(yes);
        a.onRequestPermissionsResult(MainActivity.ASK_CAMERA, new String[]{"android.permission.CAMERA"}, new int[]{PackageManager.PERMISSION_GRANTED}); assertArrayEquals(new String[]{video}, yes.granted);
        shadowOf(a.getApplication()).grantPermissions("android.permission.CAMERA");
        Cam later = new Cam("https://" + MainActivity.HOST, video); c.onPermissionRequest(later); assertNotNull(later.granted);
    }

    Uri[] pick(String accept, int mode, int result, Intent data) {
        final Uri[][] got = {{Uri.parse("never:called")}};
        WebChromeClient.FileChooserParams p = new WebChromeClient.FileChooserParams() {
            public int getMode() { return mode; } public String[] getAcceptTypes() { return new String[]{accept}; } public boolean isCaptureEnabled() { return false; }
            public CharSequence getTitle() { return null; } public String getFilenameHint() { return null; } public Intent createIntent() { return null; }
        };
        assertTrue(shadowOf(a.web).getWebChromeClient().onShowFileChooser(a.web, u -> got[0] = u, p));
        ShadowActivity.IntentForResult i = shadowOf(a).getNextStartedActivityForResult();
        assertEquals(accept.startsWith("image/") ? "image/*" : "*/*", i.intent.getType());
        assertEquals(mode == 1, i.intent.getBooleanExtra(Intent.EXTRA_ALLOW_MULTIPLE, false));
        a.onActivityResult(i.requestCode, result, data);
        return got[0];
    }
    @Test public void picksOneOrManyPhotosAndSurvivesCancel() {
        Uri x = Uri.parse("content://p/1"), y = Uri.parse("content://p/2");
        assertArrayEquals(new Uri[]{x}, pick("image/*", 1, Activity.RESULT_OK, new Intent().setData(x)));
        Intent two = new Intent(); two.setClipData(ClipData.newRawUri("", x)); two.getClipData().addItem(new ClipData.Item(y));
        assertArrayEquals(new Uri[]{x, y}, pick("image/*", 1, Activity.RESULT_OK, two));
        assertNull(pick(".json", 0, Activity.RESULT_CANCELED, null)); // must call back, or the page can never pick again
    }

    @Test public void savesChunkedExportToTheChosenPlace() throws Exception {
        MainActivity.Bridge b = (MainActivity.Bridge) shadowOf(a.web).getJavascriptInterface("CardAndroid");
        byte[] data = new byte[2_000_000]; new Random(1).nextBytes(data);
        assertTrue(b.saveBegin("名片庫備份.json", "application/json"));
        for (int i = 0; i < data.length; i += 786432) assertTrue(b.saveChunk(Base64.getEncoder().encodeToString(Arrays.copyOfRange(data, i, Math.min(data.length, i + 786432)))));
        b.saveEnd(); shadowOf(android.os.Looper.getMainLooper()).idle();
        ShadowActivity.IntentForResult i = shadowOf(a).getNextStartedActivityForResult();
        assertEquals(Intent.ACTION_CREATE_DOCUMENT, i.intent.getAction()); assertEquals("名片庫備份.json", i.intent.getStringExtra(Intent.EXTRA_TITLE));
        Uri to = Uri.parse("content://docs/1"); ByteArrayOutputStream out = new ByteArrayOutputStream();
        shadowOf(a.getContentResolver()).registerOutputStream(to, out);
        a.onActivityResult(i.requestCode, Activity.RESULT_OK, new Intent().setData(to));
        for (int k = 0; k < 100 && shadowOf(a.web).getLastEvaluatedJavascript() == null; k++) { Thread.sleep(20); shadowOf(android.os.Looper.getMainLooper()).idle(); }
        assertArrayEquals(data, out.toByteArray());
        assertTrue(shadowOf(a.web).getLastEvaluatedJavascript().contains("CardApp.saved('ok')"));
        assertFalse(b.tmp().exists()); // 個資不留在暫存區
    }

    @Test public void prefillsANewContact() throws Exception {
        Intent i = MainActivity.contactIntent(new JSONObject("{name:'林雅婷',company:'星河光電',title:'採購部 專員',address:'新竹市',website:'www.x.tw',notes:'',phones:[{type:'mobile',number:'0912'},{type:'tel',number:'03,215'},{type:'fax',number:'04'}],emails:['a@b.tw']}"));
        assertEquals(ContactsContract.Intents.Insert.ACTION, i.getAction());
        assertEquals("林雅婷", i.getStringExtra(ContactsContract.Intents.Insert.NAME)); assertFalse(i.hasExtra(ContactsContract.Intents.Insert.NOTES));
        ArrayList<ContentValues> d = i.getParcelableArrayListExtra(ContactsContract.Intents.Insert.DATA);
        assertEquals(5, d.size());
        assertEquals("0912", d.get(0).getAsString(CommonDataKinds.Phone.NUMBER)); assertEquals(CommonDataKinds.Phone.TYPE_MOBILE, (int) d.get(0).getAsInteger(CommonDataKinds.Phone.TYPE));
        assertEquals(CommonDataKinds.Phone.TYPE_FAX_WORK, (int) d.get(2).getAsInteger(CommonDataKinds.Phone.TYPE)); assertEquals("a@b.tw", d.get(3).getAsString(CommonDataKinds.Email.ADDRESS));
    }

    @Test public void backKeyAsksThePageFirst() {
        a.onBackPressed(); shadowOf(android.os.Looper.getMainLooper()).idle();
        assertTrue(shadowOf(a.web).getLastEvaluatedJavascript().contains("CardApp.back()"));
        assertFalse(a.isFinishing());
    }
}
