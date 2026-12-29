package com.j4m.eye;

import java.util.ArrayList;
import java.util.List;

/**
 * One full check cycle, lifted out of the Android service so the
 * exact code the phone runs also runs on a plain JVM under test:
 * refresh the probe list through whichever relay answers, knock on
 * every edge, deliver what can be delivered under this install's
 * eye ID, and — the real-phone fix's point — produce an honest
 * Outcome that is persisted and shown to the owner. In v1.0 the
 * cycle lived inside the service and every failure was swallowed
 * on the spot; the screen said «فعال است» while nothing had ever
 * been sent. Now a cycle that sends nothing SAYS so, in the stored
 * outcome the activity renders.
 *
 * The cadence lives here too, as named constants the service
 * schedules by: the first cycle runs IMMEDIATELY when the service
 * starts (initial delay zero — tapping start must produce a report
 * the owner can watch land, not a five-minute wait), then one
 * cycle every five minutes.
 */
public final class EyeCycle {

    /** Delay before the first cycle: none. */
    public static final long INITIAL_DELAY_SECONDS = 0;
    /** The steady cadence, in seconds: five minutes. */
    public static final long PERIOD_SECONDS = 5 * 60;

    private EyeCycle() {
    }

    /**
     * The two writes a cycle owes its host: a refreshed probe list
     * to cache, and the outcome to show. The service backs this
     * with SharedPreferences; the tests back it with a map.
     */
    public interface Store {
        void saveEdgesSpec(String spec);

        void saveLastOutcome(String stored);
    }

    /** What one cycle did, in full — including when it did badly. */
    public static final class Outcome {
        /** When the cycle ran (epoch milliseconds). */
        public final long atMs;
        /** The list the cycle actually used (after any refresh). */
        public final List<EyeProbe.Edge> edgesUsed;
        /** True when the core's list replaced the working list. */
        public final boolean listRefreshed;
        /** This cycle's own probe results. */
        public final List<EyeProbe.Result> results;
        /** How many pending results (old + fresh) were delivered. */
        public final int delivered;
        /** How many are still waiting for a future cycle. */
        public final int pending;
        /** The failure that ended the cycle early, or null. */
        public final String error;

        Outcome(long atMs, List<EyeProbe.Edge> edgesUsed,
                boolean listRefreshed, List<EyeProbe.Result> results,
                int delivered, int pending, String error) {
            this.atMs = atMs;
            this.edgesUsed = edgesUsed;
            this.listRefreshed = listRefreshed;
            this.results = results;
            this.delivered = delivered;
            this.pending = pending;
            this.error = error;
        }

        /** An outcome for a cycle that died before it could run. */
        public static Outcome failed(long atMs, String error,
                                     int pending) {
            return new Outcome(atMs, new ArrayList<EyeProbe.Edge>(),
                    false, new ArrayList<EyeProbe.Result>(),
                    0, pending, error);
        }

        /**
         * The compact stored form the service persists and the
         * activity reads back:
         * atMs;delivered;pending;error;name:1:latency,name:0:-1
         * Edge names are ours (letters, digits, dashes), so the
         * separators cannot appear inside a field; the error is a
         * bare exception class name for the same reason.
         */
        public String toStoreString() {
            StringBuilder sb = new StringBuilder();
            sb.append(atMs).append(';')
                    .append(delivered).append(';')
                    .append(pending).append(';')
                    .append(error == null ? "" : error).append(';');
            for (int i = 0; i < results.size(); i++) {
                EyeProbe.Result r = results.get(i);
                if (i > 0) {
                    sb.append(',');
                }
                sb.append(r.edge.name).append(':')
                        .append(r.reachable ? '1' : '0').append(':')
                        .append(r.latencyMs);
            }
            return sb.toString();
        }

        /** Parse a stored outcome; null when it is not one. */
        public static Outcome fromStoreString(String stored) {
            if (stored == null) {
                return null;
            }
            try {
                String[] f = stored.split(";", -1);
                if (f.length != 5) {
                    return null;
                }
                long at = Long.parseLong(f[0]);
                int delivered = Integer.parseInt(f[1]);
                int pending = Integer.parseInt(f[2]);
                String error = f[3].isEmpty() ? null : f[3];
                List<EyeProbe.Result> results = new ArrayList<>();
                if (!f[4].isEmpty()) {
                    for (String part : f[4].split(",")) {
                        String[] p = part.split(":");
                        if (p.length != 3) {
                            return null;
                        }
                        EyeProbe.Edge edge = new EyeProbe.Edge(
                                p[0], "", 0, 0);
                        results.add(new EyeProbe.Result(edge,
                                "1".equals(p[1]),
                                Long.parseLong(p[2])));
                    }
                }
                return new Outcome(at, new ArrayList<EyeProbe.Edge>(),
                        false, results, delivered, pending, error);
            } catch (NumberFormatException e) {
                return null;
            }
        }
    }

    /**
     * Run one cycle now. {@code pending} is the caller's backlog
     * (undelivered results from earlier cycles); it is mutated —
     * fresh results join it, delivered ones leave it. The outcome
     * is persisted through the store before returning, whatever
     * happened.
     */
    public static Outcome run(List<EyeProbe.Edge> current,
                              String token, String eyeId,
                              List<EyeProbe.Result> pending,
                              Store store) {
        long at = System.currentTimeMillis();
        List<EyeProbe.Edge> edges = current;
        boolean refreshed = false;
        List<EyeProbe.Edge> fetched =
                EyeProbe.fetchEdges(edges, token);
        if (fetched != null && !fetched.isEmpty()) {
            edges = fetched;
            refreshed = true;
            store.saveEdgesSpec(EyeProbe.formatSpec(fetched));
        }
        List<EyeProbe.Result> fresh = new ArrayList<>();
        for (EyeProbe.Edge edge : edges) {
            fresh.add(EyeProbe.probe(edge));
        }
        int deliveredCount;
        synchronized (pending) {
            pending.addAll(fresh);
            List<EyeProbe.Result> delivered = EyeProbe.reportAll(
                    edges, token, eyeId, new ArrayList<>(pending));
            pending.removeAll(delivered);
            deliveredCount = delivered.size();
        }
        Outcome outcome = new Outcome(at, edges, refreshed, fresh,
                deliveredCount, pending.size(), null);
        store.saveLastOutcome(outcome.toStoreString());
        return outcome;
    }
}
