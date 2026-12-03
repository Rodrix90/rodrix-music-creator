package com.rodrix.musiccreator;

import android.app.Notification;
import android.app.NotificationChannel;
import android.app.NotificationManager;
import android.app.PendingIntent;
import android.content.Context;
import android.content.Intent;
import android.content.SharedPreferences;
import android.content.pm.ServiceInfo;
import android.media.AudioDeviceInfo;
import android.media.AudioManager;
import android.media.audiofx.AudioEffect;
import android.net.ConnectivityManager;
import android.net.Network;
import android.net.NetworkCapabilities;
import android.net.Uri;
import android.os.Build;
import android.os.Bundle;
import android.os.Handler;
import android.os.Looper;
import android.os.SystemClock;

import androidx.annotation.NonNull;
import androidx.annotation.Nullable;
import androidx.annotation.OptIn;
import androidx.core.app.NotificationCompat;
import androidx.core.app.ServiceCompat;
import androidx.media3.common.AudioAttributes;
import androidx.media3.common.C;
import androidx.media3.common.Format;
import androidx.media3.common.MediaItem;
import androidx.media3.common.MediaMetadata;
import androidx.media3.common.PlaybackException;
import androidx.media3.common.Player;
import androidx.media3.common.TrackSelectionParameters;
import androidx.media3.common.util.UnstableApi;
import androidx.media3.datasource.HttpDataSource;
import androidx.media3.exoplayer.DecoderReuseEvaluation;
import androidx.media3.exoplayer.ExoPlayer;
import androidx.media3.exoplayer.analytics.AnalyticsListener;
import androidx.media3.exoplayer.source.DefaultMediaSourceFactory;
import androidx.media3.session.DefaultMediaNotificationProvider;
import androidx.media3.session.MediaSession;
import androidx.media3.session.MediaSessionService;
import androidx.media3.session.SessionCommand;
import androidx.media3.session.SessionCommands;
import androidx.media3.session.SessionResult;

import com.google.common.util.concurrent.Futures;
import com.google.common.util.concurrent.ListenableFuture;

import org.json.JSONArray;
import org.json.JSONObject;

import java.util.ArrayList;
import java.util.List;
import java.util.Locale;
import java.util.concurrent.atomic.AtomicLong;

/**
 * Motor nativo autónomo de reproducción en segundo plano para Rodrix Music Creator 4.0 (v2.1.0).
 * Basado en AndroidX Media3 (ExoPlayer + MediaSession + MediaSessionService):
 * - Promoción explícita y legítima a Foreground Service (FOREGROUND_SERVICE_TYPE_MEDIA_PLAYBACK)
 *   usando el mismo ID y canal que DefaultMediaNotificationProvider (sin notificaciones duplicadas).
 * - Propietario exclusivo de reproducción, cola, transiciones automáticas, Shuffle, Repeat,
 *   Audio Focus, BecomingNoisy, WakeMode de red y temporizador monotónico.
 * - Recuperación controlada con backoff exponencial ante cortes transitorios de red/Wi-Fi/datos.
 * - Diagnóstico sanitizado en memoria (RodrixPlaybackDiagnostics) sin exponer credenciales.
 */
public class RodrixPlaybackService extends MediaSessionService {

    public static final String ALLOWED_COOKIE_HOST = CookieRedirectSafeDataSource.ALLOWED_COOKIE_HOST;
    public static final String PLAYBACK_CHANNEL_ID = "rodrix_playback_channel";
    public static final int PLAYBACK_NOTIFICATION_ID = DefaultMediaNotificationProvider.DEFAULT_NOTIFICATION_ID;

    public static final String ACTION_PREPARE_FOREGROUND = "com.rodrix.musiccreator.PREPARE_FOREGROUND";
    public static final String ACTION_SET_SLEEP_TIMER = "com.rodrix.musiccreator.SET_SLEEP_TIMER";
    public static final String ACTION_STOP_AND_CLEAR = "com.rodrix.musiccreator.STOP_AND_CLEAR";
    public static final String ACTION_GET_EXTENDED_STATE = "com.rodrix.musiccreator.GET_EXTENDED_STATE";
    public static final String ACTION_REPLACE_QUEUE_KEEPING_CURRENT = "com.rodrix.musiccreator.REPLACE_QUEUE_KEEPING_CURRENT";
    public static final String ACTION_SET_AUDIO_PREFS = "com.rodrix.musiccreator.SET_AUDIO_PREFS";

    public static final String EXTRA_TIMER_MODE = "timer_mode";
    public static final String EXTRA_TIMER_ENDS_AT_MS = "timer_ends_at_ms";
    public static final String EXTRA_QUEUE_JSON = "queue_json";
    public static final String EXTRA_EXTERNAL_EQ_COMPAT = "external_eq_compat";
    public static final String EXTRA_DIRECT_AUDIO_MODE = "direct_audio_mode";

    public static final String KEY_FOREGROUND_ACTIVE = "foregroundActive";
    public static final String KEY_SLEEP_MODE = "sleepTimerMode";
    public static final String KEY_SLEEP_REMAINING_SEC = "sleepTimerRemainingSec";
    public static final String KEY_SLEEP_ENDS_AT_WALL_MS = "sleepTimerEndsAtWallMs";
    public static final String KEY_LAST_ERROR_CODE = "lastErrorCode";
    public static final String KEY_LAST_ERROR_MESSAGE = "lastErrorMessage";
    public static final String KEY_LAST_HTTP_STATUS = "lastHttpStatus";
    public static final String KEY_PAUSE_REASON = "pauseReason";
    public static final String KEY_AUDIO_FOCUS_STATE = "audioFocusState";
    public static final String KEY_CONNECTIVITY_TYPE = "connectivityType";
    public static final String KEY_RETRY_COUNT = "retryCount";
    public static final String KEY_STATE_SEQ = "stateSeq";
    public static final String KEY_AUDIO_SESSION_ID = "audioSessionId";
    public static final String KEY_AUDIO_EFFECT_STATE = "audioEffectState";
    public static final String KEY_EXTERNAL_EQ_COMPAT = "externalEqCompat";
    public static final String KEY_DIRECT_AUDIO_MODE = "directAudioMode";
    public static final String KEY_AUDIO_OFFLOAD_MODE = "audioOffloadMode";
    public static final String KEY_OUTPUT_ROUTE = "outputRoute";
    public static final String KEY_OPEN_BROADCASTS = "openBroadcasts";
    public static final String KEY_CLOSE_BROADCASTS = "closeBroadcasts";
    public static final String KEY_DECODED_CODEC = "decodedCodec";
    public static final String KEY_SAMPLE_RATE_HZ = "sampleRateHz";
    public static final String KEY_CHANNEL_COUNT = "channelCount";

    private static final String PREFS_AUDIO = "rodrix_audio_experience_prefs";
    private static final String PREF_KEY_EQ_COMPAT = "external_eq_compat";
    private static final String PREF_KEY_DIRECT_AUDIO = "direct_audio_mode";

    private static final int MAX_TRANSIENT_RETRIES = 3;
    private static final long[] RETRY_BACKOFF_MS = new long[]{1500L, 3500L, 7000L};

