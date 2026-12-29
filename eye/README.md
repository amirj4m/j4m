# eye/

The in-country eye: a tiny checker that lives inside the censored
network (v1: a simple Android app on an always-on phone) and regularly
tries real connections to our edges, reporting "reached / not reached"
to our collector. It routes nobody's traffic; it only looks.

## The app (stage 8, پایه ۲)

`com.j4m.eye`, launcher label «بررسی اتصال». One activity, one
foreground service, one boot receiver; framework APIs only, no
libraries. The owner installs the APK, opens it once, fetches the
eye token from the bot («توکن اپ چشم», registered users only) and
pastes it in, taps «شروع بررسی», taps Allow on the battery
question, and never touches it again. Every five minutes the
service:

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

- `BOOTSTRAP_EDGES` — `name@host:tcp:http` pairs, comma-joined:
  the two edges the app starts with before its first fetch;
- `KEYSTORE_PATH`, `KEYSTORE_PASSWORD`, `KEY_ALIAS` — the
  dedicated release keystore, which lives outside this repo.

No token enters the build. Since the public release (v1.2) the
APK is published on this repo's GitHub Releases page, and a token
compiled into a published file would be a published token. The
app ships tokenless; the token reaches a phone exactly once, by
hand: the bot hands it to a registered user, who pastes it into
the app, which keeps it in its private preferences.

## Self-update (v1.2)

The newest version always lives at the same two public
addresses — `releases/latest/download/eye-version.json` (a tiny
file carrying the latest version code) and
`releases/latest/download/j4m-eye.apk` (the APK asset, always
under that exact name). Opening the app checks the version file;
the «به‌روزرسانی» button downloads the APK and stages it
through the platform installer. Android shows its own install
confirmation — for a sideloaded app that one tap is the
platform's rule — and because every release is signed with the
same release key, it installs over the running version. Nobody
has to be sent a file ever again.

## The token risk, restated for the public build

The token no longer travels inside the APK at all. It exists in
the core's env, in the bot's one-tap handout to registered users,
and in each eye phone's private app storage. Anyone who obtains
it can lie to the collector about reachability — the standing
mitigation is unchanged: the verdict machine never trusts the
eye alone (a "blocked" verdict also needs the edge's own
heartbeat to agree the edge is alive), and the token can be
rotated in the core's env the day it is suspected; every eye
then pastes the new one once. What the token must never do is
appear in this repo, in logs, or in a release asset.
