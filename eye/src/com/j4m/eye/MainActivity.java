package com.j4m.eye;

import android.app.Activity;
import android.app.PendingIntent;
import android.content.Context;
import android.content.Intent;
import android.content.SharedPreferences;
import android.content.pm.PackageInstaller;
import android.net.Uri;
import android.os.Build;
import android.os.Bundle;
import android.os.PowerManager;
import android.provider.Settings;
import android.view.Gravity;
import android.view.View;
import android.widget.Button;
import android.widget.EditText;
import android.widget.LinearLayout;
import android.widget.TextView;

import java.io.InputStream;
import java.io.OutputStream;
import java.net.HttpURLConnection;
import java.net.URL;
import java.text.SimpleDateFormat;
import java.util.Date;
import java.util.Locale;

/**
 * The whole interface: one honest paragraph, a one-time token
 * field (only until a token is stored), one start button, one
 * update button, one status line. The person holding this phone
 * was asked for exactly one favour — install, paste the token
 * from the bot once, tap start, tap Allow once — and this screen
 * is shaped so that favour takes under a minute and never has to
 * be repeated.
 *
 * Since the public release (v1.2) the app also keeps itself
 * current: opening it checks the project's GitHub Releases for a
 * newer version, and the «به‌روزرسانی» button fetches and stages
 * it. Android still shows its own install confirmation — for a
 * sideloaded app that single tap is the platform's rule, and it
 * is the only step left to the owner; everything before it is
 * the app's work, so nobody ever has to be sent a file again.
 */
public final class MainActivity extends Activity {

    static final String PREFS = "eye";
    static final String KEY_STARTED = "started";
    static final String KEY_TOKEN = "eye_token";

    private TextView status;
    private Button startButton;
    private Button updateButton;
    private LinearLayout tokenBox;
    private EditText tokenField;
    /** Latest version code the update check found; -1 = unknown. */
    private volatile int latestCode = -1;
    /** True while a download/install is being staged. */
    private volatile boolean updating = false;

    @Override
    protected void onCreate(Bundle savedInstanceState) {
        super.onCreate(savedInstanceState);

        float density = getResources().getDisplayMetrics().density;
        int pad = (int) (24 * density);
        LinearLayout root = new LinearLayout(this);
        root.setOrientation(LinearLayout.VERTICAL);
        root.setPadding(pad, pad, pad, pad);

        TextView title = new TextView(this);
        title.setText("بررسی اتصال");
        title.setTextSize(26);
        title.setGravity(Gravity.CENTER);
        root.addView(title);

        TextView explain = new TextView(this);
        explain.setText("این برنامه هر پنج دقیقه یک بار بررسی می‌کند"
                + " که سرورهای ما از داخل ایران در دسترس‌اند یا نه و"
                + " فقط همین نتیجه را برای ما می‌فرستد.\n\n"
                + "هیچ اطلاعاتی از گوشی شما جمع‌آوری نمی‌شود و هیچ"
                + " فیلترشکنی روی گوشی شما اجرا نمی‌شود؛ گوشی شما"
                + " فقط نگاه می‌کند و خبر می‌دهد.");
        explain.setTextSize(16);
        explain.setPadding(0, pad, 0, pad);
        root.addView(explain);

        // The one-time token entry: visible only while no token
        // is stored. The public build ships tokenless; the token
        // comes from the bot («توکن اپ چشم») and is pasted here
        // exactly once — the app keeps it from then on.
        tokenBox = new LinearLayout(this);
        tokenBox.setOrientation(LinearLayout.VERTICAL);
        TextView tokenLabel = new TextView(this);
        tokenLabel.setText("توکن اپ چشم رو از بات J4M بگیر"
                + " (دکمهٔ «توکن اپ چشم») و اینجا بچسبون —"
                + " فقط یه بار لازمه:");
        tokenLabel.setTextSize(16);
        tokenBox.addView(tokenLabel);
        tokenField = new EditText(this);
        tokenField.setHint("توکن");
        tokenField.setSingleLine(true);
        tokenBox.addView(tokenField);
        Button saveTokenButton = new Button(this);
        saveTokenButton.setText("ذخیرهٔ توکن");
        saveTokenButton.setTextSize(17);
        saveTokenButton.setOnClickListener(new View.OnClickListener() {
            @Override
            public void onClick(View v) {
                saveToken();
            }
        });
        tokenBox.addView(saveTokenButton);
        tokenBox.setPadding(0, 0, 0, pad);
        root.addView(tokenBox);

        startButton = new Button(this);
        startButton.setText("شروع بررسی");
        startButton.setTextSize(18);
        startButton.setOnClickListener(new View.OnClickListener() {
            @Override
            public void onClick(View v) {
                start();
            }
        });
        root.addView(startButton);

        updateButton = new Button(this);
        updateButton.setText("به‌روزرسانی");
        updateButton.setTextSize(17);
        updateButton.setOnClickListener(new View.OnClickListener() {
            @Override
            public void onClick(View v) {
                onUpdateClicked();
            }
        });
        root.addView(updateButton);

        status = new TextView(this);
        status.setTextSize(16);
        status.setGravity(Gravity.CENTER);
        status.setPadding(0, pad, 0, 0);
        root.addView(status);

        setContentView(root);
        refreshTokenBox();
        if (prefs().getBoolean(KEY_STARTED, false)) {
            showStatus();
        }
        handleInstallerStatus(getIntent());
        // The automatic half of self-update: merely opening the
        // app checks for a newer release, quietly, and only the
        // button's label changes when one is waiting.
        checkForUpdate(false);
    }

