/* ==========================================================================
   RODRIX MUSIC STUDIO 3.0.0 — FRONTEND MODULAR CONTROLLER
   Create · Produce · Master · Listen
   Módulos:
     - window.RodrixStudioDashboard (Music Studio Home)
     - window.RodrixHiFi            (Rodrix Hi-Fi Analyzer, Mastering & Provenance)
     - window.RodrixAlbumStudio     (Rodrix Album Studio, Cover Art, Album Master & ZIP)
     - window.RodrixDiscography     (Mi Discografía, Artist Profiles & Editions)
     - window.RodrixAudioQualityPrefs (Music Experience Quality Selector)
   ========================================================================== */
(function () {
  'use strict';

  const byId = (id) => document.getElementById(id);
  const escHtml = (s) =>
    String(s === null || s === undefined ? '' : s)
      .replace(/&/g, '&amp;')
      .replace(/</g, '&lt;')
      .replace(/>/g, '&gt;')
      .replace(/"/g, '&quot;')
      .replace(/'/g, '&#39;');

  const fmtDur = (sec) => {
    const n = Math.max(0, Math.round(Number(sec || 0)));
    const m = Math.floor(n / 60);
    const s = n % 60;
    return `${m}:${String(s).padStart(2, '0')}`;
  };

  const fmtBytes = (b) => {
    const n = Number(b || 0);
    if (!n) return '0 B';
    if (n < 1024) return `${n} B`;
    if (n < 1024 * 1024) return `${(n / 1024).toFixed(1)} KB`;
    if (n < 1024 * 1024 * 1024) return `${(n / (1024 * 1024)).toFixed(2)} MB`;
    return `${(n / (1024 * 1024 * 1024)).toFixed(2)} GB`;
  };

  const toast = (msg, type = 'info') => {
    if (typeof window.showToast === 'function') window.showToast(msg, type);
  };

  async function apiJson(url, opts = {}) {
    const headers = Object.assign({}, opts.headers || {});
    if (typeof opts.body === 'string' && !headers['Content-Type'] && !headers['content-type']) {
      headers['Content-Type'] = 'application/json';
    }
    const res = await fetch(url, { cache: 'no-store', ...opts, headers });
    const data = await res.json().catch(() => ({}));
    if (!res.ok) {
      throw new Error(data.detail || data.message || `Error HTTP ${res.status}`);
    }
    return data;
  }

  function isAndroidNative() {
    return Boolean(window.AndroidMediaBridge && typeof window.AndroidMediaBridge.isAvailable === 'function' && window.AndroidMediaBridge.isAvailable());
  }

  // Reproducción siempre mediante el único Reproductor Global (sin reproductores simultáneos)
  function playSingleViaGlobal(trackObj, listContext) {
    if (typeof window.playTrack === 'function') {
      window.playTrack(trackObj, Array.isArray(listContext) ? listContext : undefined);
      return;
    }
    toast('Reproductor global no inicializado.', 'warn');
  }

  function playTrackListViaGlobal(tracks, startIdx = 0, label = 'Álbum') {
    if (!Array.isArray(tracks) || !tracks.length) {
      toast('No hay canciones disponibles para reproducir.', 'info');
      return;
    }
    const normalized = tracks.map((t) => ({
      id: t.track_id || t.id,
      title: t.title || 'Pista',
      audio_url: t.audio_url || `/api/audio_file/${t.track_id || t.id}`,
      image_url: t.image_url || '',
      duration: t.duration_sec || t.duration || 0,
      lyrics: t.lyrics || '',
    }));
    const idx = Math.max(0, Math.min(startIdx, normalized.length - 1));
    if (window.RodrixMusicExperience && typeof window.RodrixMusicExperience.setPlaybackQueue === 'function') {
      try {
        window.RodrixMusicExperience.setPlaybackQueue(normalized, idx);
      } catch (_) {}
    }
    playSingleViaGlobal(normalized[idx], normalized);
    toast(`Reproduciendo ${label} (${normalized.length} pistas en orden).`, 'ok');
  }

  // ========================================================================
  // 0. PREFERENCIA DE CALIDAD DE AUDIO PARA MUSIC EXPERIENCE
  // ========================================================================
  window.RodrixAudioQualityPrefs = (function () {
    const KEY = 'rodrix_audio_quality_pref';
    const LABELS = {
      auto: 'Automática',
      streaming: 'Streaming optimizado',
      original: 'Original',
      best_hifi: 'Alta calidad disponible',
    };
    let current = 'auto';
    try {
      const saved = localStorage.getItem(KEY);
      if (saved && LABELS[saved]) current = saved;
    } catch (_) {}

    function setQuality(mode) {
      if (!LABELS[mode]) return;
      current = mode;
      try { localStorage.setItem(KEY, mode); } catch (_) {}
      document.querySelectorAll('.mx-quality-select').forEach((sel) => { sel.value = mode; });
      const note = isAndroidNative() && mode === 'best_hifi'
        ? ' (Android Media3 priorizará el formato más alto soportado por el dispositivo)'
        : '';
      toast(`Calidad de reproducción: ${LABELS[mode]}${note}`, 'info');
    }

    function getQuality() { return current; }

    return { setQuality, getQuality, LABELS };
  })();

  // ========================================================================
  // 1. DASHBOARD PRINCIPAL — RODRIX MUSIC STUDIO
  // ========================================================================
  window.RodrixStudioDashboard = (function () {
    let lastData = null;
    let loading = false;

    async function load(force = false) {
      if (loading && !force) return;
      const root = byId('studioDashboardBody');
      if (!root) return;
      loading = true;
      try {
        const data = await apiJson('/api/studio/dashboard');
        lastData = data;
        render(data);
      } catch (err) {
        root.innerHTML = `<div class="st-card"><p style="color:#FCA5A5">No se pudo cargar el panel principal: ${escHtml(err.message)}</p></div>`;
      } finally {
        loading = false;
      }
    }

    function render(data) {
      const root = byId('studioDashboardBody');
      if (!root) return;
      const st = data.stats || {};
      const recentTracks = data.latest_tracks || [];
      const recentAlbums = data.latest_albums || [];
      const recentProds = data.latest_productions || [];
      const activeJobs = data.active_jobs || [];
      const continueAlbum = recentAlbums[0] || null;

      root.innerHTML = `
        <div class="st-hero-banner">
          <div>
            <h2 class="st-hero-title"><i class="ph ph-sparkle" style="color:#818CF8"></i> RODRIX MUSIC STUDIO</h2>
            <p class="st-hero-sub"><strong>Create · Produce · Master · Listen</strong> — Centro de operaciones unificado de producción musical profesional.</p>
          </div>
          <div style="display:flex;gap:8px;flex-wrap:wrap;align-items:center">
            <span class="st-pill indigo"><i class="ph ph-stack"></i> v${escHtml(data.version || '3.0.0')}</span>
            <span class="st-pill emerald"><i class="ph ph-cloud-check"></i> Google Drive 5TB</span>
            <button type="button" class="btn-sec" onclick="window.RodrixStudioDashboard.load(true)" style="font-size:12px;padding:7px 12px">
              <i class="ph ph-arrows-clockwise"></i> Actualizar
            </button>
          </div>
        </div>

        <div class="st-grid-kpi">
          <div class="st-kpi-card">
            <span class="st-kpi-label"><i class="ph ph-music-notes" style="color:#818CF8"></i> Canciones totales</span>
            <span class="st-kpi-val">${st.total_tracks ?? 0}</span>
            <span class="st-kpi-sub">${st.favorites_count ?? 0} en Favoritos</span>
          </div>
          <div class="st-kpi-card">
            <span class="st-kpi-label"><i class="ph ph-disc" style="color:#38BDF8"></i> Álbumes en producción</span>
            <span class="st-kpi-val">${st.albums_in_production ?? 0}</span>
            <span class="st-kpi-sub">${st.total_albums ?? 0} proyectos totales</span>
          </div>
          <div class="st-kpi-card">
            <span class="st-kpi-label"><i class="ph ph-vinyl-record" style="color:#A78BFA"></i> Producciones publicadas</span>
            <span class="st-kpi-val">${st.published_productions ?? 0}</span>
            <span class="st-kpi-sub">${st.total_editions ?? 0} ediciones en Mi Discografía</span>
          </div>
          <div class="st-kpi-card">
            <span class="st-kpi-label"><i class="ph ph-waveform" style="color:#34D399"></i> Archivos Hi-Fi</span>
            <span class="st-kpi-val">${st.hifi_assets ?? 0}</span>
            <span class="st-kpi-sub">${st.total_audio_assets ?? 0} activos registrados</span>
          </div>
          <div class="st-kpi-card">
            <span class="st-kpi-label"><i class="ph ph-faders" style="color:#F59E0B"></i> Masters disponibles</span>
            <span class="st-kpi-val">${st.masters_available ?? 0}</span>
            <span class="st-kpi-sub">${fmtBytes(st.storage_bytes_tracked)} gestionados</span>
          </div>
          <div class="st-kpi-card">
            <span class="st-kpi-label"><i class="ph ph-cpu" style="color:#F472B6"></i> Trabajos activos</span>
            <span class="st-kpi-val">${st.active_jobs_count ?? 0}</span>
            <span class="st-kpi-sub">Procesamiento controlado</span>
          </div>
        </div>

        <div class="st-quick-actions">
          <button type="button" class="st-quick-btn" onclick="showView('crear')"><i class="ph ph-plus-circle"></i><span>Crear canción</span></button>
          <button type="button" class="st-quick-btn" onclick="showView('prompt');window.RodrixPromptStudio?.setTab('lyrics')"><i class="ph ph-feather"></i><span>Componer letra</span></button>
          <button type="button" class="st-quick-btn" onclick="showView('prompt');window.RodrixPromptStudio?.setTab('style')"><i class="ph ph-sliders"></i><span>Generar estilo</span></button>
          <button type="button" class="st-quick-btn" onclick="window.RodrixStudioNav.openVirtualStudio()"><i class="ph ph-guitar"></i><span>Abrir Estudio Virtual</span></button>
          <button type="button" class="st-quick-btn" onclick="showView('hifi')"><i class="ph ph-waveform"></i><span>Analizar audio (Hi-Fi)</span></button>
          <button type="button" class="st-quick-btn" onclick="showView('albums');window.RodrixAlbumStudio?.openCreateModal()"><i class="ph ph-disc"></i><span>Crear álbum</span></button>
          <button type="button" class="st-quick-btn" onclick="showView('discography')"><i class="ph ph-vinyl-record"></i><span>Abrir Mi Discografía</span></button>
          ${continueAlbum ? `<button type="button" class="st-quick-btn" onclick="showView('albums');window.RodrixAlbumStudio?.selectAlbum('${escHtml(continueAlbum.album_id)}')"><i class="ph ph-arrow-right"></i><span>Continuar: ${escHtml(continueAlbum.title.slice(0, 22))}</span></button>` : `<button type="button" class="st-quick-btn" onclick="showView('libreria')"><i class="ph ph-books"></i><span>Abrir Biblioteca</span></button>`}
        </div>

        ${activeJobs.length ? `
        <div class="st-card" style="margin-bottom:14px;border-color:rgba(245,158,11,0.35)">
          <div class="st-card-head"><h3><i class="ph ph-spinner spinning" style="color:#F59E0B"></i> Trabajos en curso (${activeJobs.length})</h3></div>
          ${activeJobs.map((j) => `<div class="st-list-row"><span>${escHtml(j.scope || j.format_mode || 'Trabajo')} — ${escHtml(j.current_track_title || j.job_id || j.export_id)}</span><span class="st-pill amber">${j.progress_pct || 0}%</span></div>`).join('')}
        </div>` : ''}

        <div class="st-section-grid">
          <div class="st-card">
            <div class="st-card-head">
              <h3><i class="ph ph-music-notes" style="color:#818CF8"></i> Últimas canciones</h3>
              <button type="button" class="btn-sec" style="font-size:11px;padding:4px 10px" onclick="showView('libreria')">Ver todas</button>
            </div>
            ${recentTracks.length ? recentTracks.map((t) => `
              <div class="st-list-row">
                <div class="st-row-left">
                  <div class="st-thumb">${t.image_url ? `<img src="${escHtml(t.image_url)}" alt="">` : '<i class="ph ph-music-note"></i>'}</div>
                  <div style="min-width:0">
                    <div class="st-row-title">${escHtml(t.title)}</div>
                    <div class="st-row-meta">${fmtDur(t.duration)}</div>
                  </div>
                </div>
                <div style="display:flex;gap:5px">
                  <button type="button" class="btn-sec" style="padding:5px 8px;font-size:11px" title="Reproducir" onclick="window.RodrixStudioNav.playTrackById('${escHtml(t.id)}')"><i class="ph ph-play"></i></button>
                  <button type="button" class="btn-sec" style="padding:5px 8px;font-size:11px" title="Abrir en Rodrix Hi-Fi" onclick="window.RodrixStudioNav.openInHiFi('${escHtml(t.id)}')"><i class="ph ph-waveform"></i> Hi-Fi</button>
                </div>
              </div>`).join('') : '<p style="font-size:12px;color:#94A3B8">Todavía no hay canciones en tu biblioteca. Usá <strong>Crear canción</strong> para comenzar.</p>'}
          </div>

          <div class="st-card">
            <div class="st-card-head">
              <h3><i class="ph ph-disc" style="color:#38BDF8"></i> Últimos álbumes</h3>
              <button type="button" class="btn-sec" style="font-size:11px;padding:4px 10px" onclick="showView('albums')">Album Studio</button>
            </div>
            ${recentAlbums.length ? recentAlbums.map((a) => `
              <div class="st-list-row">
                <div class="st-row-left">
                  <div class="st-thumb">${a.cover_url ? `<img src="${escHtml(a.cover_url)}" alt="">` : '<i class="ph ph-disc"></i>'}</div>
                  <div style="min-width:0">
                    <div class="st-row-title">${escHtml(a.title)}</div>
                    <div class="st-row-meta">${escHtml(a.primary_artist || 'Sin artista')} • ${a.track_count} pistas • ${escHtml(a.status)}</div>
                  </div>
                </div>
                <button type="button" class="btn-sec" style="padding:5px 9px;font-size:11px" onclick="showView('albums');window.RodrixAlbumStudio?.selectAlbum('${escHtml(a.album_id)}')">Abrir</button>
              </div>`).join('') : '<p style="font-size:12px;color:#94A3B8">Aún no creaste proyectos de álbum. Creá uno en <strong>Album Studio</strong>.</p>'}
          </div>

          <div class="st-card">
            <div class="st-card-head">
              <h3><i class="ph ph-vinyl-record" style="color:#A78BFA"></i> Últimas producciones</h3>
              <button type="button" class="btn-sec" style="font-size:11px;padding:4px 10px" onclick="showView('discography')">Mi Discografía</button>
            </div>
            ${recentProds.length ? recentProds.map((e) => `
              <div class="st-list-row">
                <div class="st-row-left">
                  <div class="st-thumb">${e.cover_url ? `<img src="${escHtml(e.cover_url)}" alt="">` : '<i class="ph ph-vinyl-record"></i>'}</div>
                  <div style="min-width:0">
                    <div class="st-row-title">${escHtml(e.title)}</div>
                    <div class="st-row-meta">${escHtml(e.edition_label)} • ${e.track_count} pistas • ${e.year || ''}</div>
                  </div>
                </div>
                <button type="button" class="btn-sec" style="padding:5px 9px;font-size:11px" onclick="showView('discography');window.RodrixDiscography?.openDetail('${escHtml(e.edition_id)}')">Ver</button>
              </div>`).join('') : '<p style="font-size:12px;color:#94A3B8">Publicá un álbum terminado desde <strong>Album Studio</strong> para verlo en tu discografía.</p>'}
          </div>
        </div>
      `;
    }

    return { load, getLastData: () => lastData };
  })();

  // ========================================================================
  // 2. RODRIX HI-FI — ANALIZADOR, PROCEDENCIA, MASTERIZACIÓN Y EXPORTACIÓN
  // ========================================================================
  window.RodrixHiFi = (function () {
    let tracks = [];
    let selectedTrackId = '';
    let selectedAssetId = '';
    let detail = null;
    let abMode = 'original';
    let abCompensated = true;
    let activeJobPoll = null;
    let filterText = '';

    async function load(preferredTrackId = '') {
      try {
        const lib = await apiJson('/api/library');
        tracks = Array.isArray(lib) ? lib : (lib.tracks || []);
      } catch (_) {
        tracks = Array.isArray(window.libraryCache) ? window.libraryCache : [];
      }
      if (preferredTrackId) selectedTrackId = preferredTrackId;
      else if (!selectedTrackId && tracks.length) selectedTrackId = String(tracks[0].id);
      renderTrackSidebar();
      if (selectedTrackId) {
        await inspectTrack(selectedTrackId);
      } else {
        const panel = byId('hifiDetailPanel');
        if (panel) panel.innerHTML = '<div class="st-card"><p style="color:#94A3B8">Seleccioná una canción de tu biblioteca para inspeccionar su calidad, procedencia, análisis espectral y masterización.</p></div>';
      }
    }

    function setFilter(val) {
      filterText = String(val || '').trim().toLowerCase();
      renderTrackSidebar();
    }

    function renderTrackSidebar() {
      const list = byId('hifiTrackList');
      if (!list) return;
      const filtered = tracks.filter((t) => !filterText || String(t.title || '').toLowerCase().includes(filterText));
      if (!filtered.length) {
        list.innerHTML = '<p style="font-size:12px;color:#94A3B8;padding:8px">No se encontraron canciones.</p>';
        return;
      }
      list.innerHTML = filtered.map((t) => `
        <button type="button" class="hifi-track-item ${String(t.id) === String(selectedTrackId) ? 'active' : ''}" onclick="window.RodrixHiFi.inspectTrack('${escHtml(t.id)}')">
          <div class="st-thumb" style="width:36px;height:36px">${t.image_url ? `<img src="${escHtml(t.image_url)}" alt="">` : '<i class="ph ph-music-note"></i>'}</div>
          <div style="min-width:0;flex:1">
            <div class="st-row-title">${escHtml(t.title || 'Sin título')}</div>
            <div class="st-row-meta">${fmtDur(t.duration)}</div>
          </div>
        </button>`).join('');
    }

    async function inspectTrack(trackId) {
      selectedTrackId = String(trackId);
      renderTrackSidebar();
      const panel = byId('hifiDetailPanel');
      if (panel) panel.innerHTML = '<div class="st-card"><i class="ph ph-spinner spinning"></i> Cargando inspección Hi-Fi...</div>';
      try {
        detail = await apiJson(`/api/hifi/tracks/${encodeURIComponent(selectedTrackId)}`);
        const assets = detail.assets || [];
        if (!assets.some((a) => a.asset_id === selectedAssetId)) {
          selectedAssetId = detail.original_asset_id || (assets[0] ? assets[0].asset_id : '');
        }
        renderDetail();
      } catch (err) {
        if (panel) panel.innerHTML = `<div class="st-card"><p style="color:#FCA5A5">Error: ${escHtml(err.message)}</p></div>`;
      }
    }

    function selectAsset(assetId) {
      selectedAssetId = assetId;
      renderDetail();
    }

    function getActiveAsset() {
      if (!detail || !detail.assets) return null;
      return detail.assets.find((a) => a.asset_id === selectedAssetId) || detail.assets[0] || null;
    }

    function provenancePillClass(cat) {
      if (cat === 'verified_lossless_original' || cat === 'professional_master') return 'emerald';
      if (cat === 'provider_wav' || cat === 'user_audio') return 'indigo';
      if (cat === 'converted_wav' || cat === 'converted_flac') return 'amber';
      return '';
    }

    function renderDetail() {
      const panel = byId('hifiDetailPanel');
      if (!panel || !detail) return;
      const tr = detail.track;
      const assets = detail.assets || [];
      const cur = getActiveAsset();
      const an = cur ? cur.analysis : null;
      const wavSt = detail.provider_wav_status || {};
      const profiles = detail.mastering_profiles || [];
      const ab = detail.ab_loudness_compensation || {};
      const hasMaster = Boolean(detail.latest_master_asset_id);
      const origAsset = assets.find((a) => a.asset_id === detail.original_asset_id) || cur;
      const masterAsset = assets.find((a) => a.asset_id === detail.latest_master_asset_id) || null;

      const balPct = an && typeof an.stereo_balance_db === 'number'
        ? Math.max(5, Math.min(95, 50 + an.stereo_balance_db * 8))
        : 50;

      panel.innerHTML = `
        <div class="st-card" style="margin-bottom:14px">
          <div style="display:flex;gap:14px;flex-wrap:wrap;align-items:center;justify-content:space-between">
            <div style="display:flex;gap:12px;align-items:center;min-width:0;flex:1">
              <div class="st-thumb" style="width:68px;height:68px;border-radius:12px">${tr.image_url ? `<img src="${escHtml(tr.image_url)}" alt="">` : '<i class="ph ph-waveform" style="font-size:28px"></i>'}</div>
              <div style="min-width:0">
                <h3 style="margin:0;font-size:17px;color:#F8FAFC">${escHtml(tr.title)}</h3>
                <div style="font-size:12px;color:#94A3B8;margin-top:2px">${escHtml(tr.artist)} • ${fmtDur(tr.duration)}</div>
                <div style="display:flex;gap:6px;flex-wrap:wrap;margin-top:7px">
                  ${cur ? `<span class="st-pill ${provenancePillClass(cur.provenance_category)}"><i class="ph ph-seal-check"></i> ${escHtml(cur.provenance_label)}</span>` : ''}
                  ${tr.engine_requested ? `<span class="me-track-badge" title="Motor solicitado / informado por proveedor"><i class="ph ph-cpu"></i> ${escHtml(tr.engine_requested)}${tr.engine_reported && tr.engine_reported !== tr.engine_requested ? ` (${escHtml(tr.engine_reported)})` : ''} · ${escHtml(tr.provider_name || '')}</span>` : ''}
                  <span class="st-pill">${an ? 'Análisis completo' : 'Pendiente de análisis'}</span>
                  <span class="st-pill ${tr.gdrive_backed ? 'emerald' : 'amber'}"><i class="ph ph-cloud"></i> ${tr.gdrive_backed ? 'Respaldado en Drive' : 'Solo local'}</span>
                </div>
              </div>
            </div>
            <div style="display:flex;gap:7px;flex-wrap:wrap">
              <button type="button" class="btn-main" id="hifiAnalyzeBtn" style="padding:9px 14px;font-size:12.5px" onclick="window.RodrixHiFi.analyzeCurrent(false)">
                <i class="ph ph-chart-line-up"></i> Analizar audio
              </button>
              <button type="button" class="btn-sec" style="padding:9px 12px;font-size:12px" onclick="window.RodrixHiFi.playAsset('${escHtml(origAsset ? origAsset.asset_id : '')}', 'Original')">
                <i class="ph ph-play"></i> Reproducir original
              </button>
              ${hasMaster ? `<button type="button" class="btn-sec" style="padding:9px 12px;font-size:12px;border-color:rgba(52,211,153,0.45);color:#6EE7B7" onclick="window.RodrixHiFi.playAsset('${escHtml(masterAsset.asset_id)}', 'Master')">
                <i class="ph ph-sparkle"></i> Reproducir Hi-Fi/Master
              </button>` : ''}
              <button type="button" class="btn-sec" style="padding:9px 12px;font-size:12px" onclick="window.RodrixHiFi.quickAddToAlbum('${escHtml(tr.id)}')">
                <i class="ph ph-disc"></i> Agregar a Album Studio
              </button>
            </div>
          </div>

          ${hasMaster ? `
          <div style="margin-top:12px;padding:10px 12px;border-radius:10px;background:rgba(16,185,129,0.08);border:1px solid rgba(52,211,153,0.28);display:flex;align-items:center;justify-content:space-between;flex-wrap:wrap;gap:10px">
            <div style="font-size:12px;color:#D1FAE5">
              <strong>Comparación A/B de estudio:</strong>
              ${ab.available ? `Original ${ab.original_lufs} LUFS vs Master ${ab.master_lufs} LUFS (Δ ${ab.delta_lufs > 0 ? '+' : ''}${ab.delta_lufs} dB).` : 'Escuchá ambas versiones en el reproductor global.'}
            </div>
            <div style="display:flex;align-items:center;gap:8px;flex-wrap:wrap">
              <label style="font-size:11.5px;color:#A7F3D0;display:inline-flex;align-items:center;gap:5px;cursor:pointer">
                <input type="checkbox" id="hifiAbCompChk" ${abCompensated ? 'checked' : ''} onchange="window.RodrixHiFi.toggleAbComp(this.checked)"> Compensar volumen (LUFS-matched)
              </label>
              <button type="button" class="btn-sec" style="padding:5px 11px;font-size:11.5px" onclick="window.RodrixHiFi.switchAB('original')">A: Original</button>
              <button type="button" class="btn-sec" style="padding:5px 11px;font-size:11.5px" onclick="window.RodrixHiFi.switchAB('master')">B: Master</button>
            </div>
          </div>` : ''}
        </div>

        <div id="hifiAdaptiveHost"></div>
        <!-- Versiones disponibles + Subir Audio Original de Usuario + WAV UdioAPI -->
        <div class="st-card" style="margin-bottom:14px">
          <div class="st-card-head">
            <h3><i class="ph ph-layers" style="color:#818CF8"></i> Versiones de audio registradas (${assets.length})</h3>
            <label class="btn-sec" style="font-size:11.5px;padding:6px 11px;cursor:pointer;display:inline-flex;align-items:center;gap:6px">
              <i class="ph ph-upload-simple"></i> Importar audio de usuario
              <input type="file" accept=".wav,.flac,.mp3,.m4a,.aac,.ogg" style="display:none" onchange="window.RodrixHiFi.uploadUserAudio(this.files[0])">
            </label>
          </div>
          ${assets.map((a) => `
            <div class="st-list-row" style="${a.asset_id === selectedAssetId ? 'border-color:rgba(129,140,248,0.6);background:rgba(99,102,241,0.12)' : ''}">
              <div class="st-row-left" onclick="window.RodrixHiFi.selectAsset('${escHtml(a.asset_id)}')" style="cursor:pointer">
                <span class="st-pill ${provenancePillClass(a.provenance_category)}">${escHtml(a.format.toUpperCase())}</span>
                <div style="min-width:0">
                  <div class="st-row-title">${escHtml(a.label || a.role)} ${a.is_immutable ? '<span class="st-pill" style="font-size:9px;margin-left:4px">Original inmutable</span>' : ''}</div>
                  <div class="st-row-meta">${escHtml(a.provenance_label)} • ${a.sample_rate ? a.sample_rate + ' Hz' : 'SR pendiente'}${a.bit_depth ? ' • ' + a.bit_depth + '-bit' : ''} • ${a.bitrate ? Math.round(a.bitrate / 1000) + ' kbps' : ''} • ${fmtBytes(a.size_bytes)} • SHA256: ${escHtml((a.sha256 || '').slice(0, 12) || 'N/D')}</div>
                </div>
              </div>
              <div style="display:flex;gap:5px;flex-wrap:wrap">
                <button type="button" class="btn-sec" style="padding:5px 9px;font-size:11px" onclick="window.RodrixHiFi.playAsset('${escHtml(a.asset_id)}', '${escHtml(a.label || a.role)}')"><i class="ph ph-play"></i></button>
                <button type="button" class="btn-sec" style="padding:5px 9px;font-size:11px" onclick="window.RodrixHiFi.selectAsset('${escHtml(a.asset_id)}')">Inspeccionar</button>
              </div>
            </div>`).join('')}

          <!-- Bloque transparente de WAV oficial de UdioAPI -->
          <div style="margin-top:12px;padding:11px 13px;border-radius:10px;background:rgba(15,23,42,0.7);border:1px solid rgba(148,163,184,0.2)">
            <div style="display:flex;justify-content:space-between;align-items:center;gap:10px;flex-wrap:wrap">
              <div style="font-size:12px;color:#CBD5E1">
                <strong><i class="ph ph-cloud-arrow-down" style="color:#38BDF8"></i> WAV del proveedor UdioAPI (<code>POST /api/v2/wav/generate</code>)</strong>
                <div style="font-size:11px;color:#94A3B8;margin-top:3px">${escHtml(wavSt.credit_policy_note || '')}</div>
                ${!wavSt.eligible && (wavSt.blocking_reasons || []).length ? `<div style="font-size:11px;color:#FCD34D;margin-top:4px"><i class="ph ph-info"></i> ${escHtml(wavSt.blocking_reasons.join(' '))}</div>` : ''}
              </div>
              <button type="button" class="btn-sec" ${wavSt.eligible ? '' : 'disabled style="opacity:0.45;cursor:not-allowed"'} onclick="window.RodrixHiFi.requestProviderWav()">
                <i class="ph ph-download-simple"></i> ${wavSt.already_obtained ? 'WAV del proveedor obtenido' : 'Obtener WAV del proveedor (consume créditos)'}
              </button>
            </div>
          </div>
        </div>

        <!-- Analizador Técnico Profesional + Visualizaciones Reales -->
        <div class="st-card" style="margin-bottom:14px">
          <div class="st-card-head">
            <h3><i class="ph ph-activity" style="color:#34D399"></i> Analizador Profesional de Audio</h3>
            <button type="button" class="btn-sec" style="font-size:11.5px;padding:5px 10px" onclick="window.RodrixHiFi.analyzeCurrent(true)"><i class="ph ph-arrows-clockwise"></i> Re-analizar</button>
          </div>
          ${an ? `
            <div class="hifi-meters-grid">
              <div class="hifi-metric-box"><div class="lbl">Formato / Códec</div><div class="val">${escHtml((an.format || '').toUpperCase())} / ${escHtml(an.codec || 'N/D')}</div><div class="src">FFprobe</div></div>
              <div class="hifi-metric-box"><div class="lbl">Muestreo / Bits</div><div class="val">${an.sample_rate || 0} Hz${an.bit_depth ? ' / ' + an.bit_depth + '-bit' : ''}</div><div class="src">${an.bit_depth ? 'FFprobe' : 'N/A (con pérdida)'}</div></div>
              <div class="hifi-metric-box"><div class="lbl">Bitrate / Canales</div><div class="val">${an.bitrate ? Math.round(an.bitrate / 1000) + ' kbps' : 'N/D'} • ${an.channels}ch</div><div class="src">FFprobe • ${fmtBytes(an.size_bytes)}</div></div>
              <div class="hifi-metric-box"><div class="lbl">Loudness Integrado</div><div class="val">${an.integrated_lufs !== null ? an.integrated_lufs + ' LUFS' : 'N/D'}</div><div class="src">FFmpeg EBU R128</div></div>
              <div class="hifi-metric-box"><div class="lbl">Loudness Range</div><div class="val">${an.lra !== null ? an.lra + ' LU' : 'N/D'}</div><div class="src">EBU R128 LRA</div></div>
              <div class="hifi-metric-box"><div class="lbl">True Peak</div><div class="val" style="${(an.true_peak_dbtp ?? -2) >= -0.1 ? 'color:#FDA4AF' : 'color:#6EE7B7'}">${an.true_peak_dbtp !== null ? an.true_peak_dbtp + ' dBTP' : 'N/D'}</div><div class="src">FFmpeg True Peak</div></div>
              <div class="hifi-metric-box"><div class="lbl">RMS / Pico Máx.</div><div class="val">${an.rms_db !== null ? an.rms_db + ' dB' : 'N/D'}</div><div class="src">Pico: ${an.max_peak_db !== null ? an.max_peak_db + ' dBFS' : 'N/D'}</div></div>
              <div class="hifi-metric-box"><div class="lbl">Rango Dinámico</div><div class="val">${an.dynamic_range_db !== null ? an.dynamic_range_db + ' dB' : 'N/D'}</div><div class="src">PLR (TP - LUFS)</div></div>
              <div class="hifi-metric-box"><div class="lbl">Clipping</div><div class="val" style="${an.clipping_events > 0 ? 'color:#FDA4AF' : 'color:#6EE7B7'}">${an.clipping_events > 0 ? an.clipping_events + ' eventos' : 'Limpio (0)'}</div><div class="src">astats / True Peak</div></div>
            </div>

            <div style="margin:10px 0 12px">
              <div style="display:flex;justify-content:space-between;font-size:11px;color:#94A3B8;margin-bottom:4px">
                <span>Balance Estéreo (L)</span>
                <span><strong>${an.stereo_balance_db !== null ? (an.stereo_balance_db > 0 ? '+' : '') + an.stereo_balance_db + ' dB' : 'Mono / N/D'}</strong>${an.stereo_correlation !== null ? ' • Correlación fase: ' + an.stereo_correlation : ''}</span>
                <span>(R)</span>
              </div>
              <div class="hifi-balance-bar"><div class="hifi-balance-center"></div><div class="hifi-balance-marker" style="left:${balPct}%"></div></div>
            </div>

            <div class="hifi-canvas-wrap">
              <div style="font-size:11px;color:#94A3B8;margin-bottom:5px;font-weight:700">Waveform real (120 ventanas PCM)</div>
              <canvas id="hifiWaveformCanvas" width="840" height="105"></canvas>
            </div>
            <div class="hifi-canvas-wrap">
              <div style="font-size:11px;color:#94A3B8;margin-bottom:5px;font-weight:700">Espectro de frecuencias real (32 bandas logarítmicas 20 Hz – 20 kHz, FFT)</div>
              <canvas id="hifiSpectrumCanvas" width="840" height="115"></canvas>
            </div>
            ${an.spectrogram_url ? `
            <div class="hifi-canvas-wrap">
              <div style="font-size:11px;color:#94A3B8;margin-bottom:6px;font-weight:700">Espectrograma real (FFmpeg showspectrumpic, escala logarítmica)</div>
              <img class="hifi-spectrogram-img" src="${escHtml(an.spectrogram_url)}?t=${Date.now()}" alt="Espectrograma real">
            </div>` : ''}
            <div style="font-size:10.5px;color:#64748B;margin-top:6px">Metodología: ${escHtml(an.dynamic_range_method)}. Procedencia clasificada sin sobreestimación por extensión ni tamaño.</div>
          ` : '<p style="font-size:12.5px;color:#94A3B8">Pulsá <strong>Analizar audio</strong> para ejecutar la medición real con FFprobe, EBU R128, astats, FFT y espectrograma.</p>'}
        </div>

        <!-- Consola de Masterización Profesional Hi-Fi (13 perfiles + controles) -->
        <div class="st-card" style="margin-bottom:14px">
          <div class="st-card-head">
            <h3><i class="ph ph-faders" style="color:#F59E0B"></i> Masterización Profesional Hi-Fi (Versión Independiente)</h3>
            <span class="st-pill">El original permanece inmutable</span>
          </div>
          <div class="alb-form-grid" style="margin-bottom:10px">
            <div class="field">
              <label class="label" for="hifiMasterProfile">Perfil de masterización</label>
              <select id="hifiMasterProfile" onchange="window.RodrixHiFi.applyProfilePreset(this.value)">
                ${profiles.map((p) => `<option value="${escHtml(p.id)}" ${p.id === 'master_natural' ? 'selected' : ''}>${escHtml(p.name)}${p.is_builtin ? '' : ' (Personalizado)'}</option>`).join('')}
              </select>
            </div>
            <div class="field">
              <label class="label" for="hifiMasterFormat">Formato de salida</label>
              <select id="hifiMasterFormat">
                <option value="wav" selected>Master WAV PCM</option>
                <option value="flac">Master FLAC</option>
                <option value="mp3">Master MP3 320 kbps</option>
              </select>
            </div>
            <div class="field">
              <label class="label" for="hifiMasterSR">Frecuencia de muestreo</label>
              <select id="hifiMasterSR">
                <option value="">Original (${cur && cur.sample_rate ? cur.sample_rate + ' Hz' : 'automática'})</option>
                <option value="44100">44.1 kHz (conversión si difiere)</option>
                <option value="48000">48.0 kHz (conversión si difiere)</option>
              </select>
            </div>
            <div class="field">
              <label class="label" for="hifiMasterBits">Profundidad de bits (WAV/FLAC)</label>
              <select id="hifiMasterBits">
                <option value="16" selected>16-bit (con dithering si baja)</option>
                <option value="24">24-bit PCM</option>
              </select>
            </div>
          </div>

          <div class="hifi-controls-grid" style="margin-bottom:12px">
            <div class="hifi-slider-field"><label><span>Loudness Objetivo</span><span id="hmValLufs">-14.0 LUFS</span></label><input type="range" id="hmLufs" min="-20" max="-8" step="0.5" value="-14" oninput="document.getElementById('hmValLufs').textContent=Number(this.value).toFixed(1)+' LUFS'"></div>
            <div class="hifi-slider-field"><label><span>True Peak Máx.</span><span id="hmValTP">-1.0 dBTP</span></label><input type="range" id="hmTP" min="-3.0" max="-0.3" step="0.1" value="-1.0" oninput="document.getElementById('hmValTP').textContent=Number(this.value).toFixed(1)+' dBTP'"></div>
            <div class="hifi-slider-field"><label><span>EQ Graves (105 Hz)</span><span id="hmValLow">+0.5 dB</span></label><input type="range" id="hmLow" min="-8" max="8" step="0.5" value="0.5" oninput="document.getElementById('hmValLow').textContent=(this.value>0?'+':'')+Number(this.value).toFixed(1)+' dB'"></div>
            <div class="hifi-slider-field"><label><span>EQ Medios (1.2 kHz)</span><span id="hmValMid">0.0 dB</span></label><input type="range" id="hmMid" min="-8" max="8" step="0.5" value="0" oninput="document.getElementById('hmValMid').textContent=(this.value>0?'+':'')+Number(this.value).toFixed(1)+' dB'"></div>
            <div class="hifi-slider-field"><label><span>EQ Agudos (8.5 kHz)</span><span id="hmValHigh">+0.8 dB</span></label><input type="range" id="hmHigh" min="-8" max="8" step="0.5" value="0.8" oninput="document.getElementById('hmValHigh').textContent=(this.value>0?'+':'')+Number(this.value).toFixed(1)+' dB'"></div>
            <div class="hifi-slider-field"><label><span>Balance Tonal (Tilt)</span><span id="hmValTilt">0.0 dB</span></label><input type="range" id="hmTilt" min="-3" max="3" step="0.2" value="0" oninput="document.getElementById('hmValTilt').textContent=(this.value>0?'+':'')+Number(this.value).toFixed(1)+' dB'"></div>
            <div class="hifi-slider-field"><label><span>Compresión Ratio</span><span id="hmValComp">1.8:1</span></label><input type="range" id="hmComp" min="1.0" max="5.0" step="0.1" value="1.8" oninput="document.getElementById('hmValComp').textContent=Number(this.value).toFixed(1)+':1'"></div>
            <div class="hifi-slider-field"><label><span>Imagen Estéreo</span><span id="hmValWidth">1.05x</span></label><input type="range" id="hmWidth" min="0.7" max="1.6" step="0.02" value="1.05" oninput="document.getElementById('hmValWidth').textContent=Number(this.value).toFixed(2)+'x'"></div>
            <div class="hifi-slider-field"><label><span>Ganancia Entrada</span><span id="hmValGain">0.0 dB</span></label><input type="range" id="hmGain" min="-6" max="6" step="0.5" value="0" oninput="document.getElementById('hmValGain').textContent=(this.value>0?'+':'')+Number(this.value).toFixed(1)+' dB'"></div>
            <div class="hifi-slider-field"><label><span>Fade In / Fade Out</span><span id="hmValFade">0s / 0s</span></label>
              <div style="display:flex;gap:6px"><input type="number" id="hmFadeIn" min="0" max="10" step="0.5" value="0" style="padding:4px 6px;font-size:11.5px" oninput="document.getElementById('hmValFade').textContent=this.value+'s / '+document.getElementById('hmFadeOut').value+'s'"><input type="number" id="hmFadeOut" min="0" max="15" step="0.5" value="0" style="padding:4px 6px;font-size:11.5px" oninput="document.getElementById('hmValFade').textContent=document.getElementById('hmFadeIn').value+'s / '+this.value+'s'"></div>
            </div>
          </div>

          <div style="display:flex;gap:8px;flex-wrap:wrap;align-items:center">
            <button type="button" class="btn-main" id="hifiMasterRunBtn" onclick="window.RodrixHiFi.runMastering()" style="padding:9px 16px;font-size:12.5px">
              <i class="ph ph-magic-wand"></i> Masterizar nueva versión
            </button>
            <button type="button" class="btn-sec" onclick="window.RodrixHiFi.saveCustomPreset()" style="padding:9px 12px;font-size:12px">
              <i class="ph ph-floppy-disk"></i> Guardar preset
            </button>
            <span id="hifiMasterStatus" style="font-size:12px;color:#94A3B8"></span>
          </div>
        </div>

        <!-- Exportación y Descargas Transparentes -->
        <div class="st-card">
          <div class="st-card-head">
            <h3><i class="ph ph-download-simple" style="color:#38BDF8"></i> Descarga y Exportación de Audio</h3>
            <span class="st-pill">Frecuencia original predeterminada</span>
          </div>
          <div style="display:flex;gap:8px;flex-wrap:wrap">
            ${origAsset ? `<a class="btn-sec" href="/api/hifi/assets/${escHtml(origAsset.asset_id)}/download?format=original" download><i class="ph ph-file-audio"></i> Descargar Original</a>` : ''}
            ${cur ? `<a class="btn-sec" href="/api/hifi/assets/${escHtml(cur.asset_id)}/download?format=wav" download><i class="ph ph-waveform"></i> Descargar WAV</a>` : ''}
            ${cur ? `<a class="btn-sec" href="/api/hifi/assets/${escHtml(cur.asset_id)}/download?format=flac" download><i class="ph ph-disc"></i> Descargar FLAC</a>` : ''}
            ${cur ? `<a class="btn-sec" href="/api/hifi/assets/${escHtml(cur.asset_id)}/download?format=mp3" download><i class="ph ph-music-note"></i> Descargar MP3</a>` : ''}
            ${masterAsset ? `<a class="btn-sec" style="border-color:rgba(52,211,153,0.45);color:#6EE7B7" href="/api/hifi/assets/${escHtml(masterAsset.asset_id)}/download?format=original" download><i class="ph ph-sparkle"></i> Descargar Master</a>` : ''}
          </div>
          <p style="font-size:11px;color:#64748B;margin:8px 0 0">Cuando el archivo fuente es comprimido (MP3), exportar a WAV o FLAC constituye una conversión técnica y no recupera información acústica previa.</p>
        </div>
      `;

      if (window.RodrixIntelligentProduction) {
        window.RodrixIntelligentProduction.renderHifiOptimizeCard(detail, selectedTrackId, () => inspectTrack(selectedTrackId));
      }
      if (an) {
        drawWaveformCanvas('hifiWaveformCanvas', an.waveform_peaks || []);
        drawSpectrumCanvas('hifiSpectrumCanvas', an.spectrum_bins || []);
      }
    }

    function drawWaveformCanvas(canvasId, peaks) {
      const c = byId(canvasId);
      if (!c || !peaks.length) return;
      const ctx = c.getContext('2d');
      const w = c.width, h = c.height;
      ctx.clearRect(0, 0, w, h);
      const barW = w / peaks.length;
      ctx.fillStyle = '#818CF8';
      peaks.forEach((pk, idx) => {
        const bh = Math.max(2, Math.min(h - 6, pk * (h - 8)));
        ctx.fillRect(idx * barW + 1, (h - bh) / 2, Math.max(1.5, barW - 2), bh);
      });
    }

    function drawSpectrumCanvas(canvasId, bins) {
      const c = byId(canvasId);
      if (!c || !bins.length) return;
      const ctx = c.getContext('2d');
      const w = c.width, h = c.height;
      ctx.clearRect(0, 0, w, h);
      const barW = w / bins.length;
      bins.forEach((b, idx) => {
        const norm = Math.max(0.03, Math.min(1, (Number(b.db || -90) + 90) / 90));
        const bh = norm * (h - 20);
        const grad = ctx.createLinearGradient(0, h - bh, 0, h);
        grad.addColorStop(0, '#34D399');
        grad.addColorStop(1, '#4F46E5');
        ctx.fillStyle = grad;
        ctx.fillRect(idx * barW + 2, h - 16 - bh, Math.max(4, barW - 4), bh);
        if (idx % 4 === 0) {
          ctx.fillStyle = '#94A3B8';
          ctx.font = '9px sans-serif';
          const lbl = b.hz >= 1000 ? `${(b.hz / 1000).toFixed(1)}k` : `${b.hz}`;
          ctx.fillText(lbl, idx * barW + 2, h - 4);
        }
      });
    }

    function applyProfilePreset(profileId) {
      const prof = (detail?.mastering_profiles || []).find((p) => p.id === profileId);
      if (!prof || !prof.params) return;
      const p = prof.params;
      const setRange = (id, val, lblId, fmt) => {
        const el = byId(id);
        if (el && val !== null && val !== undefined) {
          el.value = val;
          if (byId(lblId)) byId(lblId).textContent = fmt(val);
        }
      };
      setRange('hmLufs', p.target_lufs ?? -14, 'hmValLufs', (v) => `${Number(v).toFixed(1)} LUFS`);
      setRange('hmTP', p.true_peak_db ?? -1.0, 'hmValTP', (v) => `${Number(v).toFixed(1)} dBTP`);
      setRange('hmLow', p.eq_low_db ?? 0, 'hmValLow', (v) => `${v > 0 ? '+' : ''}${Number(v).toFixed(1)} dB`);
      setRange('hmMid', p.eq_mid_db ?? 0, 'hmValMid', (v) => `${v > 0 ? '+' : ''}${Number(v).toFixed(1)} dB`);
      setRange('hmHigh', p.eq_high_db ?? 0, 'hmValHigh', (v) => `${v > 0 ? '+' : ''}${Number(v).toFixed(1)} dB`);
      setRange('hmTilt', p.tilt_db ?? 0, 'hmValTilt', (v) => `${v > 0 ? '+' : ''}${Number(v).toFixed(1)} dB`);
      setRange('hmComp', p.comp_ratio ?? 1.8, 'hmValComp', (v) => `${Number(v).toFixed(1)}:1`);
      setRange('hmWidth', p.stereo_width ?? 1.0, 'hmValWidth', (v) => `${Number(v).toFixed(2)}x`);
      setRange('hmGain', p.gain_db ?? 0, 'hmValGain', (v) => `${v > 0 ? '+' : ''}${Number(v).toFixed(1)} dB`);
    }

    function collectMasteringParams() {
      return {
        target_lufs: parseFloat(byId('hmLufs')?.value || '-14'),
        true_peak_db: parseFloat(byId('hmTP')?.value || '-1'),
        eq_low_db: parseFloat(byId('hmLow')?.value || '0'),
        eq_mid_db: parseFloat(byId('hmMid')?.value || '0'),
        eq_high_db: parseFloat(byId('hmHigh')?.value || '0'),
        tilt_db: parseFloat(byId('hmTilt')?.value || '0'),
        comp_ratio: parseFloat(byId('hmComp')?.value || '1.8'),
        stereo_width: parseFloat(byId('hmWidth')?.value || '1.05'),
        gain_db: parseFloat(byId('hmGain')?.value || '0'),
        fade_in_sec: parseFloat(byId('hmFadeIn')?.value || '0'),
        fade_out_sec: parseFloat(byId('hmFadeOut')?.value || '0'),
      };
    }

    async function analyzeCurrent(force = false) {
      if (!selectedTrackId) return;
      const btn = byId('hifiAnalyzeBtn');
      if (btn) btn.disabled = true;
      toast('Ejecutando análisis real con FFprobe / EBU R128 / FFT...', 'info');
      try {
        await apiJson(`/api/hifi/tracks/${encodeURIComponent(selectedTrackId)}/analyze`, {
          method: 'POST',
          headers: { 'Content-Type': 'application/json' },
          body: JSON.stringify({ asset_id: selectedAssetId, force }),
        });
        toast('Análisis Hi-Fi completado y guardado en caché.', 'ok');
        await inspectTrack(selectedTrackId);
      } catch (err) {
        toast('Error en análisis Hi-Fi: ' + err.message, 'err');
      } finally {
        if (btn) btn.disabled = false;
      }
    }

    async function runMastering() {
      if (!selectedTrackId) return;
      const btn = byId('hifiMasterRunBtn');
      const stEl = byId('hifiMasterStatus');
      if (btn) btn.disabled = true;
      if (stEl) stEl.textContent = 'Masterizando en dos pasadas (sin alterar original)...';
      try {
        const res = await apiJson(`/api/hifi/tracks/${encodeURIComponent(selectedTrackId)}/master`, {
          method: 'POST',
          headers: { 'Content-Type': 'application/json' },
          body: JSON.stringify({
            source_asset_id: detail?.original_asset_id || selectedAssetId,
            profile_id: byId('hifiMasterProfile')?.value || 'master_natural',
            output_format: byId('hifiMasterFormat')?.value || 'wav',
            sample_rate: byId('hifiMasterSR')?.value ? parseInt(byId('hifiMasterSR').value, 10) : null,
            bit_depth: byId('hifiMasterBits')?.value ? parseInt(byId('hifiMasterBits').value, 10) : null,
            params: collectMasteringParams(),
            wait: false,
          }),
        });
        const jobId = res.job?.job_id;
        if (!jobId) throw new Error('No se recibió job_id');
        if (activeJobPoll) clearInterval(activeJobPoll);
        activeJobPoll = setInterval(async () => {
          try {
            const jr = await apiJson(`/api/hifi/mastering/jobs/${encodeURIComponent(jobId)}`);
            const j = jr.job;
            if (stEl) stEl.textContent = `Estado: ${j.status} (${j.progress_pct}%)`;
            if (j.status === 'completed') {
              clearInterval(activeJobPoll); activeJobPoll = null;
              if (btn) btn.disabled = false;
              toast('Masterización completada como nueva versión independiente.', 'ok');
              await inspectTrack(selectedTrackId);
            } else if (j.status === 'failed' || j.status === 'cancelled') {
              clearInterval(activeJobPoll); activeJobPoll = null;
              if (btn) btn.disabled = false;
              toast(`Masterización ${j.status}: ${j.error_msg || ''}`, 'err');
            }
          } catch (_) {}
        }, 1500);
      } catch (err) {
        if (btn) btn.disabled = false;
        if (stEl) stEl.textContent = '';
        toast('Error iniciando masterización: ' + err.message, 'err');
      }
    }

    async function saveCustomPreset() {
      const name = prompt('Nombre del nuevo preset personalizado de masterización:');
      if (!name || !name.trim()) return;
      try {
        await apiJson('/api/hifi/mastering/presets', {
          method: 'POST',
          headers: { 'Content-Type': 'application/json' },
          body: JSON.stringify({ name: name.trim(), params: collectMasteringParams() }),
        });
        toast(`Preset "${name.trim()}" guardado.`, 'ok');
        await inspectTrack(selectedTrackId);
      } catch (err) {
        toast('Error guardando preset: ' + err.message, 'err');
      }
    }

    async function uploadUserAudio(file) {
      if (!file || !selectedTrackId) return;
      const fd = new FormData();
      fd.append('file', file);
      fd.append('label', `Audio usuario (${file.name.slice(0, 40)})`);
      toast('Validando e importando audio original del usuario...', 'info');
      try {
        const res = await apiJson(`/api/hifi/tracks/${encodeURIComponent(selectedTrackId)}/import-audio`, { method: 'POST', body: fd });
        toast(res.deduplicated ? 'Archivo idéntico ya registrado (deduplicado por SHA-256).' : 'Audio original importado y protegido.', 'ok');
        await inspectTrack(selectedTrackId);
      } catch (err) {
        toast('Error importando audio: ' + err.message, 'err');
      }
    }

    async function requestProviderWav() {
      if (!detail || !detail.provider_wav_status?.eligible) return;
      const ok = window.AppDialog
        ? await window.AppDialog.confirm(
            'Esta acción solicitará conversión WAV oficial a UdioAPI (POST /api/v2/wav/generate) y consumirá créditos de tu cuenta UdioAPI.\n\n¿Confirmás que deseás continuar?',
            { title: 'Confirmar consumo de créditos UdioAPI', type: 'warning', confirmText: 'Solicitar WAV', cancelText: 'Cancelar' }
          )
        : confirm('¿Confirmás solicitar WAV en UdioAPI consumiendo créditos?');
      if (!ok) return;
      toast('Solicitando WAV oficial a UdioAPI...', 'info');
      try {
        await apiJson(`/api/hifi/tracks/${encodeURIComponent(selectedTrackId)}/request-provider-wav`, {
          method: 'POST',
          headers: { 'Content-Type': 'application/json' },
          body: JSON.stringify({ confirm_credit_spend: true }),
        });
        toast('WAV del proveedor obtenido y guardado en Drive.', 'ok');
        await inspectTrack(selectedTrackId);
      } catch (err) {
        toast('Error solicitando WAV: ' + err.message, 'err');
      }
    }

    function playAsset(assetId, labelSuffix = '') {
      if (!detail || !assetId) return;
      const a = (detail.assets || []).find((x) => x.asset_id === assetId);
      if (!a) return;
      const tr = detail.track;
      playSingleViaGlobal({
        id: tr.id,
        title: labelSuffix ? `${tr.title} [${labelSuffix}]` : tr.title,
        audio_url: `/api/hifi/assets/${encodeURIComponent(assetId)}/stream`,
        image_url: tr.image_url || '',
        duration: a.duration_sec || tr.duration || 0,
      });
    }

    function toggleAbComp(checked) {
      abCompensated = Boolean(checked);
      applyAbVolume();
    }

    function applyAbVolume() {
      const audioEl = document.querySelector('audio');
      if (!audioEl) return;
      const ab = detail?.ab_loudness_compensation || {};
      if (abMode === 'master' && abCompensated && ab.available && ab.master_linear_gain) {
        audioEl.volume = Math.max(0.15, Math.min(1.0, ab.master_linear_gain));
      } else {
        audioEl.volume = 1.0;
      }
    }

    function switchAB(mode) {
      abMode = mode;
      const targetId = mode === 'master' ? detail?.latest_master_asset_id : detail?.original_asset_id;
      if (!targetId) return;
      playAsset(targetId, mode === 'master' ? 'B: Master' : 'A: Original');
      setTimeout(applyAbVolume, 250);
    }

    async function quickAddToAlbum(trackId) {
      window.showView('albums');
      if (window.RodrixAlbumStudio) {
        await window.RodrixAlbumStudio.load();
        await window.RodrixAlbumStudio.addTrackToCurrentOrPrompt(trackId);
      }
    }

    return {
      load,
      setFilter,
      inspectTrack,
      selectAsset,
      analyzeCurrent,
      applyProfilePreset,
      runMastering,
      saveCustomPreset,
      uploadUserAudio,
      requestProviderWav,
      playAsset,
      toggleAbComp,
      switchAB,
      quickAddToAlbum,
    };
  })();

  // ========================================================================
  // 3. RODRIX ALBUM STUDIO — PROYECTOS, PORTADAS, MASTER Y EXPORTACIÓN ZIP
  // ========================================================================
  window.RodrixAlbumStudio = (function () {
    let albums = [];
    let artists = [];
    let coverTemplates = [];
    let selectedAlbumId = '';
    let activeAlbum = null;
    let activeSubtab = 'tracks';
    let lastAnalysis = null;
    let dragSourceAtId = null;

    async function load() {
      const [aRes, artRes, tplRes] = await Promise.all([
        apiJson('/api/albums').catch(() => ({ albums: [] })),
        apiJson('/api/artists').catch(() => ({ artists: [] })),
        apiJson('/api/albums/cover-templates').catch(() => ({ templates: [] })),
      ]);
      albums = aRes.albums || [];
      artists = artRes.artists || [];
      coverTemplates = tplRes.templates || [];
      if (!selectedAlbumId && albums.length) selectedAlbumId = albums[0].album_id;
      renderSidebar();
      if (selectedAlbumId) await selectAlbum(selectedAlbumId);
      else renderEmptyState();
    }

    function renderSidebar() {
      const el = byId('albProjectsList');
      if (!el) return;
      if (!albums.length) {
        el.innerHTML = '<p style="font-size:12px;color:#94A3B8;padding:6px">Sin proyectos todavía. Pulsá <strong>Nuevo Proyecto</strong>.</p>';
        return;
      }
      el.innerHTML = albums.map((a) => `
        <button type="button" class="hifi-track-item ${a.album_id === selectedAlbumId ? 'active' : ''}" onclick="window.RodrixAlbumStudio.selectAlbum('${escHtml(a.album_id)}')">
          <div class="st-thumb" style="width:40px;height:40px">${a.cover_url ? `<img src="${escHtml(a.cover_url)}" alt="">` : '<i class="ph ph-disc"></i>'}</div>
          <div style="min-width:0;flex:1">
            <div class="st-row-title">${escHtml(a.title)}</div>
            <div class="st-row-meta">${escHtml(a.release_type.toUpperCase())} • ${a.track_count || 0} pistas • ${escHtml(a.status)}</div>
          </div>
        </button>`).join('');
    }

    function renderEmptyState() {
      const body = byId('albWorkspaceBody');
      if (body) {
        body.innerHTML = `<div class="st-card" style="text-align:center;padding:34px 18px">
          <i class="ph ph-disc" style="font-size:44px;color:#818CF8"></i>
          <h3 style="margin:10px 0 6px;color:#F8FAFC">Creá tu primer proyecto en Rodrix Album Studio</h3>
          <p style="font-size:12.5px;color:#94A3B8;max-width:480px;margin:0 auto 14px">Reuní canciones de tu biblioteca, diseñá la portada, nivelá y masterizá el álbum completo, exportá en ZIP y publicalo internamente en Mi Discografía.</p>
          <button type="button" class="btn-main" onclick="window.RodrixAlbumStudio.openCreateModal()"><i class="ph ph-plus"></i> Crear nuevo álbum</button>
        </div>`;
      }
    }

    async function selectAlbum(albumId) {
      selectedAlbumId = albumId;
      lastAnalysis = null;
      renderSidebar();
      try {
        const res = await apiJson(`/api/albums/${encodeURIComponent(albumId)}`);
        activeAlbum = res.album;
        renderWorkspace();
      } catch (err) {
        toast('Error cargando álbum: ' + err.message, 'err');
      }
    }

    function setSubtab(tab) {
      activeSubtab = tab;
      renderWorkspace();
    }

    async function openCreateModal() {
      const title = prompt('Nombre del nuevo álbum / proyecto (ej: Alabanza en Vivo Vol. 1):');
      if (!title || !title.trim()) return;
      try {
        const res = await apiJson('/api/albums', {
          method: 'POST',
          headers: { 'Content-Type': 'application/json' },
          body: JSON.stringify({ title: title.trim(), release_type: 'album', status: 'draft' }),
        });
        toast(`Proyecto "${res.album.title}" creado.`, 'ok');
        selectedAlbumId = res.album.album_id;
        await load();
      } catch (err) {
        toast('Error creando álbum: ' + err.message, 'err');
      }
    }

    async function addTrackToCurrentOrPrompt(trackId) {
      if (!selectedAlbumId) {
        const created = await apiJson('/api/albums', {
          method: 'POST',
          headers: { 'Content-Type': 'application/json' },
          body: JSON.stringify({ title: 'Nuevo Proyecto de Álbum', track_ids: [trackId] }),
        });
        selectedAlbumId = created.album.album_id;
        toast('Proyecto creado y canción agregada.', 'ok');
        await load();
        return;
      }
      await apiJson(`/api/albums/${encodeURIComponent(selectedAlbumId)}/tracks`, {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ track_ids: [trackId] }),
      });
      toast('Canción agregada al proyecto actual (referencia sin duplicación física).', 'ok');
      await selectAlbum(selectedAlbumId);
    }

    function renderWorkspace() {
      const body = byId('albWorkspaceBody');
      if (!body || !activeAlbum) return;
      const a = activeAlbum;
      const tracks = a.tracks || [];

      body.innerHTML = `
        <div class="st-card" style="margin-bottom:14px">
          <div style="display:flex;gap:14px;flex-wrap:wrap;align-items:center;justify-content:space-between">
            <div style="display:flex;gap:12px;align-items:center">
              <div class="st-thumb" style="width:68px;height:68px;border-radius:12px">${a.cover_url ? `<img src="${escHtml(a.cover_url)}" alt="">` : '<i class="ph ph-disc" style="font-size:28px"></i>'}</div>
              <div>
                <h3 style="margin:0;font-size:18px;color:#F8FAFC">${escHtml(a.title)}</h3>
                <div style="font-size:12px;color:#94A3B8;margin-top:2px">${escHtml(a.primary_artist || 'Artista sin definir')} • ${tracks.length} pistas • Duración total: <strong>${fmtDur(a.total_duration_sec)}</strong></div>
                <div style="display:flex;gap:6px;flex-wrap:wrap;margin-top:6px">
                  <span class="st-pill indigo">${escHtml(a.release_type.toUpperCase())}</span>
                  <span class="st-pill emerald">${escHtml(a.status)}</span>
                  <span class="st-pill">${escHtml(a.quality_summary)}</span>
                </div>
              </div>
            </div>
            <div style="display:flex;gap:7px;flex-wrap:wrap">
              <button type="button" class="btn-main" style="padding:8px 13px;font-size:12px" onclick="window.RodrixAlbumStudio.playFullAlbum()"><i class="ph ph-play"></i> Reproducir álbum</button>
              <button type="button" class="btn-sec" style="padding:8px 12px;font-size:12px" onclick="window.RodrixAlbumStudio.duplicateCurrent()"><i class="ph ph-copy"></i> Duplicar</button>
              <button type="button" class="btn-sec" style="padding:8px 12px;font-size:12px;border-color:rgba(52,211,153,0.5);color:#6EE7B7" onclick="window.RodrixAlbumStudio.publishCurrent()"><i class="ph ph-vinyl-record"></i> Publicar en Mi Discografía</button>
              <button type="button" class="btn-sec" style="padding:8px 11px;font-size:12px;color:#FDA4AF" onclick="window.RodrixAlbumStudio.deleteCurrent()"><i class="ph ph-trash"></i></button>
            </div>
          </div>
        </div>

        <div class="alb-subtabs">
          <button type="button" class="alb-subtab-btn ${activeSubtab === 'tracks' ? 'active' : ''}" onclick="window.RodrixAlbumStudio.setSubtab('tracks')"><i class="ph ph-list-numbers"></i> Pistas (${tracks.length})</button>
          <button type="button" class="alb-subtab-btn ${activeSubtab === 'meta' ? 'active' : ''}" onclick="window.RodrixAlbumStudio.setSubtab('meta')"><i class="ph ph-note-pencil"></i> Metadatos y Créditos</button>
          <button type="button" class="alb-subtab-btn ${activeSubtab === 'cover' ? 'active' : ''}" onclick="window.RodrixAlbumStudio.setSubtab('cover')"><i class="ph ph-image"></i> Portada</button>
          <button type="button" class="alb-subtab-btn ${activeSubtab === 'master' ? 'active' : ''}" onclick="window.RodrixAlbumStudio.setSubtab('master')"><i class="ph ph-faders"></i> Masterización Integral</button>
          <button type="button" class="alb-subtab-btn ${activeSubtab === 'export' ? 'active' : ''}" onclick="window.RodrixAlbumStudio.setSubtab('export')"><i class="ph ph-package"></i> Exportar ZIP &amp; Transiciones</button>
        </div>

        <div id="albSubtabContent"></div>
      `;

      const sub = byId('albSubtabContent');
      if (activeSubtab === 'tracks') renderSubTracks(sub);
      else if (activeSubtab === 'meta') renderSubMeta(sub);
      else if (activeSubtab === 'cover') renderSubCover(sub);
      else if (activeSubtab === 'master') renderSubMaster(sub);
      else if (activeSubtab === 'export') renderSubExport(sub);
    }

    function renderSubTracks(container) {
      const tracks = activeAlbum.tracks || [];
      container.innerHTML = `
        <div class="st-card">
          <div class="st-card-head">
            <h3><i class="ph ph-queue" style="color:#818CF8"></i> Lista ordenada de pistas (arrastrar o usar botones ▲/▼)</h3>
            <button type="button" class="btn-main" style="padding:7px 13px;font-size:12px" onclick="window.RodrixAlbumStudio.openTrackPicker()">
              <i class="ph ph-plus"></i> Agregar canciones (Biblioteca / Favoritos)
            </button>
          </div>
          <div id="albTracksContainer">
            ${tracks.length ? tracks.map((t, idx) => `
              <div class="alb-track-row" draggable="true" data-atid="${escHtml(t.album_track_id)}"
                   ondragstart="window.RodrixAlbumStudio.onDragStart('${escHtml(t.album_track_id)}')"
                   ondragover="event.preventDefault();this.classList.add('drag-over')"
                   ondragleave="this.classList.remove('drag-over')"
                   ondrop="this.classList.remove('drag-over');window.RodrixAlbumStudio.onDrop('${escHtml(t.album_track_id)}')">
                <span class="st-pill indigo" style="min-width:28px;justify-content:center">${t.track_number}</span>
                <div class="st-thumb" style="width:38px;height:38px">${t.image_url ? `<img src="${escHtml(t.image_url)}" alt="">` : '<i class="ph ph-music-note"></i>'}</div>
                <div style="min-width:140px;flex:1">
                  <div class="st-row-title">${escHtml(t.title)}</div>
                  <div class="st-row-meta">${fmtDur(t.duration_sec)}${t.engine_requested ? ' • ' + escHtml(t.engine_requested) : ''} • ${escHtml(t.version_label)} • ${escHtml(t.quality_label)} • ${t.integrated_lufs !== null ? t.integrated_lufs + ' LUFS' : 'Sin análisis'}${t.true_peak_dbtp !== null ? ' • TP ' + t.true_peak_dbtp + ' dB' : ''}</div>
                </div>
                <div style="display:flex;gap:5px;align-items:center;flex-wrap:wrap">
                  ${(t.available_assets || []).length > 1 ? `
                  <select style="width:auto;padding:4px 7px;font-size:11px" onchange="window.RodrixAlbumStudio.changeTrackAsset('${escHtml(t.album_track_id)}', this.value)">
                    ${t.available_assets.map((as) => `<option value="${escHtml(as.asset_id)}" ${(t.master_asset_id || t.selected_asset_id) === as.asset_id ? 'selected' : ''}>${escHtml(as.label)}</option>`).join('')}
                  </select>` : ''}
                  <button type="button" class="btn-sec" style="padding:4px 8px;font-size:11px" title="Reproducir pista" onclick="window.RodrixAlbumStudio.playTrackAt(${idx})"><i class="ph ph-play"></i></button>
                  <button type="button" class="btn-sec" style="padding:4px 8px;font-size:11px" title="Subir" ${idx === 0 ? 'disabled' : ''} onclick="window.RodrixAlbumStudio.moveTrack(${idx}, -1)">▲</button>
                  <button type="button" class="btn-sec" style="padding:4px 8px;font-size:11px" title="Bajar" ${idx === tracks.length - 1 ? 'disabled' : ''} onclick="window.RodrixAlbumStudio.moveTrack(${idx}, 1)">▼</button>
                  <button type="button" class="btn-sec" style="padding:4px 8px;font-size:11px" title="Abrir en Hi-Fi" onclick="window.RodrixStudioNav.openInHiFi('${escHtml(t.track_id)}')"><i class="ph ph-waveform"></i></button>
                  <button type="button" class="btn-sec" style="padding:4px 8px;font-size:11px;color:#FDA4AF" title="Quitar del álbum (no borra la canción)" onclick="window.RodrixAlbumStudio.removeTrack('${escHtml(t.album_track_id)}')"><i class="ph ph-x"></i></button>
                </div>
              </div>`).join('') : '<p style="font-size:12.5px;color:#94A3B8">Todavía no agregaste pistas a este álbum. Usá el botón superior para seleccionar canciones existentes sin duplicarlas.</p>'}
          </div>
          <div id="albTrackPickerInline" style="display:none;margin-top:14px;padding-top:14px;border-top:1px solid rgba(148,163,184,0.16)"></div>
        </div>
      `;
    }

    async function openTrackPicker() {
      const box = byId('albTrackPickerInline');
      if (!box) return;
      box.style.display = 'block';
      box.innerHTML = '<i class="ph ph-spinner spinning"></i> Cargando biblioteca y favoritos...';
      try {
        const lib = await apiJson('/api/library');
        const list = Array.isArray(lib) ? lib : (lib.tracks || []);
        const favIds = new Set(window.RodrixMusicExperience?.getFavorites?.() || []);
        box.innerHTML = `
          <div style="display:flex;justify-content:space-between;align-items:center;margin-bottom:8px;flex-wrap:wrap;gap:8px">
            <strong style="font-size:13px;color:#E2E8F0">Seleccioná una o varias canciones para agregar:</strong>
            <div style="display:flex;gap:6px">
              <button type="button" class="btn-main" style="padding:6px 12px;font-size:12px" onclick="window.RodrixAlbumStudio.confirmPickerSelection()">Agregar seleccionadas</button>
              <button type="button" class="btn-sec" style="padding:6px 10px;font-size:12px" onclick="document.getElementById('albTrackPickerInline').style.display='none'">Cerrar</button>
            </div>
          </div>
          <div style="max-height:240px;overflow-y:auto;display:flex;flex-direction:column;gap:5px">
            ${list.map((t) => `
              <label class="st-list-row" style="cursor:pointer;margin-bottom:0">
                <span style="display:flex;align-items:center;gap:8px">
                  <input type="checkbox" class="alb-pick-chk" value="${escHtml(t.id)}">
                  <span>${escHtml(t.title || 'Sin título')}</span>
                  ${favIds.has(String(t.id)) ? '<span class="st-pill rose">★ Favorito</span>' : ''}
                </span>
                <span style="font-size:11px;color:#94A3B8">${fmtDur(t.duration)}</span>
              </label>`).join('')}
          </div>`;
      } catch (err) {
        box.innerHTML = `<p style="color:#FCA5A5">Error: ${escHtml(err.message)}</p>`;
      }
    }

    async function confirmPickerSelection() {
      const ids = Array.from(document.querySelectorAll('.alb-pick-chk:checked')).map((el) => el.value);
      if (!ids.length) { toast('Seleccioná al menos una canción.', 'warn'); return; }
      try {
        const res = await apiJson(`/api/albums/${encodeURIComponent(selectedAlbumId)}/tracks`, {
          method: 'POST',
          headers: { 'Content-Type': 'application/json' },
          body: JSON.stringify({ track_ids: ids }),
        });
        activeAlbum = res.album;
        toast(`${ids.length} canción(es) agregadas al álbum.`, 'ok');
        renderSidebar();
        renderWorkspace();
      } catch (err) {
        toast('Error agregando canciones: ' + err.message, 'err');
      }
    }

    function onDragStart(atid) { dragSourceAtId = atid; }

    async function onDrop(targetAtId) {
      if (!dragSourceAtId || dragSourceAtId === targetAtId || !activeAlbum) return;
      const ids = (activeAlbum.tracks || []).map((t) => t.album_track_id);
      const from = ids.indexOf(dragSourceAtId);
      const to = ids.indexOf(targetAtId);
      if (from < 0 || to < 0) return;
      ids.splice(to, 0, ids.splice(from, 1)[0]);
      await commitOrder(ids);
    }

    async function moveTrack(idx, delta) {
      const ids = (activeAlbum.tracks || []).map((t) => t.album_track_id);
      const nxt = idx + delta;
      if (nxt < 0 || nxt >= ids.length) return;
      [ids[idx], ids[nxt]] = [ids[nxt], ids[idx]];
      await commitOrder(ids);
    }

    async function commitOrder(orderedIds) {
      try {
        const res = await apiJson(`/api/albums/${encodeURIComponent(selectedAlbumId)}/tracks/reorder`, {
          method: 'PUT',
          headers: { 'Content-Type': 'application/json' },
          body: JSON.stringify({ ordered_album_track_ids: orderedIds }),
        });
        activeAlbum = res.album;
        renderWorkspace();
      } catch (err) {
        toast('Error reordenando pistas: ' + err.message, 'err');
      }
    }

    async function changeTrackAsset(atId, assetId) {
      try {
        const res = await apiJson(`/api/albums/${encodeURIComponent(selectedAlbumId)}/tracks/${encodeURIComponent(atId)}`, {
          method: 'PUT',
          headers: { 'Content-Type': 'application/json' },
          body: JSON.stringify({ selected_asset_id: assetId, master_asset_id: '' }),
        });
        activeAlbum = res.album;
        toast('Versión de audio actualizada para esta pista.', 'ok');
        renderWorkspace();
      } catch (err) {
        toast('Error actualizando versión: ' + err.message, 'err');
      }
    }

    async function removeTrack(atId) {
      try {
        const res = await apiJson(`/api/albums/${encodeURIComponent(selectedAlbumId)}/tracks/${encodeURIComponent(atId)}`, { method: 'DELETE' });
        activeAlbum = res.album;
        toast('Pista quitada del álbum (la canción original sigue intacta en tu biblioteca).', 'info');
        renderSidebar();
        renderWorkspace();
      } catch (err) {
        toast('Error quitando pista: ' + err.message, 'err');
      }
    }

    function renderSubMeta(container) {
      const a = activeAlbum;
      container.innerHTML = `
        <div class="st-card">
          <div class="alb-form-grid">
            <div class="field"><label class="label">Nombre del álbum</label><input type="text" id="amTitle" value="${escHtml(a.title)}"></div>
            <div class="field"><label class="label">Tipo de proyecto</label>
              <select id="amType">
                ${[['album','Álbum'],['ep','EP'],['single','Single'],['compilation','Recopilación'],['live','Álbum en vivo'],['special_edition','Edición especial'],['custom','Personalizado']].map(([v,l]) => `<option value="${v}" ${a.release_type === v ? 'selected' : ''}>${l}</option>`).join('')}
              </select>
            </div>
            <div class="field"><label class="label">Estado de producción</label>
              <select id="amStatus">
                ${[['draft','Borrador'],['in_production','En producción'],['mastering','En masterización'],['ready_to_publish','Listo para publicar'],['published','Publicado en Mi Discografía'],['archived','Archivado']].map(([v,l]) => `<option value="${v}" ${a.status === v ? 'selected' : ''}>${l}</option>`).join('')}
              </select>
            </div>
            <div class="field"><label class="label">Perfil artístico asociado</label>
              <select id="amArtistProfile">
                <option value="">(Ninguno)</option>
                ${artists.map((ar) => `<option value="${escHtml(ar.artist_id)}" ${a.artist_profile_id === ar.artist_id ? 'selected' : ''}>${escHtml(ar.artist_name)}</option>`).join('')}
              </select>
            </div>
            <div class="field"><label class="label">Artista principal</label><input type="text" id="amPrimaryArtist" value="${escHtml(a.primary_artist)}"></div>
            <div class="field"><label class="label">Artistas invitados</label><input type="text" id="amFeat" value="${escHtml(a.featured_artists)}"></div>
            <div class="field"><label class="label">Género</label><input type="text" id="amGenre" value="${escHtml(a.genre)}"></div>
            <div class="field"><label class="label">Subgénero</label><input type="text" id="amSubgenre" value="${escHtml(a.subgenre)}"></div>
            <div class="field"><label class="label">Año</label><input type="number" id="amYear" value="${escHtml(a.year || '')}"></div>
            <div class="field"><label class="label">Fecha de lanzamiento</label><input type="date" id="amDate" value="${escHtml(a.release_date)}"></div>
            <div class="field"><label class="label">Idioma</label><input type="text" id="amLang" value="${escHtml(a.language || 'es')}"></div>
            <div class="field"><label class="label">Productor</label><input type="text" id="amProducer" value="${escHtml(a.producer)}"></div>
            <div class="field"><label class="label">Compositor</label><input type="text" id="amComposer" value="${escHtml(a.composer)}"></div>
            <div class="field"><label class="label">Autor de letras</label><input type="text" id="amLyricist" value="${escHtml(a.lyricist)}"></div>
            <div class="field"><label class="label">Sello discográfico (opcional)</label><input type="text" id="amLabel" value="${escHtml(a.record_label)}"></div>
            <div class="field"><label class="label">ISRC (solo si disponés de código real)</label><input type="text" id="amIsrc" value="${escHtml(a.isrc)}" placeholder="Opcional — no inventar"></div>
            <div class="field"><label class="label">UPC (solo si disponés de código real)</label><input type="text" id="amUpc" value="${escHtml(a.upc)}" placeholder="Opcional — no inventar"></div>
          </div>
          <div class="field" style="margin-top:10px"><label class="label">Descripción</label><textarea id="amDesc" style="min-height:70px">${escHtml(a.description)}</textarea></div>
          <div class="field"><label class="label">Concepto artístico</label><textarea id="amConcept" style="min-height:60px">${escHtml(a.artistic_concept)}</textarea></div>
          <div class="field"><label class="label">Derechos y créditos</label><textarea id="amRights" style="min-height:60px">${escHtml(a.rights_credits)}</textarea></div>
          <button type="button" class="btn-main" onclick="window.RodrixAlbumStudio.saveMetadata()"><i class="ph ph-floppy-disk"></i> Guardar metadatos</button>
        </div>
      `;
    }

    async function saveMetadata() {
      try {
        const res = await apiJson(`/api/albums/${encodeURIComponent(selectedAlbumId)}`, {
          method: 'PUT',
          headers: { 'Content-Type': 'application/json' },
          body: JSON.stringify({
            title: byId('amTitle')?.value,
            release_type: byId('amType')?.value,
            status: byId('amStatus')?.value,
            artist_profile_id: byId('amArtistProfile')?.value,
            primary_artist: byId('amPrimaryArtist')?.value,
            featured_artists: byId('amFeat')?.value,
            genre: byId('amGenre')?.value,
            subgenre: byId('amSubgenre')?.value,
            year: byId('amYear')?.value ? parseInt(byId('amYear').value, 10) : null,
            release_date: byId('amDate')?.value,
            language: byId('amLang')?.value,
            producer: byId('amProducer')?.value,
            composer: byId('amComposer')?.value,
            lyricist: byId('amLyricist')?.value,
            record_label: byId('amLabel')?.value,
            isrc: byId('amIsrc')?.value,
            upc: byId('amUpc')?.value,
            description: byId('amDesc')?.value,
            artistic_concept: byId('amConcept')?.value,
            rights_credits: byId('amRights')?.value,
          }),
        });
        activeAlbum = res.album;
        toast('Metadatos y créditos guardados.', 'ok');
        await load();
      } catch (err) {
        toast('Error guardando metadatos: ' + err.message, 'err');
      }
    }

    function renderSubCover(container) {
      const a = activeAlbum;
      const cm = a.cover_meta || {};
      container.innerHTML = `
        <div class="st-card">
          <div style="display:flex;gap:18px;flex-wrap:wrap;align-items:flex-start">
            <div>
              <div class="alb-cover-preview">${a.cover_url ? `<img src="${escHtml(a.cover_url)}?t=${Date.now()}" alt="Portada">` : '<span>Sin portada</span>'}</div>
              ${cm.output_width ? `<div style="font-size:11px;color:#94A3B8;margin-top:6px;max-width:220px">${cm.output_width}×${cm.output_height} px • ${cm.is_upscaled ? '<span style="color:#FCD34D">Reescalada desde ' + cm.native_width + '×' + cm.native_height + '</span>' : 'Resolución nativa'}</div>` : ''}
            </div>
            <div style="flex:1;min-width:260px">
              <h4 style="margin:0 0 10px;color:#F8FAFC">Diseñador local de portadas (hasta 3000×3000 px, 0 créditos)</h4>
              <div class="alb-form-grid">
                <div class="field"><label class="label">Plantilla gráfica</label>
                  <select id="covTpl">${coverTemplates.map((t) => `<option value="${escHtml(t.id)}">${escHtml(t.name)}</option>`).join('')}</select>
                </div>
                <div class="field"><label class="label">Resolución cuadrada</label>
                  <select id="covSize">
                    <option value="1600" selected>1600 × 1600 px (Rápido)</option>
                    <option value="2400">2400 × 2400 px</option>
                    <option value="3000">3000 × 3000 px (Máster)</option>
                  </select>
                </div>
                <div class="field"><label class="label">Tipografía</label>
                  <select id="covFont"><option value="sans">Moderna Sans</option><option value="serif">Clásica Serif</option><option value="mono">Estudio Mono</option></select>
                </div>
                <div class="field"><label class="label">Posición del texto</label>
                  <select id="covPos"><option value="bottom" selected>Inferior</option><option value="center">Centro</option><option value="top">Superior</option></select>
                </div>
                <div class="field"><label class="label">Título en portada</label><input type="text" id="covTitle" value="${escHtml(a.title)}"></div>
                <div class="field"><label class="label">Artista en portada</label><input type="text" id="covArtist" value="${escHtml(a.primary_artist)}"></div>
                <div class="field"><label class="label">Color texto / acento</label>
                  <div style="display:flex;gap:8px"><input type="color" id="covTextCol" value="#F8FAFC"><input type="color" id="covAccCol" value="#818CF8"></div>
                </div>
                <div class="field"><label class="label">Escala texto</label><input type="range" id="covScale" min="0.7" max="1.4" step="0.1" value="1.0"></div>
              </div>
              <div style="display:flex;gap:8px;flex-wrap:wrap;margin-top:10px">
                <button type="button" class="btn-main" onclick="window.RodrixAlbumStudio.generateTemplateCover('front')"><i class="ph ph-sparkle"></i> Generar portada</button>
                <button type="button" class="btn-sec" onclick="window.RodrixAlbumStudio.generateTemplateCover('back')"><i class="ph ph-cards"></i> Generar contraportada</button>
                <label class="btn-sec" style="cursor:pointer;display:inline-flex;align-items:center;gap:6px">
                  <i class="ph ph-upload-simple"></i> Subir imagen propia (recorte cuadrado)
                  <input type="file" accept="image/png,image/jpeg,image/webp" style="display:none" onchange="window.RodrixAlbumStudio.uploadCover(this.files[0], 'front')">
                </label>
              </div>
            </div>
          </div>
        </div>
      `;
    }

    async function generateTemplateCover(kind = 'front') {
      toast('Generando portada profesional...', 'info');
      try {
        const res = await apiJson(`/api/albums/${encodeURIComponent(selectedAlbumId)}/cover/template`, {
          method: 'POST',
          headers: { 'Content-Type': 'application/json' },
          body: JSON.stringify({
            kind,
            template_id: byId('covTpl')?.value || 'studio_dark',
            size: parseInt(byId('covSize')?.value || '1600', 10),
            font_style: byId('covFont')?.value || 'sans',
            text_position: byId('covPos')?.value || 'bottom',
            title: byId('covTitle')?.value || activeAlbum.title,
            artist: byId('covArtist')?.value || activeAlbum.primary_artist,
            text_color: byId('covTextCol')?.value || '#F8FAFC',
            accent_color: byId('covAccCol')?.value || '#818CF8',
            text_scale: parseFloat(byId('covScale')?.value || '1.0'),
          }),
        });
        activeAlbum = res.album;
        toast('Portada generada y sincronizada.', 'ok');
        renderSidebar();
        renderWorkspace();
      } catch (err) {
        toast('Error generando portada: ' + err.message, 'err');
      }
    }

    async function uploadCover(file, kind = 'front') {
      if (!file) return;
      const fd = new FormData();
      fd.append('file', file);
      fd.append('kind', kind);
      fd.append('size', byId('covSize')?.value || '1600');
      fd.append('overlay_title', byId('covTitle')?.value || '');
      fd.append('overlay_artist', byId('covArtist')?.value || '');
      fd.append('font_style', byId('covFont')?.value || 'sans');
      fd.append('text_position', byId('covPos')?.value || 'bottom');
      toast('Procesando y encuadrando imagen...', 'info');
      try {
        const res = await apiJson(`/api/albums/${encodeURIComponent(selectedAlbumId)}/cover/upload`, { method: 'POST', body: fd });
        activeAlbum = res.album;
        toast(res.cover_meta?.resolution_disclosure || 'Portada subida con éxito.', 'ok');
        renderSidebar();
        renderWorkspace();
      } catch (err) {
        toast('Error subiendo portada: ' + err.message, 'err');
      }
    }

    function renderSubMaster(container) {
      const an = lastAnalysis;
      container.innerHTML = `
        <div class="st-card">
          <div class="st-card-head">
            <h3><i class="ph ph-faders" style="color:#F59E0B"></i> Análisis Conjunto y Masterización del Álbum</h3>
            <button type="button" class="btn-sec" onclick="window.RodrixAlbumStudio.analyzeAlbum()"><i class="ph ph-chart-bar"></i> Analizar álbum completo</button>
          </div>
          ${an ? `
            <div class="hifi-meters-grid" style="margin-bottom:12px">
              <div class="hifi-metric-box"><div class="lbl">LUFS Promedio</div><div class="val">${an.summary.average_lufs ?? 'N/D'} LUFS</div></div>
              <div class="hifi-metric-box"><div class="lbl">Diferencia Máx.</div><div class="val">${an.summary.lufs_spread_db} dB</div></div>
              <div class="hifi-metric-box"><div class="lbl">DR Promedio</div><div class="val">${an.summary.average_dynamic_range_db ?? 'N/D'} dB</div></div>
              <div class="hifi-metric-box"><div class="lbl">Coherencia</div><div class="val" style="font-size:14px">${escHtml(an.summary.coherence_rating)}</div></div>
            </div>
            <div class="alb-table-wrap" style="margin-bottom:14px">
              <table class="alb-table">
                <thead><tr><th>#</th><th>Canción</th><th>Formato</th><th>SR</th><th>LUFS</th><th>Δ Prom.</th><th>True Peak</th><th>DR</th><th>Ganancia</th></tr></thead>
                <tbody>
                  ${an.tracks.map((r) => `
                    <tr>
                      <td>${r.track_number}</td>
                      <td>${escHtml(r.title)}</td>
                      <td>${escHtml((r.format || '').toUpperCase())}</td>
                      <td>${r.sample_rate || 0} Hz</td>
                      <td>${r.integrated_lufs ?? 'N/D'}</td>
                      <td>${r.delta_from_album_avg_lufs !== null ? (r.delta_from_album_avg_lufs > 0 ? '+' : '') + r.delta_from_album_avg_lufs + ' dB' : 'N/D'}</td>
                      <td>${r.true_peak_dbtp ?? 'N/D'}</td>
                      <td>${r.dynamic_range_db ?? 'N/D'}</td>
                      <td><input type="number" step="0.5" min="-8" max="8" value="${r.gain_offset_db || 0}" style="width:68px;padding:3px 6px;font-size:11.5px" onchange="window.RodrixAlbumStudio.setTrackGain('${escHtml(r.album_track_id)}', this.value)"> dB</td>
                    </tr>`).join('')}
                </tbody>
              </table>
            </div>
          ` : '<p style="font-size:12px;color:#94A3B8;margin-bottom:12px">Ejecutá <strong>Analizar álbum completo</strong> para comparar LUFS, True Peak, rango dinámico y frecuencias de muestreo entre todas las pistas.</p>'}

          <div class="alb-form-grid" style="margin-bottom:12px">
            <div class="field"><label class="label">Perfil global del álbum</label>
              <select id="albMasterProf">
                <option value="streaming_balanced">Streaming equilibrado (-14 LUFS)</option>
                <option value="master_natural">Master natural (-14 LUFS)</option>
                <option value="high_dynamics">Alta dinámica (-16 LUFS)</option>
                <option value="worship">Worship (-13.5 LUFS)</option>
                <option value="gospel">Gospel (-12.5 LUFS)</option>
                <option value="rock">Rock (-11 LUFS)</option>
                <option value="pop">Pop (-11.5 LUFS)</option>
                <option value="acoustic">Acústico (-15 LUFS)</option>
                <option value="vintage_analog">Vintage analógico (-13.5 LUFS)</option>
              </select>
            </div>
            <div class="field"><label class="label">Loudness objetivo</label><input type="number" id="albMasterLufs" step="0.5" min="-20" max="-8" value="-14"></div>
            <div class="field"><label class="label">Formato masters</label>
              <select id="albMasterFmt"><option value="wav">WAV PCM</option><option value="flac">FLAC</option><option value="mp3">MP3 320 kbps</option></select>
            </div>
            <div class="field" style="display:flex;align-items:flex-end">
              <label style="font-size:12px;color:#CBD5E1;display:inline-flex;align-items:center;gap:6px;cursor:pointer">
                <input type="checkbox" id="albKeepDyn"> Mantener dinámica original (compresión mínima)
              </label>
            </div>
          </div>
          <div style="display:flex;gap:8px;align-items:center;flex-wrap:wrap">
            <button type="button" class="btn-main" id="albMasterBtn" onclick="window.RodrixAlbumStudio.runAlbumMastering()"><i class="ph ph-magic-wand"></i> Masterizar álbum completo (secuencial)</button>
            <span id="albMasterProg" style="font-size:12px;color:#94A3B8"></span>
          </div>
        </div>
      `;
    }

    async function analyzeAlbum() {
      toast('Analizando todas las pistas del álbum...', 'info');
      try {
        lastAnalysis = await apiJson(`/api/albums/${encodeURIComponent(selectedAlbumId)}/analyze`, { method: 'POST' });
        toast('Tabla comparativa del álbum lista.', 'ok');
        renderWorkspace();
      } catch (err) {
        toast('Error analizando álbum: ' + err.message, 'err');
      }
    }

    async function setTrackGain(atId, val) {
      try {
        await apiJson(`/api/albums/${encodeURIComponent(selectedAlbumId)}/tracks/${encodeURIComponent(atId)}`, {
          method: 'PUT',
          headers: { 'Content-Type': 'application/json' },
          body: JSON.stringify({ gain_offset_db: parseFloat(val || '0') }),
        });
        toast('Ganancia relativa guardada para la pista.', 'info');
      } catch (err) {
        toast('Error guardando ganancia: ' + err.message, 'err');
      }
    }

    async function runAlbumMastering() {
      const btn = byId('albMasterBtn');
      const prog = byId('albMasterProg');
      if (btn) btn.disabled = true;
      if (prog) prog.textContent = 'Iniciando cola secuencial segura...';
      try {
        const res = await apiJson(`/api/albums/${encodeURIComponent(selectedAlbumId)}/master`, {
          method: 'POST',
          headers: { 'Content-Type': 'application/json' },
          body: JSON.stringify({
            profile_id: byId('albMasterProf')?.value || 'streaming_balanced',
            output_format: byId('albMasterFmt')?.value || 'wav',
            preserve_original_dynamics: Boolean(byId('albKeepDyn')?.checked),
            params: { target_lufs: parseFloat(byId('albMasterLufs')?.value || '-14') },
          }),
        });
        const jid = res.job?.job_id;
        const tmr = setInterval(async () => {
          try {
            const st = await apiJson(`/api/hifi/mastering/jobs/${encodeURIComponent(jid)}`);
            const j = st.job;
            if (prog) prog.textContent = `${j.status} (${j.progress_pct}%) • ${j.completed_items}/${j.total_items} ${j.current_track_title ? '— ' + j.current_track_title : ''}`;
            if (['completed', 'completed_with_warnings', 'failed', 'cancelled'].includes(j.status)) {
              clearInterval(tmr);
              if (btn) btn.disabled = false;
              toast(j.status.startsWith('completed') ? 'Masterización del álbum finalizada.' : `Masterización finalizada: ${j.error_msg}`, j.status.startsWith('completed') ? 'ok' : 'warn');
              await selectAlbum(selectedAlbumId);
            }
          } catch (_) {}
        }, 1800);
      } catch (err) {
        if (btn) btn.disabled = false;
        toast('Error masterizando álbum: ' + err.message, 'err');
      }
    }

    function renderSubExport(container) {
      const prefs = activeAlbum.playback_prefs || {};
      container.innerHTML = `
        <div class="st-card" style="margin-bottom:14px">
          <div class="st-card-head"><h3><i class="ph ph-package" style="color:#38BDF8"></i> Exportación de Paquete ZIP (Streaming en Disco)</h3></div>
          <div class="alb-form-grid" style="margin-bottom:10px">
            <div class="field"><label class="label">Formato de pistas</label>
              <select id="albExpFmt">
                <option value="original" selected>Originales / Masters disponibles (sin recompresión)</option>
                <option value="mp3">MP3 (320 kbps)</option>
                <option value="wav">WAV PCM</option>
                <option value="flac">FLAC</option>
              </select>
            </div>
            <div class="field"><label class="label">Versión fuente</label>
              <select id="albExpSrc">
                <option value="masters_or_original" selected>Priorizar Masters existentes</option>
                <option value="originals_only">Solo Originales sin masterizar</option>
              </select>
            </div>
          </div>
          <div style="display:flex;gap:14px;flex-wrap:wrap;margin-bottom:12px;font-size:12px;color:#CBD5E1">
            <label><input type="checkbox" id="expAudio" checked> Canciones numeradas (01 - Título)</label>
            <label><input type="checkbox" id="expCover" checked> Portada y contraportada</label>
            <label><input type="checkbox" id="expLyrics" checked> Letras (.txt)</label>
            <label><input type="checkbox" id="expMeta" checked> Metadatos y tracklist</label>
            <label><input type="checkbox" id="expCredits" checked> Créditos</label>
            <label><input type="checkbox" id="expReport" checked> Informe técnico Hi-Fi</label>
            <label><input type="checkbox" id="expM3u" checked> Playlist M3U8</label>
          </div>
          <div style="display:flex;gap:10px;align-items:center;flex-wrap:wrap">
            <button type="button" class="btn-main" id="albExportBtn" onclick="window.RodrixAlbumStudio.runExportZip()"><i class="ph ph-file-zip"></i> Generar y descargar ZIP</button>
            <span id="albExportStatus" style="font-size:12px;color:#94A3B8"></span>
          </div>
        </div>

        <div class="st-card">
          <div class="st-card-head"><h3><i class="ph ph-waveform" style="color:#A78BFA"></i> Transiciones y Reproducción del Álbum</h3></div>
          <div class="alb-form-grid" style="margin-bottom:10px">
            <div class="field"><label class="label">Pausa entre canciones (segundos)</label><input type="number" id="albGapSec" min="0" max="5" step="0.5" value="${prefs.gap_seconds ?? 1}"></div>
            <div class="field"><label class="label">Repetir álbum al finalizar</label>
              <select id="albRepeat"><option value="false" ${!prefs.repeat_album ? 'selected' : ''}>Desactivado</option><option value="true" ${prefs.repeat_album ? 'selected' : ''}>Repetir álbum</option></select>
            </div>
          </div>
          <button type="button" class="btn-sec" onclick="window.RodrixAlbumStudio.savePlaybackPrefs()"><i class="ph ph-floppy-disk"></i> Guardar preferencias de reproducción</button>
          <p style="font-size:11px;color:#64748B;margin:8px 0 0">En Android APK 2.2.0 (Media3), la reproducción continua ordenada y repetición están soportadas nativamente; el crossfade en vivo entre pistas requiere procesamiento continuo web/masterizado.</p>
        </div>
      `;
    }

    async function savePlaybackPrefs() {
      try {
        const res = await apiJson(`/api/albums/${encodeURIComponent(selectedAlbumId)}`, {
          method: 'PUT',
          headers: { 'Content-Type': 'application/json' },
          body: JSON.stringify({
            playback_prefs: {
              gap_seconds: parseFloat(byId('albGapSec')?.value || '1'),
              repeat_album: byId('albRepeat')?.value === 'true',
            },
          }),
        });
        activeAlbum = res.album;
        toast('Preferencias de reproducción guardadas.', 'ok');
      } catch (err) {
        toast('Error guardando preferencias: ' + err.message, 'err');
      }
    }

    async function runExportZip() {
      const btn = byId('albExportBtn');
      const stEl = byId('albExportStatus');
      if (btn) btn.disabled = true;
      if (stEl) stEl.textContent = 'Empaquetando álbum en disco...';
      try {
        const res = await apiJson(`/api/albums/${encodeURIComponent(selectedAlbumId)}/export`, {
          method: 'POST',
          headers: { 'Content-Type': 'application/json' },
          body: JSON.stringify({
            format_mode: byId('albExpFmt')?.value || 'original',
            source_version: byId('albExpSrc')?.value || 'masters_or_original',
            include_audio: Boolean(byId('expAudio')?.checked),
            include_cover: Boolean(byId('expCover')?.checked),
            include_back_cover: Boolean(byId('expCover')?.checked),
            include_lyrics: Boolean(byId('expLyrics')?.checked),
            include_metadata: Boolean(byId('expMeta')?.checked),
            include_credits: Boolean(byId('expCredits')?.checked),
            include_quality_report: Boolean(byId('expReport')?.checked),
            include_m3u8: Boolean(byId('expM3u')?.checked),
          }),
        });
        const eid = res.job?.export_id;
        const tmr = setInterval(async () => {
          try {
            const st = await apiJson(`/api/albums/exports/${encodeURIComponent(eid)}`);
            const j = st.job;
            if (stEl) stEl.textContent = `${j.status} (${j.progress_pct}%)`;
            if (j.status === 'completed') {
              clearInterval(tmr);
              if (btn) btn.disabled = false;
              if (stEl) stEl.innerHTML = `<a class="st-pill emerald" href="${escHtml(j.download_url)}" download><i class="ph ph-download-simple"></i> Descargar ${escHtml(j.output_filename)} (${fmtBytes(j.output_size_bytes)})</a>`;
              toast('Paquete ZIP listo para descargar.', 'ok');
            } else if (j.status === 'failed') {
              clearInterval(tmr);
              if (btn) btn.disabled = false;
              if (stEl) stEl.textContent = `Error: ${j.error_msg}`;
              toast('Error en exportación ZIP: ' + j.error_msg, 'err');
            }
          } catch (_) {}
        }, 1200);
      } catch (err) {
        if (btn) btn.disabled = false;
        toast('Error iniciando exportación: ' + err.message, 'err');
      }
    }

    async function duplicateCurrent() {
      if (!selectedAlbumId) return;
      try {
        const res = await apiJson(`/api/albums/${encodeURIComponent(selectedAlbumId)}/duplicate`, { method: 'POST', headers: { 'Content-Type': 'application/json' }, body: '{}' });
        selectedAlbumId = res.album.album_id;
        toast('Proyecto duplicado.', 'ok');
        await load();
      } catch (err) {
        toast('Error duplicando proyecto: ' + err.message, 'err');
      }
    }

    async function deleteCurrent() {
      if (!selectedAlbumId) return;
      const ok = window.AppDialog
        ? await window.AppDialog.confirm('¿Eliminar este proyecto de álbum?\n\nTus canciones originales en la Biblioteca y tus ediciones ya publicadas en Mi Discografía permanecerán intactas.', { title: 'Eliminar proyecto de álbum', type: 'warning', confirmText: 'Eliminar proyecto', cancelText: 'Cancelar' })
        : confirm('¿Eliminar proyecto de álbum? Las canciones originales no se borran.');
      if (!ok) return;
      try {
        await apiJson(`/api/albums/${encodeURIComponent(selectedAlbumId)}`, { method: 'DELETE' });
        selectedAlbumId = '';
        activeAlbum = null;
        toast('Proyecto eliminado (canciones preservadas).', 'info');
        await load();
      } catch (err) {
        toast('Error eliminando proyecto: ' + err.message, 'err');
      }
    }

    async function publishCurrent() {
      if (!activeAlbum) return;
      const editionType = prompt('Tipo de edición interna (original / remastered / acoustic / anniversary / instrumental / special):', 'original');
      if (editionType === null) return;
      const editionLabel = prompt('Etiqueta visible de la edición (ej: Edición original, Remaster 2026):', editionType === 'original' ? 'Edición original' : '');
      try {
        const res = await apiJson(`/api/albums/${encodeURIComponent(selectedAlbumId)}/publish`, {
          method: 'POST',
          headers: { 'Content-Type': 'application/json' },
          body: JSON.stringify({ edition_type: editionType.trim() || 'original', edition_label: (editionLabel || '').trim() }),
        });
        toast(`Publicado internamente en Mi Discografía (${res.edition.edition_label}).`, 'ok');
        window.showView('discography');
        window.RodrixDiscography?.openDetail(res.edition.edition_id);
      } catch (err) {
        toast('Error publicando en Mi Discografía: ' + err.message, 'err');
      }
    }

    function playFullAlbum() {
      if (!activeAlbum || !(activeAlbum.tracks || []).length) {
        toast('Agregá pistas al álbum primero.', 'info');
        return;
      }
      playTrackListViaGlobal(activeAlbum.tracks, 0, activeAlbum.title);
    }

    function playTrackAt(idx) {
      if (!activeAlbum) return;
      playTrackListViaGlobal(activeAlbum.tracks || [], idx, activeAlbum.title);
    }

    return {
      load,
      selectAlbum,
      setSubtab,
      openCreateModal,
      addTrackToCurrentOrPrompt,
      openTrackPicker,
      confirmPickerSelection,
      onDragStart,
      onDrop,
      moveTrack,
      changeTrackAsset,
      removeTrack,
      saveMetadata,
      generateTemplateCover,
      uploadCover,
      analyzeAlbum,
      setTrackGain,
      runAlbumMastering,
      savePlaybackPrefs,
      runExportZip,
      duplicateCurrent,
      deleteCurrent,
      publishCurrent,
      playFullAlbum,
      playTrackAt,
    };
  })();

  // ========================================================================
  // 4. MI DISCOGRAFÍA — CATÁLOGO, PERFILES ARTÍSTICOS Y EDICIONES INMUTABLES
  // ========================================================================
  window.RodrixDiscography = (function () {
    let editions = [];
    let artists = [];
    let stats = null;
    let viewMode = 'grid';
    let detailData = null;
    let filters = { release_type: 'all', q: '', sort: 'newest', genre: '', status: 'all' };

    async function load() {
      const qs = new URLSearchParams();
      if (filters.release_type && filters.release_type !== 'all') qs.set('release_type', filters.release_type);
      if (filters.q) qs.set('q', filters.q);
      if (filters.sort) qs.set('sort', filters.sort);
      if (filters.genre) qs.set('genre', filters.genre);
      if (filters.status && filters.status !== 'all') qs.set('status', filters.status);

      const [edRes, stRes, artRes] = await Promise.all([
        apiJson('/api/discography?' + qs.toString()).catch(() => ({ editions: [] })),
        apiJson('/api/discography/stats').catch(() => ({ stats: {} })),
        apiJson('/api/artists').catch(() => ({ artists: [] })),
      ]);
      editions = edRes.editions || [];
      stats = stRes.stats || {};
      artists = artRes.artists || [];
      render();
    }

    function setFilter(key, val) {
      filters[key] = val;
      load();
    }

    function setViewMode(mode) {
      viewMode = mode === 'list' ? 'list' : 'grid';
      render();
    }

    function render() {
      const root = byId('discoBody');
      if (!root) return;
      if (detailData) {
        renderDetail(root, detailData);
        return;
      }
      const st = stats || {};
      root.innerHTML = `
        <div class="st-grid-kpi" style="margin-bottom:14px">
          <div class="st-kpi-card"><span class="st-kpi-label">Canciones</span><span class="st-kpi-val">${st.songs_count ?? 0}</span></div>
          <div class="st-kpi-card"><span class="st-kpi-label">Álbumes / EPs / Singles</span><span class="st-kpi-val">${st.albums_count ?? 0} / ${st.eps_count ?? 0} / ${st.singles_count ?? 0}</span></div>
          <div class="st-kpi-card"><span class="st-kpi-label">Duración catálogo</span><span class="st-kpi-val">${fmtDur(st.total_discography_duration_sec)}</span></div>
          <div class="st-kpi-card"><span class="st-kpi-label">Masters / WAV</span><span class="st-kpi-val">${st.masters_count ?? 0} / ${st.wav_files_count ?? 0}</span></div>
          <div class="st-kpi-card"><span class="st-kpi-label">Orig. Comprimidos / Lossless</span><span class="st-kpi-val">${st.compressed_originals_count ?? 0} / ${st.verified_lossless_count ?? 0}</span></div>
          <div class="st-kpi-card"><span class="st-kpi-label">Espacio registrado</span><span class="st-kpi-val" style="font-size:20px">${fmtBytes(st.tracked_storage_bytes)}</span></div>
        </div>

        <!-- Perfiles Artísticos Privados -->
        <div class="st-card" style="margin-bottom:14px">
          <div class="st-card-head">
            <h3><i class="ph ph-user-circle" style="color:#A78BFA"></i> Perfiles Artísticos Privados (${artists.length})</h3>
            <button type="button" class="btn-sec" style="font-size:12px;padding:6px 11px" onclick="window.RodrixDiscography.createArtistPrompt()"><i class="ph ph-plus"></i> Nuevo perfil artístico</button>
          </div>
          <div style="display:flex;gap:10px;flex-wrap:wrap">
            ${artists.length ? artists.map((ar) => `
              <div class="st-list-row" style="margin-bottom:0;flex:0 1 280px">
                <div class="st-row-left">
                  <div class="st-thumb">${ar.photo_url ? `<img src="${escHtml(ar.photo_url)}" alt="">` : '<i class="ph ph-microphone-stage"></i>'}</div>
                  <div style="min-width:0">
                    <div class="st-row-title">${escHtml(ar.artist_name)}</div>
                    <div class="st-row-meta">${escHtml(ar.genres || 'Sin género')} ${ar.country ? '• ' + escHtml(ar.country) : ''} • Privado</div>
                  </div>
                </div>
                <button type="button" class="btn-sec" style="padding:4px 7px;font-size:11px;color:#FDA4AF" onclick="window.RodrixDiscography.deleteArtist('${escHtml(ar.artist_id)}')"><i class="ph ph-trash"></i></button>
              </div>`).join('') : '<span style="font-size:12px;color:#94A3B8">Creá uno o varios perfiles artísticos privados para asociarlos a tus álbumes y discografía.</span>'}
          </div>
        </div>

        <!-- Filtros y búsqueda de Mi Discografía -->
        <div class="disco-toolbar">
          <input type="text" placeholder="Buscar producción, artista o edición..." value="${escHtml(filters.q)}" oninput="window.RodrixDiscography.setFilter('q', this.value)">
          <select onchange="window.RodrixDiscography.setFilter('release_type', this.value)">
            ${[['all','Todos los tipos'],['album','Álbumes'],['single','Singles'],['ep','EP'],['compilation','Recopilaciones'],['live','En vivo'],['special_edition','Ediciones especiales']].map(([v,l]) => `<option value="${v}" ${filters.release_type === v ? 'selected' : ''}>${l}</option>`).join('')}
          </select>
          <select onchange="window.RodrixDiscography.setFilter('status', this.value)">
            <option value="all" ${filters.status === 'all' ? 'selected' : ''}>Todos los estados</option>
            <option value="published" ${filters.status === 'published' ? 'selected' : ''}>Publicados</option>
            <option value="archived" ${filters.status === 'archived' ? 'selected' : ''}>Archivados</option>
          </select>
          <select onchange="window.RodrixDiscography.setFilter('sort', this.value)">
            <option value="newest" ${filters.sort === 'newest' ? 'selected' : ''}>Más recientes</option>
            <option value="oldest" ${filters.sort === 'oldest' ? 'selected' : ''}>Más antiguos</option>
            <option value="alpha" ${filters.sort === 'alpha' ? 'selected' : ''}>Alfabético</option>
            <option value="release_date" ${filters.sort === 'release_date' ? 'selected' : ''}>Fecha lanzamiento</option>
            <option value="duration" ${filters.sort === 'duration' ? 'selected' : ''}>Duración</option>
            <option value="tracks" ${filters.sort === 'tracks' ? 'selected' : ''}>Cantidad de canciones</option>
          </select>
          <button type="button" class="btn-sec" style="padding:8px 10px" onclick="window.RodrixDiscography.setViewMode('${viewMode === 'grid' ? 'list' : 'grid'}')">
            <i class="ph ${viewMode === 'grid' ? 'ph-list' : 'ph-squares-four'}"></i>
          </button>
        </div>

        ${editions.length ? (viewMode === 'grid' ? `
          <div class="disco-grid">
            ${editions.map((e) => `
              <div class="disco-card" onclick="window.RodrixDiscography.openDetail('${escHtml(e.edition_id)}')">
                <div class="disco-cover-box">${e.cover_url ? `<img src="${escHtml(e.cover_url)}" alt="${escHtml(e.title)}" loading="lazy">` : '<i class="ph ph-vinyl-record" style="font-size:48px;color:#818CF8"></i>'}</div>
                <div class="disco-card-body">
                  <div class="st-row-title">${escHtml(e.title)}</div>
                  <div class="st-row-meta">${escHtml(e.primary_artist || 'Artista')} • ${e.year || ''}</div>
                  <div style="display:flex;gap:5px;flex-wrap:wrap;margin-top:4px">
                    <span class="st-pill indigo">${escHtml(e.release_type.toUpperCase())}</span>
                    <span class="st-pill">${escHtml(e.edition_label)}</span>
                  </div>
                  <div class="st-row-meta" style="margin-top:3px">${e.track_count} pistas • ${fmtDur(e.total_duration_sec)} • ${escHtml(e.status)}</div>
                </div>
              </div>`).join('')}
          </div>` : `
          <div class="st-card">
            ${editions.map((e) => `
              <div class="st-list-row" style="cursor:pointer" onclick="window.RodrixDiscography.openDetail('${escHtml(e.edition_id)}')">
                <div class="st-row-left">
                  <div class="st-thumb">${e.cover_url ? `<img src="${escHtml(e.cover_url)}" alt="">` : '<i class="ph ph-vinyl-record"></i>'}</div>
                  <div style="min-width:0">
                    <div class="st-row-title">${escHtml(e.title)} <span class="st-pill" style="margin-left:5px">${escHtml(e.edition_label)}</span></div>
                    <div class="st-row-meta">${escHtml(e.primary_artist || 'Artista')} • ${escHtml(e.release_type)} • ${e.year || ''} • ${e.track_count} pistas • ${fmtDur(e.total_duration_sec)} • ${escHtml(e.quality_summary)}</div>
                  </div>
                </div>
                <span class="st-pill ${e.status === 'published' ? 'emerald' : 'amber'}">${escHtml(e.status)}</span>
              </div>`).join('')}
          </div>`) : `
          <div class="st-card" style="text-align:center;padding:32px 16px">
            <i class="ph ph-vinyl-record" style="font-size:42px;color:#A78BFA"></i>
            <h3 style="margin:8px 0 6px;color:#F8FAFC">Tu discografía interna está lista</h3>
            <p style="font-size:12.5px;color:#94A3B8;max-width:460px;margin:0 auto 14px">Publicá un álbum, EP o single terminado desde <strong>Album Studio</strong> para crear ediciones inmutables con portada, créditos y reproducción ordenada.</p>
            <button type="button" class="btn-main" onclick="showView('albums')"><i class="ph ph-disc"></i> Ir a Album Studio</button>
          </div>`}
      `;
    }

    async function openDetail(editionId) {
      try {
        detailData = await apiJson(`/api/discography/${encodeURIComponent(editionId)}`);
        render();
      } catch (err) {
        toast('Error abriendo producción: ' + err.message, 'err');
      }
    }

    function closeDetail() {
      detailData = null;
      render();
    }

    function renderDetail(root, data) {
      const ed = data.edition;
      const snap = ed.snapshot || {};
      const tracks = snap.tracks || [];
      const siblings = data.related_editions || [];

      root.innerHTML = `
        <div style="margin-bottom:12px">
          <button type="button" class="btn-sec" onclick="window.RodrixDiscography.closeDetail()"><i class="ph ph-arrow-left"></i> Volver al catálogo</button>
        </div>
        <div class="st-card" style="margin-bottom:14px">
          <div class="disco-detail-hero">
            <div class="disco-detail-cover">${ed.cover_url ? `<img src="${escHtml(ed.cover_url)}" alt="">` : '<i class="ph ph-vinyl-record" style="font-size:64px;color:#818CF8"></i>'}</div>
            <div style="flex:1;min-width:240px">
              <div style="display:flex;gap:6px;flex-wrap:wrap;margin-bottom:6px">
                <span class="st-pill indigo">${escHtml(ed.release_type.toUpperCase())}</span>
                <span class="st-pill emerald">${escHtml(ed.edition_label)} (v${ed.version_number})</span>
                <span class="st-pill">${escHtml(ed.status)}</span>
              </div>
              <h2 style="margin:0;font-size:24px;color:#F8FAFC">${escHtml(ed.title)}</h2>
              <div style="font-size:13.5px;color:#CBD5E1;margin-top:4px">${escHtml(ed.primary_artist || 'Artista')} • ${ed.year || ''} ${ed.genre ? '• ' + escHtml(ed.genre) : ''} • ${tracks.length} canciones • ${fmtDur(ed.total_duration_sec)}</div>
              ${snap.description ? `<p style="font-size:12.5px;color:#94A3B8;margin:8px 0 0">${escHtml(snap.description)}</p>` : ''}
              <div style="display:flex;gap:7px;flex-wrap:wrap;margin-top:12px">
                <button type="button" class="btn-main" style="padding:8px 14px;font-size:12.5px" onclick="window.RodrixDiscography.playEdition(0)"><i class="ph ph-play"></i> Reproducir álbum</button>
                <button type="button" class="btn-sec" style="padding:8px 12px;font-size:12px" onclick="window.RodrixDiscography.exportEditionZip('${escHtml(ed.edition_id)}')"><i class="ph ph-file-zip"></i> Descargar álbum (ZIP)</button>
                ${ed.cover_url ? `<a class="btn-sec" style="padding:8px 12px;font-size:12px" href="${escHtml(ed.cover_url)}" download="${escHtml(ed.title)}_cover.jpg"><i class="ph ph-image"></i> Descargar portada</a>` : ''}
                <button type="button" class="btn-sec" style="padding:8px 12px;font-size:12px" onclick="window.RodrixDiscography.openInStudio('${escHtml(ed.edition_id)}', false)"><i class="ph ph-disc"></i> Abrir en Album Studio</button>
                <button type="button" class="btn-sec" style="padding:8px 12px;font-size:12px" onclick="window.RodrixDiscography.openInStudio('${escHtml(ed.edition_id)}', true)"><i class="ph ph-git-branch"></i> Crear nueva edición</button>
                <button type="button" class="btn-sec" style="padding:8px 11px;font-size:12px" onclick="window.RodrixDiscography.toggleArchive('${escHtml(ed.edition_id)}', '${ed.status === 'archived' ? 'published' : 'archived'}')">${ed.status === 'archived' ? 'Restaurar' : 'Archivar'}</button>
                <button type="button" class="btn-sec" style="padding:8px 11px;font-size:12px;color:#FDA4AF" onclick="window.RodrixDiscography.deleteEdition('${escHtml(ed.edition_id)}')"><i class="ph ph-trash"></i> Eliminar publicación</button>
              </div>
            </div>
          </div>

          ${siblings.length > 1 ? `
          <div style="margin-bottom:12px;display:flex;gap:6px;flex-wrap:wrap;align-items:center">
            <span style="font-size:11.5px;color:#94A3B8;font-weight:700">Ediciones de esta producción:</span>
            ${siblings.map((s) => `<button type="button" class="st-pill ${s.edition_id === ed.edition_id ? 'indigo' : ''}" style="cursor:pointer" onclick="window.RodrixDiscography.openDetail('${escHtml(s.edition_id)}')">v${s.version_number} • ${escHtml(s.edition_label)}</button>`).join('')}
          </div>` : ''}

          <h3 style="font-size:14px;color:#E2E8F0;margin:10px 0">Lista de canciones (instantánea inmutable de esta edición)</h3>
          ${tracks.map((t, idx) => `
            <div class="st-list-row">
              <div class="st-row-left">
                <span class="st-pill indigo">${t.track_number}</span>
                <div style="min-width:0">
                  <div class="st-row-title">${escHtml(t.title)}</div>
                  <div class="st-row-meta">${fmtDur(t.duration_sec)}${t.engine_requested ? ' • ' + escHtml(t.engine_requested) : ''} • ${escHtml(t.version_label || 'Original')} • ${escHtml(t.quality_label || '')}${t.integrated_lufs !== null && t.integrated_lufs !== undefined ? ' • ' + t.integrated_lufs + ' LUFS' : ''}</div>
                </div>
              </div>
              <div style="display:flex;gap:5px;flex-wrap:wrap">
                <button type="button" class="btn-sec" style="padding:5px 8px;font-size:11px" onclick="window.RodrixDiscography.playEdition(${idx})"><i class="ph ph-play"></i></button>
                <button type="button" class="btn-sec" style="padding:5px 8px;font-size:11px" title="Favorito" onclick="window.RodrixMusicExperience?.toggleFavorite?.('${escHtml(t.track_id)}')"><i class="ph ph-heart"></i></button>
                ${t.lyrics ? `<button type="button" class="btn-sec" style="padding:5px 8px;font-size:11px" onclick="window.RodrixDiscography.showLyrics(${idx})"><i class="ph ph-note-pencil"></i> Letra</button>` : ''}
              </div>
            </div>`).join('')}

          <details class="adv" style="margin-top:12px">
            <summary><i class="ph ph-info"></i> Créditos e información técnica de la edición</summary>
            <div class="adv-body" style="font-size:12px;color:#CBD5E1;line-height:1.6">
              <div><strong>Productor:</strong> ${escHtml(snap.producer || 'No especificado')} • <strong>Compositor:</strong> ${escHtml(snap.composer || 'No especificado')} • <strong>Letras:</strong> ${escHtml(snap.lyricist || 'No especificado')}</div>
              <div><strong>Sello:</strong> ${escHtml(snap.record_label || 'Independiente')} • <strong>Calidad:</strong> ${escHtml(ed.quality_summary)}</div>
              ${snap.isrc ? `<div><strong>ISRC:</strong> ${escHtml(snap.isrc)}</div>` : ''}
              ${snap.upc ? `<div><strong>UPC:</strong> ${escHtml(snap.upc)}</div>` : ''}
              ${snap.rights_credits ? `<div style="margin-top:6px">${escHtml(snap.rights_credits)}</div>` : ''}
            </div>
          </details>
        </div>
      `;
    }

    function playEdition(startIdx = 0) {
      const tracks = detailData?.edition?.snapshot?.tracks || [];
      playTrackListViaGlobal(tracks, startIdx, detailData?.edition?.title || 'Producción');
    }

    function showLyrics(idx) {
      const tr = (detailData?.edition?.snapshot?.tracks || [])[idx];
      if (!tr || !tr.lyrics) return;
      if (window.AppDialog) {
        window.AppDialog.alert(tr.lyrics, { title: `Letra — ${tr.title}`, type: 'info', icon: 'ph-note-pencil' });
      } else {
        alert(tr.lyrics);
      }
    }

    async function exportEditionZip(editionId) {
      toast('Preparando paquete ZIP de la edición...', 'info');
      try {
        const res = await apiJson(`/api/discography/${encodeURIComponent(editionId)}/export`, {
          method: 'POST',
          headers: { 'Content-Type': 'application/json' },
          body: JSON.stringify({ format_mode: 'original', wait: true }),
        });
        if (res.job?.download_url) {
          window.location.href = res.job.download_url;
          toast('Descarga ZIP iniciada.', 'ok');
        }
      } catch (err) {
        toast('Error exportando edición: ' + err.message, 'err');
      }
    }

    async function openInStudio(editionId, asNewEdition = false) {
      try {
        const res = await apiJson(`/api/discography/${encodeURIComponent(editionId)}/open-in-studio`, {
          method: 'POST',
          headers: { 'Content-Type': 'application/json' },
          body: JSON.stringify({ as_new_edition: asNewEdition }),
        });
        toast(asNewEdition ? 'Copia creada en Album Studio para nueva edición (edición previa inmutable).' : 'Proyecto abierto en Album Studio.', 'ok');
        window.showView('albums');
        await window.RodrixAlbumStudio.load();
        if (res.album?.album_id) window.RodrixAlbumStudio.selectAlbum(res.album.album_id);
      } catch (err) {
        toast('Error abriendo en Album Studio: ' + err.message, 'err');
      }
    }

    async function toggleArchive(editionId, status) {
      try {
        await apiJson(`/api/discography/${encodeURIComponent(editionId)}/status`, {
          method: 'PUT',
          headers: { 'Content-Type': 'application/json' },
          body: JSON.stringify({ status }),
        });
        toast(status === 'archived' ? 'Producción archivada.' : 'Producción restaurada.', 'info');
        await openDetail(editionId);
      } catch (err) {
        toast('Error cambiando estado: ' + err.message, 'err');
      }
    }

    async function deleteEdition(editionId) {
      const ok = window.AppDialog
        ? await window.AppDialog.confirm('¿Eliminar esta publicación interna de Mi Discografía?\n\nTus canciones originales y archivos de audio NO se eliminarán.', { title: 'Confirmar eliminación de publicación', type: 'warning', confirmText: 'Eliminar publicación', cancelText: 'Cancelar' })
        : confirm('¿Eliminar publicación interna? Las canciones originales se preservan.');
      if (!ok) return;
      try {
        await apiJson(`/api/discography/${encodeURIComponent(editionId)}`, { method: 'DELETE' });
        detailData = null;
        toast('Publicación eliminada (canciones originales preservadas).', 'info');
        await load();
      } catch (err) {
        toast('Error eliminando publicación: ' + err.message, 'err');
      }
    }

    async function createArtistPrompt() {
      const name = prompt('Nombre artístico del perfil privado:');
      if (!name || !name.trim()) return;
      const genres = prompt('Géneros musicales principales (opcional):', '') || '';
      const bio = prompt('Biografía breve (opcional):', '') || '';
      try {
        await apiJson('/api/artists', {
          method: 'POST',
          headers: { 'Content-Type': 'application/json' },
          body: JSON.stringify({ artist_name: name.trim(), genres: genres.trim(), bio: bio.trim() }),
        });
        toast(`Perfil artístico privado "${name.trim()}" creado.`, 'ok');
        await load();
      } catch (err) {
        toast('Error creando perfil artístico: ' + err.message, 'err');
      }
    }

    async function deleteArtist(artistId) {
      if (!confirm('¿Eliminar este perfil artístico privado?')) return;
      try {
        await apiJson(`/api/artists/${encodeURIComponent(artistId)}`, { method: 'DELETE' });
        toast('Perfil artístico eliminado.', 'info');
        await load();
      } catch (err) {
        toast('Error eliminando perfil: ' + err.message, 'err');
      }
    }

    return {
      load,
      setFilter,
      setViewMode,
      openDetail,
      closeDetail,
      playEdition,
      showLyrics,
      exportEditionZip,
      openInStudio,
      toggleArchive,
      deleteEdition,
      createArtistPrompt,
      deleteArtist,
    };
  })();

  // ========================================================================
  // 5. CONECTORES DE NAVEGACIÓN INTEGRADA (FLUJO DE PRODUCCIÓN STUDIO 3.0)
  // ========================================================================
  window.RodrixStudioNav = {
    openVirtualStudio() {
      this.openCreationPanel(
        'studioVirtualSelectorsPanel',
        'nav-virtual-studio'
      );
    },
    openChordAssistant() {
      this.openCreationPanel(
        'chordDetails',
        'nav-chords'
      );
    },
    openCreationPanel(panelId, navId) {
      if (typeof window.showView !== 'function') {
        console.error('Rodrix: showView unavailable');
        return;
      }

      window.showView('crear');

      setTimeout(() => {
        const el = document.getElementById(panelId);

        if (!el) {
          console.error('Rodrix: panel unavailable', panelId);
          return;
        }

        let parent = el;

        while (parent) {
          if (parent.tagName === 'DETAILS') {
            parent.open = true;
          }
          parent = parent.parentElement;
        }

        document.querySelectorAll('.nav a').forEach(a => {
          a.classList.remove('active');
        });

        const nav = document.getElementById(navId);
        if (nav) nav.classList.add('active');

        requestAnimationFrame(() => {
          el.scrollIntoView({
            behavior: 'smooth',
            block: 'start',
            inline: 'nearest'
          });
        });
      }, 250);
    },

    openMusicExperience(subtab = 'all') {
      if (typeof window.showView === 'function') window.showView('libreria');
      setTimeout(() => {
        if (window.RodrixMusicExperience && typeof window.RodrixMusicExperience.setSubtab === 'function') {
          window.RodrixMusicExperience.setSubtab(subtab);
        }
      }, 220);
    },
    openInHiFi(trackId) {
      if (typeof window.showView === 'function') window.showView('hifi');
      if (window.RodrixHiFi) window.RodrixHiFi.load(trackId);
    },
    async playTrackById(trackId) {
      try {
        const lib = await apiJson('/api/library');
        const list = Array.isArray(lib) ? lib : (lib.tracks || []);
        const tr = list.find((t) => String(t.id) === String(trackId));
        if (tr) playSingleViaGlobal(tr, list);
      } catch (_) {}
    },
  };

  // ========================================================================
  // 6. FIX GLOBAL SCROLL DESKTOP (ONLY >= 761px — PRESERVA MÓVIL INTACTO)
  // ========================================================================
  window.RodrixDesktopScrollManager = (function () {
    let initialized = false;

    function isDesktopViewport() {
      return window.innerWidth > 760;
    }

    function syncPlayerHeightVar() {
      if (!isDesktopViewport()) return;
      const gp = byId('globalMiniPlayer');
      let h = 0;
      if (gp && document.body.classList.contains('has-gplayer')) {
        const rect = gp.getBoundingClientRect();
        if (rect && rect.height > 0) h = Math.ceil(rect.height);
        else h = 84;
      }
      document.documentElement.style.setProperty('--gplayer-height', `${h}px`);
    }

    function getMainScrollEl() {
      return document.querySelector('main.center') || document.querySelector('.center');
    }

    function resetMainScrollTop() {
      if (!isDesktopViewport()) return;
      const mainEl = getMainScrollEl();
      if (mainEl) mainEl.scrollTop = 0;
    }

    function handleDesktopKeyScroll(ev) {
      if (!isDesktopViewport()) return;
      if (ev.altKey || ev.ctrlKey || ev.metaKey) return;
      const tag = (ev.target && ev.target.tagName ? ev.target.tagName : '').toUpperCase();
      if (tag === 'INPUT' || tag === 'TEXTAREA' || tag === 'SELECT' || (ev.target && ev.target.isContentEditable)) {
        return;
      }
      const mainEl = getMainScrollEl();
      if (!mainEl) return;
      const pageStep = Math.max(220, Math.round(mainEl.clientHeight * 0.85));
      if (ev.key === 'PageDown') {
        ev.preventDefault();
        mainEl.scrollBy({ top: pageStep, behavior: 'auto' });
      } else if (ev.key === 'PageUp') {
        ev.preventDefault();
        mainEl.scrollBy({ top: -pageStep, behavior: 'auto' });
      } else if (ev.key === 'Home') {
        ev.preventDefault();
        mainEl.scrollTo({ top: 0, behavior: 'auto' });
      } else if (ev.key === 'End') {
        ev.preventDefault();
        mainEl.scrollTo({ top: mainEl.scrollHeight, behavior: 'auto' });
      }
    }

    function init() {
      if (initialized) return;
      initialized = true;
      const mainEl = getMainScrollEl();
      if (mainEl && !mainEl.hasAttribute('tabindex')) {
        mainEl.setAttribute('tabindex', '-1');
      }
      syncPlayerHeightVar();
      window.addEventListener('resize', syncPlayerHeightVar, { passive: true });
      window.addEventListener('keydown', handleDesktopKeyScroll);

      const gp = byId('globalMiniPlayer');
      if (gp && typeof ResizeObserver !== 'undefined') {
        try {
          const ro = new ResizeObserver(syncPlayerHeightVar);
          ro.observe(gp);
        } catch (_) {}
      }
      if (typeof MutationObserver !== 'undefined') {
        try {
          const mo = new MutationObserver(syncPlayerHeightVar);
          mo.observe(document.body, { attributes: true, attributeFilter: ['class'] });
          if (gp) mo.observe(gp, { attributes: true, attributeFilter: ['class', 'style'] });
        } catch (_) {}
      }
    }

    if (document.readyState === 'loading') {
      document.addEventListener('DOMContentLoaded', init);
    } else {
      init();
    }

    return {
      syncPlayerHeightVar,
      resetMainScrollTop,
      isDesktopViewport,
    };
  })();

  // ========================================================================
  // 7. RODRIX MULTI-ENGINE — SELECTOR, COMPATIBILIDAD, COSTOS Y COMPARADOR
  // ========================================================================
  // ========================================================================
  // 2b. RODRIX INTELLIGENT PRODUCTION (v3.2.0) — CALIDAD DE PRODUCCIÓN,
  //     OPTIMIZACIÓN SONORA AUTOMÁTICA, HI-FI OPTIMIZE, AUDIO TÉCNICO Y EQ EXTERNO
  // ========================================================================
  window.RodrixIntelligentProduction = (function () {
    let profiles = [];
    let prefs = { default_profile: 'hifi_natural', auto_optimize: true, playback_mode: 'auto', direct_audio_mode: false, external_eq_compat: true };
    let selected = 'hifi_natural';
    let autoOptimize = true;
    let loaded = false;
    let loading = false;
    let saveTimer = null;

    const PLAYBACK_MODES = [
      ['auto', 'Automático'],
      ['original', 'Original'],
      ['best_hifi', 'Hi-Fi optimizado'],
      ['streaming', 'Streaming'],
    ];

    function getProfile(pid) {
      return profiles.find((p) => p.id === pid) || null;
    }

    function bridge() {
      try {
        const b = window.AndroidMediaBridge;
        if (b && typeof b.isAvailable === 'function' && b.isAvailable()) return b;
      } catch (_) {}
      return null;
    }

    async function load(force = false) {
      if (loading) return;
      if (loaded && !force) {
        renderSelector();
        return;
      }
      loading = true;
      try {
        const res = await apiJson('/api/production/profiles');
        profiles = res.profiles || [];
        prefs = Object.assign(prefs, res.preferences || {});
        window.RodrixPlaybackMode = prefs.playback_mode;
        selected = getProfile(prefs.default_profile) ? prefs.default_profile : (res.default_profile || 'hifi_natural');
        autoOptimize = Boolean(prefs.auto_optimize);
        loaded = true;
        syncNativeAudioPrefs();
        renderSelector();
      } catch (err) {
        const host = byId('productionQualityHost');
        if (host) {
          host.innerHTML = `<div class="me-warn-banner danger"><i class="ph ph-warning-circle"></i> No se pudieron cargar los perfiles de calidad: ${escHtml(err.message)}</div>`;
        }
      } finally {
        loading = false;
      }
    }

    function renderSelector() {
      const host = byId('productionQualityHost');
      if (!host) return;
      const prof = getProfile(selected);
      if (!prof) {
        host.innerHTML = '';
        return;
      }
      host.innerHTML = `
        <div class="prod-card" id="prodQualityCard">
          <div class="prod-head">
            <label class="label" for="prodProfileSelect" style="margin:0"><i class="ph ph-sliders-horizontal" style="color:#34D399"></i> Calidad de Producción</label>
            <select id="prodProfileSelect" class="prod-select" onchange="window.RodrixIntelligentProduction.selectProfile(this.value)">
              ${profiles.map((p) => `<option value="${escHtml(p.id)}" ${p.id === selected ? 'selected' : ''}>${escHtml(p.name)}</option>`).join('')}
            </select>
          </div>
          <div class="prod-type">${escHtml(prof.production_type || '')}</div>
          <div class="prod-desc">${escHtml(prof.short_desc || '')}</div>
          <ul class="prod-highlights">
            ${(prof.highlights || []).slice(0, 3).map((h) => `<li>${escHtml(h)}</li>`).join('')}
          </ul>
          <label class="prod-toggle">
            <input type="checkbox" id="prodAutoOptimizeChk" ${autoOptimize ? 'checked' : ''} onchange="window.RodrixIntelligentProduction.setAutoOptimize(this.checked)">
            <span><strong>Optimización sonora automática</strong> · analiza el resultado y aplica correcciones conservadoras solo si hacen falta (0 créditos extra, el original siempre se conserva).</span>
          </label>
          ${prof.motor_limitation_note ? `<div class="prod-note"><i class="ph ph-info"></i> ${escHtml(prof.motor_limitation_note)}</div>` : ''}
        </div>`;
    }

    function selectProfile(pid) {
      if (!getProfile(pid)) return;
      selected = pid;
      const prof = getProfile(pid);
      // El auto-optimize del perfil sólo se aplica si el usuario cambia a un perfil con otro default
      autoOptimize = Boolean(prof.auto_optimize_default);
      renderSelector();
      schedulePersist();
      if (typeof window.scheduleStyleFinalPreview === 'function') {
        try { window.scheduleStyleFinalPreview(true); } catch (_) {}
      }
    }

    function setAutoOptimize(v) {
      autoOptimize = Boolean(v);
      schedulePersist();
    }

    function schedulePersist() {
      clearTimeout(saveTimer);
      saveTimer = setTimeout(persist, 350);
    }

    async function persist(extra = {}) {
      const body = Object.assign({
        default_profile: selected,
        auto_optimize: autoOptimize,
      }, extra);
      try {
        const res = await apiJson('/api/production/preferences', {
          method: 'PUT',
          headers: { 'Content-Type': 'application/json' },
          body: JSON.stringify(body),
        });
        if (res && res.preferences) prefs = Object.assign(prefs, res.preferences);
      } catch (_) {}
    }

    function getSelectedProfileId() { return selected; }
    function getAutoOptimize() { return autoOptimize; }

    function appendToFormData(fd) {
      if (!fd) return;
      fd.set('production_profile', selected || 'standard');
      fd.set('auto_optimize_audio', autoOptimize ? 'true' : 'false');
    }

    // ---------- Reproducción: Direct Audio + EQ externo ----------
    function syncNativeAudioPrefs() {
      const b = bridge();
      if (!b) return;
      try {
        if (typeof b.setExternalEqCompatibility === 'function') b.setExternalEqCompatibility(Boolean(prefs.external_eq_compat));
        if (typeof b.setDirectAudioMode === 'function') b.setDirectAudioMode(Boolean(prefs.direct_audio_mode));
      } catch (_) {}
    }

    function setExternalEq(v) {
      prefs.external_eq_compat = Boolean(v);
      persist({ external_eq_compat: prefs.external_eq_compat });
      syncNativeAudioPrefs();
    }

    function setDirectAudio(v) {
      prefs.direct_audio_mode = Boolean(v);
      persist({ direct_audio_mode: prefs.direct_audio_mode });
      syncNativeAudioPrefs();
    }

    async function setPlaybackMode(m) {
      const select = byId('prodPlaybackMode');
      if (!PLAYBACK_MODES.some(([v]) => v === m)) return;
      if (select) select.disabled = true;
      try {
        const res = await apiJson('/api/production/preferences', {
          method: 'PUT', headers: { 'Content-Type': 'application/json' },
          body: JSON.stringify({ playback_mode: m }),
        });
        if (!res || !res.preferences || res.preferences.playback_mode !== m) throw new Error('Preferencia no confirmada');
        prefs = Object.assign(prefs, res.preferences);
        window.RodrixPlaybackMode = m;
        toast('Modo guardado. Se aplica al iniciar una nueva reproducción o cola.', 'ok');
      } catch (err) {
        toast('No se pudo guardar el modo de reproducción.', 'error');
      } finally {
        if (select) { select.value = prefs.playback_mode; select.disabled = false; }
      }
    }

    function renderPlaybackPrefsCard(hostId) {
      const host = byId(hostId);
      if (!host) return;
      const inApk = Boolean(bridge());
      host.innerHTML = `
        <div class="prod-card">
          <div class="prod-head"><strong><i class="ph ph-headphones" style="color:#818CF8"></i> Reproducción Hi-Fi</strong></div>
          <div class="prod-row">
            <label class="label" for="prodPlaybackMode" style="margin:0">Modo de reproducción</label>
            <select id="prodPlaybackMode" class="prod-select" onchange="window.RodrixIntelligentProduction.setPlaybackMode(this.value)">
              ${PLAYBACK_MODES.map(([v, l]) => `<option value="${v}" ${prefs.playback_mode === v ? 'selected' : ''}>${l}</option>`).join('')}
            </select>
          </div>
          <div class="prod-note">El modo se aplica a nuevas reproducciones. Si no hay un master aprobado o una copia streaming registrada, se usa el original. Las colas Android ya cargadas conservan sus archivos.</div>
          <label class="prod-toggle">
            <input type="checkbox" ${prefs.direct_audio_mode ? 'checked' : ''} onchange="window.RodrixIntelligentProduction.setDirectAudio(this.checked)">
            <span><strong>Direct Audio</strong> · reduce procesamiento propio de la app. No garantiza reproducción bit-perfect: el mezclador de Android y los ecualizadores externos pueden seguir actuando.</span>
          </label>
          <label class="prod-toggle">
            <input type="checkbox" ${prefs.external_eq_compat ? 'checked' : ''} onchange="window.RodrixIntelligentProduction.setExternalEq(this.checked)">
            <span><strong>Compatibilidad con ecualizadores externos (Poweramp EQ)</strong> · anuncia la sesión de audio real y desactiva Audio Offload${inApk ? '' : ' (aplica dentro de la APK Android)'}.</span>
          </label>
        </div>`;
    }

    // ---------- Insignia técnica de audio (reproductor expandido) ----------
    function updateAudioTechBadge(info) {
      const el = byId('gplayerExpAudioTechBadge');
      if (!el) return;
      if (!info || (!info.format && !info.codec)) {
        el.style.display = 'none';
        el.textContent = '';
        return;
      }
      const parts = [];
      if (info.format) parts.push(String(info.format).toUpperCase());
      if (info.codec && String(info.codec).toLowerCase() !== String(info.format || '').toLowerCase()) parts.push(info.codec);
      if (info.sample_rate) parts.push(`${(Number(info.sample_rate) / 1000).toFixed(1).replace(/\.0$/, '')} kHz`);
      if (info.bit_depth) parts.push(`${info.bit_depth}-bit`);
      if (info.bitrate) parts.push(`${Math.round(Number(info.bitrate) / 1000)} kbps`);
      if (info.origin) parts.push(info.origin);
      el.textContent = parts.join(' · ');
      el.title = 'Datos técnicos reales del archivo en reproducción. No implica salida bit-perfect.';
      el.style.display = parts.length ? 'inline-flex' : 'none';
    }

    // ---------- Rodrix Hi-Fi: Optimizar calidad sonora ----------
    function fmtNum(v, d = 1, unit = '') {
      if (v === null || v === undefined || Number.isNaN(Number(v))) return 'N/D';
      return `${Number(v).toFixed(d)}${unit}`;
    }

    function metricRow(label, b, a, d, unit) {
      return `<tr><td>${escHtml(label)}</td><td>${fmtNum(b, d, unit)}</td><td>${a === undefined ? '—' : fmtNum(a, d, unit)}</td></tr>`;
    }

    function renderHifiOptimizeCard(det, trackId, refresh) {
      const host = byId('hifiAdaptiveHost');
      if (!host || !det) return;
      const run = det.adaptive_run || null;
      const profs = det.production_profiles || profiles || [];
      const curProf = (run && run.production_profile) || selected || 'hifi_natural';
      const before = run && run.before_analysis && run.before_analysis.base ? run.before_analysis.base : null;
      const after = run && run.after_analysis && run.after_analysis.base ? run.after_analysis.base : null;
      const diag = run && run.before_analysis && run.before_analysis.diagnosis ? run.before_analysis.diagnosis : null;
      const pref = (run && run.user_preferred_version) || 'recommended';
      const hasOpt = Boolean(run && run.optimized_asset_id);

      host.innerHTML = `
        <div class="st-card prod-hifi-card" style="margin-bottom:14px">
          <div class="st-card-head">
            <h3><i class="ph ph-magic-wand" style="color:#34D399"></i> Optimizar calidad sonora</h3>
            <span class="st-pill emerald">0 créditos · el original no se modifica</span>
          </div>
          <p class="prod-desc" style="margin:0 0 10px">Analiza el espectro, el estéreo y los transitorios agudos de esta canción y aplica solo correcciones conservadoras si son necesarias. Si el resultado no mejora, se conserva el original.</p>
          <div style="display:flex;gap:8px;flex-wrap:wrap;align-items:center">
            <select id="hifiOptProfile" class="prod-select">
              ${profs.map((p) => `<option value="${escHtml(p.id)}" ${p.id === curProf ? 'selected' : ''}>${escHtml(p.name)}</option>`).join('')}
            </select>
            <button type="button" class="btn-main" id="hifiOptimizeBtn" style="padding:9px 15px;font-size:12.5px">
              <i class="ph ph-sparkle"></i> Optimizar calidad sonora
            </button>
            <span id="hifiOptStatus" class="prod-status"></span>
          </div>
          ${run ? `
          <div class="prod-result">
            <div class="prod-result-msg"><i class="ph ph-${run.decision === 'optimized' ? 'check-circle' : 'shield-check'}"></i> ${escHtml(run.status_message || '')}</div>
            ${diag && diag.summary_message ? `<div class="prod-note">${escHtml(diag.summary_message)}</div>` : ''}
            ${diag && (diag.findings || []).filter((f) => f.severity && !['ok','info'].includes(f.severity)).slice(0, 4).map((f) => `<div class="prod-note"><i class="ph ph-warning"></i> ${escHtml(f.label || f.code)}: ${escHtml(f.detail || '')}</div>`).join('') || ''}
            ${before ? `
            <table class="prod-table">
              <thead><tr><th>Medición real</th><th>Original</th><th>${hasOpt && after ? 'Optimizado' : 'Optimizado'}</th></tr></thead>
              <tbody>
                ${metricRow('Loudness (LUFS)', before.integrated_lufs, hasOpt && after ? after.integrated_lufs : undefined, 1, '')}
                ${metricRow('True Peak (dBTP)', before.true_peak_dbtp, hasOpt && after ? after.true_peak_dbtp : undefined, 1, '')}
                ${metricRow('Rango dinámico (dB)', before.dynamic_range_db, hasOpt && after ? after.dynamic_range_db : undefined, 1, '')}
                ${metricRow('Correlación estéreo', before.stereo_correlation, hasOpt && after ? after.stereo_correlation : undefined, 2, '')}
              </tbody>
            </table>` : ''}
            <div class="prod-ab">
              <span class="prod-ab-label">Versión preferida:</span>
              <button type="button" class="prod-pill ${pref === 'original' ? 'active' : ''}" data-pref="original">Preferir original</button>
              <button type="button" class="prod-pill ${pref === 'optimized' ? 'active' : ''}" data-pref="optimized" ${hasOpt ? '' : 'disabled'}>Preferir versión optimizada</button>
              <button type="button" class="prod-pill ${pref === 'recommended' ? 'active' : ''}" data-pref="recommended">Restaurar recomendada</button>
            </div>
            <div class="prod-note">Recomendación del análisis: <strong>${run.recommended_version === 'optimized' ? 'versión optimizada' : 'original'}</strong>. La comparación A/B usa volumen compensado (LUFS-matched) cuando ambas versiones existen.</div>
          </div>` : ''}
        </div>`;

      const btn = byId('hifiOptimizeBtn');
      if (btn) {
        btn.addEventListener('click', async () => {
          const profSel = byId('hifiOptProfile');
          const st = byId('hifiOptStatus');
          btn.disabled = true;
          if (st) st.innerHTML = '<i class="ph ph-spinner spinning"></i> Analizando y optimizando…';
          try {
            const res = await apiJson(`/api/hifi/tracks/${encodeURIComponent(trackId)}/optimize`, {
              method: 'POST',
              headers: { 'Content-Type': 'application/json' },
              body: JSON.stringify({ profile_id: profSel ? profSel.value : curProf }),
            });
            toast((res.run && res.run.status_message) || 'Análisis completado.', 'ok');
            if (typeof loadLibrary === 'function') await loadLibrary();
            if (typeof refresh === 'function') await refresh();
          } catch (err) {
            if (st) st.textContent = '';
            toast(`No se pudo optimizar: ${err.message}`, 'error');
            btn.disabled = false;
          }
        });
      }
      host.querySelectorAll('.prod-pill[data-pref]').forEach((b) => {
        b.addEventListener('click', async () => {
          try {
            await apiJson(`/api/hifi/tracks/${encodeURIComponent(trackId)}/preferred-version`, {
              method: 'PUT',
              headers: { 'Content-Type': 'application/json' },
              body: JSON.stringify({ preference: b.getAttribute('data-pref') }),
            });
            toast('Preferencia de versión guardada.', 'ok');
            if (typeof loadLibrary === 'function') await loadLibrary();
            if (typeof refresh === 'function') await refresh();
          } catch (err) {
            toast(`No se pudo guardar: ${err.message}`, 'error');
          }
        });
      });
    }

    // ---------- Mi Perfil: diagnóstico de audio Android ----------
    function renderAndroidAudioDiagnostics(hostId) {
      const host = byId(hostId);
      if (!host) return;
      const b = bridge();
      if (!b || typeof b.getAudioDiagnosticsJson !== 'function') {
        let instVer = '';
        try { if (window.AndroidMediaBridge && typeof window.AndroidMediaBridge.getBridgeStatusJson === 'function') { instVer = (JSON.parse(window.AndroidMediaBridge.getBridgeStatusJson() || '{}').apkVersionName) || ''; } } catch (_) {}
        host.innerHTML = `<div class="prod-note"><i class="ph ph-info"></i> El diagnóstico de audio nativo (AudioSessionId, AudioEffect, Offload, ruta de salida) está disponible dentro de la APK Android 2.2.0 o superior.</div>${apkUpdateNoticeHtml(instVer)}`;
        return;
      }
      let d = {};
      try { d = JSON.parse(b.getAudioDiagnosticsJson() || '{}'); } catch (_) {}
      let st = {};
      try { st = JSON.parse(b.getStateJson() || '{}'); } catch (_) {}
      const rows = [
        ['AudioSessionId', st.audioSessionId],
        ['Estado AudioEffect', st.audioEffectState],
        ['Broadcasts OPEN / CLOSE', `${st.openBroadcasts ?? 0} / ${st.closeBroadcasts ?? 0}`],
        ['Compatibilidad EQ externo', st.externalEqCompat ? 'Activada' : 'Desactivada'],
        ['Direct Audio', st.directAudioMode ? 'Activado' : 'Desactivado'],
        ['Audio Offload', st.audioOffloadMode],
        ['Ruta de salida', st.outputRoute],
        ['Códec decodificado', st.decodedCodec || 'N/D'],
        ['Frecuencia / Canales', `${st.sampleRateHz || 0} Hz / ${st.channelCount || 0}`],
      ];
      host.innerHTML = `
        <div class="prod-card">
          <div class="prod-head"><strong><i class="ph ph-waveform" style="color:#34D399"></i> Diagnóstico de audio Android</strong></div>
          <table class="prod-table"><tbody>${rows.map(([k, v]) => `<tr><td>${escHtml(k)}</td><td>${escHtml(v === undefined || v === null || v === '' ? 'N/D' : v)}</td></tr>`).join('')}</tbody></table>
          <div class="prod-note"><i class="ph ph-info"></i> Que Poweramp Equalizer modifique el sonido solo puede confirmarse escuchando en el teléfono. Este panel muestra que la sesión de audio fue anunciada, no el efecto audible.</div>
          <div style="display:flex;gap:7px;margin-top:8px">
            <button type="button" class="btn-sec" style="padding:5px 10px;font-size:11.5px" id="prodDiagCopy"><i class="ph ph-copy"></i> Copiar</button>
            <button type="button" class="btn-sec" style="padding:5px 10px;font-size:11.5px" id="prodDiagExport"><i class="ph ph-export"></i> Exportar</button>
          </div>
        </div>`;
      const cp = byId('prodDiagCopy');
      if (cp) cp.addEventListener('click', async () => {
        try {
          const txt = typeof b.getDiagnosticsReport === 'function' ? b.getDiagnosticsReport() : JSON.stringify(rows);
          await navigator.clipboard.writeText(txt);
          toast('Diagnóstico copiado.', 'ok');
        } catch (_) { toast('No se pudo copiar.', 'error'); }
      });
      const ex = byId('prodDiagExport');
      if (ex) ex.addEventListener('click', () => { try { b.exportDiagnosticsReport(); } catch (_) {} });
    }

    function apkUpdateNoticeHtml(installedVersionName) {
      const v = String(installedVersionName || '').trim();
      if (!v) return '';
      const parts = v.split('.').map((x) => parseInt(x, 10) || 0);
      const older = parts[0] < 2 || (parts[0] === 2 && parts[1] < 2);
      if (!older) return '';
      return `<div class="prod-note" style="margin-top:6px"><i class="ph ph-download-simple"></i> Hay una APK nueva (2.2.0) con compatibilidad mejorada para ecualizadores externos. <a href="/api/download/apk" style="color:#34D399">Descargar actualización</a></div>`;
    }

    return {
      load,
      selectProfile,
      setAutoOptimize,
      getSelectedProfileId,
      getAutoOptimize,
      appendToFormData,
      setExternalEq,
      setDirectAudio,
      setPlaybackMode,
      renderPlaybackPrefsCard,
      updateAudioTechBadge,
      renderHifiOptimizeCard,
      renderAndroidAudioDiagnostics,
      apkUpdateNoticeHtml,
      getPrefs: () => Object.assign({}, prefs),
    };
  })();

  // ========================================================================
  // 2c. GOOGLE GEMINI · AI MUSIC ASSISTANT (Prompt Lyrics / Prompt Style)
  //     Solo backend: la API Key nunca llega al navegador. Conserva el contenido ante errores.
  // ========================================================================
  window.RodrixGeminiAssistant = (function () {
    let status = null;
    let busy = false;

    const STYLE_FIELDS = [
      ['genre', 'psStyleGenre'], ['subgenre', 'psStyleSubgenre'], ['era', 'psStyleEra'], ['vocal_type', 'psStyleVocalType'],
      ['vocal_format', 'psStyleVocalFormat'], ['vocal_harmonies', 'psStyleHarmonies'], ['backing_vocals', 'psStyleBacking'],
      ['guitar', 'psStyleGuitar'], ['bass', 'psStyleBass'], ['drums', 'psStyleDrums'], ['piano', 'psStylePiano'],
      ['organ', 'psStyleOrgan'], ['extra_instruments', 'psStyleExtraInst'], ['time_signature', 'psStyleMeter'],
      ['musical_key', 'psStyleKey'], ['chord_progression', 'psStyleChords'], ['dynamics', 'psStyleDynamics'],
      ['atmosphere', 'psStyleAtmosphere'], ['production_type', 'psStyleProduction'], ['sound_quality', 'psStyleQuality'],
      ['mix_characteristics', 'psStyleMix'], ['structure', 'psStyleStructure'], ['additional_instructions', 'psStyleExtra'],
    ];
    const LYRIC_FIELDS = [
      ['theme', 'psLyricsTheme'], ['required_words', 'psLyricsWords'], ['emotions', 'psLyricsEmotions'],
      ['main_message', 'psLyricsMessage'], ['genre', 'psLyricsGenre'], ['structure', 'psLyricsStructure'],
      ['additional_instructions', 'psLyricsExtra'],
    ];

    const _gtoast = (m, t) => { try { (window.showToast || toast)(m, t); } catch (_) {} };
    const v = (id) => { const el = byId(id); return el ? String(el.value || '').trim() : ''; };
    const setV = (id, val) => {
      const el = byId(id);
      if (!el) return;
      el.value = val == null ? '' : String(val);
      el.dispatchEvent(new Event('input', { bubbles: true }));
    };

    function engineId() {
      try {
        const e = window.RodrixMultiEngine && window.RodrixMultiEngine.getSelectedEngine && window.RodrixMultiEngine.getSelectedEngine();
        return (e && e.engine_id) || 'udio_suno_v6';
      } catch (_) { return 'udio_suno_v6'; }
    }

    function stylePayload(extra) {
      const p = { description: v('psStyleDesc'), engine_id: engineId(), bpm: v('psStyleBpm') ? parseInt(v('psStyleBpm'), 10) : null };
      STYLE_FIELDS.forEach(([k, id]) => { p[k] = v(id); });
      p.exclude_styles = v('excludeInput');
      return Object.assign(p, extra || {});
    }

    function lyricsPayload(extra) {
      const p = { description: v('psLyricsDesc'), engine_id: engineId(), language: v('psLyricsLang') || 'auto' };
      LYRIC_FIELDS.forEach(([k, id]) => { p[k] = v(id); });
      return Object.assign(p, extra || {});
    }

    function stateClass(s) {
      return { available: 'ok', configured: 'ok', fallback_active: 'warn', rate_limited: 'warn', unavailable: 'warn' }[s] || 'off';
    }

    function renderBar() {
      const host = byId('psGeminiBar');
      if (!host) return;
      const s = status || { state: 'not_configured', label: 'Consultando…', model: '' };
      host.innerHTML = `
        <span class="gem-dot ${stateClass(s.state)}"></span>
        <strong class="gem-title"><i class="ph ph-sparkle"></i> Google Gemini · AI Music Assistant</strong>
        <span class="gem-state" id="psGeminiState">${escHtml(s.label)}${s.model && s.configured ? ' · ' + escHtml(s.model) : ''}${s.state === 'rate_limited' && s.retry_after_sec ? ' (' + s.retry_after_sec + 's)' : ''}</span>`;
      host.title = s.free_tier_note || '';
      const ok = Boolean(s.configured);
      ['psGemImproveLyricsBtn', 'psGemStyleBtn', 'psGemImproveStyleBtn', 'psGemBothBtn'].forEach((id) => {
        const b = byId(id);
        if (!b) return;
        b.disabled = busy || !ok;
        b.title = ok ? '' : 'Gemini no está configurado: se usa el motor existente.';
      });
      const lg = byId('psLyricsGenBtn');
      if (lg) { const sp = lg.querySelector('span'); if (sp) sp.textContent = ok ? 'Generar letra con Gemini' : 'GENERAR LETRA'; }
    }

    async function refreshStatus() {
      try {
        const r = await fetch('/api/prompt-studio/gemini/status', { cache: 'no-store', credentials: 'same-origin' });
        if (r.ok) status = await r.json();
      } catch (_) {}
      renderBar();
      return status;
    }

    function inject() {
      const card = document.querySelector('#view-prompt .form-card');
      const tabs = card && card.querySelector('.ps-tabs');
      if (!card || !tabs || byId('psGeminiBar')) return;
      const bar = document.createElement('div');
      bar.id = 'psGeminiBar';
      bar.className = 'gem-bar';
      bar.setAttribute('role', 'status');
      card.insertBefore(bar, tabs);

      const mk = (id, icon, text, fn, cls) => {
        const b = document.createElement('button');
        b.type = 'button'; b.id = id; b.className = cls || 'btn-sec';
        b.innerHTML = `<i class="ph ${icon}"></i> <span>${text}</span>`;
        b.addEventListener('click', fn);
        return b;
      };
      const lyClear = byId('psLyricsClearBtn');
      if (lyClear && lyClear.parentNode) {
        lyClear.parentNode.insertBefore(mk('psGemImproveLyricsBtn', 'ph-pencil-simple-line', 'Mejorar letra', improveLyrics), lyClear);
        lyClear.parentNode.insertBefore(mk('psGemBothBtn', 'ph-magic-wand', 'Generar ambos', generateBoth), lyClear);
      }
      const stClear = byId('psStyleClearBtn');
      if (stClear && stClear.parentNode) {
        stClear.parentNode.insertBefore(mk('psGemStyleBtn', 'ph-sparkle', 'Generar Style con Gemini', () => styleAI(false), 'btn-main'), stClear);
        stClear.parentNode.insertBefore(mk('psGemImproveStyleBtn', 'ph-pencil-simple-line', 'Mejorar Style', () => styleAI(true)), stClear);
      }
      renderBar();
    }

    function setBusy(flag, label) {
      busy = flag;
      const host = byId('psGeminiState');
      if (host && flag) host.innerHTML = '<i class="ph ph-spinner spinning"></i> ' + escHtml(label || 'Procesando…');
      if (!flag) renderBar(); else {
        ['psGemImproveLyricsBtn', 'psGemStyleBtn', 'psGemImproveStyleBtn', 'psGemBothBtn', 'psLyricsGenBtn', 'psStyleGenBtn'].forEach((id) => { const b = byId(id); if (b) b.disabled = true; });
      }
      if (!flag) ['psLyricsGenBtn', 'psStyleGenBtn'].forEach((id) => { const b = byId(id); if (b) b.disabled = false; });
    }

    async function post(path, body) {
      const r = await fetch(path, { method: 'POST', headers: { 'Content-Type': 'application/json' }, cache: 'no-store', credentials: 'same-origin', body: JSON.stringify(body) });
      const data = await r.json().catch(() => ({}));
      if (data && data.gemini) { status = data.gemini; }
      if (!r.ok) {
        const err = new Error(data.detail || ('Error HTTP ' + r.status));
        err.code = data.code || '';
        throw err;
      }
      return data;
    }

    function note(id, html) { const el = byId(id); if (el) el.innerHTML = html; }

    function engineNote(data, kind) {
      if (data.source === 'gemini') return `<i class="ph ph-check-circle" style="color:#34D399"></i> Google Gemini (${escHtml(data.model || '')}) · ${escHtml(data.engine_name || '')} · ${kind} · 0 créditos UdioAPI`;
      return `<i class="ph ph-info" style="color:#FBBF24"></i> Motor alternativo: ${escHtml(data.engine_label || (data.source === 'local_semantic_engine' ? 'Motor semántico local' : data.source || ''))} (Gemini no respondió) · 0 créditos`;
    }

    async function styleAI(improve) {
      if (busy) return null;
      const payload = stylePayload({ improve: Boolean(improve), current_style: v('psStyleOutput') });
      setBusy(true, improve ? 'Mejorando Style con Gemini…' : 'Generando Style con Gemini…');
      try {
        const data = await post('/api/prompt-studio/gemini/style', payload);
        const out = String(data.style || data.prompt || '').trim();
        if (!out) throw new Error('Respuesta vacía.');
        setV('psStyleOutput', out);
        note('psStyleEngineNote', engineNote(data, improve ? 'Style mejorado' : 'Style generado'));
        _gtoast(improve ? 'Style mejorado.' : 'Style generado.', 'ok');
        return data;
      } catch (err) {
        _gtoast('No se modificó tu Style: ' + err.message, 'err');
        return null;
      } finally { setBusy(false); }
    }

    async function improveLyrics() {
      if (busy) return null;
      const cur = v('psLyricsOutput');
      if (cur.length < 20) { _gtoast('Primero generá o pegá una letra para mejorar.', 'warn'); return null; }
      const keep = Boolean(byId('psLyricsKeepTitle') && byId('psLyricsKeepTitle').checked);
      const payload = lyricsPayload({ current_lyrics: cur, current_title: v('psLyricsTitleOutput'), keep_title: keep });
      setBusy(true, 'Mejorando letra con Gemini…');
      try {
        const data = await post('/api/prompt-studio/gemini/lyrics-improve', payload);
        const out = String(data.lyrics || '').trim();
        if (!out) throw new Error('Respuesta vacía.');
        setV('psLyricsOutput', out);
        if (data.title && !keep) setV('psLyricsTitleOutput', data.title);
        note('psLyricsEngineNote', engineNote(data, 'Letra mejorada'));
        _gtoast('Letra mejorada. Tu título se conservó si lo pediste.', 'ok');
        return data;
      } catch (err) {
        _gtoast('No se modificó tu letra: ' + err.message, 'err');
        return null;
      } finally { setBusy(false); }
    }

    async function generateBoth() {
      if (busy) return null;
      const desc = v('psLyricsDesc') || v('psStyleDesc');
      const payload = Object.assign(stylePayload({}), lyricsPayload({}), {
        description: desc,
        genre: v('psStyleGenre') || v('psLyricsGenre'),
        structure: v('psLyricsStructure'),
        additional_instructions: [v('psLyricsExtra'), v('psStyleExtra')].filter(Boolean).join('. '),
      });
      setBusy(true, 'Generando Style y Letra con Gemini…');
      try {
        const data = await post('/api/prompt-studio/gemini/both', payload);
        if (!data.lyrics || !data.style) throw new Error('Resultado incompleto.');
        setV('psLyricsOutput', data.lyrics);
        if (data.title) setV('psLyricsTitleOutput', data.title);
        setV('psStyleOutput', data.style);
        note('psLyricsEngineNote', engineNote(data, 'Letra + Style'));
        note('psStyleEngineNote', engineNote(data, 'Letra + Style'));
        _gtoast('Style y Letra generados. Revisalos y editalos antes de usarlos en Crear.', 'ok');
        return data;
      } catch (err) {
        _gtoast('No se modificó nada: ' + err.message, 'err');
        return null;
      } finally { setBusy(false); }
    }

    function init() { inject(); refreshStatus(); }
    if (document.readyState === 'loading') document.addEventListener('DOMContentLoaded', init); else init();

    return { refreshStatus, styleAI, improveLyrics, generateBoth, getStatus: () => status, isBusy: () => busy, _payloads: { stylePayload, lyricsPayload } };
  })();

  window.RodrixMultiEngine = (function () {
    let catalog = [];
    let defaultEngineId = 'udio_suno_v6';
    let selectedEngineId = 'udio_suno_v6';
    let ratingCriteria = [];
    let balances = {};
    let comparisons = [];
    let selectedCompEngines = ['udio_suno_v6', 'udio_suno_v6_mini'];
    let activeComparisonId = '';
    let loaded = false;
    let loading = false;

    const COMPAT_LABELS = {
      prompt_lyrics: 'Prompt Lyrics',
      prompt_style: 'Prompt Style',
      title: 'Título',
      bpm: 'BPM',
      key: 'Tonalidad',
      chord_progression: 'Progresión armónica',
      virtual_studio: 'Estudio Virtual',
      chord_assistant: 'Asistente de Acordes',
      style_final: 'STYLE FINAL',
      audio_reference: 'Audio de referencia',
      instrumental: 'Instrumental',
      extend_song: 'Extensión',
      mastering: 'Masterización Hi-Fi',
      duration: 'Duración',
      result_count: 'Resultados',
    };

    function getEngine(eid) {
      return catalog.find((e) => e.engine_id === eid) || catalog[0] || null;
    }

    function fmtUsdRange(minV, maxV) {
      if (minV == null && maxV == null) return 'Según plan del proveedor';
      const a = Number(minV);
      const b = Number(maxV != null ? maxV : minV);
      if (Math.abs(a - b) < 0.001) return `~$${a.toFixed(3).replace(/0$/, '')} USD`;
      return `~$${a.toFixed(3).replace(/0$/, '')} – $${b.toFixed(3).replace(/0$/, '')} USD`;
    }

    function fmtCreditsText(eng) {
      const p = eng.pricing || {};
      const n = Number(eng.results_per_request || 1);
      if (p.billing_unit === 'minute') {
        return `~${p.credits_per_minute || 900} cr/min (~$${Number(p.usd_per_minute || 0.15).toFixed(2)}/min)`;
      }
      if (p.credits_per_request != null) {
        return `${p.credits_per_request} cr/solicitud (${p.credits_per_song} cr/canción · ${n} ${n === 1 ? 'pista' : 'pistas'})`;
      }
      return `${fmtUsdRange(p.usd_per_request_min, p.usd_per_request_max)} (${n} ${n === 1 ? 'pista' : 'pistas'})`;
    }

    function getProviderBalanceText(providerId) {
      const b = balances[providerId];
      if (!b) return 'Consultando saldo...';
      if (!b.configured) return 'Sin API Key configurada';
      if (!b.supported) return 'Facturación directa (sin consulta de saldo API)';
      if (b.ok && b.credits != null) {
        return `${b.credits} créditos disponibles${b.used_credits != null ? ` (${b.used_credits} usados)` : ''}`;
      }
      return b.error ? `No disponible (${b.error})` : 'Saldo no disponible';
    }

    async function load(force = false) {
      if (loading) return;
      if (loaded && !force) {
        renderAll();
        return;
      }
      loading = true;
      try {
        const res = await apiJson('/api/engines/catalog');
        catalog = (res.engines || []).filter(e => ['udio_suno_v6', 'udio_suno_v6_mini', 'udio_suno_v6_wild', 'udio_minimax_music'].includes(e.engine_id) && e.provider_id === 'udioapi_pro');
        defaultEngineId = 'udio_suno_v6';
        ratingCriteria = res.rating_criteria || [];
        if (!catalog.some((e) => e.engine_id === selectedEngineId)) {
          selectedEngineId = defaultEngineId;
        }
        const availIds = catalog.filter((e) => e.can_generate).map((e) => e.engine_id);
        if (availIds.length >= 2) {
          selectedCompEngines = availIds.slice(0, 2);
        }
        loaded = true;
        renderAll();
        applyCompatibilityToCreateForm();
        // Consultas no bloqueantes de saldo (0 créditos) y comparaciones guardadas
        loadBalances(false);
        loadComparisons();
      } catch (err) {
        const host = byId('multiEngineHost');
        if (host) {
          host.innerHTML = `<div class="me-warn-banner danger"><i class="ph ph-warning-circle"></i> No se pudo cargar el catálogo Multi-Engine: ${escHtml(err.message)}</div>`;
        }
      } finally {
        loading = false;
      }
    }

    async function loadBalances(forceRefresh = false) {
      try {
        const res = await apiJson(`/api/engines/balance${forceRefresh ? '?refresh=true' : ''}`);
        balances = res.balances || {};
        renderHeaderBalance();
        renderInfoCard();
      } catch (_) {}
    }

    async function loadComparisons() {
      try {
        const res = await apiJson('/api/engines/comparisons');
        comparisons = res.comparisons || [];
        if (!activeComparisonId && comparisons.length) {
          activeComparisonId = comparisons[0].comparison_id;
        }
        renderComparator();
      } catch (_) {}
    }

    function renderHeaderBalance() {
      const el = byId('meLiveBalancePill');
      if (!el) return;
      const eng = getEngine(selectedEngineId);
      if (!eng) return;
      const txt = getProviderBalanceText(eng.provider_id);
      el.innerHTML = `<i class="ph ph-coins"></i> <span>${escHtml(eng.provider_name)}: ${escHtml(txt)}</span>`;
    }

    function selectEngine(eid) {
      if (!catalog.some((e) => e.engine_id === eid)) return;
      selectedEngineId = eid;
      const eng = getEngine(eid);
      // Sincronizar #modelInput si corresponde a la familia UdioAPI chirp
      const mSel = byId('modelInput');
      if (mSel && eng && eng.provider_id === 'udioapi_pro') {
        const opt = Array.from(mSel.options).find((o) => o.value === eng.model_id);
        if (opt) mSel.value = eng.model_id;
      }
      renderSelectorGrid();
      renderHeaderBalance();
      renderInfoCard();
      applyCompatibilityToCreateForm();
    }

    function syncFromLegacyModelSelect(modelVal) {
      const map = {
        'chirp-v6': 'udio_suno_v6',
        'chirp-v5': 'udio_suno_v6',
        'chirp-v5-5': 'udio_suno_v6',
        'chirp-v6-mini': 'udio_suno_v6_mini',
        'chirp-v4-5': 'udio_suno_v6_mini',
        'chirp-v4-5-plus': 'udio_suno_v6_mini',
        'chirp-v4': 'udio_suno_v6_mini',
        'chirp-v3-5': 'udio_suno_v6_mini',
        'chirp-v6-wild': 'udio_suno_v6_wild',
      };
      const target = map[String(modelVal || '').trim()];
      if (target && target !== selectedEngineId && catalog.some((e) => e.engine_id === target)) {
        selectedEngineId = target;
        renderSelectorGrid();
        renderHeaderBalance();
        renderInfoCard();
        applyCompatibilityToCreateForm();
      }
    }

    function applyCompatibilityToCreateForm() {
      const eng = getEngine(selectedEngineId);
      if (!eng) return;
      const compat = eng.compatibility || {};
      const warnings = [];

      // 1. Audio de referencia
      const audioInput = byId('audioInput');
      const refSupported = Boolean(compat.audio_reference && compat.audio_reference.supported);
      if (audioInput) {
        audioInput.disabled = !refSupported;
        if (!refSupported) {
          if (audioInput.files && audioInput.files.length > 0) {
            warnings.push(`Quitá el archivo de audio de referencia: ${eng.commercial_name} no admite Upload & Cover.`);
          }
        }
      }

      // 2. Instrumental / Letra
      const instrChk = byId('instrumental');
      const lyrInput = byId('lyricsInput');
      const instrMode = compat.instrumental ? compat.instrumental.mode : 'native';
      const lyrMode = compat.prompt_lyrics ? compat.prompt_lyrics.mode : 'native';
      if (instrChk) {
        if (instrMode === 'forced_only') {
          instrChk.checked = true;
          instrChk.disabled = true;
          warnings.push(`${eng.commercial_name} genera únicamente música instrumental (~32,8 s en WAV 48 kHz).`);
        } else if (instrMode === 'unsupported') {
          instrChk.checked = false;
          instrChk.disabled = true;
          warnings.push(`${eng.commercial_name} exige letra (10–3.000 caracteres) y no admite modo instrumental puro.`);
        } else {
          instrChk.disabled = false;
        }
      }
      if (lyrInput) {
        const maxC = (compat.prompt_lyrics && compat.prompt_lyrics.max_chars) || 5000;
        if (maxC > 0) lyrInput.maxLength = maxC;
        lyrInput.disabled = (lyrMode === 'unsupported');
      }

      // 3. Botón principal de generación (NUNCA permitir generar con motor sin configurar)
      const submitBtn = byId('submitBtn');
      const submitText = byId('submitBtnText');
      if (submitBtn && submitText) {
        if (!eng.can_generate) {
          submitBtn.disabled = true;
          submitBtn.dataset.meBlocked = '1';
          submitText.textContent = `${eng.commercial_name} — ${eng.status_label}`;
        } else {
          if (submitBtn.dataset.meBlocked === '1') {
            submitBtn.disabled = false;
            delete submitBtn.dataset.meBlocked;
          }
          const cr = eng.pricing && eng.pricing.credits_per_request != null
            ? `${eng.pricing.credits_per_request} cr`
            : fmtUsdRange(eng.pricing && eng.pricing.usd_per_request_min, eng.pricing && eng.pricing.usd_per_request_max);
          submitText.textContent = `Generar con ${eng.commercial_name} (${cr})`;
        }
      }

      const warnEl = byId('meCompatAlertBox');
      if (warnEl) {
        if (!eng.can_generate) {
          warnEl.innerHTML = `<div class="me-warn-banner danger"><i class="ph ph-lock-key"></i><div><strong>${escHtml(eng.commercial_name)} (${escHtml(eng.status_label)}):</strong> ${escHtml((eng.availability && eng.availability.reason) || 'Motor no configurado.')} Seleccioná un motor <strong>Disponible</strong> para generar.</div></div>`;
        } else if (warnings.length) {
          warnEl.innerHTML = `<div class="me-warn-banner"><i class="ph ph-info"></i><div>${warnings.map((w) => escHtml(w)).join('<br>')}</div></div>`;
        } else {
          warnEl.innerHTML = '';
        }
      }
    }

    function renderSelectorGrid() {
      const grid = byId('meSelectorGrid');
      if (!grid) return;
      const cost = (e) => {
        const p = e.pricing || {};
        if (p.billing_unit === 'minute' && p.credits_per_minute != null) return `~${p.credits_per_minute} cr/min`;
        return p.credits_per_request != null ? `${p.credits_per_request} cr / solicitud` : fmtUsdRange(p.usd_per_request_min, p.usd_per_request_max);
      };
      let select = byId('meCompactSelect');
      if (!select) {
        grid.innerHTML = `<select id="meCompactSelect" aria-label="Motor de inteligencia musical"></select><div id="meCompactStatus" aria-live="polite"></div>`;
        select = byId('meCompactSelect');
        select.addEventListener('change', () => window.RodrixMultiEngine.selectEngine(select.value));
      }
      select.innerHTML = catalog.map(e => `<option value="${escHtml(e.engine_id)}">${escHtml(e.commercial_name)} · ${escHtml(cost(e))}${e.can_generate ? '' : ' · '+escHtml(e.status_label)}</option>`).join('');
      select.value = selectedEngineId;
      select.disabled = !catalog.length;
      const e = getEngine(selectedEngineId);
      const status = byId('meCompactStatus');
      status.innerHTML = e ? `<span class="me-compact-state ${e.can_generate ? 'ready' : 'blocked'}"><span class="me-status-dot ${escHtml(e.status)}"></span>${escHtml(e.status_label)}</span><span>${escHtml(cost(e))}</span>` : 'Catálogo no disponible';
    }

    function renderInfoCard() {
      const card = byId('meInfoCard');
      if (!card) return;
      const e = getEngine(selectedEngineId);
      if (!e) return;
      const p = e.pricing || {};
      const compat = e.compatibility || {};
      const nRes = Number(e.results_per_request || 1);
      const crReq = p.credits_per_request != null
        ? (p.billing_unit === 'minute' ? `~${p.credits_per_minute || 900} cr/min` : `${p.credits_per_request} créditos`)
        : 'Facturación directa USD';
      const crSong = p.credits_per_song != null
        ? (p.billing_unit === 'minute' ? `~${p.credits_per_request} cr (3 min)` : `${p.credits_per_song} cr / canción`)
        : fmtUsdRange(p.usd_per_song_min, p.usd_per_song_max);

      const compatPills = Object.keys(COMPAT_LABELS).map((k) => {
        const c = compat[k];
        if (!c) return '';
        const cls = !c.supported ? 'no' : (c.mode === 'descriptive_only' ? 'desc' : 'ok');
        const ic = !c.supported ? '✕' : (c.mode === 'descriptive_only' ? '≈' : '✓');
        return `<span class="me-compat-pill ${cls}" title="${escHtml(c.note || '')}">${ic} ${escHtml(COMPAT_LABELS[k])}</span>`;
      }).join('');

      card.innerHTML = `
        <div class="me-info-head">
          <div class="me-info-title-row">
            <div class="me-info-icon" style="color:${escHtml(e.accent_color || '#818CF8')}"><i class="ph ${escHtml(e.icon || 'ph-sparkle')}"></i></div>
            <div>
              <div style="font-size:14.5px;font-weight:800;color:#F8FAFC;display:flex;align-items:center;gap:8px;flex-wrap:wrap">
                ${escHtml(e.commercial_name)}
                <span style="font-size:11px;font-weight:600;color:#94A3B8">v: ${escHtml(e.version)} · ${escHtml(e.provider_name)}</span>
                ${e.is_default ? '<span class="st-pill emerald" style="font-size:10px">Motor actual por defecto</span>' : ''}
              </div>
              <div class="me-info-desc" style="margin-top:3px">${escHtml(e.description)}</div>
            </div>
          </div>
          <span class="me-status-pill ${escHtml(e.status)}"><span class="me-status-dot ${escHtml(e.status)}"></span> ${escHtml(e.status_label)}</span>
        </div>

        <div class="me-excels-box">
          <div class="me-excels-title">SE DESTACA EN</div>
          <ul class="me-excels-list">
            ${(e.excels_at || []).map((item) => `<li><i class="ph ph-check-circle"></i><span>${escHtml(item)}</span></li>`).join('')}
          </ul>
        </div>

        <div class="me-genre-row">
          <span style="font-size:10.5px;font-weight:700;color:#94A3B8;text-transform:uppercase;margin-right:4px">Géneros sugeridos:</span>
          ${(e.suggested_genres || []).map((g) => `<span class="me-genre-chip">${escHtml(g)}</span>`).join('')}
        </div>

        <div class="me-cost-strip" id="mePreGenCostBox">
          <div class="me-cost-item">
            <span class="me-cost-k">Motor / Modelo</span>
            <span class="me-cost-v">${escHtml(e.commercial_name)}</span>
            <span class="me-cost-s">${escHtml(e.model_id)} · ${escHtml(e.provider_name)}</span>
          </div>
          <div class="me-cost-item">
            <span class="me-cost-k">Costo por solicitud</span>
            <span class="me-cost-v">${escHtml(crReq)}</span>
            <span class="me-cost-s">${escHtml(fmtUsdRange(p.usd_per_request_min, p.usd_per_request_max))}</span>
          </div>
          <div class="me-cost-item">
            <span class="me-cost-k">Costo por canción (${nRes} ${nRes === 1 ? 'resultado' : 'resultados'})</span>
            <span class="me-cost-v">${escHtml(crSong)}</span>
            <span class="me-cost-s">${escHtml(e.supports_direct_wav ? 'WAV nativo disponible' : (e.supports_provider_wav_addon ? 'WAV adicional opcional' : 'Salida MP3'))}</span>
          </div>
          <div class="me-cost-item">
            <span class="me-cost-k">Saldo disponible</span>
            <span class="me-cost-v" style="font-size:11.5px">${escHtml(getProviderBalanceText(e.provider_id))}</span>
            <span class="me-cost-s">${escHtml(e.duration_label)}</span>
          </div>
        </div>

        <details class="me-details">
          <summary><i class="ph ph-sliders"></i> Detalles técnicos, formatos, tarifas WAV y compatibilidad de herramientas (15 parámetros)</summary>
          <div class="me-details-body">
            <div class="me-meta-grid">
              <div class="me-meta-box"><strong>Calidad vocal</strong>${escHtml(e.vocal_quality)}</div>
              <div class="me-meta-box"><strong>Características instrumentales</strong>${escHtml(e.instrumental_traits)}</div>
              <div class="me-meta-box"><strong>Capacidades de composición</strong>${escHtml(e.composition_capabilities)}</div>
              <div class="me-meta-box"><strong>Formatos de audio</strong>${escHtml((e.audio_formats || []).join(' · '))}</div>
              <div class="me-meta-box"><strong>Duración admitida</strong>${escHtml(e.duration_label)}</div>
              <div class="me-meta-box"><strong>Letra / Audio de referencia</strong>Letra personalizada: ${e.supports_custom_lyrics ? 'Sí' : 'No'} · Audio referencia: ${e.supports_audio_reference ? 'Sí' : 'No'}</div>
            </div>
            <div style="font-size:11px;color:#94A3B8;line-height:1.45">
              <strong>Nota de tarifas y WAV:</strong> ${escHtml(p.usd_note || '')} ${escHtml(p.wav_addon_note || '')}
            </div>
            <div>
              <div style="font-size:10.5px;font-weight:700;text-transform:uppercase;color:#94A3B8;margin-bottom:5px">
                Compatibilidad de parámetros (✓ nativo · ≈ descriptivo sin garantía exacta · ✕ no admitido)
              </div>
              <div class="me-compat-grid">${compatPills}</div>
            </div>
          </div>
        </details>
      `;
    }

    function toggleCompEngine(eid, checked) {
      if (checked) {
        if (!selectedCompEngines.includes(eid)) selectedCompEngines.push(eid);
      } else {
        selectedCompEngines = selectedCompEngines.filter((x) => x !== eid);
      }
      renderComparator();
    }

    function renderComparator() {
      const host = byId('multiEngineComparatorHost');
      if (!host) return;
      const wasOpen = Boolean(byId('engineComparatorDetails') && byId('engineComparatorDetails').open);

      // Calcular costo total combinado antes de iniciar
      let totalCr = 0;
      let totalMin = 0;
      let totalMax = 0;
      let totalSongs = 0;
      const selObjs = selectedCompEngines.map((id) => getEngine(id)).filter(Boolean);
      selObjs.forEach((e) => {
        const p = e.pricing || {};
        if (e.provider_id === 'udioapi_pro' && p.credits_per_request != null) totalCr += Number(p.credits_per_request);
        if (p.usd_per_request_min != null) totalMin += Number(p.usd_per_request_min);
        if (p.usd_per_request_max != null) totalMax += Number(p.usd_per_request_max);
        totalSongs += Number(e.results_per_request || 1);
      });
      const allAvail = selObjs.length >= 2 && selObjs.every((e) => e.can_generate);

      const activeComp = comparisons.find((c) => c.comparison_id === activeComparisonId) || comparisons[0] || null;

      host.innerHTML = `
        <details class="adv" id="engineComparatorDetails" style="margin-top:8px" ${wasOpen ? 'open' : ''}>
          <summary><i class="ph ph-scales"></i> Comparar motores (A/B multimotor · sin inicio automático)</summary>
          <div class="adv-body">
            <div class="me-comp-panel">
              <div style="font-size:12px;color:#CBD5E1;line-height:1.45">
                Seleccioná <strong>2 o más motores</strong> para evaluar con las mismas instrucciones musicales.
                El costo total se calcula antes de confirmar y <strong>nunca se inicia ninguna generación automáticamente</strong>.
              </div>
              <div class="me-comp-checks">
                ${catalog.map((e) => {
                  const chk = selectedCompEngines.includes(e.engine_id);
                  const cr = e.pricing && e.pricing.credits_per_request != null ? `${e.pricing.credits_per_request} cr` : fmtUsdRange(e.pricing && e.pricing.usd_per_request_min, e.pricing && e.pricing.usd_per_request_max);
                  return `
                    <label class="me-comp-chk-card ${e.can_generate ? '' : 'disabled'}">
                      <input type="checkbox" ${chk ? 'checked' : ''} ${e.can_generate ? '' : 'disabled'}
                             onchange="window.RodrixMultiEngine.toggleCompEngine('${escHtml(e.engine_id)}', this.checked)">
                      <span style="flex:1;min-width:0">
                        <strong style="display:block;color:#F8FAFC">${escHtml(e.commercial_name)}</strong>
                        <span style="font-size:10px;color:${e.can_generate ? '#6EE7B7' : '#FCD34D'}">${escHtml(e.status_label)} · ${escHtml(cr)}</span>
                      </span>
                    </label>
                  `;
                }).join('')}
              </div>

              <div class="me-cost-strip" id="meComparatorTotalCost">
                <div class="me-cost-item">
                  <span class="me-cost-k">Motores seleccionados</span>
                  <span class="me-cost-v">${selObjs.length} motores</span>
                  <span class="me-cost-s">${selObjs.map((x) => escHtml(x.commercial_name)).join(' vs ') || 'Elegí al menos 2'}</span>
                </div>
                <div class="me-cost-item">
                  <span class="me-cost-k">Créditos UdioAPI estimados</span>
                  <span class="me-cost-v">${totalCr} créditos</span>
                  <span class="me-cost-s">${totalSongs} pistas esperadas en total</span>
                </div>
                <div class="me-cost-item">
                  <span class="me-cost-k">Costo USD orientativo total</span>
                  <span class="me-cost-v">${fmtUsdRange(totalMin, totalMax)}</span>
                  <span class="me-cost-s">Sin gastos ocultos ni fallback automático</span>
                </div>
              </div>

              <div style="display:flex;gap:8px;flex-wrap:wrap">
                <button type="button" class="btn-sec" id="meCompDraftBtn" style="padding:8px 13px;font-size:12px"
                        ${selObjs.length < 2 ? 'disabled' : ''}
                        onclick="window.RodrixMultiEngine.createComparison(false)">
                  <i class="ph ph-table"></i> Crear hoja de comparación (0 créditos)
                </button>
                <button type="button" class="btn-main" id="meCompLaunchBtn" style="padding:8px 14px;font-size:12px;flex:0 1 auto"
                        ${!allAvail ? 'disabled' : ''}
                        onclick="window.RodrixMultiEngine.createComparison(true)">
                  <i class="ph ph-play-circle"></i> Confirmar costo y generar comparación
                </button>
              </div>

              ${comparisons.length ? `
                <div style="border-top:1px solid rgba(148,163,184,0.16);padding-top:10px">
                  <div style="display:flex;align-items:center;justify-content:space-between;gap:8px;flex-wrap:wrap;margin-bottom:8px">
                    <strong style="font-size:12px;color:#E0E7FF">Comparaciones guardadas (${comparisons.length})</strong>
                    <select id="meCompSelect" style="width:auto;min-width:220px;padding:5px 8px;font-size:11.5px" onchange="window.RodrixMultiEngine.selectComparison(this.value)">
                      ${comparisons.map((c) => `<option value="${escHtml(c.comparison_id)}" ${activeComp && c.comparison_id === activeComp.comparison_id ? 'selected' : ''}>${escHtml(c.title)} (${(c.engine_ids || []).length} motores)</option>`).join('')}
                    </select>
                  </div>
                  ${activeComp ? renderComparisonDetailHtml(activeComp) : ''}
                </div>
              ` : ''}
            </div>
          </div>
        </details>
      `;
    }

    function renderComparisonDetailHtml(comp) {
      const entries = comp.entries || [];
      const ratingsByEng = {};
      (comp.ratings || []).forEach((r) => { ratingsByEng[r.engine_id] = r; });

      return `
        <div class="me-comp-table-wrap">
          <table class="me-comp-table">
            <thead>
              <tr>
                <th>Motor / Modelo</th>
                <th>Estado</th>
                <th>Tiempo</th>
                <th>Costo</th>
                <th>Duración</th>
                <th>Formato / Codec</th>
                <th>Sample Rate / Bitrate</th>
                <th>LUFS / True Peak</th>
                <th>Calidad</th>
              </tr>
            </thead>
            <tbody>
              ${entries.map((e) => {
                const tech = e.technical || {};
                const lufsTxt = tech.lufs != null ? `${tech.lufs} LUFS` : '—';
                const tpTxt = tech.true_peak_dbtp != null ? `${tech.true_peak_dbtp} dBTP` : '—';
                return `
                  <tr>
                    <td><strong>${escHtml(e.commercial_name)}</strong><div style="font-size:10px;color:#94A3B8">${escHtml(e.model_reported || e.model_id)}</div></td>
                    <td>${escHtml(e.status || 'draft')}</td>
                    <td>${e.generation_time_sec != null ? `${e.generation_time_sec}s` : '—'}</td>
                    <td>${e.credits_consumed != null ? `${e.credits_consumed} cr` : (e.credits_estimated != null ? `${e.credits_estimated} cr est.` : '—')}</td>
                    <td>${tech.duration_sec ? fmtDur(tech.duration_sec) : '—'}</td>
                    <td>${escHtml((tech.format || '—').toUpperCase())} ${tech.codec ? `/ ${escHtml(tech.codec)}` : ''}</td>
                    <td>${tech.sample_rate ? `${tech.sample_rate} Hz` : '—'} ${tech.bitrate_kbps ? `/ ${tech.bitrate_kbps} kbps` : ''}</td>
                    <td>${lufsTxt} / ${tpTxt}</td>
                    <td>${escHtml(tech.provenance_label || 'Sin pista vinculada')}</td>
                  </tr>
                `;
              }).join('')}
            </tbody>
          </table>
        </div>

        <div style="margin-top:10px">
          <div style="font-size:11px;font-weight:700;color:#A5B4FC;margin-bottom:6px">
            Evaluación subjetiva personal (1 a 5 estrellas · sin puntajes automáticos ficticios)
          </div>
          <div style="display:grid;grid-template-columns:repeat(auto-fit,minmax(260px,1fr));gap:10px">
            ${entries.map((e) => {
              const rat = ratingsByEng[e.engine_id] || { scores: {}, notes: '' };
              const sc = rat.scores || {};
              return `
                <div class="me-meta-box" style="padding:10px 12px">
                  <div style="display:flex;justify-content:space-between;align-items:center;margin-bottom:6px">
                    <strong style="font-size:12px;color:#F8FAFC;text-transform:none">${escHtml(e.commercial_name)}</strong>
                    ${e.track_id ? `<button type="button" class="btn-sec" style="padding:3px 8px;font-size:10.5px" onclick="window.RodrixStudioNav.playTrackById('${escHtml(e.track_id)}')"><i class="ph ph-play"></i> Escuchar</button>` : ''}
                  </div>
                  ${ratingCriteria.map((cr) => {
                    const curVal = Number(sc[cr.key] || 0);
                    return `
                      <div style="display:flex;justify-content:space-between;align-items:center;gap:6px;padding:2px 0;font-size:11px">
                        <span>${escHtml(cr.label)}</span>
                        <span class="me-stars-row">
                          ${[1, 2, 3, 4, 5].map((st) => `
                            <button type="button" class="me-star-btn ${curVal >= st ? 'on' : ''}"
                                    aria-label="${escHtml(cr.label)} ${st} estrellas"
                                    onclick="window.RodrixMultiEngine.rateCriterion('${escHtml(comp.comparison_id)}','${escHtml(e.engine_id)}','${escHtml(e.track_id || '')}','${escHtml(cr.key)}',${st})">★</button>
                          `).join('')}
                        </span>
                      </div>
                    `;
                  }).join('')}
                </div>
              `;
            }).join('')}
          </div>
        </div>
      `;
    }

    async function createComparison(launchTasks) {
      if (selectedCompEngines.length < 2) {
        toast('Seleccioná al menos 2 motores para comparar.', 'warn');
        return;
      }
      const title = ((byId('titleInput') && byId('titleInput').value) || 'Comparación Multi-Engine').trim();
      const style = ((byId('styleInput') && byId('styleInput').value) || '').trim();
      const lyrics = ((byId('lyricsInput') && byId('lyricsInput').value) || '').trim();
      const isInstr = Boolean(byId('instrumental') && byId('instrumental').checked);

      if (launchTasks) {
        const estRes = await apiJson('/api/engines/estimate', {
          method: 'POST',
          body: JSON.stringify({
            engine_ids: selectedCompEngines,
            is_instrumental: isInstr,
            lyrics,
            style,
          }),
        });
        const est = estRes.estimate || {};
        const msg = `¿Confirmás iniciar generación en ${est.engine_count} motores?\n\n` +
          `• Créditos UdioAPI estimados: ${est.total_udio_credits || 0}\n` +
          `• Costo USD orientativo: ${fmtUsdRange(est.total_usd_min, est.total_usd_max)}\n` +
          `• Pistas resultantes estimadas: ${est.total_expected_songs || 0}`;
        if (!window.confirm(msg)) return;
      }

      try {
        const res = await apiJson('/api/engines/comparisons', {
          method: 'POST',
          body: JSON.stringify({
            title,
            style,
            lyrics,
            is_instrumental: isInstr,
            engine_ids: selectedCompEngines,
            launch_tasks: Boolean(launchTasks),
            confirm_total_cost: Boolean(launchTasks),
          }),
        });
        if (res.comparison) {
          activeComparisonId = res.comparison.comparison_id;
          await loadComparisons();
          toast(launchTasks ? 'Comparación multimotor iniciada.' : 'Hoja de comparación creada (0 créditos).', 'ok');
        }
      } catch (err) {
        toast('Error en comparador: ' + err.message, 'err');
      }
    }

    function selectComparison(cid) {
      activeComparisonId = cid;
      renderComparator();
    }

    async function rateCriterion(comparisonId, engineId, trackId, criterionKey, stars) {
      const comp = comparisons.find((c) => c.comparison_id === comparisonId);
      const existing = comp && (comp.ratings || []).find((r) => r.engine_id === engineId);
      const nextScores = Object.assign({}, (existing && existing.scores) || {});
      nextScores[criterionKey] = stars;
      try {
        const res = await apiJson(`/api/engines/comparisons/${encodeURIComponent(comparisonId)}/ratings`, {
          method: 'POST',
          body: JSON.stringify({
            engine_id: engineId,
            track_id: trackId || '',
            scores: nextScores,
            notes: (existing && existing.notes) || '',
          }),
        });
        if (res.comparison) {
          const idx = comparisons.findIndex((c) => c.comparison_id === comparisonId);
          if (idx >= 0) comparisons[idx] = res.comparison;
          renderComparator();
          toast(`Valoración guardada (${stars}/5 ★).`, 'ok');
        }
      } catch (err) {
        toast('No se pudo guardar valoración: ' + err.message, 'err');
      }
    }

    function renderAll() {
      const host = byId('multiEngineHost');
      if (!host) return;
      if (!host.querySelector('#meSelectorGrid')) {
        host.innerHTML = `
          <div class="me-shell">
            <div class="me-header">
              <div class="me-header-title">
                <i class="ph ph-cpu" style="color:#818CF8;font-size:17px"></i>
                <span>Motor de Inteligencia Musical</span>
              </div>
              <div class="me-header-actions">
                <span class="me-balance-pill" id="meLiveBalancePill"><i class="ph ph-coins"></i> Consultando saldo...</span>
                <button type="button" class="btn-sec" style="padding:4px 9px;font-size:11px;border-radius:7px" onclick="window.RodrixMultiEngine.loadBalances(true)" title="Actualizar saldo (0 créditos)">
                  <i class="ph ph-arrows-clockwise"></i> Saldo
                </button>
              </div>
            </div>
            <div class="me-selector-grid" id="meSelectorGrid"></div>
            <div id="meCompatAlertBox"></div>
            <details class="me-compact-details" id="meCompactDetails">
              <summary>Información del motor</summary>
              <div class="me-info-card" id="meInfoCard"></div>
            </details>
          </div>
        `;
      }
      renderSelectorGrid();
      renderHeaderBalance();
      renderInfoCard();
      renderComparator();
    }

    function getSelectedEngineId() {
      return selectedEngineId || defaultEngineId;
    }

    function getSelectedEngine() {
      return getEngine(selectedEngineId);
    }

    function appendToFormData(fd) {
      const eng = getSelectedEngine();
      if (fd && eng) {
        fd.set('engine_id', eng.engine_id);
        if (eng.model_id) fd.set('model', eng.model_id);
      }
    }

    return {
      load,
      loadBalances,
      loadComparisons,
      selectEngine,
      syncFromLegacyModelSelect,
      applyCompatibilityToCreateForm,
      toggleCompEngine,
      createComparison,
      selectComparison,
      rateCriterion,
      getSelectedEngineId,
      getSelectedEngine,
      appendToFormData,
    };
  })();
})();
