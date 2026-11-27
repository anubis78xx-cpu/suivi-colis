package fr.suivicolis.app;

import android.app.Activity;
import android.app.AlertDialog;
import android.app.PendingIntent;
import android.content.BroadcastReceiver;
import android.content.ClipData;
import android.content.ClipboardManager;
import android.content.Context;
import android.content.Intent;
import android.content.IntentFilter;
import android.content.pm.PackageInfo;
import android.content.pm.PackageInstaller;
import android.graphics.Color;
import android.net.Uri;
import android.os.Build;
import android.os.Bundle;
import android.view.View;
import android.view.WindowInsets;
import android.webkit.JavascriptInterface;
import android.webkit.WebChromeClient;
import android.webkit.WebResourceRequest;
import android.webkit.WebSettings;
import android.webkit.WebView;
import android.webkit.WebViewClient;
import android.widget.FrameLayout;
import android.widget.Toast;

import org.json.JSONObject;

import java.io.ByteArrayOutputStream;
import java.io.File;
import java.io.FileInputStream;
import java.io.FileOutputStream;
import java.io.InputStream;
import java.io.OutputStream;
import java.net.HttpURLConnection;
import java.net.URL;
import java.nio.charset.StandardCharsets;
import java.security.MessageDigest;
import java.util.Iterator;
import java.util.concurrent.ExecutorService;
import java.util.concurrent.Executors;

/**
 * Suivi Colis on the phone. The page is the same as on the PC (assets/index.html, built
 * from colis/ui.html); assets/android_api.js gives it the API the PC app gives it, and
 * this class gives that script what a page alone cannot do: network calls to any site,
 * a private data file, links in the phone's browser, the clipboard, and installing a
 * new version of the app downloaded from your own server.
 */
public class MainActivity extends Activity {

    private static final String UA = "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
            + "(KHTML, like Gecko) Chrome/140.0 Safari/537.36";
    private static final String INSTALL_DONE = "fr.suivicolis.app.INSTALL_DONE";
    private static final String BG = "#0b1220";

    private WebView web;
    private final ExecutorService pool = Executors.newFixedThreadPool(6);
    private final Object fileLock = new Object();
    private BroadcastReceiver installReceiver;

    @Override
    protected void onCreate(Bundle savedInstanceState) {
        super.onCreate(savedInstanceState);
        getWindow().setStatusBarColor(Color.parseColor(BG));
        getWindow().setNavigationBarColor(Color.parseColor(BG));

        FrameLayout root = new FrameLayout(this);
        root.setBackgroundColor(Color.parseColor(BG));
        web = new WebView(this);
        web.setBackgroundColor(Color.parseColor(BG));
        root.addView(web);
        setContentView(root);
        // Android 15 draws apps under the status and navigation bars: keep the page clear of them
        root.setOnApplyWindowInsetsListener((v, insets) -> {
            if (Build.VERSION.SDK_INT >= 30) {
                android.graphics.Insets bars = insets.getInsets(WindowInsets.Type.systemBars() | WindowInsets.Type.ime());
                v.setPadding(bars.left, bars.top, bars.right, bars.bottom);
            } else {
                v.setPadding(insets.getSystemWindowInsetLeft(), insets.getSystemWindowInsetTop(),
                        insets.getSystemWindowInsetRight(), insets.getSystemWindowInsetBottom());
            }
            return insets;
        });

        WebSettings s = web.getSettings();
        s.setJavaScriptEnabled(true);
        s.setDomStorageEnabled(true);
        s.setAllowFileAccess(false);
        web.addJavascriptInterface(new Bridge(), "Native");
        web.setWebChromeClient(new WebChromeClient());  // alert / confirm / prompt as phone dialogs
        web.setWebViewClient(new WebViewClient() {
            @Override
            public boolean shouldOverrideUrlLoading(WebView view, WebResourceRequest request) {
                Uri uri = request.getUrl();
                if (uri.toString().startsWith("file:///android_asset/")) return false;
                openOutside(uri);
                return true;
            }
        });
        web.loadUrl("file:///android_asset/index.html");

        installReceiver = new BroadcastReceiver() {
            @Override
            public void onReceive(Context ctx, Intent intent) {
                onInstallStatus(intent);
            }
        };
        IntentFilter filter = new IntentFilter(INSTALL_DONE);
        if (Build.VERSION.SDK_INT >= 33) registerReceiver(installReceiver, filter, Context.RECEIVER_NOT_EXPORTED);
        else registerReceiver(installReceiver, filter);
    }

    private void openOutside(Uri uri) {
        try {
            startActivity(new Intent(Intent.ACTION_VIEW, uri));
        } catch (Exception ignored) {
            // no app for this link
        }
    }

    private void js(String code) {
        web.post(() -> web.evaluateJavascript(code, null));
    }