    @Override
    protected void onResume() {
        super.onResume();
        // Coming back to the screen re-reads the last cycle's
        // outcome, so what the owner sees is never staler than the
        // service's own record.
        refreshTokenBox();
        if (prefs().getBoolean(KEY_STARTED, false)) {
            showStatus();
        }
    }

    @Override
    protected void onNewIntent(Intent intent) {
        super.onNewIntent(intent);
        setIntent(intent);
        handleInstallerStatus(intent);
    }

    private SharedPreferences prefs() {
        return getSharedPreferences(PREFS, Context.MODE_PRIVATE);
    }

    private String storedToken() {
        String t = prefs().getString(KEY_TOKEN, null);
        return EyeToken.isValid(t) ? t : null;
    }

    private void refreshTokenBox() {
        tokenBox.setVisibility(
                storedToken() == null ? View.VISIBLE : View.GONE);
    }

    private void saveToken() {
        String cleaned = EyeToken.clean(
                tokenField.getText().toString());
        if (cleaned == null) {
            status.setText("این توکن درست نیست — از بات دوباره"
                    + " کپی کن و بچسبون.");
            return;
        }
        prefs().edit().putString(KEY_TOKEN, cleaned).apply();
        refreshTokenBox();
        if (prefs().getBoolean(KEY_STARTED, false)) {
            // The upgrade path: the checker was already started
            // (under an older build) and is waiting for exactly
            // this — wake it so the first token-bearing cycle
            // runs now, not in five minutes.
            kickService();
            showStatus();
        } else {
            status.setText("توکن ذخیره شد — حالا «شروع بررسی»"
                    + " رو بزن.");
        }
    }

    private void kickService() {
        Intent svc = new Intent(this, EyeService.class);
        if (Build.VERSION.SDK_INT >= 26) {
            startForegroundService(svc);
        } else {
            startService(svc);
        }
    }

    private void start() {
        if (storedToken() == null) {
            refreshTokenBox();
            status.setText("اول توکن رو از بات بگیر و بالا"
                    + " بچسبون؛ بعد شروع می‌کنیم.");
            return;
        }
        // The one system question: may this app keep working with
        // the screen off? Without the exemption Android puts the
        // checker to sleep and the eye goes quiet — which the core
        // reads as an alarm, so the exemption is the favour that
        // makes the rest possible.
        PowerManager pm =
                (PowerManager) getSystemService(Context.POWER_SERVICE);
        if (pm != null
                && !pm.isIgnoringBatteryOptimizations(getPackageName())) {
            Intent ask = new Intent(
                    Settings.ACTION_REQUEST_IGNORE_BATTERY_OPTIMIZATIONS,
                    Uri.parse("package:" + getPackageName()));
            try {
                startActivity(ask);
            } catch (RuntimeException ignored) {
                // Some builds hide the dialog; the service still
                // starts, and Android's own settings remain open
                // to the owner if it ever matters.
            }
        }
        kickService();
        prefs().edit().putBoolean(KEY_STARTED, true).apply();
        showStatus();
    }

