package com.j4m.eye;

/**
 * The eye token as the app holds it since the public release
 * (v1.2): NOT compiled in. The published APK ships tokenless —
 * a token printed inside a file anyone can download would be a
 * published token — so the owner fetches the token from the bot
 * («توکن اپ چشم», registered users only) and pastes it into the
 * app once. The app stores it in its private preferences and
 * never asks again.
 *
 * This class is the token's only rulebook, kept pure so the JVM
 * tests can pin it: a token is the core's bearer string, pasted
 * by hand, so the rules forgive a stray space at the edges and
 * nothing else — a real token has no whitespace inside it, is
 * long enough to be a credential, and short enough to be sane.
 */
public final class EyeToken {

    /** Shortest string this app will treat as a credential. */
    public static final int MIN_LENGTH = 16;
    /** Longest: a pasted paragraph is a mistake, not a token. */
    public static final int MAX_LENGTH = 256;

    private EyeToken() {
    }

    /** Clean a pasted token: trim the edges, or null when the
     * result is not a token at all. */
    public static String clean(String raw) {
        if (raw == null) {
            return null;
        }
        String t = raw.trim();
        return isValid(t) ? t : null;
    }

    /** True when {@code t} is shaped like the credential. */
    public static boolean isValid(String t) {
        if (t == null
                || t.length() < MIN_LENGTH
                || t.length() > MAX_LENGTH) {
            return false;
        }
        for (int i = 0; i < t.length(); i++) {
            if (Character.isWhitespace(t.charAt(i))) {
                return false;
            }
        }
        return true;
    }
}
