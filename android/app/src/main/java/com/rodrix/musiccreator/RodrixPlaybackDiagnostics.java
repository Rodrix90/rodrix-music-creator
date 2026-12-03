package com.rodrix.musiccreator;

import android.os.Build;
import android.os.SystemClock;

import androidx.annotation.NonNull;
import androidx.annotation.Nullable;

import org.json.JSONObject;

import java.text.SimpleDateFormat;
import java.util.ArrayDeque;
import java.util.ArrayList;
import java.util.Date;
import java.util.List;
import java.util.Locale;
import java.util.TimeZone;
import java.util.regex.Pattern;

/**
 * Buffer limitado y sanitizado de diagnóstico para reproducción multimedia Android.
 * Permite correlacionar con precisión qué ocurre antes y durante los segundos posteriores
 * al bloqueo de pantalla sin exponer cookies, tokens, credenciales, letras, correos ni URLs privadas.
 */
public final class RodrixPlaybackDiagnostics {

    public static final int MAX_EVENTS = 200;
    public static final String APK_VERSION_NAME = "2.2.0";
    public static final int APK_VERSION_CODE = 4;
    public static final String MEDIA3_VERSION = "1.4.1";

    private static final Pattern EMAIL_PATTERN =
            Pattern.compile("[A-Za-z0-9._%+\\-]+@[A-Za-z0-9.\\-]+\\.[A-Za-z]{2,}");
    private static final Pattern URL_PATTERN =
            Pattern.compile("https?://[^\\s\"'<>]+", Pattern.CASE_INSENSITIVE);
    private static final Pattern SECRET_PATTERN =
            Pattern.compile("(?i)(cookie|authorization|bearer|token|session|secret|api[_-]?key)\\s*[:=]\\s*[^\\s,;\"']+");

    private static final RodrixPlaybackDiagnostics INSTANCE = new RodrixPlaybackDiagnostics();

    public static RodrixPlaybackDiagnostics getInstance() {
        return INSTANCE;
    }

    private final Object lock = new Object();
    private final ArrayDeque<String> events = new ArrayDeque<>(MAX_EVENTS);

    private String activeEngine = "NATIVE";
    private boolean bridgeConnected = false;
    private boolean serviceCreated = false;
    private boolean foregroundActive = false;
    private boolean mediaSessionActive = false;
    private String playbackState = "IDLE";
    private boolean playWhenReady = false;
    private boolean isPlaying = false;
    private long positionMs = 0L;
    private long durationMs = 0L;
    private int bufferedPercent = 0;
    private String audioFocusState = "UNKNOWN";
    private String pauseReason = "NONE";
    private String lastMediaError = "NONE";
    private int lastHttpStatusCode = 0;
    private String connectivityType = "UNKNOWN";
    private String sleepTimerMode = "off";
    private long sleepTimerRemainingSec = 0L;
    private int retryCount = 0;
    private String lastStartedAtUtc = "N/A";
    private String lastStoppedAtUtc = "N/A";
    private String lastTrackTransition = "NONE";

    // Android Audio Experience & Poweramp Equalizer (AudioEffect) diagnostics
    private int audioSessionId = 0;
    private String audioEffectState = "WAITING_VALID_SESSION";
    private boolean externalEqCompatEnabled = true;
    private boolean directAudioMode = false;
    private int openBroadcastCount = 0;
    private int closeBroadcastCount = 0;
    private String lastAudioEffectBroadcast = "NONE";
    private String audioAttributesSummary = "USAGE_MEDIA / CONTENT_TYPE_MUSIC";
    private String audioOffloadMode = "DISABLED_FOR_EXTERNAL_EQ";
    private String sourceMimeType = "N/A";
    private String decodedCodec = "N/A";
    private int sampleRateHz = 0;
    private int channelCount = 0;
    private int bitrateBps = 0;
    private String outputRoute = "DESCONOCIDO";
    private String bluetoothCodecInfo = "No disponible sin permisos privilegiados";

    private RodrixPlaybackDiagnostics() {
    }

