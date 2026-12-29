package com.j4m.eye;

import android.app.Activity;
import android.content.Context;
import android.content.Intent;
import android.content.SharedPreferences;
import android.net.Uri;
import android.os.Build;
import android.os.Bundle;
import android.os.PowerManager;
import android.provider.Settings;
import android.view.Gravity;
import android.view.View;
import android.widget.Button;
import android.widget.LinearLayout;
import android.widget.TextView;

import java.text.SimpleDateFormat;
import java.util.Date;
import java.util.Locale;

/**
 * The whole interface: one honest paragraph, one button, one
 * status line. The person holding this phone was asked for exactly
 * one favour — install, tap start, tap Allow once — and this
 * screen is shaped so that favour takes under a minute and never
 * has to be repeated.
 */
public final class MainActivity extends Activity {

    static final String PREFS = "eye";
    static final String KEY_STARTED = "started";

    private TextView status;
    private Button startButton;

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

        status = new TextView(this);
        status.setTextSize(16);
        status.setGravity(Gravity.CENTER);
        status.setPadding(0, pad, 0, 0);
        root.addView(status);

        setContentView(root);
        if (prefs().getBoolean(KEY_STARTED, false)) {
            showStatus();
        }
    }

    @Override
    protected void onResume() {
        super.onResume();
        // Coming back to the screen re-reads the last cycle's
        // outcome, so what the owner sees is never staler than the
        // service's own record.
        if (prefs().getBoolean(KEY_STARTED, false)) {
            showStatus();
        }
    }

    private SharedPreferences prefs() {
        return getSharedPreferences(PREFS, Context.MODE_PRIVATE);
    }

    private void start() {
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
        Intent svc = new Intent(this, EyeService.class);
        if (Build.VERSION.SDK_INT >= 26) {
            startForegroundService(svc);
        } else {
            startService(svc);
        }
        prefs().edit().putBoolean(KEY_STARTED, true).apply();
        showStatus();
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