    // -- self-update ---------------------------------------------------

    /**
     * Ask the releases page what the newest version is. Quiet
     * when {@code fromButton} is false (the automatic check on
     * open): only a waiting update changes anything on screen.
     */
    private void checkForUpdate(final boolean fromButton) {
        new Thread(new Runnable() {
            @Override
            public void run() {
                int found = -1;
                try {
                    HttpURLConnection conn = (HttpURLConnection)
                            new URL(EyeUpdate.VERSION_URL)
                                    .openConnection();
                    conn.setConnectTimeout(5000);
                    conn.setReadTimeout(5000);
                    conn.setRequestProperty("User-Agent", "j4m-eye");
                    if (conn.getResponseCode() == 200) {
                        java.io.ByteArrayOutputStream buf =
                                new java.io.ByteArrayOutputStream();
                        InputStream in = conn.getInputStream();
                        byte[] chunk = new byte[2048];
                        int n;
                        while ((n = in.read(chunk)) != -1) {
                            buf.write(chunk, 0, n);
                        }
                        found = EyeUpdate.parseLatestVersionCode(
                                buf.toString("UTF-8"));
                    }
                    conn.disconnect();
                } catch (Exception ignored) {
                    // No answer: nothing to offer, nothing to claim.
                }
                final int latest = found;
                runOnUiThread(new Runnable() {
                    @Override
                    public void run() {
                        if (latest > 0) {
                            latestCode = latest;
                        }
                        if (EyeUpdate.isNewer(latestCode,
                                BuildConfig.VERSION_CODE)) {
                            updateButton.setText("به‌روزرسانی"
                                    + " (نسخهٔ تازه آماده است)");
                            if (fromButton) {
                                downloadAndInstall();
                            }
                        } else if (fromButton) {
                            status.setText("اپ به‌روز است — نسخهٔ"
                                    + " تازه‌ای نیست.");
                        }
                    }
                });
            }
        }).start();
    }

    private void onUpdateClicked() {
        if (updating) {
            return;
        }
        if (EyeUpdate.isNewer(latestCode, BuildConfig.VERSION_CODE)) {
            downloadAndInstall();
        } else {
            checkForUpdate(true);
        }
    }

    /**
     * Fetch the latest APK and hand it to the platform installer.
     * PackageInstaller is the framework's own road for this — no
     * libraries: stream the download into an install session,
     * then commit it with a pending intent back to this activity.
     * The platform takes it from there and shows its install
     * confirmation; that one tap belongs to the owner.
     */
    private void downloadAndInstall() {
        updating = true;
        status.setText("در حال دریافت نسخهٔ تازه…");
        new Thread(new Runnable() {
            @Override
            public void run() {
                String failure = null;
                try {
                    HttpURLConnection conn = (HttpURLConnection)
                            new URL(EyeUpdate.APK_URL).openConnection();
                    conn.setConnectTimeout(10000);
                    conn.setReadTimeout(30000);
                    conn.setRequestProperty("User-Agent", "j4m-eye");
                    if (conn.getResponseCode() != 200) {
                        throw new IllegalStateException(
                                "HTTP " + conn.getResponseCode());
                    }
                    PackageInstaller installer =
                            getPackageManager().getPackageInstaller();
                    PackageInstaller.SessionParams params =
                            new PackageInstaller.SessionParams(
                                    PackageInstaller.SessionParams
                                            .MODE_FULL_INSTALL);
                    int sessionId = installer.createSession(params);
                    PackageInstaller.Session session =
                            installer.openSession(sessionId);
                    try {
                        OutputStream out = session.openWrite(
                                "j4m-eye.apk", 0, -1);
                        try {
                            InputStream in = conn.getInputStream();
                            byte[] chunk = new byte[8192];
                            int n;
                            while ((n = in.read(chunk)) != -1) {
                                out.write(chunk, 0, n);
                            }
                            session.fsync(out);
                        } finally {
                            out.close();
                        }
                        Intent back = new Intent(
                                MainActivity.this, MainActivity.class);
                        int flags = PendingIntent.FLAG_UPDATE_CURRENT;
                        if (Build.VERSION.SDK_INT >= 31) {
                            flags |= PendingIntent.FLAG_MUTABLE;
                        }
                        PendingIntent pending = PendingIntent
                                .getActivity(MainActivity.this, 0,
                                        back, flags);
                        session.commit(pending.getIntentSender());
                    } finally {
                        session.close();
                    }
                    conn.disconnect();
                } catch (Exception e) {
                    failure = e.getClass().getSimpleName();
                }
                final String failed = failure;
                runOnUiThread(new Runnable() {
                    @Override
                    public void run() {
                        updating = false;
                        if (failed != null) {
                            status.setText("به‌روزرسانی انجام نشد"
                                    + " (" + failed + ")؛ بعداً"
                                    + " دوباره تلاش کن.");
                        }
                    }
                });
            }
        }).start();
    }

