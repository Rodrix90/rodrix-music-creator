# Changelog — Rodrix Music Creator 4.0 / Rodrix Music Experience

## [2.2.0] - 2026-12-03

### Nueva sección Prompt, optimización de navegación, limpieza de Crear y versión centralizada (sin requerir reinstalar APK 2.1.0)
- **Nueva sección `Prompt` (`prompt_studio_engine.py`, `app.py`, `index.html`)**:
  - Incorporada opción **Prompt** (`ph-magic-wand`) en la navegación lateral izquierda, barra inferior móvil y menú desplegable móvil, con dos herramientas independientes sin consumo de créditos UdioAPI:
    - **Prompt Lyrics**: descripción libre + 10 parámetros opcionales (tema, palabras obligatorias con extracción automática desde lenguaje natural, idioma, emociones, mensaje principal, perspectiva narrativa, profundidad poética, tipo de rima, estructura musical e instrucciones adicionales), 9 presets rápidos editables para temáticas religiosas y no religiosas, salida editable y botones *Generar Prompt*, *Regenerar*, *Copiar al portapapeles* (con confirmación visual breve), *Usar en Crear* (con advertencia antes de sobrescribir contenido existente) y *Limpiar*.
    - **Prompt Style**: descripción libre + 24 parámetros musicales opcionales (género, subgénero, década/época, BPM exactos, tipo/formato vocal, armonías, coros, instrumentación detallada, compás, tonalidad, progresión armónica, dinámica, ambiente, producción, calidad, estética analógica/digital/híbrida, mezcla, estructura e instrucciones adicionales), selector de idioma de salida (Inglés predeterminado para UdioAPI, Español y Automático), 14 presets editables, motor anti-contradicciones (`sin batería`, `sin voz`/`instrumental`, `solo piano`, `sin sintetizadores`, `digital` vs `analógico`), techo estricto compatible con UdioAPI (`<= 780` caracteres para convivir con *Estudio Virtual* y *Asistente de Acordes* bajo el límite de 1.000 caracteres) y sincronización automática con **STYLE FINAL** y BPM al usar *Usar en Crear*.
  - Motor **Motor Semántico Musical Local** (`local_semantic_musical_engine`) transparente, rápido, sin dependencias pagas externas y con endpoints autenticados `GET /api/prompt-studio/presets`, `POST /api/prompt-studio/lyrics` y `POST /api/prompt-studio/style`.
- **Optimización de la columna izquierda y barra móvil (`index.html`)**:
  - Eliminado el acceso redundante **Ajustes** (`#nav-ajustes`, `#bnav-ajustes`) preservando todas las configuraciones operativas en sus módulos correspondientes.
- **Limpieza de la vista `Crear` (`index.html`)**:
  - Eliminados los dos bloques redundantes debajo de *Opciones avanzadas* (*Cuenta Administrador* y tarjeta duplicada de cuenta/cierre de sesión), acercando visualmente *Masterización profesional* y *Generar canción con IA (Udio)* sin perder ninguna capacidad administrativa, de sesión ni de diagnóstico Android (botón *Diagnóstico reproducción* reubicado en *Mi Perfil*).
- **Versión verificable centralizada en `Mi Perfil` (`app.py`, `index.html`)**:
  - Fuente centralizada de versiones en backend expuesta en `GET /api/version` y `GET /api/health` (`web_version: 2.2.0`, `apk_version: 2.1.0`, `apk_version_code: 3`, `persistence_schema_version: 2`).
  - Bloque discreto en la parte inferior del modal **Mi Perfil** (debajo de *Actualizar App / Limpiar Caché* y encima de *Cerrar sesión*) diferenciando explícitamente **Versión Web** y **Versión Android** (leyendo además la versión real instalada vía `AndroidMediaBridge.getBridgeStatusJson()` dentro del APK).
- **Auditorías técnicas y regresión (`tests/test_prompt_studio_and_v220.py`)**:
  - Auditoría técnica forense de calidad WAV de UdioAPI (0 créditos consumidos) documentando la cadena real actual (descarga MP3 + transcodificación FFmpeg a PCM 16-bit/44.1 kHz) y viabilidad futura para fase *Rodrix Hi-Fi*.
  - Auditoría de reproducción Android Media3 sobre el APK 2.1.0 existente (`versionCode 3`, 8/8 pruebas unitarias JUnit aprobadas, sin recompilación innecesaria).
  - Regresión completa verificada sobre Favoritos 2.1.1, Music Experience, Global Player y nueva suite v2.2.0 (Chrome y Edge).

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
