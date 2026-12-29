package com.j4m.eye;

import com.sun.net.httpserver.HttpExchange;
import com.sun.net.httpserver.HttpServer;

import java.io.ByteArrayOutputStream;
import java.io.IOException;
import java.io.InputStream;
import java.io.OutputStream;
import java.net.InetSocketAddress;
import java.nio.charset.StandardCharsets;
import java.util.ArrayList;
import java.util.Collections;
import java.util.HashMap;
import java.util.List;
import java.util.Map;

/**
 * The eye's JVM self-test: the pure classes (EyeProbe, EyeCycle,
 * EyeIdentity) exercised end to end against a loopback fake core —
 * the same harness shape that proved the pipeline in stage 8, now
 * kept in the repo and extended with the real-phone fix's claims:
 * the report contract carries the eye's identity, the first cycle
 * is immediate by the same constants the service schedules with,
 * a full cycle delivers against a live relay, and a dead relay
 * produces an honest stored outcome instead of silence.
 *
 * What this does NOT prove: anything about a real phone. The v1.0
 * failure lived in Android's cleartext policy, which no JVM has;
 * this harness guards the logic, and only a real install can
 * guard the platform.
 */
public final class EyeSelfTest {

    private static int failures = 0;

    private static void check(boolean ok, String label) {
        System.out.println((ok ? "PASS " : "FAIL ") + label);
        if (!ok) {
            failures++;
        }
    }

    /** An EyeCycle.Store backed by a map. */
    private static final class MapStore implements EyeCycle.Store {
        final Map<String, String> map = new HashMap<>();

        @Override
        public void saveEdgesSpec(String spec) {
            map.put("edges", spec);
        }

        @Override
        public void saveLastOutcome(String stored) {
            map.put("outcome", stored);
        }
    }

