package com.j4m.eye;

import java.io.ByteArrayOutputStream;
import java.io.IOException;
import java.io.InputStream;
import java.io.OutputStream;
import java.net.HttpURLConnection;
import java.net.InetSocketAddress;
import java.net.Socket;
import java.net.URL;
import java.nio.charset.StandardCharsets;
import java.util.ArrayList;
import java.util.List;

/**
 * The eye's senses and voice, kept free of Android on purpose: this
 * class is pure java.net, so the exact code the phone runs can also
 * run on a plain JVM — in the loopback harness that proves the
 * pipeline, and in the live-fire check that proves it against the
 * real fleet.
 *
 * The eye never learns the core's own address. Everything it says
 * to the core travels through an edge's port-80 relay, addressed to
 * the edge, exactly like a subscription fetch does. If every edge
 * is unreachable there is nowhere to report to — the reports wait
 * for the next cycle, and the silence itself is the loudest signal
 * the design has (the core alarms on a quiet eye; it never mistakes
 * quiet for a block).
 */
public final class EyeProbe {

    /** How long a probe knock waits before it counts as silence. */
    public static final int CONNECT_TIMEOUT_MS = 3000;
    /** How long any relay conversation may take, end to end. */
    public static final int READ_TIMEOUT_MS = 5000;

    private EyeProbe() {
    }

    /** One edge as the eye knows it: a name and a public face. */
    public static final class Edge {
        public final String name;
        public final String host;
        public final int tcpPort;
        public final int httpPort;

        public Edge(String name, String host, int tcpPort, int httpPort) {
            this.name = name;
            this.host = host;
            this.tcpPort = tcpPort;
            this.httpPort = httpPort;
        }

        /** The relay base this edge fronts the core on. */
        public String relayBase() {
            return "http://" + host + ":" + httpPort;
        }

        @Override
        public boolean equals(Object o) {
            if (!(o instanceof Edge)) {
                return false;
            }
            Edge e = (Edge) o;
            return name.equals(e.name) && host.equals(e.host)
                    && tcpPort == e.tcpPort && httpPort == e.httpPort;
        }

        @Override
        public int hashCode() {
            return name.hashCode() * 31 + host.hashCode();
        }

        @Override
        public String toString() {
            return name + "@" + host + ":" + tcpPort + ":" + httpPort;
        }
    }

    /** One edge's verdict from here: reached or not, and how fast. */
    public static final class Result {
        public final Edge edge;
        public final boolean reachable;
        /** Milliseconds of the successful knock; -1 when none did. */
        public final long latencyMs;

        public Result(Edge edge, boolean reachable, long latencyMs) {
            this.edge = edge;
            this.reachable = reachable;
            this.latencyMs = latencyMs;
        }
    }

    // -- the compact spec form: name@host:tcp:http, comma-joined ------
    // One format for the build-time bootstrap, the persisted cache
    // and the harness, so there is exactly one parser to trust.

    public static List<Edge> parseSpec(String spec) {
        List<Edge> out = new ArrayList<>();
        if (spec == null) {
            return out;
        }
        for (String part : spec.split(",")) {
            part = part.trim();
            int at = part.indexOf('@');
            if (at <= 0) {
                continue;
            }
            String[] hp = part.substring(at + 1).split(":");
            if (hp.length != 3) {
                continue;
            }
            try {
                out.add(new Edge(part.substring(0, at), hp[0],
                        Integer.parseInt(hp[1]),
                        Integer.parseInt(hp[2])));
            } catch (NumberFormatException ignored) {
                // A malformed entry is skipped, never fatal.
            }
        }
        return out;
    }

    public static String formatSpec(List<Edge> edges) {
        StringBuilder sb = new StringBuilder();
        for (Edge e : edges) {
            if (sb.length() > 0) {
                sb.append(',');
            }
            sb.append(e.name).append('@').append(e.host)
                    .append(':').append(e.tcpPort)
                    .append(':').append(e.httpPort);
        }
        return sb.toString();
    }

    // -- fetching the probe list --------------------------------------