    public static String sanitizeText(@Nullable String raw) {
        if (raw == null) return "";
        String clean = raw.replace('\r', ' ').replace('\n', ' ').trim();
        clean = SECRET_PATTERN.matcher(clean).replaceAll("$1=[REDACTED]");
        clean = EMAIL_PATTERN.matcher(clean).replaceAll("[EMAIL_REDACTED]");
        clean = URL_PATTERN.matcher(clean).replaceAll("[URL_REDACTED]");
        if (clean.length() > 260) {
            clean = clean.substring(0, 260) + "...";
        }
        return clean;
    }

    private static String nowUtcIso() {
        SimpleDateFormat sdf = new SimpleDateFormat("yyyy-MM-dd'T'HH:mm:ss.SSS'Z'", Locale.US);
        sdf.setTimeZone(TimeZone.getTimeZone("UTC"));
        return sdf.format(new Date());
    }

    private static long nowMonotonicMs() {
        try {
            return SystemClock.elapsedRealtime();
        } catch (Throwable ignored) {
            return System.currentTimeMillis();
        }
    }

    public void recordEvent(@NonNull String category, @Nullable String detail) {
        String safeCat = sanitizeText(category);
        String safeDetail = sanitizeText(detail);
        String line = String.format(
                Locale.US,
                "%s | mono=%dms | %s | %s",
                nowUtcIso(),
                nowMonotonicMs(),
                safeCat,
                safeDetail.isEmpty() ? "-" : safeDetail
        );
        synchronized (lock) {
            if (events.size() >= MAX_EVENTS) {
                events.removeFirst();
            }
            events.addLast(line);
        }
    }

    public void setActiveEngine(@NonNull String engine) {
        synchronized (lock) {
            this.activeEngine = sanitizeText(engine);
        }
    }

    public void setBridgeConnected(boolean connected) {
        synchronized (lock) {
            this.bridgeConnected = connected;
        }
        recordEvent("BRIDGE", "controllerConnected=" + connected);
    }

    public void setServiceCreated(boolean created) {
        synchronized (lock) {
            this.serviceCreated = created;
        }
        recordEvent("SERVICE_LIFECYCLE", "serviceCreated=" + created);
    }

    public void setForegroundActive(boolean active, @Nullable String reason) {
        synchronized (lock) {
            this.foregroundActive = active;
        }
        recordEvent("FOREGROUND", "active=" + active + (reason != null ? " reason=" + sanitizeText(reason) : ""));
    }

    public void setMediaSessionActive(boolean active) {
        synchronized (lock) {
            this.mediaSessionActive = active;
        }
        recordEvent("MEDIA_SESSION", "active=" + active);
    }

    public void updatePlayerSnapshot(
            @NonNull String pbState,
            boolean playWhenReadyVal,
            boolean isPlayingVal,
            long posMs,
            long durMs,
            int bufPct
    ) {
        boolean transitionedToPlaying;
        boolean transitionedToStopped;
        synchronized (lock) {
            transitionedToPlaying = (!this.isPlaying && isPlayingVal);
            transitionedToStopped = (this.isPlaying && !isPlayingVal);
            this.playbackState = sanitizeText(pbState);
            this.playWhenReady = playWhenReadyVal;
            this.isPlaying = isPlayingVal;
            this.positionMs = Math.max(0L, posMs);
            this.durationMs = Math.max(0L, durMs);
            this.bufferedPercent = Math.max(0, Math.min(100, bufPct));
            if (transitionedToPlaying) {
                this.lastStartedAtUtc = nowUtcIso();
            } else if (transitionedToStopped) {
                this.lastStoppedAtUtc = nowUtcIso();
            }
        }
        if (transitionedToPlaying) {
            recordEvent("PLAYBACK_START", "state=" + pbState + " posMs=" + posMs + " durMs=" + durMs);
        } else if (transitionedToStopped) {
            recordEvent("PLAYBACK_STOP", "state=" + pbState + " pwr=" + playWhenReadyVal + " posMs=" + posMs);
        }
    }

    public void setAudioFocusState(@NonNull String focusState) {
        synchronized (lock) {
            this.audioFocusState = sanitizeText(focusState);
        }
        recordEvent("AUDIO_FOCUS", focusState);
    }

