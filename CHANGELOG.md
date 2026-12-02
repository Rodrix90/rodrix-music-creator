# Changelog — Rodrix Music Creator 4.0 / Rodrix Music Experience

## [2.1.1] - 2026-12-02

### Hotfix Favoritos y Persistencia Music Experience (sin requerir reinstalar APK 2.1.0)
- **Causa raíz corregida en `app.py`**:
  - `MUSIC_EXPERIENCE_STORE` usaba `lambda: SQLITE_DB_PATH` (símbolo inexistente → `NameError: name 'SQLITE_DB_PATH' is not defined` en cada escritura en producción, provocando HTTP 500 y reversión optimista inmediata del corazón al marcar Favoritos). Corregido a `music_experience.MusicExperienceStore(_get_db_path)` y expuesto indicador booleano `music_experience.store_ready` en `/api/health`.
- **Operación idempotente de Favoritos y respaldo durable (`music_experience.py`, `app.py`)**:
  - Agregado `set_favorite(owner_email, track_id, is_favorite: bool)` idempotente (repetir `{track_id, is_favorite: true}` nunca quita la canción de Favoritos) y endpoint REST `PUT /api/music-experience/favorites/{track_id}`, preservando compatibilidad total con `POST /api/music-experience/favorites/toggle`.
  - Respuestas enriquecidas ahora incluyen `version`, `revision`, `updated_at`, `favorites_updated_at` y cabecera `Cache-Control: no-store, no-cache, must-revalidate`.
  - Los cambios en Favoritos disparan respaldo coalescido en Google Drive (`force=True`, debounce trailing-edge 3s) sin escrituras redundantes.
- **Protección contra respuestas fuera de orden y sincronización universal (`index.html`)**:
  - `RodrixMusicExperience` ahora envía estado explícito idempotente `{ track_id, is_favorite }`, protege mutaciones en vuelo (`pendingFavOps`), descarta snapshots antiguos (`revision` / `favorites_updated_at`), evita doble disparo accidental (<220ms), fuerza `cache: 'no-store'` y sincroniza todos los corazones en Biblioteca, Favoritos, Minirreproductor y Reproductor Expandido sin alterar el diseño visual ni la reproducción.
  - Compatible directamente con el **APK Android 2.1.0 (`versionCode 3`)** (cuya WebView utiliza `WebSettings.LOAD_NO_CACHE` y `clearCache(true)`).
- **Pruebas de regresión (`tests/test_favorites_regression.py`)**:
  - Incorporada suite dedicada de 20 escenarios sobre el `MUSIC_EXPERIENCE_STORE` real de `app.py`, persistencia 5s/30s/120s, duplicados, respuestas fuera de orden, fallos de red, Google Drive, backups desactualizados, reinicio de backend, aislamiento por usuario y coexistencia con `AndroidMediaBridge`.

## [2.1.0] - 2026-12-01

### Android Background Playback & Native Media3 Engine (`versionCode 3`)
- **Promoción explícita y robusta de Foreground Service (`RodrixPlaybackService.java`, `MainActivity.java`)**:
  - Inicio explícito vía `ContextCompat.startForegroundService(..., ACTION_PREPARE_FOREGROUND)` desde interacciones legítimas de reproducción del usuario, eliminando la condición de carrera al desvincular `MediaController` en `MainActivity.onStop()` (~5s tras bloquear pantalla).
  - Registro explícito de `addSession(mediaSession)` y `MediaSessionService.Listener` (`onForegroundServiceStartNotAllowedException`) más `DefaultMediaNotificationProvider` con canal dedicado `rodrix_playback_channel` e ícono monocromático `ic_stat_rodrix_music`.
  - Declaración de `android.media.browse.MediaBrowserService` junto a `androidx.media3.session.MediaSessionService` en `AndroidManifest.xml`.
- **Streaming seguro y recuperación ante microcortes (`CookieRedirectSafeDataSource.java`, `RodrixPlaybackService.java`)**:
  - Manejo manual de redirecciones (máximo 5 hops) que adjunta la cookie de sesión estrictamente al origen `rodrix-music-creator.onrender.com` y la descarta ante redirecciones externas; soporte completo HTTP `Range` (`206`/`416`).
  - `CookieManager.flush()` tras carga OAuth y al iniciar reproducción.
  - Recuperación con backoff exponencial acotado (`1.5s`, `3.5s`, `7.0s`, máximo 3 reintentos) preservando posición ante errores transitorios + `ConnectivityManager.NetworkCallback`, y clasificación no reintentable para `401`/`403`/`404`/`410`.
- **Sincronización exclusiva de motor y cola (`index.html`, `MainActivity.java`, `RodrixPlaybackService.java`)**:
  - `RodrixWaveformEngine` lee la posición del motor nativo cuando corre en Android (corrige cursor congelado en `0:00`).
  - Mutaciones de cola (`playNext`, `addToQueue`, `removeFromQueue`, `moveQueueItem`, `clearQueue`, `toggleShuffle`) se sincronizan con ExoPlayer sin interrumpir la pista actual (`ACTION_REPLACE_QUEUE_KEEPING_CURRENT`) y sin doble shuffle.
  - `nextTrack`, `prevTrack` y `playQueueIndex` delegan al motor nativo; `_onNativeState` incorpora protección secuencial (`seq`), sincronización de temporizador monotónico y superficie visible de errores nativos sin fallback silencioso a HTML5 Audio.
  - Limpieza explícita de reproducción nativa y cookies de sesión al cerrar sesión (`/api/logout` / `onLogout()`).
- **Diagnóstico exportable sanitizado (`RodrixPlaybackDiagnostics.java`, `index.html`)**:
  - Registro circular en memoria (200 eventos) libre de cookies, tokens, correos, URLs privadas y letras; botón discreto *Diagnóstico reproducción* en Ajustes (visible únicamente en la app Android).
- **Versionado del código fuente Android**:
  - Código fuente completo y reproducible del cliente Android incorporado en `android/` con Gradle Wrapper 8.12, `README_BUILD.md` y `ARCHITECTURE.md`.

### Persistencia durable en Render + Google Drive (`music_experience.py`, `app.py`)
- Esquema v2 con `revision` y marcas de tiempo por sección (`favorites_updated_at`, `playlists_updated_at`, `history_updated_at`, `playback_state_updated_at`) y fusión segura sin pérdida entre dispositivos (`merge_user_records`).
- Protección anti-sobrescritura de estado vacío antes de la hidratación cloud (`_MUSIC_EXP_CLOUD_HYDRATED`), bloqueo `asyncio.Lock`, reintentos acotados (`2s`, `5s`, `10s`) y debounce/throttle coalescido para sincronizar también `playback_state` en Google Drive.
- Cabeceras de versión y no-cache (`X-Rodrix-APK-Version: 2.1.0`, `X-Rodrix-APK-Version-Code: 3`) en `/api/download/apk` y telemetría no sensible en `/api/health`.

## [2.0.0] - 2026-12-01
- Lanzamiento inicial de **Rodrix Music Experience** (listas de reproducción, favoritos, historial reciente, cola editable, Fisher-Yates shuffle, temporizador de apagado, memoria de reproducción y primera integración de AndroidX Media3 1.4.1).