    public static void main(String[] args) throws Exception {
        // -- the spec form still round-trips ------------------------
        List<EyeProbe.Edge> edges = EyeProbe.parseSpec(
                "zurich-1@192.0.2.10:443:80,frankfurt-1@192.0.2.20:443:80");
        check(edges.size() == 2
                        && "zurich-1".equals(edges.get(0).name)
                        && edges.get(1).tcpPort == 443,
                "spec parse");
        check(EyeProbe.formatSpec(edges).contains("frankfurt-1@192.0.2.20:443:80"),
                "spec format round-trip");

        // -- identity: minted once, valid, distinct -----------------
        String idA = EyeIdentity.generate();
        String idB = EyeIdentity.generate();
        check(EyeIdentity.isValid(idA) && EyeIdentity.isValid(idB)
                        && !idA.equals(idB),
                "identity generates valid distinct ids");
        check(!EyeIdentity.isValid(null)
                        && !EyeIdentity.isValid("short")
                        && !EyeIdentity.isValid("has space in it"),
                "identity rejects junk");

        // -- the report contract carries the eye's identity ---------
        EyeProbe.Edge e0 = edges.get(0);
        String json = EyeProbe.reportJson(idA,
                new EyeProbe.Result(e0, true, 42), 1700000000L);
        check(json.contains("\"eye_id\":\"" + idA + "\"")
                        && json.contains("\"edge\":\"zurich-1\"")
                        && json.contains("\"reachable\":true")
                        && json.contains("\"latency_ms\":42")
                        && json.contains("\"ts\":1700000000"),
                "report json carries eye_id and the contract fields");
        String jsonDown = EyeProbe.reportJson(idA,
                new EyeProbe.Result(e0, false, -1), 1700000000L);
        check(jsonDown.contains("\"reachable\":false")
                        && jsonDown.contains("\"latency_ms\":null"),
                "unreachable report carries null latency");

        // -- the cadence the service schedules by -------------------
        check(EyeCycle.INITIAL_DELAY_SECONDS == 0,
                "first cycle is immediate (initial delay 0)");
        check(EyeCycle.PERIOD_SECONDS == 300,
                "steady cadence is five minutes");

        // -- a full cycle against a live fake core ------------------
        final List<String> reports =
                Collections.synchronizedList(new ArrayList<String>());
        HttpServer server = HttpServer.create(
                new InetSocketAddress("127.0.0.1", 0), 0);
        final int port = server.getAddress().getPort();
        server.createContext("/eye/edges", exchange -> {
            String body = "{\"edges\": [{\"name\": \"loop-a\","
                    + " \"host\": \"127.0.0.1\", \"tcp_port\": " + port
                    + ", \"http_port\": " + port + "}]}";
            respond(exchange, body);
        });
        server.createContext("/eye/report", exchange -> {
            reports.add(readBody(exchange));
            respond(exchange, "{}");
        });
        server.start();
        try {
            List<EyeProbe.Edge> bootstrap = EyeProbe.parseSpec(
                    "loop-a@127.0.0.1:443:" + port);
            MapStore store = new MapStore();
            List<EyeProbe.Result> pending = new ArrayList<>();
            EyeCycle.Outcome outcome = EyeCycle.run(
                    bootstrap, "test-token", idA, pending, store);
            check(outcome.results.size() == 1
                            && outcome.results.get(0).reachable,
                    "cycle probes the fetched edge and reaches it");
            check(outcome.delivered == 1 && outcome.pending == 0
                            && pending.isEmpty(),
                    "cycle delivers its report");
            check(reports.size() == 1
                            && reports.get(0).contains(
                                    "\"eye_id\":\"" + idA + "\"")
                            && reports.get(0).contains(
                                    "\"edge\":\"loop-a\""),
                    "the core received the report under the eye's id");
            check(store.map.containsKey("edges")
                            && store.map.containsKey("outcome"),
                    "cycle persists the refreshed list and the outcome");
            EyeCycle.Outcome back = EyeCycle.Outcome.fromStoreString(
                    store.map.get("outcome"));
            check(back != null && back.delivered == 1
                            && back.results.size() == 1
                            && back.results.get(0).reachable
                            && back.error == null,
                    "stored outcome round-trips for the status line");
        } finally {
            server.stop(0);
        }

        // -- the token: validated, pasted once, then carried --------
        // The public build ships tokenless (v1.2): the owner pastes
        // the token from the bot into the app once and the app
        // stores it. The store here is a plain map standing in for
        // the app's preferences; the flow is the app's flow —
        // clean the paste, keep the cleaned value, hand exactly
        // that value to the cycle.
        Map<String, String> prefs = new HashMap<>();
        check(EyeToken.clean("  pasted-token-0123456789  ")
                        .equals("pasted-token-0123456789"),
                "token paste is trimmed and kept");
        check(EyeToken.clean("too short") == null
                        && EyeToken.clean("has space inside it........")
                                == null
                        && EyeToken.clean(null) == null
                        && EyeToken.clean("") == null,
                "token rejects junk pastes");
        prefs.put("eye_token",
                EyeToken.clean("  pasted-token-0123456789  "));
        String storedToken = prefs.get("eye_token");
        check(EyeToken.isValid(storedToken),
                "stored token reads back valid");

        // -- the cycle runs under the stored token ------------------
        // The fake core now also records the Authorization header:
        // the report (and the edge-list fetch) must carry the
        // stored token as their bearer, or the core would refuse
        // them and the eye would be silent again.
        final List<String> authHeaders =
                Collections.synchronizedList(new ArrayList<String>());
        HttpServer authServer = HttpServer.create(
                new InetSocketAddress("127.0.0.1", 0), 0);
        final int authPort = authServer.getAddress().getPort();
        authServer.createContext("/eye/edges", exchange -> {
            authHeaders.add(
                    exchange.getRequestHeaders()
                            .getFirst("Authorization"));
            String body = "{\"edges\": [{\"name\": \"loop-b\","
                    + " \"host\": \"127.0.0.1\", \"tcp_port\": "
                    + authPort + ", \"http_port\": " + authPort
                    + "}]}";
            respond(exchange, body);
        });
        authServer.createContext("/eye/report", exchange -> {
            authHeaders.add(
                    exchange.getRequestHeaders()
                            .getFirst("Authorization"));
            readBody(exchange);
            respond(exchange, "{}");
        });
        authServer.start();
        try {
            List<EyeProbe.Edge> boot = EyeProbe.parseSpec(
                    "loop-b@127.0.0.1:443:" + authPort);
            EyeCycle.Outcome oc = EyeCycle.run(boot, storedToken,
                    idA, new ArrayList<EyeProbe.Result>(),
                    new MapStore());
            check(oc.delivered == 1,
                    "token flow: cycle delivers under the stored token");
            check(authHeaders.size() >= 2
                            && authHeaders.stream().allMatch(
                                    h -> ("Bearer " + storedToken)
                                            .equals(h)),
                    "token flow: every core call carries the stored"
                            + " token as its bearer");
        } finally {
            authServer.stop(0);
        }

        // -- self-update: the version file decides ------------------
        check(EyeUpdate.parseLatestVersionCode(
                        "{\"version_code\": 3,"
                                + " \"version_name\": \"1.2\"}") == 3,
                "update check parses the version file");
        check(EyeUpdate.parseLatestVersionCode(
                        "{ \"version_code\" :  12 }") == 12,
                "update check tolerates spacing");
        check(EyeUpdate.parseLatestVersionCode("not json") == -1
                        && EyeUpdate.parseLatestVersionCode("{}")
                                == -1
                        && EyeUpdate.parseLatestVersionCode(null)
                                == -1,
                "update check reads garbage as no-news");
        check(EyeUpdate.isNewer(3, 2)
                        && !EyeUpdate.isNewer(3, 3)
                        && !EyeUpdate.isNewer(2, 3)
                        && !EyeUpdate.isNewer(-1, 3),
                "update check: newer means strictly greater");
        check(EyeUpdate.VERSION_URL.endsWith(
                        "/releases/latest/download/eye-version.json")
                        && EyeUpdate.APK_URL.endsWith(
                                "/releases/latest/download/"
                                        + "j4m-eye.apk"),
                "update addresses are the stable latest spellings");

        // -- a dead relay: honest outcome, nothing thrown -----------
        List<EyeProbe.Edge> dead = EyeProbe.parseSpec(
                "dead-1@127.0.0.1:443:1");
        MapStore deadStore = new MapStore();
        List<EyeProbe.Result> deadPending = new ArrayList<>();
        EyeCycle.Outcome deadOutcome = EyeCycle.run(
                dead, "test-token", idA, deadPending, deadStore);
        check(deadOutcome.results.size() == 1
                        && !deadOutcome.results.get(0).reachable
                        && deadOutcome.delivered == 0
                        && deadOutcome.pending == 1
                        && deadPending.size() == 1,
                "dead relay: probe fails, report waits, outcome says so");
        check(deadStore.map.containsKey("outcome"),
                "dead relay: the failure outcome is still persisted");

        System.out.println(failures == 0
                ? "ALL EYE TESTS PASSED"
                : failures + " EYE TEST(S) FAILED");
        System.exit(failures == 0 ? 0 : 1);
    }

    private static void respond(HttpExchange exchange, String body)
            throws IOException {
        byte[] bytes = body.getBytes(StandardCharsets.UTF_8);
        exchange.sendResponseHeaders(200, bytes.length);
        OutputStream out = exchange.getResponseBody();
        out.write(bytes);
        out.close();
    }

    private static String readBody(HttpExchange exchange)
            throws IOException {
        InputStream in = exchange.getRequestBody();
        ByteArrayOutputStream buf = new ByteArrayOutputStream();
        byte[] chunk = new byte[4096];
        int n;
        while ((n = in.read(chunk)) != -1) {
            buf.write(chunk, 0, n);
        }
        return new String(buf.toByteArray(), StandardCharsets.UTF_8);
    }
}
