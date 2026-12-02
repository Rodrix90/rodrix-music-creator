# Arquitectura Android — Rodrix Native Playback Engine (Media3)

## Visión general

```text
WebView (https://rodrix-music-creator.onrender.com)
  ↕  @JavascriptInterface (origen verificado: Rodrix origin only)
MainActivity (NativeMediaBridge + MediaController)
  ↕  Binder / Media3 Session IPC (independiente del ciclo de vida de la Activity)
RodrixPlaybackService (MediaSessionService + ForegroundService mediaPlayback)
  ↕
MediaSession + ExoPlayer (AndroidX Media3 1.4.1)
  ↕  CookieRedirectSafeDataSource (cookies acotadas al origen Rodrix, HTTP Range 206/416)
FastAPI /api/audio_file/{task_id} -> Disco local / Google Drive 5 TB
```

## Componentes principales

1. **`RodrixPlaybackService.java`** (`MediaSessionService`):
   - Propietario exclusivo del motor de audio (`ExoPlayer`), `MediaSession`, cola de reproducción, temporizador de apagado monotónico (`SystemClock.elapsedRealtime()`), audio focus (`handleAudioFocus = true`), desconexión de auriculares (`handleAudioBecomingNoisy = true`) y WakeLock/WifiLock (`C.WAKE_MODE_NETWORK`).
   - Configura explícitamente `DefaultMediaNotificationProvider` en canal dedicado `rodrix_playback_channel` (ID `1001`) con ícono monocromático `ic_stat_rodrix_music`.
   - Registra `addSession(mediaSession)` y `setListener(...)` para capturar `onForegroundServiceStartNotAllowedException()`.
   - Responde a `ACTION_PREPARE_FOREGROUND` con `ServiceCompat.startForeground(..., FOREGROUND_SERVICE_TYPE_MEDIA_PLAYBACK)` de forma inmediata usando el mismo ID/canal que Media3 actualiza in-place (sin notificaciones duplicadas).
   - Soporta sincronización incremental de cola sin interrumpir la canción actual (`ACTION_REPLACE_QUEUE_KEEPING_CURRENT`), recuperación ante errores transitorios de red con backoff acotado (`1.5s`, `3.5s`, `7.0s`, máximo 3 reintentos) y `ConnectivityManager.NetworkCallback`.
   - Declara intent-filters de `androidx.media3.session.MediaSessionService` y `android.media.browse.MediaBrowserService` para compatibilidad con controles de pantalla de bloqueo, Bluetooth y Android Auto.

2. **`CookieRedirectSafeDataSource.java`**:
   - Reemplaza redirecciones automáticas por resolución manual acotada (máximo 5 saltos).
   - Adjunta la cookie de sesión de `CookieManager` **únicamente** a `https://rodrix-music-creator.onrender.com` y la elimina en redirecciones externas.
   - Respeta `Range` (`206 Partial Content`) y reporta estados HTTP (`401`/`403`/`404`/`410`/`416`/`5xx`) a `RodrixPlaybackDiagnostics` sin almacenar URLs completas ni cookies.

3. **`MainActivity.java`**:
   - Conecta `MediaController` en `onStart()` y lo libera en `onStop()` sin detener ni afectar `RodrixPlaybackService`.
   - Valida el origen confiable (`isTrustedOriginUrl`) antes de ejecutar cualquier comando de `@JavascriptInterface`.
   - Al iniciar reproducción por acción del usuario (`loadQueueAndPlay`, `play`, `playIndex`), llama explícitamente `ContextCompat.startForegroundService(..., ACTION_PREPARE_FOREGROUND)` y `CookieManager.flush()`.
   - Intercepta `/api/logout` y `onLogout()` para detener el servicio nativo (`ACTION_STOP_AND_CLEAR`) y limpiar cookies de sesión.

4. **`RodrixPlaybackDiagnostics.java`**:
   - Buffer circular en memoria (200 eventos) con timestamps UTC + monotónicos y sanitización estricta (redacta cookies, tokens, Bearer, emails, URLs firmadas y letras).
   - Exportable desde **Ajustes → Diagnóstico reproducción** vía `FileProvider` (`cache/diagnostics/`).

## Exclusión mutua de motores

- En la APK Android, `GlobalAudioController` detecta `AndroidMediaBridge`, detiene y silencia `<audio id="globalAudioElement">` y delega reproducción, cola, siguiente/anterior, seek y temporizador al motor nativo.
- Si el puente Android está presente pero falla, se muestra un error visible en la UI en lugar de hacer fallback silencioso a HTML5 Audio.
- En navegadores web/PC/PWA (sin `AndroidMediaBridge`), se conserva íntegramente HTML5 Audio + Media Session API.