    public void setPauseReason(@NonNull String reason) {
        synchronized (lock) {
            this.pauseReason = sanitizeText(reason);
        }
        recordEvent("PAUSE_REASON", reason);
    }

    public void setLastMediaError(@Nullable String errorSummary, int httpStatus) {
        synchronized (lock) {
            this.lastMediaError = (errorSummary == null || errorSummary.isEmpty()) ? "NONE" : sanitizeText(errorSummary);
            if (httpStatus > 0) {
                this.lastHttpStatusCode = httpStatus;
            }
        }
        if (errorSummary != null && !errorSummary.isEmpty()) {
            recordEvent("MEDIA_ERROR", "http=" + httpStatus + " detail=" + errorSummary);
        }
    }

    public void setLastHttpStatusCode(int httpStatus) {
        synchronized (lock) {
            this.lastHttpStatusCode = httpStatus;
        }
    }

    public void setConnectivityType(@NonNull String connType) {
        boolean changed;
        synchronized (lock) {
            String clean = sanitizeText(connType);
            changed = !clean.equals(this.connectivityType);
            this.connectivityType = clean;
        }
        if (changed) {
            recordEvent("CONNECTIVITY", "network=" + connType);
        }
    }

    public void setSleepTimerStatus(@NonNull String mode, long remainingSec) {
        synchronized (lock) {
            this.sleepTimerMode = sanitizeText(mode);
            this.sleepTimerRemainingSec = Math.max(0L, remainingSec);
        }
    }

    public void setRetryCount(int retries) {
        synchronized (lock) {
            this.retryCount = Math.max(0, retries);
        }
    }

    public void recordTrackTransition(int index, @Nullable String safeMediaId, @NonNull String reason) {
        String idClean = (safeMediaId == null || safeMediaId.isEmpty()) ? "none" : sanitizeText(safeMediaId);
        if (idClean.length() > 36) idClean = idClean.substring(0, 36);
        String summary = "index=" + index + " id=" + idClean + " reason=" + sanitizeText(reason);
        synchronized (lock) {
            this.lastTrackTransition = summary;
        }
        recordEvent("TRACK_TRANSITION", summary);
    }

    public void updateAudioEffectState(
            int sessionId,
            @NonNull String stateLabel,
            boolean eqCompat,
            boolean directMode,
            int openCount,
            int closeCount,
            @NonNull String lastAction,
            @NonNull String offloadMode
    ) {
        synchronized (lock) {
            this.audioSessionId = Math.max(0, sessionId);
            this.audioEffectState = sanitizeText(stateLabel);
            this.externalEqCompatEnabled = eqCompat;
            this.directAudioMode = directMode;
            this.openBroadcastCount = Math.max(0, openCount);
            this.closeBroadcastCount = Math.max(0, closeCount);
            this.lastAudioEffectBroadcast = sanitizeText(lastAction);
            this.audioOffloadMode = sanitizeText(offloadMode);
        }
    }

    public void updateAudioFormat(
            @Nullable String mimeType,
            @Nullable String codec,
            int sampleRate,
            int channels,
            int bitrate
    ) {
        synchronized (lock) {
            this.sourceMimeType = (mimeType != null && !mimeType.isEmpty()) ? sanitizeText(mimeType) : "N/A";
            this.decodedCodec = (codec != null && !codec.isEmpty()) ? sanitizeText(codec) : this.sourceMimeType;
            this.sampleRateHz = Math.max(0, sampleRate);
            this.channelCount = Math.max(0, channels);
            this.bitrateBps = Math.max(0, bitrate);
        }
        recordEvent("AUDIO_FORMAT", "mime=" + this.sourceMimeType + " sr=" + this.sampleRateHz + "Hz ch=" + this.channelCount);
    }

    public void setOutputRoute(@NonNull String route, @Nullable String btCodecInfo) {
        boolean changed;
        String cleanRoute = sanitizeText(route);
        synchronized (lock) {
            changed = !cleanRoute.equals(this.outputRoute);
            this.outputRoute = cleanRoute;
            if (btCodecInfo != null && !btCodecInfo.isEmpty()) {
                this.bluetoothCodecInfo = sanitizeText(btCodecInfo);
            }
        }
        if (changed) {
            recordEvent("AUDIO_ROUTE", cleanRoute);
        }
    }