    private ExoPlayer player;
    private MediaSession mediaSession;
    private RodrixAudioEffectSessionManager audioEffectSessionManager;
    private boolean externalEqCompatEnabled = true;
    private boolean audioEffectDestroying = false;
    private boolean directAudioMode = false;
    private String currentAudioOffloadMode = "DISABLED_FOR_EXTERNAL_EQ";
    private String currentOutputRoute = "DESCONOCIDO";
    private String currentDecodedCodec = "N/A";
    private int currentSampleRateHz = 0;
    private int currentChannelCount = 0;
    private final Handler mainHandler = new Handler(Looper.getMainLooper());
    private final AtomicLong stateSeq = new AtomicLong(1L);

    private boolean foregroundPromoted = false;
    private String sleepTimerMode = "off"; // "off" | "duration" | "end_of_track"
    private long sleepTimerElapsedDeadlineMs = 0L;
    private long sleepTimerWallClockEndsAtMs = 0L;

    private String lastErrorCode = "";
    private String lastErrorMessage = "";
    private int lastHttpStatus = 0;
    private String pauseReason = "NONE";
    private String audioFocusState = "READY";
    private String connectivityType = "UNKNOWN";

    private int transientRetryCount = 0;
    private boolean pendingNetworkRecovery = false;
    private boolean userManuallyPaused = false;
    private long lastKnownPositionMs = 0L;
    private int lastKnownMediaIndex = 0;

    @Nullable
    private ConnectivityManager connectivityManager;
    @Nullable
    private ConnectivityManager.NetworkCallback networkCallback;

    private final Runnable sleepTimerRunnable = () -> {
        if ("duration".equals(sleepTimerMode) && player != null) {
            long remMs = sleepTimerElapsedDeadlineMs - SystemClock.elapsedRealtime();
            if (remMs > 500L) {
                mainHandler.postDelayed(this.sleepTimerRunnable, remMs);
                return;
            }
            sleepTimerMode = "off";
            sleepTimerElapsedDeadlineMs = 0L;
            sleepTimerWallClockEndsAtMs = 0L;
            pauseReason = "SLEEP_TIMER_DURATION";
            userManuallyPaused = true;
            RodrixPlaybackDiagnostics diag = RodrixPlaybackDiagnostics.getInstance();
            diag.setSleepTimerStatus("off", 0L);
            diag.setPauseReason(pauseReason);
            diag.recordEvent("SLEEP_TIMER", "fired_duration_pause");
            player.pause();
            bumpSeq();
        }
    };

    private final Runnable transientRetryRunnable = () -> {
        if (player == null || userManuallyPaused) return;
        if (player.getMediaItemCount() == 0) return;
        RodrixPlaybackDiagnostics diag = RodrixPlaybackDiagnostics.getInstance();
        diag.recordEvent("NETWORK_RETRY", "attempt=" + transientRetryCount + " index=" + lastKnownMediaIndex + " posMs=" + lastKnownPositionMs);
        int safeIdx = Math.max(0, Math.min(player.getMediaItemCount() - 1, lastKnownMediaIndex));
        long safePos = Math.max(0L, lastKnownPositionMs);
        player.seekTo(safeIdx, safePos);
        player.prepare();
        player.play();
        bumpSeq();
    };

    public static boolean shouldAttachSessionCookie(@Nullable String host) {
        return CookieRedirectSafeDataSource.shouldAttachSessionCookie(host);
    }

    public static int mapRepeatModeFromWeb(@Nullable String mode) {
        if (mode == null) return Player.REPEAT_MODE_OFF;
        String clean = mode.trim().toLowerCase(Locale.ROOT);
        if ("one".equals(clean)) return Player.REPEAT_MODE_ONE;
        if ("all".equals(clean)) return Player.REPEAT_MODE_ALL;
        return Player.REPEAT_MODE_OFF;
    }

    public static String mapRepeatModeToWeb(int repeatMode) {
        if (repeatMode == Player.REPEAT_MODE_ONE) return "one";
        if (repeatMode == Player.REPEAT_MODE_ALL) return "all";
        return "none";
    }

    public static String mapPlaybackStateName(int pbState) {
        if (pbState == Player.STATE_BUFFERING) return "BUFFERING";
        if (pbState == Player.STATE_READY) return "READY";
        if (pbState == Player.STATE_ENDED) return "ENDED";
        return "IDLE";
    }

    public static String mapPlayWhenReadyChangeReason(int reason) {
        if (reason == Player.PLAY_WHEN_READY_CHANGE_REASON_USER_REQUEST) return "USER_REQUEST";
        if (reason == Player.PLAY_WHEN_READY_CHANGE_REASON_AUDIO_FOCUS_LOSS) return "AUDIO_FOCUS_LOSS";
        if (reason == Player.PLAY_WHEN_READY_CHANGE_REASON_AUDIO_BECOMING_NOISY) return "AUDIO_BECOMING_NOISY";
        if (reason == Player.PLAY_WHEN_READY_CHANGE_REASON_REMOTE) return "REMOTE";
        if (reason == Player.PLAY_WHEN_READY_CHANGE_REASON_END_OF_MEDIA_ITEM) return "END_OF_MEDIA_ITEM";
        return "OTHER_" + reason;
    }

    public static boolean isTransientPlaybackError(int errorCode, int httpStatus) {
        if (httpStatus == 401 || httpStatus == 403 || httpStatus == 404 || httpStatus == 410 || httpStatus == 416) {
            return false;
        }
        if (CookieRedirectSafeDataSource.isRetryableHttpStatus(httpStatus)) {
            return true;
        }
        return errorCode == PlaybackException.ERROR_CODE_IO_NETWORK_CONNECTION_FAILED
                || errorCode == PlaybackException.ERROR_CODE_IO_NETWORK_CONNECTION_TIMEOUT
                || errorCode == PlaybackException.ERROR_CODE_IO_UNSPECIFIED
                || errorCode == PlaybackException.ERROR_CODE_TIMEOUT;
    }

    public static String classifyErrorForUser(int errorCode, int httpStatus) {
        if (httpStatus == 401) return "Sesión expirada. Inicia sesión nuevamente en Rodrix.";
        if (httpStatus == 403) return "Sin permisos para reproducir esta pista.";
        if (httpStatus == 404 || httpStatus == 410) return "Archivo de audio no disponible en el servidor.";
        if (httpStatus == 416) return "Rango de reproducción inválido; reintentando desde el inicio.";
        if (CookieRedirectSafeDataSource.isRetryableHttpStatus(httpStatus)) {
            return "Error temporal del servidor (HTTP " + httpStatus + "). Reintentando conexión...";
        }
        if (errorCode == PlaybackException.ERROR_CODE_IO_NETWORK_CONNECTION_FAILED
                || errorCode == PlaybackException.ERROR_CODE_IO_NETWORK_CONNECTION_TIMEOUT) {
            return "Sin conexión estable a internet. Reintentando reproducción...";
        }
        return "Error del reproductor nativo (código " + errorCode + ").";
    }

    private void bumpSeq() {
        stateSeq.incrementAndGet();
    }