    /**
     * Ask the core, through the relays in order, which edges to
     * witness. Returns null when no relay answers — the caller then
     * keeps its cached (or bootstrap) list, which is the designed
     * behaviour, not an error path.
     */
    public static List<Edge> fetchEdges(List<Edge> relays, String token) {
        for (Edge relay : relays) {
            try {
                String body = httpGetBody(
                        relay.relayBase() + "/eye/edges", token);
                List<Edge> edges = parseEdgesJson(body);
                if (!edges.isEmpty()) {
                    return edges;
                }
            } catch (IOException ignored) {
                // The next relay gets its turn.
            }
        }
        return null;
    }

    /**
     * The /eye/edges payload is small and regular — our own server's
     * answer, not arbitrary JSON — so the parser scans for the four
     * known fields per object instead of growing a JSON library.
     */
    static List<Edge> parseEdgesJson(String body) {
        List<Edge> out = new ArrayList<>();
        int i = 0;
        while (true) {
            int open = body.indexOf('{', i);
            if (open < 0) {
                break;
            }
            int close = body.indexOf('}', open);
            if (close < 0) {
                break;
            }
            String obj = body.substring(open, close + 1);
            i = close + 1;
            String name = jsonString(obj, "name");
            String host = jsonString(obj, "host");
            Integer tcp = jsonInt(obj, "tcp_port");
            Integer http = jsonInt(obj, "http_port");
            if (name != null && host != null
                    && tcp != null && http != null) {
                out.add(new Edge(name, host, tcp, http));
            }
        }
        return out;
    }

    private static String jsonString(String obj, String key) {
        int k = obj.indexOf("\"" + key + "\"");
        if (k < 0) {
            return null;
        }
        int colon = obj.indexOf(':', k);
        int q1 = obj.indexOf('"', colon);
        int q2 = q1 < 0 ? -1 : obj.indexOf('"', q1 + 1);
        if (q1 < 0 || q2 < 0) {
            return null;
        }
        return obj.substring(q1 + 1, q2);
    }

    private static Integer jsonInt(String obj, String key) {
        int k = obj.indexOf("\"" + key + "\"");
        if (k < 0) {
            return null;
        }
        int colon = obj.indexOf(':', k);
        if (colon < 0) {
            return null;
        }
        int j = colon + 1;
        while (j < obj.length()
                && (obj.charAt(j) == ' ' || obj.charAt(j) == '\t')) {
            j++;
        }
        int start = j;
        if (j < obj.length() && obj.charAt(j) == '-') {
            j++;
        }
        while (j < obj.length() && Character.isDigit(obj.charAt(j))) {
            j++;
        }
        if (j == start) {
            return null;
        }
        try {
            return Integer.parseInt(obj.substring(start, j));
        } catch (NumberFormatException e) {
            return null;
        }
    }

    // -- probing --------------------------------------------------------

    /**
     * Knock on one edge twice over: a bare TCP connect to its public
     * port (the honest test — did a real connection open?), and,
     * failing that, an HTTP request to its relay port, where ANY
     * HTTP answer at all counts. Reachable when either knock is
     * answered; the latency is whichever knock succeeded.
     */
    public static Result probe(Edge edge) {
        long t0 = System.nanoTime();
        Socket socket = new Socket();
        try {
            socket.connect(new InetSocketAddress(edge.host, edge.tcpPort),
                    CONNECT_TIMEOUT_MS);
            return new Result(edge, true, elapsedMs(t0));
        } catch (IOException ignored) {
            // No TCP answer; the HTTP knock gets its turn.
        } finally {
            try {
                socket.close();
            } catch (IOException ignored) {
            }
        }
        long t1 = System.nanoTime();
        try {
            httpStatus("GET",
                    "http://" + edge.host + ":" + edge.httpPort + "/",
                    null, null);
            return new Result(edge, true, elapsedMs(t1));
        } catch (IOException ignored) {
            return new Result(edge, false, -1);
        }
    }

    private static long elapsedMs(long startNanos) {
        return (System.nanoTime() - startNanos) / 1_000_000L;
    }

    // -- reporting ------------------------------------------------------

