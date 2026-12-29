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
 * notification) that runs one EyeCycle immediately on start and
 * then every five minutes — refresh the probe list through
 * whichever relay answers, knock on every edge, hand the results
 * to the core through the first relay that takes them. Results
 * that cannot be delivered wait in {@code pending} for the next
 * cycle; nothing is ever reported anywhere else, and the core's
 * own address is never stored here — only edge addresses, which
 * are public by design.
 *
 * The service is a thin shell: the cycle itself is EyeCycle (pure
 * Java, JVM-tested), this class owns the Android pieces — the
 * notification, the scheduler, the persisted state (edge list,
 * this install's eye ID, and the last cycle's honest outcome,
 * which is what the activity shows its owner).
 */
public final class EyeService extends Service {

    private static final String CHANNEL_ID = "eye-status";
    private static final int NOTIFICATION_ID = 1;
    private static final String KEY_EDGES_SPEC = "edges_spec";
    static final String KEY_EYE_ID = "eye_id";
    static final String KEY_LAST_OUTCOME = "last_outcome";

    private ScheduledExecutorService scheduler;
    private List<EyeProbe.Edge> edges = new ArrayList<>();
    private final List<EyeProbe.Result> pending = new ArrayList<>();

    @Override
    public void onCreate() {
        super.onCreate();
        edges = loadEdges();
        eyeId();
        startInForeground();
        scheduler = Executors.newSingleThreadScheduledExecutor();
        scheduler.scheduleWithFixedDelay(new Runnable() {
            @Override
            public void run() {
                runCycle();
            }
        }, EyeCycle.INITIAL_DELAY_SECONDS, EyeCycle.PERIOD_SECONDS,
                TimeUnit.SECONDS);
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

    /** This install's eye ID: minted once, then kept for the
     * life of the install, so the core always knows which phone
     * a report came from and no two phones share a witness row. */
    private String eyeId() {
        String id = prefs().getString(KEY_EYE_ID, null);
        if (!EyeIdentity.isValid(id)) {
            id = EyeIdentity.generate();
            prefs().edit().putString(KEY_EYE_ID, id).apply();
        }
        return id;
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

    private EyeCycle.Store store() {
        return new EyeCycle.Store() {
            @Override
            public void saveEdgesSpec(String spec) {
                prefs().edit().putString(KEY_EDGES_SPEC, spec)
                        .apply();
            }

            @Override
            public void saveLastOutcome(String stored) {
                prefs().edit().putString(KEY_LAST_OUTCOME, stored)
                        .apply();
            }
        };
    }

    /**
     * The token this install works under: pasted once by the
     * owner (fetched from the bot), stored in the app's private
     * preferences, never compiled in — the public build ships
     * tokenless (see EyeToken). Null until it exists.
     */
    private String token() {
        String t = prefs().getString(MainActivity.KEY_TOKEN, null);
        return EyeToken.isValid(t) ? t : null;
    }

    private void runCycle() {
        String token = token();
        if (token == null) {
            // No token yet: there is nothing this cycle may say
            // and nowhere it may say it. The outcome still records
            // WHY it was quiet, so the screen never claims health
            // it does not have (the v1.0 lesson, applied to the
            // tokenless build).
            try {
                store().saveLastOutcome(EyeCycle.Outcome.failed(
                        System.currentTimeMillis(), "MissingToken",
                        0).toStoreString());
            } catch (RuntimeException ignored) {
                // The activity's own token check covers this case
                // even if the record itself cannot be written.
            }
            return;
        }
        try {
            EyeCycle.Outcome outcome = EyeCycle.run(
                    edges, token, eyeId(),
                    pending, store());
            edges = outcome.edgesUsed;
        } catch (RuntimeException e) {
            // A bad cycle is no longer a silent cycle: its failure
            // is the outcome the owner sees, and the next cycle
            // still runs on schedule.
            try {
                int waiting;
                synchronized (pending) {
                    waiting = pending.size();
                }
                store().saveLastOutcome(EyeCycle.Outcome.failed(
                        System.currentTimeMillis(),
                        e.getClass().getSimpleName(),
                        waiting).toStoreString());
            } catch (RuntimeException ignored) {
                // Nothing left to record with; the next cycle is
                // five minutes away either way.
            }
        }
    }
}
