package nz.indoorraceway.control;

import java.util.Locale;

final class OfflineTimer {
    final String phase;
    final boolean advancing;
    private final boolean laps;
    private final String lapLeader;
    private final long milliseconds;
    private final long capturedAt;

    OfflineTimer(String phase, long milliseconds, boolean advancing, long capturedAt) {
        this(phase, milliseconds, advancing, capturedAt, false, "");
    }

    OfflineTimer(String phase, long milliseconds, boolean advancing, long capturedAt, boolean laps, String lapLeader) {
        this.lapLeader = lapLeader;
        this.phase = phase;
        this.laps = laps;
        this.milliseconds = milliseconds;
        this.advancing = advancing && !laps;
        this.capturedAt = capturedAt;
    }

    boolean showsLeader() {
        return laps;
    }

    static String leaderText(String kart) {
        return kart.isEmpty() || "Unassigned".equals(kart) ? "No leader" : kart;
    }

    String text(long now) {
        if (laps) return leaderText(lapLeader);
        long elapsed = advancing ? Math.max(0, now - capturedAt) : 0;
        long seconds = (Math.max(0, milliseconds - elapsed) + 999) / 1000;
        return String.format(Locale.ROOT, "%02d:%02d", seconds / 60, seconds % 60);
    }
}
