package com.j4m.eye;

import android.app.Notification;
import android.app.NotificationChannel;
import android.app.NotificationManager;
import android.app.Service;
import android.content.Context;
import android.content.Intent;
import android.content.SharedPreferences;
import android.content.pm.ServiceInfo;
import android.os.Build;
import android.os.IBinder;

import java.util.ArrayList;
import java.util.List;
import java.util.concurrent.Executors;
import java.util.concurrent.ScheduledExecutorService;
import java.util.concurrent.TimeUnit;

/**
 * The checker itself: a foreground service (Android insists a
 * long-lived checker be visible, hence the small permanent
 * notification) that wakes every five minutes and runs one cycle —
 * refresh the probe list through whichever relay answers, knock on
 * every edge, hand the results to the core through the first relay
 * that takes them. Results that cannot be delivered wait in
 * {@code pending} for the next cycle; nothing is ever reported
 * anywhere else, and the core's own address is never stored here —
 * only edge addresses, which are public by design.
 */
public final class EyeService extends Service {

    private static final String CHANNEL_ID = "eye-status";
    private static final int NOTIFICATION_ID = 1;
    private static final String KEY_EDGES_SPEC = "edges_spec";
    private static final long CYCLE_MINUTES = 5;

    private ScheduledExecutorService scheduler;
    private List<EyeProbe.Edge> edges = new ArrayList<>();
    private final List<EyeProbe.Result> pending = new ArrayList<>();

    @Override
    public void onCreate() {
        super.onCreate();
        edges = loadEdges();
        startInForeground();
        scheduler = Executors.newSingleThreadScheduledExecutor();
        scheduler.scheduleWithFixedDelay(new Runnable() {
            @Override
            public void run() {
                runCycle();
            }
        }, 0, CYCLE_MINUTES, TimeUnit.MINUTES);
    }

    @Override
    public int onStartCommand(Intent intent, int flags, int startId) {
        // Sticky: if Android kills the process under pressure, it
        // brings the checker back on its own.
        return START_STICKY;
    }

    @Override
    public void onDestroy() {
        if (scheduler != null) {
            scheduler.shutdownNow();
        }
        super.onDestroy();
    }

    @Override
    public IBinder onBind(Intent intent) {
        return null;
    }

    private void startInForeground() {
        NotificationManager nm = (NotificationManager)
                getSystemService(Context.NOTIFICATION_SERVICE);
        if (nm != null && Build.VERSION.SDK_INT >= 26) {
            nm.createNotificationChannel(new NotificationChannel(
                    CHANNEL_ID, "بررسی اتصال",
                    NotificationManager.IMPORTANCE_LOW));
        }
        Notification notification =
                new Notification.Builder(this, CHANNEL_ID)
                        .setContentTitle("بررسی اتصال")
                        .setContentText("بررسی دسترسی سرورها فعال است")
                        .setSmallIcon(android.R.drawable.stat_sys_upload)
                        .setOngoing(true)
                        .build();
        if (Build.VERSION.SDK_INT >= 29) {
            startForeground(NOTIFICATION_ID, notification,
                    ServiceInfo.FOREGROUND_SERVICE_TYPE_DATA_SYNC);
        } else {
            startForeground(NOTIFICATION_ID, notification);
        }
    }

    private SharedPreferences prefs() {
        return getSharedPreferences(MainActivity.PREFS,
                Context.MODE_PRIVATE);
    }

    /** The working list: the last one the core gave us, else the
     * build-time bootstrap. */
    private List<EyeProbe.Edge> loadEdges() {
        String spec = prefs().getString(KEY_EDGES_SPEC, null);
        List<EyeProbe.Edge> cached = EyeProbe.parseSpec(spec);
        if (!cached.isEmpty()) {
            return cached;
        }
        return EyeProbe.parseSpec(BuildConfig.BOOTSTRAP_SPEC);
    }

    private void runCycle() {
        try {
            List<EyeProbe.Edge> fetched =
                    EyeProbe.fetchEdges(edges, BuildConfig.EYE_TOKEN);
            if (fetched != null && !fetched.isEmpty()) {
                edges = fetched;
                prefs().edit().putString(KEY_EDGES_SPEC,
                        EyeProbe.formatSpec(fetched)).apply();
            }
            List<EyeProbe.Result> fresh = new ArrayList<>();
            for (EyeProbe.Edge edge : edges) {
                fresh.add(EyeProbe.probe(edge));
            }
            synchronized (pending) {
                pending.addAll(fresh);
                List<EyeProbe.Result> delivered = EyeProbe.reportAll(
                        edges, BuildConfig.EYE_TOKEN,
                        new ArrayList<>(pending));
                pending.removeAll(delivered);
            }
        } catch (RuntimeException ignored) {
            // A bad cycle is just a quiet cycle: the next one runs
            // in five minutes, and unexplained silence is a state
            // the core already knows how to read.
        }
    }
}
