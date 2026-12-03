# Changelog — Rodrix Music Studio 3.1.0

## [3.1.0] - 2026-12-03

### RODRIX Multi-Engine (Generación Musical Multimotor) + Fix Global Scroll Desktop (sin requerir reinstalar APK 2.1.0)
- **Arquitectura modular multimotor RODRIX Multi-Engine (`multi_engine_registry.py`, `studio_router.py`, `app.py`, `assets/studio_v3.js`)**:
  - Catálogo centralizado y verificado con **8 motores reales en 4 proveedores** sin eliminar ni reemplazar la integración existente de UdioAPI Pro v2 y manteniendo **Suno V6 (`chirp-v6`)** seleccionado por defecto para preservar exactamente el costo y comportamiento previos:
    - **Operativos con `UDIO_API_KEY` existente**: **Suno V6** (`chirp-v6`, 12 cr/solicitud = 2 pistas), **Suno V6 Mini** (`chirp-v6-mini`, 10 cr/solicitud = 2 pistas), **Suno V6 Wild** (`chirp-v6-wild`, 12 cr/solicitud = 2 pistas) y **MiniMax Music 2.5** (`minimax-music-2.5` vía `/api/v2/minimax/generate`, 30 cr/solicitud = 1 pista, MP3 256 kbps).
    - **Adaptadores reales preparados sujetos a credenciales externas en el servidor**: **Google Lyria 3 Pro** (`lyria-3-pro-preview`, `GEMINI_API_KEY`), **Google Lyria 2 Instrumental WAV 48 kHz** (`lyria-002`, Vertex AI: `GOOGLE_CLOUD_PROJECT` + `VERTEX_AI_ACCESS_TOKEN`), **Eleven Music** (`music_v1`, `ELEVENLABS_API_KEY`, MP3 y PCM 44.1 kHz en plan Pro+) y **Mureka O2** (`mureka-o2`, `MUREKA_API_KEY`).
  - Selector **Motor de Inteligencia Musical** en **Crear** con tarjeta dinámica (*SE DESTACA EN*, géneros sugeridos, calidad vocal/instrumental, formatos, duración, detalles colapsables), diferenciación estricta de estados (*Disponible*, *Requiere API Key*, *Requiere configuración*, *No disponible*, *Temporalmente fuera de servicio*), consulta de saldo de solo lectura (`GET /api/engines/balance` → UdioAPI `/api/v2/credits` y ElevenLabs `/v1/user/subscription`, 0 créditos consumidos) y desglose de costos previo a generar (por solicitud y por canción, más nota de WAV opcional).
  - **Compatibilidad dinámica y salvaguardas**: matriz de 15 parámetros que adapta controles de **Crear** (deshabilitando audio de referencia o modo instrumental cuando el motor no los soporta, señalando explícitamente que BPM/tonalidad/progresiones son descriptivos), bloquea intentos de generación en motores no configurados (`HTTP 400`) y nunca realiza fallback silencioso hacia un motor más costoso.
  - **Comparador de motores (`Comparar motores`)**: permite comparar 2 o más motores mostrando el costo combinado total antes de iniciar (sin inicio automático), crear hojas de comparación con 0 créditos, comparar métricas reales (tiempo, costo, duración, formato, codec, sample rate, bitrate, LUFS, True Peak, procedencia) y guardar valoraciones subjetivas personales de **1 a 5 estrellas** en 8 criterios (`studio_engine_comparisons` y `studio_engine_ratings` en SQLite + sincronización Google Drive `rodrix_studio_v3.json`).
  - **Integración transversal**: metadatos de motor/proveedor/modelo visibles en **Rodrix Hi-Fi**, **Album Studio** (álbumes multimotor) y **Mi Discografía**, y **6 filtros en Biblioteca** (*Proveedor*, *Motor*, *Modelo*, *Calidad*, *Formato* y *Fecha*) manteniendo un único reproductor global.
- **Fix Global Scroll Desktop (`assets/studio_v3.css`, `assets/studio_v3.js`, `index.html`)**:
  - Corregida la causa raíz arquitectónica en escritorio (`@media (min-width: 761px)`): `.app` ahora define `grid-template-rows: minmax(0, 1fr); height: 100dvh; overflow: hidden;`, impidiendo que el sidebar estire la fila implícita del grid más allá del viewport y recorte la parte inferior de todas las vistas tras `body { overflow: hidden }`.
  - **Scroll vertical independiente en columna izquierda**: logo/identidad **RODRIX MUSIC STUDIO**, selector *Modo Asistente / Estudio Pro* y pie de usuario (**Mi Perfil**) permanecen fijos y accesibles, mientras `.sidebar > .nav` dispone de desplazamiento vertical propio.
  - **Scroll vertical completo en área principal (`.center`)**: desplazamiento garantizado hasta el último elemento de cada vista (*Dashboard*, *Crear* incluyendo *Opciones avanzadas*, *Masterización*, *Comparador*, botón *Generar* y *Consola*, *Prompt*, *Voz en Off*, *Rodrix Hi-Fi*, *Album Studio*, *Biblioteca*, *Mi Discografía* y *Administración*), con reserva dinámica inferior (`--gplayer-height`) cuando el reproductor global está activo, soporte de teclado (`PageUp`/`PageDown`/`Home`/`End`) y barras de desplazamiento oscuras modernas de 8 px.
  - **Versión móvil 100 % preservada sin alteraciones** (`@media (max-width: 760px)` intacto; validado en `390×844`, `360×800` y `412×915`; APK Android `2.1.0` / `versionCode 3` sin cambios).