    /**
     * Hand one result to the core through one relay. The report
     * shape is the collector's contract, fixed in stage 8 and
     * extended in the real-phone fix: {"eye_id", "edge",
     * "reachable", "latency_ms", "ts"} — the core judges freshness
     * by its own clock; ts is the eye's, kept for the record. The
     * eye_id is this install's own persistent identity (see
     * EyeIdentity): the core stores each eye's witness separately,
     * so two phones can never overwrite each other.
     */
    public static boolean report(Edge relay, String token, String eyeId,
                                 Result r) {
        String json = reportJson(eyeId, r,
                System.currentTimeMillis() / 1000L);
        try {
            return httpStatus("POST", relay.relayBase() + "/eye/report",
                    token, json) == 200;
        } catch (IOException e) {
            return false;
        }
    }

    /** The report body, factored out so the JVM tests can pin the
     * contract without a network. */
    static String reportJson(String eyeId, Result r, long tsSeconds) {
        return "{\"eye_id\":\"" + jsonEscape(eyeId)
                + "\",\"edge\":\"" + jsonEscape(r.edge.name)
                + "\",\"reachable\":" + r.reachable
                + ",\"latency_ms\":"
                + (r.reachable ? Long.toString(r.latencyMs) : "null")
                + ",\"ts\":" + tsSeconds + "}";
    }

    /**
     * Deliver what can be delivered: each pending result is offered
     * to the relays in order until one takes it. Returns the results
     * that landed; the rest stay pending for the next cycle.
     */
    public static List<Result> reportAll(List<Edge> relays, String token,
                                         String eyeId,
                                         List<Result> pending) {
        List<Result> delivered = new ArrayList<>();
        for (Result r : pending) {
            for (Edge relay : relays) {
                if (report(relay, token, eyeId, r)) {
                    delivered.add(r);
                    break;
                }
            }
        }
        return delivered;
    }

    private static String jsonEscape(String s) {
        StringBuilder sb = new StringBuilder();
        for (int i = 0; i < s.length(); i++) {
            char c = s.charAt(i);
            if (c == '"' || c == '\\') {
                sb.append('\\');
            }
            sb.append(c);
        }
        return sb.toString();
    }

    // -- the HTTP plumbing ----------------------------------------------

    private static String httpGetBody(String url, String token)
            throws IOException {
        HttpURLConnection conn = open(url, "GET", token, null);
        try {
            int code = conn.getResponseCode();
            if (code != 200) {
                throw new IOException("HTTP " + code + " from " + url);
            }
            InputStream in = conn.getInputStream();
            ByteArrayOutputStream buf = new ByteArrayOutputStream();
            byte[] chunk = new byte[4096];
            int n;
            while ((n = in.read(chunk)) != -1) {
                buf.write(chunk, 0, n);
            }
            return new String(buf.toByteArray(), StandardCharsets.UTF_8);
        } finally {
            conn.disconnect();
        }
    }

    private static int httpStatus(String method, String url, String token,
                                  String jsonBody) throws IOException {
        HttpURLConnection conn = open(url, method, token, jsonBody);
        try {
            return conn.getResponseCode();
        } finally {
            conn.disconnect();
        }
    }

    private static HttpURLConnection open(String url, String method,
                                          String token, String jsonBody)
            throws IOException {
        HttpURLConnection conn =
                (HttpURLConnection) new URL(url).openConnection();
        conn.setConnectTimeout(CONNECT_TIMEOUT_MS);
        conn.setReadTimeout(READ_TIMEOUT_MS);
        conn.setRequestMethod(method);
        conn.setRequestProperty("User-Agent", "j4m-eye");
        if (token != null) {
            conn.setRequestProperty("Authorization", "Bearer " + token);
        }
        if (jsonBody != null) {
            byte[] bytes = jsonBody.getBytes(StandardCharsets.UTF_8);
            conn.setDoOutput(true);
            conn.setRequestProperty("Content-Type", "application/json");
            conn.setRequestProperty("Content-Length",
                    Integer.toString(bytes.length));
            OutputStream out = conn.getOutputStream();
            out.write(bytes);
            out.close();
        }
        return conn;
    }
}
