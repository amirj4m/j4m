package com.j4m.eye;

import java.security.SecureRandom;

/**
 * This install's own name on the wire. Every eye carries a
 * persistent, self-generated ID in each report so the core can
 * keep one witness per phone: before this, every report landed on
 * the edge's single row and whichever phone reported last silently
 * overwrote the others — an eye in Athens could mask a dead eye in
 * Iran just by being healthy.
 *
 * The ID is random, carries no device information, and is
 * generated once and persisted by the service (SharedPreferences);
 * this class only mints and validates, so both run on a plain JVM
 * under test.
 */
public final class EyeIdentity {

    private EyeIdentity() {
    }

    /** A fresh identity: "eye-" plus 16 random hex characters. */
    public static String generate() {
        byte[] raw = new byte[8];
        new SecureRandom().nextBytes(raw);
        StringBuilder sb = new StringBuilder("eye-");
        for (byte b : raw) {
            sb.append(Character.forDigit((b >> 4) & 0xF, 16));
            sb.append(Character.forDigit(b & 0xF, 16));
        }
        return sb.toString();
    }

    /** The shape the core accepts: 8–64 of [A-Za-z0-9_-]. */
    public static boolean isValid(String id) {
        if (id == null || id.length() < 8 || id.length() > 64) {
            return false;
        }
        for (int i = 0; i < id.length(); i++) {
            char c = id.charAt(i);
            boolean ok = (c >= 'a' && c <= 'z')
                    || (c >= 'A' && c <= 'Z')
                    || (c >= '0' && c <= '9')
                    || c == '-' || c == '_';
            if (!ok) {
                return false;
            }
        }
        return true;
    }
}