- **Verificación integral (`tests/test_multi_engine_and_scroll_v310.py`)**:
  - 253/253 pruebas Python aprobadas, 8/8 pruebas JUnit Android aprobadas, 10/10 pruebas E2E Multi-Engine + Scroll Desktop (6 resoluciones × 2 modos + 6 niveles de zoom + 8 vistas + regresión móvil) aprobadas en **Google Chrome**, **Microsoft Edge** y **Brave**, y regresión Music Experience preservada.

## [3.0.0] - 2026-12-03

### Evolución integral a RODRIX MUSIC STUDIO (Create · Produce · Master · Listen) — sin requerir reinstalar APK 2.1.0
- **Fase 1 — Rodrix Hi-Fi (`hifi_audio_engine.py`, `studio_router.py`, `assets/studio_v3.js`)**:
  - Auditoría técnica oficial de UdioAPI WAV (`POST /api/v2/wav/generate` y `GET /api/v2/wav/status`): integración completa implementada con pre-verificación de elegibilidad, almacenamiento de `provider_work_id` y `provider_audio_id` en nuevas generaciones, y confirmación explícita obligatoria (`confirm_credit_spend: true`) para evitar cualquier consumo accidental de créditos.
  - Clasificación estricta y verificable de procedencia sonora en 7 categorías (`verified_lossless_original`, `provider_wav`, `derived_from_lossless`, `high_quality_compressed_original`, `compressed_original`, `recompressed_from_lossy`, `converted_from_lossy`) sin falsificar calidad sin pérdidas por extensión, tamaño o sobremuestreo.
  - Preservación inmutable del archivo original (`is_immutable_original`) con integridad SHA-256 en streaming (bloques de 256 KB) y copias derivadas independientes en `studio_audio_assets`.
  - Analizador de audio real con FFprobe + FFmpeg EBU R128 (`LUFS integrado`, `LRA`, `True Peak dBTP`), `astats` (`RMS`, `Peak`, recorte/clipping, balance estéreo), espectro FFT de 32 bandas, envolvente de forma de onda (120 picos) y espectrograma PNG real (`showspectrumpic`).
  - Motor de masterización profesional de doble pasada (`loudnorm`) con **13 perfiles de estudio** (incluyendo *Transparent Hi-Fi*, *Streaming Balanced*, *Streaming Modern*, *Warm Analog*, *Acoustic Natural*, *Vocal Forward*, *Worship Arena*, *Rock Punch*, *Electronic Club*, *Lo-Fi Vintage*, *Podcast / Voice Clarity*, *Dynamic Master* y *Loud Radio*), dithering triangular (`aresample=dither_method=triangular`) ante reducción de profundidad de bits, límite seguro de concurrencia (`HEAVY_FFMPEG_SEMAPHORE = 1`) apto para Render 512 MB RAM, comparación A/B compensada por sonoridad (LUFS-matched) y exportación multiformato (WAV 16/24-bit, FLAC, MP3 320 kbps, M4A AAC 256 kbps, OGG Vorbis) con aviso transparente sobre conversiones desde origen comprimido.
- **Fase 2 — Rodrix Album Studio (`album_export_engine.py`, `studio_store.py`, `studio_router.py`, `assets/studio_v3.js`)**:
  - Gestión completa de proyectos discográficos (`album`, `ep`, `single`, `compilation`, `live`, `special_edition`, `custom`) con metadatos editoriales, créditos de producción e identificadores opcionales ISRC/UPC (nunca inventados).
  - Gestión de pistas por referencia sin duplicar audios ni borrar canciones originales de la biblioteca al quitarlas de un proyecto; selección múltiple desde Biblioteca/Favoritos/Hi-Fi, reordenamiento drag-and-drop y botones accesibles ▲/▼, selector de versión/master por pista y ajuste de ganancia por pista.
  - Estudio visual de portada integrado con **6 plantillas locales** (`obsidian_gold`, `cathedral_light`, `midnight_vinyl`, `amber_tape`, `emerald_acoustic`, `minimal_ivory`) y carga validada de imagen propia con recorte cuadrado hasta `3000×3000 px` e indicación honesta de resolución nativa vs. reescalada (`Pillow`).
  - Análisis comparativo de sonoridad de álbum (LUFS/True Peak/LRA por pista y consistencia inter-pistas) y masterización secuencial de álbum completa con el mismo perfil y coherencia sonora.
  - Reproducción íntegra de álbum usando el único reproductor global existente y exportación ZIP en streaming sobre disco (`MAX_ZIP_EXPORT_BYTES = 180 MB`) con pistas numeradas (`01 - Título.ext`), portada, letras, metadatos JSON, tracklist, créditos, reporte técnico y `playlist.m3u8` relativo.