    private File dataFile() {
        return new File(getFilesDir(), "colis.json");
    }

    private static String readAll(InputStream in) throws Exception {
        ByteArrayOutputStream out = new ByteArrayOutputStream();
        byte[] buf = new byte[16384];
        int n;
        while ((n = in.read(buf)) > 0) out.write(buf, 0, n);
        return out.toString("UTF-8");
    }

    /** What the page's script can call, as window.Native.* */
    private class Bridge {

        /** Any web request; the answer comes back through window.__nativeHttp(id, status, text). */
        @JavascriptInterface
        public void http(int id, String method, String url, String headersJson, String body) {
            pool.execute(() -> {
                int status;
                String text;
                HttpURLConnection c = null;
                try {
                    c = (HttpURLConnection) new URL(url).openConnection();
                    c.setConnectTimeout(20000);
                    c.setReadTimeout(25000);
                    c.setRequestMethod(method);
                    c.setRequestProperty("User-Agent", UA);
                    c.setRequestProperty("Accept", "application/json");
                    c.setRequestProperty("Accept-Language", "fr-FR,fr;q=0.9");
                    JSONObject h = new JSONObject(headersJson == null || headersJson.isEmpty() ? "{}" : headersJson);
                    for (Iterator<String> it = h.keys(); it.hasNext(); ) {
                        String k = it.next();
                        c.setRequestProperty(k, h.getString(k));
                    }
                    if (body != null && !body.isEmpty() && !"GET".equals(method)) {
                        c.setDoOutput(true);
                        try (OutputStream os = c.getOutputStream()) {
                            os.write(body.getBytes(StandardCharsets.UTF_8));
                        }
                    }
                    status = c.getResponseCode();
                    InputStream in = status >= 400 ? c.getErrorStream() : c.getInputStream();
                    text = in == null ? "" : readAll(in);
                } catch (Exception e) {
                    status = -1;
                    text = e.getClass().getSimpleName();
                } finally {
                    if (c != null) c.disconnect();
                }
                js("window.__nativeHttp(" + id + "," + status + "," + JSONObject.quote(text) + ")");
            });
        }

        @JavascriptInterface
        public String load() {
            synchronized (fileLock) {
                File f = dataFile();
                if (!f.exists()) return "{}";
                try (InputStream in = new FileInputStream(f)) {
                    return readAll(in);
                } catch (Exception e) {
                    return "{}";
                }
            }
        }

        @JavascriptInterface
        public void save(String json) {
            synchronized (fileLock) {
                File tmp = new File(getFilesDir(), "colis.json.tmp");
                try (OutputStream out = new FileOutputStream(tmp)) {
                    out.write(json.getBytes(StandardCharsets.UTF_8));
                } catch (Exception e) {
                    return;
                }
                //noinspection ResultOfMethodCallIgnored
                tmp.renameTo(dataFile());
            }
        }

        /** Settings set at build time (sync code of the PC, update address). */
        @JavascriptInterface
        public String config() {
            try (InputStream in = getAssets().open("config.json")) {
                return readAll(in);
            } catch (Exception e) {
                return "{}";
            }
        }

        @JavascriptInterface
        public String md5(String text) {
            try {
                byte[] d = MessageDigest.getInstance("MD5").digest(text.getBytes(StandardCharsets.UTF_8));
                StringBuilder sb = new StringBuilder();
                for (byte b : d) sb.append(String.format("%02x", b));
                return sb.toString();
            } catch (Exception e) {
                return "";
            }
        }

        @JavascriptInterface
        public void openUrl(String url) {
            runOnUiThread(() -> openOutside(Uri.parse(url)));
        }

        @JavascriptInterface
        public void copy(String text) {
            runOnUiThread(() -> {
                ClipboardManager cm = (ClipboardManager) getSystemService(CLIPBOARD_SERVICE);
                cm.setPrimaryClip(ClipData.newPlainText("Numéro de suivi", text));
            });
        }

        @JavascriptInterface
        public String appVersion() {
            try {
                PackageInfo pi = getPackageManager().getPackageInfo(getPackageName(), 0);
                long code = Build.VERSION.SDK_INT >= 28 ? pi.getLongVersionCode() : pi.versionCode;
                return new JSONObject().put("code", code).put("name", pi.versionName).toString();
            } catch (Exception e) {
                return "{\"code\":0,\"name\":\"?\"}";
            }
        }

        @JavascriptInterface
        public void installUpdate(String url) {
            pool.execute(() -> downloadAndInstall(url));
        }
    }

    /* ------------------------------------------------------------ update */

    private void progress(int pct, String msg) {
        js("window.updateProgress && window.updateProgress(" + pct + "," + (msg == null ? "null" : JSONObject.quote(msg)) + ")");
    }

