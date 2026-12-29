# eye/

The in-country eye: a tiny checker that lives inside the censored
network (v1: a simple Android app on an always-on phone) and regularly
tries real connections to our edges, reporting "reached / not reached"
to our collector. It routes nobody's traffic; it only looks.

## The app (stage 8, پایه ۲)

`com.j4m.eye`, launcher label «بررسی اتصال». One activity, one
foreground service, one boot receiver; framework APIs only, no
libraries. The owner installs the APK, opens it once, taps «شروع
بررسی», taps Allow on the battery question, and never touches it
again. Every five minutes the service:

1. asks the core — through an edge's port-80 relay, never at the
   core's own address — for the current probe list
   (`GET /eye/edges`, the eye token); a failed fetch keeps the
   cached list, and the build-time bootstrap list underneath it;
2. knocks on each edge (a real TCP connect to its public port,
   then any HTTP answer from its relay port);
3. reports each verdict through the first relay that accepts it
   (`POST /eye/report`). Undeliverable reports wait for the next
   cycle; if nothing is reachable, the eye is simply silent, and
   the core reads that silence as its own alarm.

The probe/report logic is one pure-`java.net` class,
`src/com/j4m/eye/EyeProbe.java`, with no Android imports, so the
identical code runs on a JVM for the pipeline proofs.

## Building

`build.sh` — hand-rolled (aapt + javac + d8 + zipalign +
apksigner), no Gradle. It needs a JDK and the Android SDK
platform 34 + build-tools 34.0.0 under `~/workspace/toolchain`
(override with `J4M_TOOLCHAIN`), and a local `build-secrets.env`
(gitignored, mode 600):

- `EYE_TOKEN` — the core's `J4M_CORE_EYE_TOKEN`, read from the
  core's own env file on its server, carried file-to-file;
- `BOOTSTRAP_EDGES` — `name@host:tcp:http` pairs, comma-joined:
  the two edges the app starts with before its first fetch;
- `KEYSTORE_PATH`, `KEYSTORE_PASSWORD`, `KEY_ALIAS` — the
  dedicated release keystore, which lives outside this repo.

## The accepted v1 risk, stated plainly

The eye token is compiled into the distributed APK. Anyone who
extracts it can lie to the collector about reachability. That is
accepted for v1 because the verdict machine never trusts the eye
alone: a "blocked" verdict also needs the edge's own heartbeat to
agree the edge is alive, and the token can be rotated (new token
in the core's env, rebuild, redistribute) the day it is suspected.
What the token must never do is appear in this repo, in logs, or
in chat — it travels server → build file → APK, and nowhere else.