    /**
     * The installer's verdict arrives back at this activity (it is
     * singleTop, and the session's pending intent points here).
     * PENDING_USER_ACTION carries the platform's own confirmation
     * intent — showing it is the owner's one tap.
     */
    private void handleInstallerStatus(Intent intent) {
        if (intent == null
                || !intent.hasExtra(PackageInstaller.EXTRA_STATUS)) {
            return;
        }
        int st = intent.getIntExtra(
                PackageInstaller.EXTRA_STATUS,
                PackageInstaller.STATUS_FAILURE);
        if (st == PackageInstaller.STATUS_PENDING_USER_ACTION) {
            Intent confirm = intent.getParcelableExtra(
                    Intent.EXTRA_INTENT);
            if (confirm != null) {
                startActivity(confirm);
            }
        } else if (st == PackageInstaller.STATUS_SUCCESS) {
            status.setText("نسخهٔ تازه نصب شد ✅");
        } else {
            String msg = intent.getStringExtra(
                    PackageInstaller.EXTRA_STATUS_MESSAGE);
            status.setText("نصب نسخهٔ تازه انجام نشد"
                    + (msg == null ? "" : ": " + msg));
        }
    }

    /**
     * The honest status: what the last cycle actually did, read
     * from the outcome the service persisted — never a bare
     * «فعال است». In v1.0 this line was printed from the started
     * flag alone, so it claimed health while every report had
     * failed on its way out; the owner trusted it, and so did we.
     * Now: no outcome yet means the first check is still running;
     * an outcome shows its time, which edges answered, and whether
     * the report was delivered.
     */
    private void showStatus() {
        startButton.setEnabled(false);
        if (storedToken() == null) {
            status.setText("توکن هنوز وارد نشده — از بات بگیرش"
                    + " و بالا بچسبون.");
            return;
        }
        EyeCycle.Outcome outcome = EyeCycle.Outcome.fromStoreString(
                prefs().getString(EyeService.KEY_LAST_OUTCOME, null));
        if (outcome == null) {
            status.setText("فعال است — اولین بررسی در حال انجام است…");
            return;
        }
        String time = new SimpleDateFormat("HH:mm", Locale.US)
                .format(new Date(outcome.atMs));
        StringBuilder sb = new StringBuilder();
        sb.append("آخرین بررسی: ").append(time);
        for (EyeProbe.Result r : outcome.results) {
            sb.append("\n").append(r.edge.name).append(": ");
            if (r.reachable) {
                sb.append("رسید (").append(r.latencyMs)
                        .append(" ms)");
            } else {
                sb.append("نرسید");
            }
        }
        sb.append("\n");
        if (outcome.error != null) {
            sb.append("این بررسی با خطا تمام شد؛ بررسی بعدی خودکار"
                    + " انجام می‌شود.");
        } else if (outcome.pending == 0 && outcome.delivered > 0) {
            sb.append("گزارش ارسال شد — دیگر کاری لازم نیست");
        } else if (outcome.delivered > 0) {
            sb.append("گزارش ناقص ارسال شد؛ بقیه در نوبت بعدی"
                    + " فرستاده می‌شود.");
        } else {
            sb.append("گزارش ارسال نشد؛ در نوبت بعدی دوباره تلاش"
                    + " می‌شود.");
        }
        status.setText(sb.toString());
    }
}