- **Fase 3 — Mi Discografía (`studio_store.py`, `studio_router.py`, `assets/studio_v3.js`)**:
  - Perfiles Artísticos privados por usuario (nombre artístico, biografía, géneros, influencias, avatar y estilos visuales).
  - Publicación interna dentro de Rodrix Music Studio con **snapshots inmutables de edición** (`original`, `remastered`, `acoustic`, `anniversary`, `instrumental`, `special`) y linaje de ediciones (`edition_number`, `parent_edition_id`) que preservan el historial aunque el borrador cambie luego.
  - Catálogo en vista cuadrícula o lista con búsqueda, filtros y ordenamiento; estadísticas reales calculadas exclusivamente sobre datos verificables del usuario (sin reproducciones ni seguidores ficticios); vista detallada de lanzamiento; archivo/desarchivo y despublicación segura sin eliminar canciones de la biblioteca.
- **Fase 4 — Consolidación RODRIX MUSIC STUDIO, Infraestructura y Calidad (`app.py`, `index.html`, `login.html`, `studio_store.py`, `tests/`)**:
  - Identidad consolidada **RODRIX MUSIC STUDIO** (*Create · Produce · Master · Listen*), nuevo **Dashboard Music Studio** como pantalla inicial, navegación izquierda en 5 grupos (`INICIO`, `CREACIÓN`, `PRODUCCIÓN`, `MI MÚSICA`, `CUENTA`) preservando *Voz en Off / Predicación* y manteniendo retirados *Ajustes* y *Melodías MIDI & Himnario*.
  - Flujo productivo conectado entre módulos (*Prompt Studio → Crear → Biblioteca / Rodrix Hi-Fi → Album Studio → Mi Discografía*), selector de calidad preferida en Biblioteca (`#mxQualitySelect`) y carga/descarga resumible en chunks para Google Drive (2 MB subida / 64 KB bajada).
  - Persistencia aditiva **SQLite Schema v3** (10 tablas nuevas + sincronización cloud anti-sobrescritura `rodrix_studio_v3.json` en Google Drive + recuperación de trabajos interrumpidos al reiniciar) preservando intacto **Music Experience Schema v2** y el 100 % de los datos históricos.
  - Corregida la última prueba heredada desactualizada (`test_dual_mode_switcher_present_in_markup` en `tests/test_phase2_studio_pro.py`) para verificar `#drawerModeToggle` / `toggleStudioMode()`, logrando **100 % de pruebas Python aprobadas** junto con la nueva suite integral `tests/test_rodrix_music_studio_v300.py`.
  - Versión Web actualizada a **3.0.0** (`/api/version`, `/api/health`, `/manifest.webmanifest`, modal *Mi Perfil* y `login.html`); APK Android mantenida sin cambios en **2.1.0** (`versionCode 3`, SHA-256 intacto).

## [2.2.1] - 2026-12-03