    @NonNull
    public JSONObject buildDiagnosticsJson() {
        JSONObject j = new JSONObject();
        try {
            synchronized (lock) {
                j.put("apkVersionName", APK_VERSION_NAME);
                j.put("apkVersionCode", APK_VERSION_CODE);
                j.put("media3Version", MEDIA3_VERSION);
                j.put("activeEngine", activeEngine);
                j.put("foregroundActive", foregroundActive);
                j.put("mediaSessionActive", mediaSessionActive);
                j.put("playbackState", playbackState);
                j.put("isPlaying", isPlaying);
                j.put("audioSessionId", audioSessionId);
                j.put("audioEffectState", audioEffectState);
                j.put("externalEqCompatEnabled", externalEqCompatEnabled);
                j.put("directAudioMode", directAudioMode);
                j.put("openBroadcastCount", openBroadcastCount);
                j.put("closeBroadcastCount", closeBroadcastCount);
                j.put("lastAudioEffectBroadcast", lastAudioEffectBroadcast);
                j.put("audioAttributes", audioAttributesSummary);
                j.put("audioOffloadMode", audioOffloadMode);
                j.put("sourceMimeType", sourceMimeType);
                j.put("decodedCodec", decodedCodec);
                j.put("sampleRateHz", sampleRateHz);
                j.put("channelCount", channelCount);
                j.put("bitrateBps", bitrateBps);
                j.put("outputRoute", outputRoute);
                j.put("bluetoothCodecInfo", bluetoothCodecInfo);
                j.put("audioFocusState", audioFocusState);
                j.put("connectivityType", connectivityType);
                j.put("equalizerVerificationNote",
                        "Compatibilidad AudioEffect implementada y sesión anunciada vía broadcast estándar Android; "
                                + "la aplicación efectiva de efectos por Poweramp Equalizer requiere validación física audible en el dispositivo.");
            }
        } catch (Throwable ignored) {
        }
        return j;
    }

    public int getEventCount() {
        synchronized (lock) {
            return events.size();
        }
    }

    public List<String> getEventsSnapshot() {
        synchronized (lock) {
            return new ArrayList<>(events);
        }
    }

    public void clearForTest() {
        synchronized (lock) {
            events.clear();
            lastMediaError = "NONE";
            lastHttpStatusCode = 0;
        }
    }

