package com.rodrix.musiccreator;

import android.media.audiofx.AudioEffect;

import androidx.annotation.NonNull;
import androidx.annotation.Nullable;

/**
 * Gestor centralizado de sesiones Android AudioEffect para compatibilidad estándar con
 * Poweramp Equalizer, Wavelet y ecualizadores del sistema.
 *
 * Reglas estrictas:
 * - Nunca anuncia sessionId == 0 ni C.AUDIO_SESSION_ID_UNSET (<= 0).
 * - Evita broadcasts OPEN duplicados para la misma sesión activa.
 * - Al cambiar de sessionId cierra primero la sesión anterior antes de abrir la nueva.
 * - Conserva estable la sesión durante cambios de pista, listas, pausa y segundo plano.
 * - Cierra siempre la sesión al liberar el reproductor o destruir el servicio (cero sesiones huérfanas).
 */
public final class RodrixAudioEffectSessionManager {

    public static final int AUDIO_SESSION_ID_UNSET = 0;

    public interface BroadcastDispatcher {
        void dispatch(@NonNull String action, int audioSessionId, @NonNull String packageName, int contentType);
    }

    private final Object lock = new Object();
    private final String packageName;
    private final BroadcastDispatcher dispatcher;

    private boolean externalEqCompatEnabled = true;
    private int knownSessionId = AUDIO_SESSION_ID_UNSET;
    private int openedSessionId = AUDIO_SESSION_ID_UNSET;
    private int openBroadcastCount = 0;
    private int closeBroadcastCount = 0;
    private String lastBroadcastAction = "NONE";
    private int lastBroadcastSessionId = AUDIO_SESSION_ID_UNSET;
    private String dispatchError = "NONE";

    public RodrixAudioEffectSessionManager(
            @NonNull String packageName,
            @NonNull BroadcastDispatcher dispatcher
    ) {
        this.packageName = packageName;
        this.dispatcher = dispatcher;
    }

    public static boolean isValidAudioSessionId(int sessionId) {
        return sessionId > 0;
    }

    public boolean isExternalEqCompatEnabled() {
        synchronized (lock) {
            return externalEqCompatEnabled;
        }
    }

    public int getKnownSessionId() {
        synchronized (lock) {
            return knownSessionId;
        }
    }

    public int getOpenedSessionId() {
        synchronized (lock) {
            return openedSessionId;
        }
    }

    public boolean isSessionOpen() {
        synchronized (lock) {
            return isValidAudioSessionId(openedSessionId);
        }
    }

    public int getOpenBroadcastCount() {
        synchronized (lock) {
            return openBroadcastCount;
        }
    }

    public int getCloseBroadcastCount() {
        synchronized (lock) {
            return closeBroadcastCount;
        }
    }

    @NonNull
    public String getLastBroadcastAction() {
        synchronized (lock) {
            return lastBroadcastAction;
        }
    }

    @NonNull
    public String getSessionStateLabel() {
        synchronized (lock) {
            if (!"NONE".equals(dispatchError)) return dispatchError;
            if (!externalEqCompatEnabled) return "DISABLED_BY_USER";
            if (isValidAudioSessionId(openedSessionId)) return "OPENED";
            return "WAITING_VALID_SESSION";
        }
    }

    // Serialize state transitions and dispatch. A failed CLOSE keeps the old
    // announced session so the next event can retry before opening another.
    private void reconcileLocked() {
        int desired = externalEqCompatEnabled ? knownSessionId : AUDIO_SESSION_ID_UNSET;
        if (isValidAudioSessionId(openedSessionId) && openedSessionId != desired) {
            int id = openedSessionId;
            try {
                dispatcher.dispatch(AudioEffect.ACTION_CLOSE_AUDIO_EFFECT_CONTROL_SESSION,
                        id, packageName, AudioEffect.CONTENT_TYPE_MUSIC);
            } catch (RuntimeException failure) {
                dispatchError = "CLOSE_DISPATCH_FAILED";
                return;
            }
            openedSessionId = AUDIO_SESSION_ID_UNSET;
            closeBroadcastCount++;
            lastBroadcastAction = AudioEffect.ACTION_CLOSE_AUDIO_EFFECT_CONTROL_SESSION;
            lastBroadcastSessionId = id;
        }
        if (isValidAudioSessionId(desired) && openedSessionId != desired) {
            try {
                dispatcher.dispatch(AudioEffect.ACTION_OPEN_AUDIO_EFFECT_CONTROL_SESSION,
                        desired, packageName, AudioEffect.CONTENT_TYPE_MUSIC);
            } catch (RuntimeException failure) {
                dispatchError = "OPEN_DISPATCH_FAILED";
                return;
            }
            openedSessionId = desired;
            openBroadcastCount++;
            lastBroadcastAction = AudioEffect.ACTION_OPEN_AUDIO_EFFECT_CONTROL_SESSION;
            lastBroadcastSessionId = desired;
        }
        dispatchError = "NONE";
    }

    public void setExternalEqCompatEnabled(boolean enabled) {
        synchronized (lock) {
            externalEqCompatEnabled = enabled;
            reconcileLocked();
        }
    }

    public void onAudioSessionIdChanged(int newSessionId) {
        synchronized (lock) {
            knownSessionId = isValidAudioSessionId(newSessionId)
                    ? newSessionId : AUDIO_SESSION_ID_UNSET;
            reconcileLocked();
        }
    }

    public void ensureSessionOpenedForPlayback(int currentPlayerSessionId) {
        onAudioSessionIdChanged(currentPlayerSessionId);
    }

    public void onPlayerReleased() {
        onAudioSessionIdChanged(AUDIO_SESSION_ID_UNSET);
    }

    @Nullable
    public String getSummaryForDiagnostics() {
        synchronized (lock) {
            return "state=" + getSessionStateLabel()
                    + " sessionId=" + knownSessionId
                    + " openedId=" + openedSessionId
                    + " openCount=" + openBroadcastCount
                    + " closeCount=" + closeBroadcastCount;
        }
    }
}