    private void downloadAndInstall(String url) {
        File apk = new File(getCacheDir(), "update.apk");
        HttpURLConnection c = null;
        try {
            c = (HttpURLConnection) new URL(url).openConnection();
            c.setConnectTimeout(20000);
            c.setReadTimeout(60000);
            int status = c.getResponseCode();
            if (status != 200) throw new Exception("erreur " + status);
            long total = c.getContentLengthLong();
            try (InputStream in = c.getInputStream(); OutputStream out = new FileOutputStream(apk)) {
                byte[] buf = new byte[65536];
                long got = 0;
                int n, last = -1;
                while ((n = in.read(buf)) > 0) {
                    out.write(buf, 0, n);
                    got += n;
                    int pct = total > 0 ? (int) (got * 100 / total) : 0;
                    if (pct != last) {
                        last = pct;
                        progress(pct, null);
                    }
                }
            }
        } catch (Exception e) {
            progress(0, "Téléchargement impossible (" + e.getMessage() + "). Réessaie plus tard.");
            return;
        } finally {
            if (c != null) c.disconnect();
        }
        progress(100, "Installation… confirme sur l'écran d'Android.");
        try {
            PackageInstaller installer = getPackageManager().getPackageInstaller();
            PackageInstaller.SessionParams params = new PackageInstaller.SessionParams(
                    PackageInstaller.SessionParams.MODE_FULL_INSTALL);
            params.setAppPackageName(getPackageName());
            if (Build.VERSION.SDK_INT >= 31) {
                params.setRequireUserAction(PackageInstaller.SessionParams.USER_ACTION_NOT_REQUIRED);
            }
            int sessionId = installer.createSession(params);
            try (PackageInstaller.Session session = installer.openSession(sessionId)) {
                try (InputStream in = new FileInputStream(apk);
                     OutputStream out = session.openWrite("suivicolis.apk", 0, apk.length())) {
                    byte[] buf = new byte[65536];
                    int n;
                    while ((n = in.read(buf)) > 0) out.write(buf, 0, n);
                    session.fsync(out);
                }
                Intent done = new Intent(INSTALL_DONE).setPackage(getPackageName());
                int flags = PendingIntent.FLAG_UPDATE_CURRENT | (Build.VERSION.SDK_INT >= 31 ? PendingIntent.FLAG_MUTABLE : 0);
                PendingIntent pi = PendingIntent.getBroadcast(this, sessionId, done, flags);
                session.commit(pi.getIntentSender());
            }
        } catch (Exception e) {
            progress(0, "Installation impossible (" + e.getMessage() + ").");
        }
    }

    private void onInstallStatus(Intent intent) {
        int status = intent.getIntExtra(PackageInstaller.EXTRA_STATUS, PackageInstaller.STATUS_FAILURE);
        if (status == PackageInstaller.STATUS_PENDING_USER_ACTION) {
            Intent confirm = intent.getParcelableExtra(Intent.EXTRA_INTENT);
            if (confirm != null) {
                confirm.addFlags(Intent.FLAG_ACTIVITY_NEW_TASK);
                try {
                    startActivity(confirm);
                } catch (Exception e) {
                    progress(0, "Android refuse d'ouvrir l'installation.");
                }
            }
        } else if (status == PackageInstaller.STATUS_SUCCESS) {
            Toast.makeText(this, "Suivi Colis est à jour", Toast.LENGTH_LONG).show();
        } else if (status == PackageInstaller.STATUS_FAILURE_ABORTED) {
            progress(0, "Installation annulée. Touche Installer pour recommencer.");
        } else {
            String msg = intent.getStringExtra(PackageInstaller.EXTRA_STATUS_MESSAGE);
            progress(0, "Installation impossible" + (msg != null ? " : " + msg : "") + ".");
            new AlertDialog.Builder(this)
                    .setTitle("Mise à jour")
                    .setMessage("Si Android bloque l'installation, autorise « Installer des applis inconnues » "
                            + "pour Suivi Colis dans les réglages, puis réessaie.")
                    .setPositiveButton("OK", null)
                    .show();
        }
    }

    /* ------------------------------------------------------------ lifecycle */

    @Override
    public void onBackPressed() {
        // A dialog open in the page closes first; otherwise the app goes to the background
        web.evaluateJavascript("(() => { const d = document.querySelector('dialog[open]'); if (d) { d.close(); return 1; } return 0; })()",
                r -> {
                    if (!"1".equals(r)) moveTaskToBack(true);
                });
    }

    @Override
    protected void onDestroy() {
        try {
            unregisterReceiver(installReceiver);
        } catch (Exception ignored) {
            // already gone
        }
        pool.shutdownNow();
        if (web != null) {
            web.setVisibility(View.GONE);
            web.destroy();
        }
        super.onDestroy();
    }
}