    @NonNull
    public String buildExportableReport() {
        StringBuilder sb = new StringBuilder();
        String androidRelease = "unknown";
        int androidSdk = 0;
        String manufacturer = "unknown";
        String model = "unknown";
        try {
            if (Build.VERSION.RELEASE != null) androidRelease = Build.VERSION.RELEASE;
            androidSdk = Build.VERSION.SDK_INT;
            if (Build.MANUFACTURER != null) manufacturer = Build.MANUFACTURER;
            if (Build.MODEL != null) model = Build.MODEL;
        } catch (Throwable ignored) {
        }

        List<String> snapshotEvents;
        synchronized (lock) {
            snapshotEvents = new ArrayList<>(events);
            sb.append("====================================================================\n");
            sb.append("RODRIX MUSIC STUDIO — ANDROID AUDIO & PLAYBACK DIAGNOSTICS (SANITIZED)\n");
            sb.append("====================================================================\n");
            sb.append("Generated UTC       : ").append(nowUtcIso()).append('\n');
            sb.append("APK Version         : ").append(APK_VERSION_NAME).append(" (code ").append(APK_VERSION_CODE).append(")\n");
            sb.append("Media3 Version      : ").append(MEDIA3_VERSION).append('\n');
            sb.append("Android OS          : ").append(androidRelease).append(" (API ").append(androidSdk).append(")\n");
            sb.append("Device              : ").append(sanitizeText(manufacturer)).append(' ').append(sanitizeText(model)).append('\n');
            sb.append("--------------------------------------------------------------------\n");
            sb.append("Active Engine       : ").append(activeEngine).append('\n');
            sb.append("Bridge Connected    : ").append(bridgeConnected).append('\n');
            sb.append("Service Created     : ").append(serviceCreated).append('\n');
            sb.append("Foreground Active   : ").append(foregroundActive).append('\n');
            sb.append("MediaSession Active : ").append(mediaSessionActive).append('\n');
            sb.append("ExoPlayer State     : ").append(playbackState).append('\n');
            sb.append("playWhenReady       : ").append(playWhenReady).append('\n');
            sb.append("isPlaying           : ").append(isPlaying).append('\n');
            sb.append("Position / Duration : ").append(positionMs).append(" ms / ").append(durationMs).append(" ms\n");
            sb.append("Buffered            : ").append(bufferedPercent).append("%\n");
            sb.append("--------------------------------------------------------------------\n");
            sb.append("ANDROID AUDIO EXPERIENCE & POWERAMP EQUALIZER (AudioEffect)\n");
            sb.append("AudioSessionId      : ").append(audioSessionId > 0 ? audioSessionId : "UNSET (0)").append('\n');
            sb.append("AudioEffect State   : ").append(audioEffectState).append('\n');
            sb.append("External EQ Compat  : ").append(externalEqCompatEnabled ? "ENABLED" : "DISABLED").append('\n');
            sb.append("Direct Audio (App)  : ").append(directAudioMode ? "REQUESTED (no garantiza bit-perfect)" : "STANDARD").append('\n');
            sb.append("Broadcast dispatch  : OPEN=").append(openBroadcastCount).append(" | CLOSE=").append(closeBroadcastCount).append('\n');
            sb.append("Last EQ Broadcast   : ").append(lastAudioEffectBroadcast).append('\n');
            sb.append("AudioAttributes     : ").append(audioAttributesSummary).append('\n');
            sb.append("Audio Offload Mode  : ").append(audioOffloadMode).append('\n');
            sb.append("Source / Decoded    : ").append(sourceMimeType).append(" / ").append(decodedCodec).append('\n');
            sb.append("Sample Rate / Ch    : ").append(sampleRateHz).append(" Hz / ").append(channelCount).append(" ch (").append(bitrateBps).append(" bps)\n");
            sb.append("Output Route        : ").append(outputRoute).append('\n');
            sb.append("Bluetooth Codec     : ").append(bluetoothCodecInfo).append('\n');
            sb.append("Verification Note   : Compatibilidad AudioEffect implementada; validar efecto audible en dispositivo real.\n");
            sb.append("--------------------------------------------------------------------\n");
            sb.append("Audio Focus         : ").append(audioFocusState).append('\n');
            sb.append("Pause Reason        : ").append(pauseReason).append('\n');
            sb.append("Last Media Error    : ").append(lastMediaError).append('\n');
            sb.append("Last HTTP Status    : ").append(lastHttpStatusCode).append('\n');
            sb.append("Connectivity        : ").append(connectivityType).append('\n');
            sb.append("Sleep Timer         : ").append(sleepTimerMode).append(" (remaining=").append(sleepTimerRemainingSec).append("s)\n");
            sb.append("Transient Retries   : ").append(retryCount).append('\n');
            sb.append("Last Start UTC      : ").append(lastStartedAtUtc).append('\n');
            sb.append("Last Stop UTC       : ").append(lastStoppedAtUtc).append('\n');
            sb.append("Last Transition     : ").append(lastTrackTransition).append('\n');
            sb.append("--------------------------------------------------------------------\n");
            sb.append("RECENT EVENTS (max ").append(MAX_EVENTS).append(", total=").append(snapshotEvents.size()).append("):\n");
            sb.append("--------------------------------------------------------------------\n");
        }
        for (String ev : snapshotEvents) {
            sb.append(ev).append('\n');
        }
        sb.append("====================================================================\n");
        sb.append("Privacidad: sin cookies, tokens, credenciales, letras, correos ni URLs.\n");
        sb.append("====================================================================\n");
        return sb.toString();
    }
}