    @Override
    public void onCreate() {
        super.onCreate();
        RodrixPlaybackDiagnostics diag = RodrixPlaybackDiagnostics.getInstance();
        diag.setServiceCreated(true);
        diag.setActiveEngine("NATIVE");

        ensurePlaybackNotificationChannel();

        DefaultMediaNotificationProvider notificationProvider =
                new DefaultMediaNotificationProvider.Builder(this)
                        .setNotificationId(PLAYBACK_NOTIFICATION_ID)
                        .setChannelId(PLAYBACK_CHANNEL_ID)
                        .setChannelName(R.string.playback_channel_name)
                        .build();
        notificationProvider.setSmallIcon(R.drawable.ic_stat_rodrix_music);
        setMediaNotificationProvider(notificationProvider);

        AudioAttributes audioAttributes = new AudioAttributes.Builder()
                .setUsage(C.USAGE_MEDIA)
                .setContentType(C.AUDIO_CONTENT_TYPE_MUSIC)
                .build();

        CookieRedirectSafeDataSource.Factory safeDataSourceFactory = new CookieRedirectSafeDataSource.Factory();

        SharedPreferences audioPrefs = getSharedPreferences(PREFS_AUDIO, Context.MODE_PRIVATE);
        externalEqCompatEnabled = audioPrefs.getBoolean(PREF_KEY_EQ_COMPAT, true);
        directAudioMode = audioPrefs.getBoolean(PREF_KEY_DIRECT_AUDIO, false);

        audioEffectSessionManager = new RodrixAudioEffectSessionManager(
                getPackageName(),
                (action, sessionId, pkg, contentType) -> {
                    Intent eqIntent = new Intent(action);
                    eqIntent.putExtra(AudioEffect.EXTRA_AUDIO_SESSION, sessionId);
                    eqIntent.putExtra(AudioEffect.EXTRA_PACKAGE_NAME, pkg);
                    eqIntent.putExtra(AudioEffect.EXTRA_CONTENT_TYPE, contentType);
                    try {
                        sendBroadcast(eqIntent);
                    } catch (RuntimeException failure) {
                        RodrixPlaybackDiagnostics.getInstance().recordEvent(
                                "AUDIO_EFFECT_BROADCAST_ERR", failure.getClass().getSimpleName());
                        throw failure;
                    }
                    RodrixPlaybackDiagnostics.getInstance().recordEvent(
                            "AUDIO_EFFECT_BROADCAST",
                            action + " sessionId=" + sessionId + " contentType=" + contentType);
                }
        );
        audioEffectSessionManager.setExternalEqCompatEnabled(externalEqCompatEnabled);

        player = new ExoPlayer.Builder(this)
                .setAudioAttributes(audioAttributes, /* handleAudioFocus= */ true)
                .setHandleAudioBecomingNoisy(true)
                .setWakeMode(C.WAKE_MODE_NETWORK)
                .setMediaSourceFactory(new DefaultMediaSourceFactory(safeDataSourceFactory))
                .build();

        applyAudioOffloadPreference();
        syncAudioEffectDiagnostics();
        updateAudioOutputRoute();

        // Anunciar sesión real si ExoPlayer ya asignó un AudioSessionId válido al crearse
        int initialSessionId = getCurrentExoAudioSessionId();
        if (RodrixAudioEffectSessionManager.isValidAudioSessionId(initialSessionId)) {
            audioEffectSessionManager.onAudioSessionIdChanged(initialSessionId);
            syncAudioEffectDiagnostics();
        }

        registerAudioAnalyticsListener();

        player.addListener(new Player.Listener() {
            @Override
            public void onMediaItemTransition(@Nullable MediaItem mediaItem, int reason) {
                lastKnownMediaIndex = player.getCurrentMediaItemIndex();
                lastKnownPositionMs = Math.max(0L, player.getCurrentPosition());
                String safeId = (mediaItem != null) ? mediaItem.mediaId : "none";
                diag.recordTrackTransition(lastKnownMediaIndex, safeId, "reason=" + reason);
                checkMonotonicSleepTimerInline();

                if ("end_of_track".equals(sleepTimerMode) && reason == Player.MEDIA_ITEM_TRANSITION_REASON_AUTO) {
                    sleepTimerMode = "off";
                    sleepTimerElapsedDeadlineMs = 0L;
                    sleepTimerWallClockEndsAtMs = 0L;
                    pauseReason = "SLEEP_TIMER_END_OF_TRACK";
                    userManuallyPaused = true;
                    diag.setSleepTimerStatus("off", 0L);
                    diag.setPauseReason(pauseReason);
                    diag.recordEvent("SLEEP_TIMER", "fired_end_of_track_transition");
                    player.pause();
                }
                bumpSeq();
            }

            @Override
            public void onPlaybackStateChanged(int playbackState) {
                String stateName = mapPlaybackStateName(playbackState);
                long pos = Math.max(0L, player.getCurrentPosition());
                long dur = Math.max(0L, player.getDuration());
                if (pos > 0L) lastKnownPositionMs = pos;
                lastKnownMediaIndex = player.getCurrentMediaItemIndex();
                diag.updatePlayerSnapshot(stateName, player.getPlayWhenReady(), player.isPlaying(), pos, dur, player.getBufferedPercentage());

                if (playbackState == Player.STATE_READY && player.getPlayWhenReady()) {
                    transientRetryCount = 0;
                    pendingNetworkRecovery = false;
                    lastErrorCode = "";
                    lastErrorMessage = "";
                    diag.setRetryCount(0);
                    diag.setLastMediaError(null, 0);
                }

                if ("end_of_track".equals(sleepTimerMode) && playbackState == Player.STATE_ENDED) {
                    sleepTimerMode = "off";
                    sleepTimerElapsedDeadlineMs = 0L;
                    sleepTimerWallClockEndsAtMs = 0L;
                    pauseReason = "SLEEP_TIMER_END_OF_TRACK";
                    userManuallyPaused = true;
                    diag.setSleepTimerStatus("off", 0L);
                    diag.setPauseReason(pauseReason);
                    player.pause();
                }
                bumpSeq();
            }

            @Override
            public void onIsPlayingChanged(boolean isPlaying) {
                long pos = Math.max(0L, player.getCurrentPosition());
                long dur = Math.max(0L, player.getDuration());
                if (pos > 0L) lastKnownPositionMs = pos;
                diag.updatePlayerSnapshot(
                        mapPlaybackStateName(player.getPlaybackState()),
                        player.getPlayWhenReady(),
                        isPlaying,
                        pos,
                        dur,
                        player.getBufferedPercentage()
                );
                if (isPlaying) {
                    audioFocusState = "GRANTED";
                    diag.setAudioFocusState(audioFocusState);
                    pauseReason = "NONE";
                    if (audioEffectSessionManager != null) {
                        audioEffectSessionManager.ensureSessionOpenedForPlayback(getCurrentExoAudioSessionId());
                        syncAudioEffectDiagnostics();
                    }
                    updateAudioOutputRoute();
                }
                bumpSeq();
            }

            @Override
            public void onPlayWhenReadyChanged(boolean playWhenReady, int reason) {
                String reasonName = mapPlayWhenReadyChangeReason(reason);
                if (!playWhenReady) {
                    pauseReason = reasonName;
                    if (reason == Player.PLAY_WHEN_READY_CHANGE_REASON_USER_REQUEST
                            || reason == Player.PLAY_WHEN_READY_CHANGE_REASON_REMOTE) {
                        userManuallyPaused = true;
                        pendingNetworkRecovery = false;
                        mainHandler.removeCallbacks(transientRetryRunnable);
                    }
                    if (reason == Player.PLAY_WHEN_READY_CHANGE_REASON_AUDIO_FOCUS_LOSS) {
                        audioFocusState = "LOST";
                        diag.setAudioFocusState(audioFocusState);
                    }
                    diag.setPauseReason(reasonName);
                } else {
                    userManuallyPaused = false;
                    pauseReason = "NONE";
                    diag.recordEvent("PLAY_WHEN_READY", "true reason=" + reasonName);
                }
                bumpSeq();
            }

            @Override
            public void onPlaybackSuppressionReasonChanged(int playbackSuppressionReason) {
                if (playbackSuppressionReason == Player.PLAYBACK_SUPPRESSION_REASON_TRANSIENT_AUDIO_FOCUS_LOSS) {
                    audioFocusState = "TRANSIENT_LOSS";
                    diag.setAudioFocusState(audioFocusState);
                } else if (playbackSuppressionReason == Player.PLAYBACK_SUPPRESSION_REASON_NONE) {
                    audioFocusState = "ACTIVE";
                    diag.setAudioFocusState(audioFocusState);
                } else {
                    diag.recordEvent("SUPPRESSION", "reason=" + playbackSuppressionReason);
                }
                bumpSeq();
            }

            @Override
            public void onPlayerError(@NonNull PlaybackException error) {
                int httpCode = extractHttpStatusCode(error);
                lastHttpStatus = httpCode;
                lastErrorCode = error.getErrorCodeName();
                lastErrorMessage = classifyErrorForUser(error.errorCode, httpCode);
                long currentPos = Math.max(0L, player.getCurrentPosition());
                if (currentPos > 0L) lastKnownPositionMs = currentPos;
                lastKnownMediaIndex = player.getCurrentMediaItemIndex();

                diag.setLastMediaError(lastErrorCode + ": " + lastErrorMessage, httpCode);

                // Si hubo 416 (Range inválido), reintentar 1 vez desde posición 0
                if (httpCode == 416 && transientRetryCount == 0 && !userManuallyPaused) {
                    transientRetryCount = 1;
                    lastKnownPositionMs = 0L;
                    diag.setRetryCount(transientRetryCount);
                    mainHandler.removeCallbacks(transientRetryRunnable);
                    mainHandler.postDelayed(transientRetryRunnable, 500L);
                    bumpSeq();
                    return;
                }

                if (isTransientPlaybackError(error.errorCode, httpCode) && !userManuallyPaused) {
                    if (transientRetryCount < MAX_TRANSIENT_RETRIES) {
                        long backoff = RETRY_BACKOFF_MS[Math.min(transientRetryCount, RETRY_BACKOFF_MS.length - 1)];
                        transientRetryCount++;
                        pendingNetworkRecovery = true;
                        diag.setRetryCount(transientRetryCount);
                        diag.recordEvent("RETRY_SCHEDULED", "attempt=" + transientRetryCount + " delayMs=" + backoff);
                        mainHandler.removeCallbacks(transientRetryRunnable);
                        mainHandler.postDelayed(transientRetryRunnable, backoff);
                    } else {
                        pendingNetworkRecovery = true;
                        diag.recordEvent("RETRY_EXHAUSTED", "max=" + MAX_TRANSIENT_RETRIES + " waiting_network");
                    }
                } else {
                    pendingNetworkRecovery = false;
                }
                bumpSeq();
            }
        });

        Intent launchIntent = new Intent(this, MainActivity.class);
        launchIntent.addFlags(Intent.FLAG_ACTIVITY_SINGLE_TOP | Intent.FLAG_ACTIVITY_CLEAR_TOP);
        PendingIntent sessionActivityPendingIntent = PendingIntent.getActivity(
                this,
                0,
                launchIntent,
                PendingIntent.FLAG_IMMUTABLE | PendingIntent.FLAG_UPDATE_CURRENT
        );

        mediaSession = new MediaSession.Builder(this, player)
                .setSessionActivity(sessionActivityPendingIntent)
                .setCallback(new RodrixSessionCallback())
                .build();

        // Registrar explícitamente la sesión desde onCreate para que MediaNotificationManager
        // conecte su controlador interno inmediatamente y no compita con Activity.onStop().
        addSession(mediaSession);
        setListener(new Listener() {
            @Override
            public void onForegroundServiceStartNotAllowedException() {
                foregroundPromoted = false;
                RodrixPlaybackDiagnostics.getInstance().setForegroundActive(
                        false,
                        "ForegroundServiceStartNotAllowedException"
                );
            }
        });
        diag.setMediaSessionActive(true);

        registerConnectivityMonitor();
    }