### Hotfix: Compositor Automático de Letras con IA Generativa + Eliminación de Melodías MIDI & Himnario (sin requerir reinstalar APK 2.1.0)
- **Corrección conceptual y nuevo Compositor Automático de Letras (`lyrics_composer_engine.py`, `app.py`, `index.html`)**:
  - Transformada la pestaña **Prompt Lyrics** en el **Compositor inteligente de letras**: ahora compone directamente letras musicales originales completas listas para cantar (`[Verse 1]`, `[Pre-Chorus]`, `[Chorus]`, `[Verse 2]`, `[Bridge]`, `[Final Chorus]`) en lugar de generar instrucciones descriptivas sobre cómo escribir la canción.
  - Implementado motor generativo multi-proveedor asíncrono (`lyrics_composer_engine.py`, REST `httpx`) con prioridad costo cero y sin consumir créditos de UdioAPI:
    1. `GEMINI_API_KEY` (`gemini-2.5-flash`, capa gratuita Google AI Studio, opcional vía variable de entorno en Render).
    2. `GROQ_API_KEY` (`llama-3.3-70b-versatile`, capa gratuita Groq Cloud, opcional).
    3. `OPENROUTER_API_KEY` (`meta-llama/llama-3.3-70b-instruct:free`, opcional).
    4. `OPENAI_API_KEY` (`gpt-4o-mini`, opcional).
    5. **Pollinations Generative Text API** (`https://text.pollinations.ai/openai`, modelo `openai`, costo \$0 sin tarjeta de crédito ni clave obligatoria, operativo de fábrica; o `POLLINATIONS_API_KEY` opcional).
  - Admite cualquier temática musical (alabanza, amor, desamor, amistad, infancia, nostalgia, superación, humor, historias libres) con descripción libre suficiente y parámetros opcionales ampliados (género musical, duración aproximada, palabras obligatorias, idioma, emociones, perspectiva, rima y estructura musical personalizada).
  - Salvaguardas integradas: detección automática contra instrucciones descriptivas o textos de error de proveedor, respeto del límite real de UdioAPI (`<= 5.000` caracteres para letra y `<= 100` para título) con recorte únicamente en límites de estrofa sin truncar versos, bloqueo anti-doble clic, indicador de procesamiento y mensajes de error claros (HTTP `429` con `Retry-After` y HTTP `503`).
- **Generación automática de título independiente y regeneración creativa (`lyrics_composer_engine.py`, `index.html`)**:
  - Campo independiente y editable **Título generado (editable)** con botón **Copiar título** y casilla **Conservar título al regenerar**.
  - **Regenerar letra** envía la letra y el título previos junto con directivas creativas y semillas aleatorias para componer una canción completamente distinta en versos, imágenes, rimas, estribillo y título, manteniendo la temática, idioma, palabras obligatorias y estructura solicitadas.
  - **Copiar al portapapeles** copia exclusivamente la letra preservando saltos de línea y etiquetas; **Usar en Crear** navega a `Crear`, transfiere letra y título (sin insertar el título dentro del cuerpo de la letra), actualiza el contador en vivo `#createLyricsCharCount`, solicita confirmación antes de sobrescribir contenido existente y nunca inicia automáticamente la generación musical.
- **Prompt Style preservado intacto (`prompt_studio_engine.py`, `app.py`, `index.html`)**:
  - Mantenido sin alteraciones funcionales el Motor Semántico Musical Local, sus 14 presets, BPM, exclusiones anti-contradicción, integración con *Estudio Virtual*, *Asistente de Acordes* y **STYLE FINAL**.
- **Eliminación definitiva de Melodías MIDI & Himnario (`index.html`, `app.py`, `requirements.txt`)**:
  - Retirado completamente de la navegación izquierda (`#nav-partituras`), barra inferior móvil (`#bnav-partituras`), vista `#view-partituras`, badge `#loadedSkeletonBadge` en `Crear`, estilos CSS exclusivos (`.piano-roll-*`, `.hymn-*`, `.album-stitcher-card`) y toda la lógica JavaScript asociada (`selectedSheetFiles`, `scannedHymnsData`, `drawPianoRollDemo`, `loadCuratedHymn`, `openAlbumStitcherModal`, etc.).
  - Retirados del backend los endpoints y componentes exclusivos: `HYMNAL_KNOWLEDGE_BASE`, `BATCH_TASKS`, `parse_ocr_lyrics`, `midi_to_audio_wave`, `analyze_sheet_music_file`, `run_batch_worker`, `POST /api/scan_sheet_music`, `POST /api/batch_generate`, `GET /api/batch_status/{batch_id}` y `POST /api/merge_continuous_album` (todos responden ahora HTTP `404`).
  - Eliminadas las dependencias Python exclusivas no utilizadas (`pydub`, `fal-client`), preservando `mido` y `free_instruments_engine.py` (dependencias compartidas de instrumentación virtual), así como todas las canciones existentes, biblioteca musical, SQLite Schema v2 y Google Drive.
- **Limpieza de pruebas heredadas, versionado y regresión (`tests/`)**:
  - Sustituidas las 3 pruebas heredadas fallidas de `tests/test_hymn_restoration.py` (endpoint retirado `/api/hymn_production/restore`) y las 2 pruebas obsoletas de pantalla 2 en `tests/test_phase2_studio_pro.py` por verificaciones de discontinuación limpia.
  - Versión web actualizada a **2.2.1** en `app.py` (`/api/version`, `/api/health` y modal *Mi Perfil*); APK Android preservada intacta en **2.1.0** (`versionCode 3`, SHA-256 sin cambios).
  - Ejecutadas pruebas reales en vivo de composición de letras (11 escenarios + 3 regeneraciones), suite completa Python, pruebas JUnit Android y regresión E2E en Chrome y Edge.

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
