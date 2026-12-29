package com.j4m.eye;

/**
 * Self-update, public-release style (v1.2): the app's newest
 * version lives on the project's public GitHub Releases page —
 * a fixed, public address that names no server of ours: not the
 * core (whose address is never spoken), not an edge (edges are
 * doors, not shelves). GitHub serves the file; the app only has
 * to ask what the latest version is.
 *
 * Both addresses are the stable "latest" spellings, so they keep
 * working across every future release with no change here:
 *
 *   .../releases/latest/download/eye-version.json — a tiny file
 *       carrying {"version_code": N, "version_name": "x.y"}; the
 *       app compares N with its own version code;
 *   .../releases/latest/download/j4m-eye.apk — the APK itself,
 *       always under the same asset name, signed with the same
 *       release key, so it installs over the running version.
 *
 * The decision logic lives here, pure, so the JVM tests pin it;
 * the Android glue (fetch, download, PackageInstaller) lives in
 * MainActivity and is deliberately thin. The one step no code
 * here can take is the owner's tap on Android's own install
 * confirmation — for a sideloaded app that tap is the platform's
 * rule, not a choice of ours.
 */
public final class EyeUpdate {

    /** Where the latest version announces itself. */
    public static final String VERSION_URL =
            "https://github.com/amirj4m/j4m/releases/latest/download/"
            + "eye-version.json";

    /** Where the latest APK itself is fetched from. */
    public static final String APK_URL =
            "https://github.com/amirj4m/j4m/releases/latest/download/"
            + "j4m-eye.apk";

    private EyeUpdate() {
    }

    /**
     * The latest release's version code out of the version file's
     * body; -1 when the body does not carry one. The file is our
     * own release asset — small and regular — so, like EyeProbe's
     * edge parser, this scans for the one known field instead of
     * growing a JSON library.
     */
    public static int parseLatestVersionCode(String body) {
        if (body == null) {
            return -1;
        }
        int k = body.indexOf("\"version_code\"");
        if (k < 0) {
            return -1;
        }
        int colon = body.indexOf(':', k);
        if (colon < 0) {
            return -1;
        }
        int j = colon + 1;
        while (j < body.length()
                && (body.charAt(j) == ' '
                || body.charAt(j) == '\t')) {
            j++;
        }
        int start = j;
        while (j < body.length() && Character.isDigit(body.charAt(j))) {
            j++;
        }
        if (j == start) {
            return -1;
        }
        try {
            return Integer.parseInt(body.substring(start, j));
        } catch (NumberFormatException e) {
            return -1;
        }
    }

    /** Newer means strictly greater; equal is already current. */
    public static boolean isNewer(int latestCode, int currentCode) {
        return latestCode > currentCode;
    }
}