    private void ensurePlaybackNotificationChannel() {
        if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.O) {
            NotificationManager nm = (NotificationManager) getSystemService(Context.NOTIFICATION_SERVICE);
            if (nm != null && nm.getNotificationChannel(PLAYBACK_CHANNEL_ID) == null) {
                NotificationChannel channel = new NotificationChannel(
                        PLAYBACK_CHANNEL_ID,
                        getString(R.string.playback_channel_name),
                        NotificationManager.IMPORTANCE_LOW
                );
                channel.setDescription("Controles de reproducción musical en segundo plano");
                channel.setShowBadge(false);
                channel.setLockscreenVisibility(Notification.VISIBILITY_PUBLIC);
                nm.createNotificationChannel(channel);
            }
        }
    }

    @Override
    public int onStartCommand(@Nullable Intent intent, int flags, int startId) {
        String action = (intent != null) ? intent.getAction() : null;
        RodrixPlaybackDiagnostics diag = RodrixPlaybackDiagnostics.getInstance();
        diag.recordEvent("SERVICE_ON_START_COMMAND", "action=" + (action != null ? action : "null"));

        if (ACTION_PREPARE_FOREGROUND.equals(action)) {
            promoteToForegroundBootstrap();
        }
        super.onStartCommand(intent, flags, startId);
        // START_NOT_STICKY evita reinicios fantasma vacíos si el usuario forzó la detención
        return START_NOT_STICKY;
    }

    /**
     * Satisface de inmediato el contrato de startForegroundService() (<5s en Android 8-15)
     * utilizando el MISMO ID y canal que DefaultMediaNotificationProvider para que Media3
     * actualice la notificación en el lugar con portada y botones multimedia sin duplicados.
     */
    private void promoteToForegroundBootstrap() {
        try {
            ensurePlaybackNotificationChannel();
            Intent launchIntent = new Intent(this, MainActivity.class);
            launchIntent.addFlags(Intent.FLAG_ACTIVITY_SINGLE_TOP | Intent.FLAG_ACTIVITY_CLEAR_TOP);
            PendingIntent pi = PendingIntent.getActivity(
                    this, 0, launchIntent, PendingIntent.FLAG_IMMUTABLE | PendingIntent.FLAG_UPDATE_CURRENT
            );

            String title = "Rodrix Music Creator";
            if (player != null && player.getCurrentMediaItem() != null) {
                MediaMetadata meta = player.getCurrentMediaItem().mediaMetadata;
                if (meta.title != null && meta.title.length() > 0) {
                    title = meta.title.toString();
                }
            }

            Notification notification = new NotificationCompat.Builder(this, PLAYBACK_CHANNEL_ID)
                    .setSmallIcon(R.drawable.ic_stat_rodrix_music)
                    .setContentTitle(title)
                    .setContentText("Reproducción activa")
                    .setContentIntent(pi)
                    .setVisibility(NotificationCompat.VISIBILITY_PUBLIC)
                    .setSilent(true)
                    .setOngoing(true)
                    .build();

            int fgsType = (Build.VERSION.SDK_INT >= Build.VERSION_CODES.Q)
                    ? ServiceInfo.FOREGROUND_SERVICE_TYPE_MEDIA_PLAYBACK
                    : 0;
            ServiceCompat.startForeground(this, PLAYBACK_NOTIFICATION_ID, notification, fgsType);
            foregroundPromoted = true;
            RodrixPlaybackDiagnostics.getInstance().setForegroundActive(true, "bootstrap_prepare_foreground");
        } catch (Throwable t) {
            RodrixPlaybackDiagnostics.getInstance().setForegroundActive(false, "bootstrap_error_" + t.getClass().getSimpleName());
        }
    }

    @Override
    public void onUpdateNotification(@NonNull MediaSession session, boolean startInForegroundRequired) {
        try {
            super.onUpdateNotification(session, startInForegroundRequired);
            foregroundPromoted = startInForegroundRequired;
            RodrixPlaybackDiagnostics.getInstance().setForegroundActive(
                    startInForegroundRequired,
                    "media3_onUpdateNotification"
            );
        } catch (Throwable t) {
            RodrixPlaybackDiagnostics.getInstance().setForegroundActive(
                    false,
                    "media3_update_failed_" + t.getClass().getSimpleName()
            );
        }
    }

    @Nullable
    @Override
    public MediaSession onGetSession(@NonNull MediaSession.ControllerInfo controllerInfo) {
        return mediaSession;
    }

    @Override
    public void onTaskRemoved(@Nullable Intent rootIntent) {
        Player p = (mediaSession != null) ? mediaSession.getPlayer() : null;
        boolean activelyPlaying = (p != null && p.getPlayWhenReady() && p.getMediaItemCount() > 0 && p.getPlaybackState() != Player.STATE_ENDED);
        RodrixPlaybackDiagnostics.getInstance().recordEvent("SERVICE_ON_TASK_REMOVED", "keepAlive=" + activelyPlaying);
        if (!activelyPlaying) {
            stopSelf();
        }
    }

    @Override
    public void onDestroy() {
        RodrixPlaybackDiagnostics diag = RodrixPlaybackDiagnostics.getInstance();
        diag.recordEvent("SERVICE_ON_DESTROY", "releasing_session_and_player");
        mainHandler.removeCallbacks(sleepTimerRunnable);
        mainHandler.removeCallbacks(transientRetryRunnable);
        unregisterConnectivityMonitor();
        audioEffectDestroying = true;

        if (audioEffectSessionManager != null) {
            audioEffectSessionManager.onPlayerReleased();
            syncAudioEffectDiagnostics();
        }
        if (mediaSession != null) {
            mediaSession.getPlayer().release();
            mediaSession.release();
            mediaSession = null;
        }
        player = null;
        foregroundPromoted = false;
        diag.setForegroundActive(false, "service_destroyed");
        diag.setMediaSessionActive(false);
        diag.setServiceCreated(false);
        super.onDestroy();
    }

    private void registerConnectivityMonitor() {
        try {
            connectivityManager = (ConnectivityManager) getSystemService(Context.CONNECTIVITY_SERVICE);
            if (connectivityManager == null) return;
            updateCurrentConnectivityType();
            if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.N) {
                networkCallback = new ConnectivityManager.NetworkCallback() {
                    @Override
                    public void onAvailable(@NonNull Network network) {
                        mainHandler.post(() -> {
                            updateCurrentConnectivityType();
                            if (pendingNetworkRecovery && !userManuallyPaused && player != null && player.getMediaItemCount() > 0) {
                                pendingNetworkRecovery = false;
                                transientRetryCount = 0;
                                RodrixPlaybackDiagnostics.getInstance().recordEvent("NETWORK_RECOVERED", "retrying_playback");
                                mainHandler.removeCallbacks(transientRetryRunnable);
                                mainHandler.postDelayed(transientRetryRunnable, 800L);
                            }
                        });
                    }

                    @Override
                    public void onLost(@NonNull Network network) {
                        mainHandler.post(() -> updateCurrentConnectivityType());
                    }

                    @Override
                    public void onCapabilitiesChanged(@NonNull Network network, @NonNull NetworkCapabilities caps) {
                        mainHandler.post(() -> updateCurrentConnectivityType());
                    }
                };
                connectivityManager.registerDefaultNetworkCallback(networkCallback);
            }
        } catch (Throwable ignored) {
        }
    }

    private void unregisterConnectivityMonitor() {
        try {
            if (connectivityManager != null && networkCallback != null && Build.VERSION.SDK_INT >= Build.VERSION_CODES.N) {
                connectivityManager.unregisterNetworkCallback(networkCallback);
            }
        } catch (Throwable ignored) {
        }
        networkCallback = null;
    }

    private void updateCurrentConnectivityType() {
        String type = "NONE";
        try {
            if (connectivityManager != null) {
                Network active = connectivityManager.getActiveNetwork();
                NetworkCapabilities caps = (active != null) ? connectivityManager.getNetworkCapabilities(active) : null;
                if (caps != null) {
                    if (caps.hasTransport(NetworkCapabilities.TRANSPORT_WIFI)) type = "WIFI";
                    else if (caps.hasTransport(NetworkCapabilities.TRANSPORT_CELLULAR)) type = "CELLULAR";
                    else if (caps.hasTransport(NetworkCapabilities.TRANSPORT_ETHERNET)) type = "ETHERNET";
                    else type = "OTHER";
                }
            }
        } catch (Throwable ignored) {
            type = "UNKNOWN";
        }
        connectivityType = type;
        RodrixPlaybackDiagnostics.getInstance().setConnectivityType(type);
    }

    private static int extractHttpStatusCode(@NonNull PlaybackException error) {
        Throwable cause = error.getCause();
        while (cause != null) {
            if (cause instanceof HttpDataSource.InvalidResponseCodeException) {
                return ((HttpDataSource.InvalidResponseCodeException) cause).responseCode;
            }
            cause = cause.getCause();
        }
        return 0;
    }

    private void checkMonotonicSleepTimerInline() {
        if ("duration".equals(sleepTimerMode) && sleepTimerElapsedDeadlineMs > 0L) {
            if (SystemClock.elapsedRealtime() >= sleepTimerElapsedDeadlineMs) {
                mainHandler.removeCallbacks(sleepTimerRunnable);
                sleepTimerRunnable.run();
            }
        }
    }

    private long getSleepTimerRemainingSeconds() {
        if (!"duration".equals(sleepTimerMode) || sleepTimerElapsedDeadlineMs <= 0L) {
            return 0L;
        }
        long remMs = sleepTimerElapsedDeadlineMs - SystemClock.elapsedRealtime();
        return Math.max(0L, (remMs + 999L) / 1000L);
    }

    private void applySleepTimer(@Nullable String mode, long endsAtWallClockMs) {
        mainHandler.removeCallbacks(sleepTimerRunnable);
        String cleanMode = (mode == null) ? "off" : mode.trim().toLowerCase(Locale.ROOT);
        RodrixPlaybackDiagnostics diag = RodrixPlaybackDiagnostics.getInstance();

        if ("end_of_track".equals(cleanMode)) {
            sleepTimerMode = "end_of_track";
            sleepTimerElapsedDeadlineMs = 0L;
            sleepTimerWallClockEndsAtMs = 0L;
            diag.setSleepTimerStatus("end_of_track", 0L);
            diag.recordEvent("SLEEP_TIMER", "armed mode=end_of_track");
            bumpSeq();
            return;
        }
        if ("duration".equals(cleanMode) && endsAtWallClockMs > 0L) {
            long delayMs = endsAtWallClockMs - System.currentTimeMillis();
            if (delayMs <= 0L) {
                sleepTimerMode = "off";
                sleepTimerElapsedDeadlineMs = 0L;
                sleepTimerWallClockEndsAtMs = 0L;
                diag.setSleepTimerStatus("off", 0L);
                if (player != null) player.pause();
            } else {
                sleepTimerMode = "duration";
                sleepTimerWallClockEndsAtMs = endsAtWallClockMs;
                sleepTimerElapsedDeadlineMs = SystemClock.elapsedRealtime() + delayMs;
                mainHandler.postDelayed(sleepTimerRunnable, delayMs);
                diag.setSleepTimerStatus("duration", (delayMs + 999L) / 1000L);
                diag.recordEvent("SLEEP_TIMER", "armed mode=duration delaySec=" + (delayMs / 1000L));
            }
            bumpSeq();
            return;
        }
        sleepTimerMode = "off";
        sleepTimerElapsedDeadlineMs = 0L;
        sleepTimerWallClockEndsAtMs = 0L;
        diag.setSleepTimerStatus("off", 0L);
        diag.recordEvent("SLEEP_TIMER", "cancelled");
        bumpSeq();
    }

    /**
     * Reemplaza los elementos anteriores y posteriores en la cola de ExoPlayer
     * SIN reiniciar ni interrumpir la canción que está sonando actualmente.
     */
    private void replaceQueueKeepingCurrent(@Nullable String queueJson) {
        if (player == null || queueJson == null || queueJson.isEmpty()) return;
        try {
            JSONObject root = new JSONObject(queueJson);
            JSONArray arr = root.optJSONArray("tracks");
            if (arr == null || arr.length() == 0) return;

            List<MediaItem> newItems = parseMediaItems(arr);
            if (newItems.isEmpty()) return;

            int desiredCurIdx = Math.max(0, Math.min(newItems.size() - 1, root.optInt("currentIndex", 0)));
            MediaItem currentItem = player.getCurrentMediaItem();
            int liveCurIdx = player.getCurrentMediaItemIndex();

            if (currentItem != null
                    && liveCurIdx >= 0
                    && liveCurIdx < player.getMediaItemCount()
                    && currentItem.mediaId.equals(newItems.get(desiredCurIdx).mediaId)) {
                // Quitar todos los elementos posteriores al actual
                int afterCount = player.getMediaItemCount() - (liveCurIdx + 1);
                if (afterCount > 0) {
                    player.removeMediaItems(liveCurIdx + 1, player.getMediaItemCount());
                }
                // Quitar todos los elementos anteriores al actual
                if (liveCurIdx > 0) {
                    player.removeMediaItems(0, liveCurIdx);
                }
                // Ahora el elemento actual está en índice 0 sin interrupción alguna
                if (desiredCurIdx > 0) {
                    player.addMediaItems(0, newItems.subList(0, desiredCurIdx));
                }
                if (desiredCurIdx + 1 < newItems.size()) {
                    player.addMediaItems(newItems.subList(desiredCurIdx + 1, newItems.size()));
                }
            } else {
                long keepPos = Math.max(0L, player.getCurrentPosition());
                boolean wasPlaying = player.getPlayWhenReady();
                player.setMediaItems(newItems, desiredCurIdx, keepPos);
                player.prepare();
                player.setPlayWhenReady(wasPlaying);
            }
            RodrixPlaybackDiagnostics.getInstance().recordEvent("QUEUE_SYNC", "size=" + player.getMediaItemCount() + " curIdx=" + player.getCurrentMediaItemIndex());
            bumpSeq();
        } catch (Throwable t) {
            RodrixPlaybackDiagnostics.getInstance().recordEvent("QUEUE_SYNC_ERR", t.getClass().getSimpleName());
        }
    }

    @NonNull
    public static List<MediaItem> parseMediaItems(@NonNull JSONArray arr) {
        List<MediaItem> items = new ArrayList<>();
        for (int i = 0; i < arr.length(); i++) {
            JSONObject t = arr.optJSONObject(i);
            if (t == null) continue;
            String url = t.optString("url", "").trim();
            if (url.isEmpty()) continue;

            String id = t.optString("id", "track_" + i);
            String title = t.optString("title", "Rodrix Track");
            String artist = t.optString("artist", "Rodrix Music Creator");
            String album = t.optString("album", "Rodrix Master Pro");
            String artworkUrl = sanitizeArtworkUrl(t.optString("artworkUrl", ""));

            MediaMetadata.Builder meta = new MediaMetadata.Builder()
                    .setTitle(title)
                    .setArtist(artist)
                    .setAlbumTitle(album);
            if (artworkUrl != null) {
                meta.setArtworkUri(Uri.parse(artworkUrl));
            }

            MediaItem item = new MediaItem.Builder()
                    .setMediaId(id)
                    .setUri(Uri.parse(url))
                    .setMediaMetadata(meta.build())
                    .build();
            items.add(item);
        }
        return items;
    }

    /**
     * Filtra URIs no rasterizables por Android BitmapFactory (ej. data:image/svg+xml)
     * para evitar errores en DefaultMediaNotificationProvider y usa el ícono PNG oficial.
     */
    @Nullable
    public static String sanitizeArtworkUrl(@Nullable String rawUrl) {
        if (rawUrl == null) return "https://" + ALLOWED_COOKIE_HOST + "/assets/icons/icon-512.png";
        String trimmed = rawUrl.trim();
        if (trimmed.isEmpty()) return "https://" + ALLOWED_COOKIE_HOST + "/assets/icons/icon-512.png";
        String lower = trimmed.toLowerCase(Locale.ROOT);
        if (lower.startsWith("https://") || lower.startsWith("http://")) {
            if (lower.endsWith(".svg")) {
                return "https://" + ALLOWED_COOKIE_HOST + "/assets/icons/icon-512.png";
            }
            return trimmed;
        }
        return "https://" + ALLOWED_COOKIE_HOST + "/assets/icons/icon-512.png";
    }

    private Bundle buildExtendedStateBundle() {
        checkMonotonicSleepTimerInline();
        long remSec = getSleepTimerRemainingSeconds();
        RodrixPlaybackDiagnostics.getInstance().setSleepTimerStatus(sleepTimerMode, remSec);

        Bundle b = new Bundle();
        b.putBoolean(KEY_FOREGROUND_ACTIVE, foregroundPromoted);
        b.putString(KEY_SLEEP_MODE, sleepTimerMode);
        b.putLong(KEY_SLEEP_REMAINING_SEC, remSec);
        b.putLong(KEY_SLEEP_ENDS_AT_WALL_MS, sleepTimerWallClockEndsAtMs);
        b.putString(KEY_LAST_ERROR_CODE, lastErrorCode);
        b.putString(KEY_LAST_ERROR_MESSAGE, lastErrorMessage);
        b.putInt(KEY_LAST_HTTP_STATUS, lastHttpStatus);
        b.putString(KEY_PAUSE_REASON, pauseReason);
        b.putString(KEY_AUDIO_FOCUS_STATE, audioFocusState);
        b.putString(KEY_CONNECTIVITY_TYPE, connectivityType);
        b.putInt(KEY_RETRY_COUNT, transientRetryCount);
        b.putLong(KEY_STATE_SEQ, stateSeq.get());
        b.putInt(KEY_AUDIO_SESSION_ID, audioEffectSessionManager != null ? audioEffectSessionManager.getKnownSessionId() : 0);
        b.putString(KEY_AUDIO_EFFECT_STATE, audioEffectSessionManager != null ? audioEffectSessionManager.getSessionStateLabel() : "WAITING_VALID_SESSION");
        b.putBoolean(KEY_EXTERNAL_EQ_COMPAT, externalEqCompatEnabled);
        b.putBoolean(KEY_DIRECT_AUDIO_MODE, directAudioMode);
        b.putString(KEY_AUDIO_OFFLOAD_MODE, currentAudioOffloadMode);
        b.putString(KEY_OUTPUT_ROUTE, currentOutputRoute);
        b.putInt(KEY_OPEN_BROADCASTS, audioEffectSessionManager != null ? audioEffectSessionManager.getOpenBroadcastCount() : 0);
        b.putInt(KEY_CLOSE_BROADCASTS, audioEffectSessionManager != null ? audioEffectSessionManager.getCloseBroadcastCount() : 0);
        b.putString(KEY_DECODED_CODEC, currentDecodedCodec);
        b.putInt(KEY_SAMPLE_RATE_HZ, currentSampleRateHz);
        b.putInt(KEY_CHANNEL_COUNT, currentChannelCount);
        return b;
    }

    @OptIn(markerClass = UnstableApi.class)
    private int getCurrentExoAudioSessionId() {
        if (player == null) return 0;
        try {
            int sid = player.getAudioSessionId();
            return sid == C.AUDIO_SESSION_ID_UNSET ? 0 : Math.max(0, sid);
        } catch (Throwable ignored) {
            return 0;
        }
    }

    /**
     * Configura AudioOffloadPreferences en Media3 ExoPlayer:
     * Cuando la compatibilidad con ecualizadores externos (Poweramp EQ, Wavelet, EQ sistema)
     * está habilitada, desactiva Audio Offload para garantizar paso por AudioFlinger/PCM
     * donde los efectos AudioEffect pueden engancharse de forma estándar.
     */
    @OptIn(markerClass = UnstableApi.class)
    private void applyAudioOffloadPreference() {
        if (player == null) return;
        try {
            int offloadMode = (externalEqCompatEnabled || !directAudioMode)
                    ? TrackSelectionParameters.AudioOffloadPreferences.AUDIO_OFFLOAD_MODE_DISABLED
                    : TrackSelectionParameters.AudioOffloadPreferences.AUDIO_OFFLOAD_MODE_ENABLED;
            TrackSelectionParameters.AudioOffloadPreferences offloadPrefs =
                    new TrackSelectionParameters.AudioOffloadPreferences.Builder()
                            .setAudioOffloadMode(offloadMode)
                            .setIsGaplessSupportRequired(false)
                            .setIsSpeedChangeSupportRequired(false)
                            .build();
            player.setTrackSelectionParameters(
                    player.getTrackSelectionParameters()
                            .buildUpon()
                            .setAudioOffloadPreferences(offloadPrefs)
                            .build()
            );
            currentAudioOffloadMode = externalEqCompatEnabled ? "DISABLED_FOR_EXTERNAL_EQ"
                    : (directAudioMode ? "REQUESTED_DIRECT_PREF" : "DISABLED_STANDARD");
            RodrixPlaybackDiagnostics.getInstance().recordEvent("AUDIO_OFFLOAD", currentAudioOffloadMode);
        } catch (Throwable t) {
            currentAudioOffloadMode = "DEFAULT_FALLBACK";
            RodrixPlaybackDiagnostics.getInstance().recordEvent("AUDIO_OFFLOAD_ERR", t.getClass().getSimpleName());
        }
    }

    @OptIn(markerClass = UnstableApi.class)
    private void registerAudioAnalyticsListener() {
        if (player == null) return;
        player.addAnalyticsListener(new AnalyticsListener() {
            @Override
            public void onAudioSessionIdChanged(@NonNull EventTime eventTime, int audioSessionId) {
                if (audioEffectDestroying) return;
                int cleanId = (audioSessionId == C.AUDIO_SESSION_ID_UNSET) ? 0 : audioSessionId;
                if (audioEffectSessionManager != null) {
                    audioEffectSessionManager.onAudioSessionIdChanged(cleanId);
                }
                syncAudioEffectDiagnostics();
                updateAudioOutputRoute();
                bumpSeq();
            }

            @Override
            public void onAudioInputFormatChanged(
                    @NonNull EventTime eventTime,
                    @NonNull Format format,
                    @Nullable DecoderReuseEvaluation decoderReuseEvaluation
            ) {
                currentDecodedCodec = (format.codecs != null && !format.codecs.isEmpty())
                        ? format.codecs
                        : (format.sampleMimeType != null ? format.sampleMimeType : "N/A");
                currentSampleRateHz = Math.max(0, format.sampleRate);
                currentChannelCount = Math.max(0, format.channelCount);
                RodrixPlaybackDiagnostics.getInstance().updateAudioFormat(
                        format.sampleMimeType,
                        currentDecodedCodec,
                        currentSampleRateHz,
                        currentChannelCount,
                        Math.max(0, format.bitrate)
                );
                bumpSeq();
            }
        });
    }

    private void syncAudioEffectDiagnostics() {
        if (audioEffectSessionManager == null) return;
        RodrixPlaybackDiagnostics.getInstance().updateAudioEffectState(
                audioEffectSessionManager.getKnownSessionId(),
                audioEffectSessionManager.getSessionStateLabel(),
                externalEqCompatEnabled,
                directAudioMode,
                audioEffectSessionManager.getOpenBroadcastCount(),
                audioEffectSessionManager.getCloseBroadcastCount(),
                audioEffectSessionManager.getLastBroadcastAction(),
                currentAudioOffloadMode
        );
    }

    private void updateAudioOutputRoute() {
        String route = "ALTAVOZ";
        try {
            AudioManager am = (AudioManager) getSystemService(Context.AUDIO_SERVICE);
            if (am != null) {
                AudioDeviceInfo[] outputs = am.getDevices(AudioManager.GET_DEVICES_OUTPUTS);
                boolean hasUsb = false;
                boolean hasBt = false;
                boolean hasWired = false;
                for (AudioDeviceInfo dev : outputs) {
                    int t = dev.getType();
                    if (t == AudioDeviceInfo.TYPE_USB_DEVICE
                            || t == AudioDeviceInfo.TYPE_USB_HEADSET
                            || t == AudioDeviceInfo.TYPE_USB_ACCESSORY) {
                        hasUsb = true;
                    } else if (t == AudioDeviceInfo.TYPE_BLUETOOTH_A2DP
                            || t == AudioDeviceInfo.TYPE_BLUETOOTH_SCO
                            || (Build.VERSION.SDK_INT >= 31 && (t == AudioDeviceInfo.TYPE_BLE_HEADSET || t == AudioDeviceInfo.TYPE_BLE_SPEAKER))) {
                        hasBt = true;
                    } else if (t == AudioDeviceInfo.TYPE_WIRED_HEADPHONES
                            || t == AudioDeviceInfo.TYPE_WIRED_HEADSET
                            || t == AudioDeviceInfo.TYPE_LINE_ANALOG) {
                        hasWired = true;
                    }
                }
                if (hasUsb) route = "DAC_USB";
                else if (hasBt) route = "BLUETOOTH";
                else if (hasWired) route = "AURICULARES_CABLE";
                else route = "ALTAVOZ";
            }
        } catch (Throwable ignored) {
            route = "DESCONOCIDO";
        }
        currentOutputRoute = route;
        RodrixPlaybackDiagnostics.getInstance().setOutputRoute(route, null);
    }

    private void applyUserAudioPrefs(boolean eqCompat, boolean directMode) {
        externalEqCompatEnabled = eqCompat;
        directAudioMode = directMode;
        try {
            getSharedPreferences(PREFS_AUDIO, Context.MODE_PRIVATE)
                    .edit()
                    .putBoolean(PREF_KEY_EQ_COMPAT, eqCompat)
                    .putBoolean(PREF_KEY_DIRECT_AUDIO, directMode)
                    .apply();
        } catch (Throwable ignored) {
        }
        applyAudioOffloadPreference();
        if (audioEffectSessionManager != null) {
            audioEffectSessionManager.setExternalEqCompatEnabled(eqCompat);
            if (eqCompat) {
                audioEffectSessionManager.ensureSessionOpenedForPlayback(getCurrentExoAudioSessionId());
            }
        }
        syncAudioEffectDiagnostics();
        updateAudioOutputRoute();
        bumpSeq();
    }

    private class RodrixSessionCallback implements MediaSession.Callback {
        @NonNull
        @Override
        public MediaSession.ConnectionResult onConnect(
                @NonNull MediaSession session,
                @NonNull MediaSession.ControllerInfo controller
        ) {
            SessionCommands sessionCommands = MediaSession.ConnectionResult.DEFAULT_SESSION_COMMANDS
                    .buildUpon()
                    .add(new SessionCommand(ACTION_SET_SLEEP_TIMER, Bundle.EMPTY))
                    .add(new SessionCommand(ACTION_STOP_AND_CLEAR, Bundle.EMPTY))
                    .add(new SessionCommand(ACTION_GET_EXTENDED_STATE, Bundle.EMPTY))
                    .add(new SessionCommand(ACTION_REPLACE_QUEUE_KEEPING_CURRENT, Bundle.EMPTY))
                    .add(new SessionCommand(ACTION_SET_AUDIO_PREFS, Bundle.EMPTY))
                    .build();
            return new MediaSession.ConnectionResult.AcceptedResultBuilder(session)
                    .setAvailableSessionCommands(sessionCommands)
                    .build();
        }

        @NonNull
        @Override
        public ListenableFuture<SessionResult> onCustomCommand(
                @NonNull MediaSession session,
                @NonNull MediaSession.ControllerInfo controller,
                @NonNull SessionCommand customCommand,
                @NonNull Bundle args
        ) {
            if (ACTION_SET_SLEEP_TIMER.equals(customCommand.customAction)) {
                String mode = args.getString(EXTRA_TIMER_MODE, "off");
                long endsAt = args.getLong(EXTRA_TIMER_ENDS_AT_MS, 0L);
                applySleepTimer(mode, endsAt);
                return Futures.immediateFuture(new SessionResult(SessionResult.RESULT_SUCCESS, buildExtendedStateBundle()));
            }
            if (ACTION_REPLACE_QUEUE_KEEPING_CURRENT.equals(customCommand.customAction)) {
                replaceQueueKeepingCurrent(args.getString(EXTRA_QUEUE_JSON, ""));
                return Futures.immediateFuture(new SessionResult(SessionResult.RESULT_SUCCESS, buildExtendedStateBundle()));
            }
            if (ACTION_GET_EXTENDED_STATE.equals(customCommand.customAction)) {
                updateAudioOutputRoute();
                syncAudioEffectDiagnostics();
                return Futures.immediateFuture(new SessionResult(SessionResult.RESULT_SUCCESS, buildExtendedStateBundle()));
            }
            if (ACTION_SET_AUDIO_PREFS.equals(customCommand.customAction)) {
                boolean eq = args.getBoolean(EXTRA_EXTERNAL_EQ_COMPAT, externalEqCompatEnabled);
                boolean direct = args.getBoolean(EXTRA_DIRECT_AUDIO_MODE, directAudioMode);
                applyUserAudioPrefs(eq, direct);
                return Futures.immediateFuture(new SessionResult(SessionResult.RESULT_SUCCESS, buildExtendedStateBundle()));
            }
            if (ACTION_STOP_AND_CLEAR.equals(customCommand.customAction)) {
                applySleepTimer("off", 0L);
                mainHandler.removeCallbacks(transientRetryRunnable);
                pendingNetworkRecovery = false;
                transientRetryCount = 0;
                userManuallyPaused = true;
                lastErrorCode = "";
                lastErrorMessage = "";
                pauseReason = "STOP_AND_CLEAR";
                if (audioEffectSessionManager != null) {
                    audioEffectSessionManager.onPlayerReleased();
                    syncAudioEffectDiagnostics();
                }
                if (player != null) {
                    player.stop();
                    player.clearMediaItems();
                }
                ServiceCompat.stopForeground(RodrixPlaybackService.this, ServiceCompat.STOP_FOREGROUND_REMOVE);
                foregroundPromoted = false;
                RodrixPlaybackDiagnostics.getInstance().setForegroundActive(false, "stop_and_clear");
                bumpSeq();
                return Futures.immediateFuture(new SessionResult(SessionResult.RESULT_SUCCESS, buildExtendedStateBundle()));
            }
            return Futures.immediateFuture(new SessionResult(SessionResult.RESULT_ERROR_NOT_SUPPORTED));
        }
    }
}
