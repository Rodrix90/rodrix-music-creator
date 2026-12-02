# -*- coding: utf-8 -*-
"""
RODRIX MUSIC EXPERIENCE — HOTFIX FAVORITOS 2.1.1 — SUITE DE REGRESIÓN (20 ESCENARIOS)
Valida de punta a punta (con 0 llamadas a UdioAPI / 0 créditos consumidos):
 1. Agregar canción a Favoritos usando el MUSIC_EXPERIENCE_STORE real de app.py (_get_db_path, sin mock de store).
 2. Mantener favorito marcado tras 5 segundos (+ polling/ticks de reproducción).
 3. Mantener favorito marcado tras 30 segundos.
 4. Mantener favorito marcado tras 120 segundos.
 5. Quitar favorito mediante acción explícita (POST idempotente y PUT /api/music-experience/favorites/{id}).
 6. Recargar la página (nueva instancia frontend leyendo /api/music-experience/state).
 7. Cambiar de canción sin perder favoritos.
 8. Cambiar de sección (Todas -> Favoritos -> Listas -> Historial -> Todas).
 9. Sincronización universal de corazones en todas las vistas (.track .fav-btn, wsFavBtn, gplayerFavBtn, gplayerExpFavBtn).
10. Solicitudes duplicadas (reintentos POST idempotentes + doble clic rápido <220ms en frontend).
11. Respuestas HTTP fuera de orden (revisión menor o recordHistory lento llegando después de marcar favorito).
12. Errores de conexión / HTTP 500 (reversión controlada al estado previo y recuperación posterior).
13. Sincronización durable hacia Google Drive (snapshot v2 con favorites_updated_at).
14. Recuperación de respaldo desactualizado de Google Drive (no borra favoritos recientes ni resucita eliminados).
15. Persistencia tras reinicio completo del backend (nuevo MusicExperienceStore sobre SQLite y rehidratación desde nube).
16. Aislamiento estricto entre usuarios (403 sobre pistas ajenas, 401 sin sesión).
17. Eliminación durable de favoritos (no reaparece tras merge con backup antiguo ni tras reinicio).
18. Compatibilidad con AndroidMediaBridge (eventos _onNativeState continuos nunca alteran favoritos).
19. Marcar/quitar favoritos no interrumpe la reproducción en curso.
20. Marcar/quitar favoritos no altera cola, posición ni temporizador de apagado.
"""

import asyncio
import json
import os
import re
import subprocess
import tempfile
import time
import unittest
from unittest.mock import AsyncMock, patch

from fastapi.testclient import TestClient

import app as rodrix_app
import music_experience

BASE_DIR = os.path.abspath(os.path.join(os.path.dirname(__file__), ".."))
INDEX_HTML_PATH = os.path.join(BASE_DIR, "index.html")


def _extract_iife_js(html: str, global_name: str) -> str:
    m = re.search(
        rf"(window\.{re.escape(global_name)}\s*=\s*\(function\(\)\s*\{{[\s\S]*?\}}\)\(\);)",
        html,
    )
    if not m:
        raise AssertionError(f"No se encontró window.{global_name} en index.html")
    return m.group(1)


class TestFavoritesBackendAndPersistence(unittest.TestCase):
    """Pruebas de regresión usando el MUSIC_EXPERIENCE_STORE REAL instanciado en app.py."""

    def setUp(self):
        self.tmpdir = tempfile.TemporaryDirectory()
        self.db_path = os.path.join(self.tmpdir.name, "rodrix_fav_regression.db")
        self.json_path = os.path.join(self.tmpdir.name, "mx_fav_regression.json")

        self._prev_db_env = os.environ.get("RODRIX_DB_PATH")
        os.environ["RODRIX_DB_PATH"] = self.db_path

        # Preservar el STORE real de app.py (que usa _get_db_path) y solo redirigir json_file_path al tmpdir
        self.real_store = rodrix_app.MUSIC_EXPERIENCE_STORE
        self.assertIsNotNone(self.real_store, "MUSIC_EXPERIENCE_STORE debe existir en app.py")
        self._prev_json_path = self.real_store._json_file_path
        self.real_store._json_file_path = self.json_path

        self.fake_library = [
            {"id": "trk_fav_1", "title": "Sublime Gracia", "duration": 210.0, "owner_email": "alice@example.com", "image_url": "https://cdn.example.com/1.jpg"},
            {"id": "trk_fav_2", "title": "Castillo Fuerte", "duration": 195.0, "owner_email": "alice@example.com", "image_url": "https://cdn.example.com/2.jpg"},
            {"id": "trk_priv_bob", "title": "Privada de Bob", "duration": 180.0, "owner_email": "bob@example.com", "image_url": ""},
        ]
        self.active_user = "alice@example.com"
        self.drive_sync_calls = []

        self.p_lib = patch.object(rodrix_app, "load_library", side_effect=lambda: list(self.fake_library))
        self.p_sync = patch.object(
            rodrix_app,
            "_schedule_music_experience_drive_sync",
            side_effect=lambda force=False, reason="update": self.drive_sync_calls.append((force, reason)),
        )
        self.p_lib.start()
        self.p_sync.start()

        rodrix_app.app.dependency_overrides[rodrix_app.get_current_user] = lambda: self.active_user
        self.client = TestClient(rodrix_app.app)

    def tearDown(self):
        rodrix_app.app.dependency_overrides.clear()
        self.p_lib.stop()
        self.p_sync.stop()
        self.real_store._json_file_path = self._prev_json_path
        if self._prev_db_env is None:
            os.environ.pop("RODRIX_DB_PATH", None)
        else:
            os.environ["RODRIX_DB_PATH"] = self._prev_db_env
        self.tmpdir.cleanup()

    def test_01_real_app_store_add_favorite_and_health_store_ready(self):
        # Regresión directa del bug 2.1.0 (NameError: SQLITE_DB_PATH): usa el store real sin parchearlo
        resolved_db = self.real_store._get_db_path()
        self.assertEqual(resolved_db, self.db_path)

        r = self.client.post(
            "/api/music-experience/favorites/toggle",
            json={"track_id": "trk_fav_1", "is_favorite": True},
        )
        self.assertEqual(r.status_code, 200)
        body = r.json()
        self.assertTrue(body["is_favorite"])
        self.assertEqual(body["state"]["favorites"], ["trk_fav_1"])
        self.assertGreaterEqual(body["state"]["revision"], 1)
        self.assertGreater(body["state"]["favorites_updated_at"], 0)
        self.assertIn("no-store", r.headers.get("cache-control", "").lower())
        # Confirmar que programa respaldo durable en Drive (force=True con debounce 3s)
        self.assertEqual(self.drive_sync_calls[-1], (True, "favorites"))

        # Confirmar /api/health expone store_ready=True
        h = self.client.get("/api/health").json()
        self.assertTrue(h["music_experience"]["store_ready"])

    def test_02_03_04_favorite_persists_at_5s_30s_120s_with_playback_and_history_activity(self):
        base_t = time.time()
        with patch("music_experience.time.time", return_value=base_t):
            r = self.client.post(
                "/api/music-experience/favorites/toggle",
                json={"track_id": "trk_fav_1", "is_favorite": True},
            )
            self.assertEqual(r.status_code, 200)
            self.assertEqual(r.json()["state"]["favorites"], ["trk_fav_1"])

        # Simular actividad continua a los +5s, +30s y +120s (playback_state, history, state polling)
        for elapsed in (5.0, 30.0, 120.0):
            with patch("music_experience.time.time", return_value=base_t + elapsed):
                r_ps = self.client.put(
                    "/api/music-experience/playback-state",
                    json={"track_id": "trk_fav_1", "position_sec": elapsed, "queue_ids": ["trk_fav_1", "trk_fav_2"]},
                )
                self.assertEqual(r_ps.status_code, 200)
                r_hist = self.client.post(
                    "/api/music-experience/history",
                    json={"track_id": "trk_fav_2", "position_sec": elapsed / 2},
                )
                self.assertEqual(r_hist.status_code, 200)
                self.assertEqual(r_hist.json()["state"]["favorites"], ["trk_fav_1"])

                r_state = self.client.get("/api/music-experience/state")
                self.assertEqual(r_state.status_code, 200)
                self.assertEqual(r_state.json()["state"]["favorites"], ["trk_fav_1"])

    def test_05_explicit_removal_and_put_idempotent_endpoint(self):
        # Agregar vía PUT idempotente
        r_add = self.client.put("/api/music-experience/favorites/trk_fav_1", json={"is_favorite": True})
        self.assertEqual(r_add.status_code, 200)
        self.assertTrue(r_add.json()["is_favorite"])
        self.assertEqual(r_add.json()["state"]["favorites"], ["trk_fav_1"])

        # Quitar explícitamente vía POST con is_favorite=False
        r_rem = self.client.post(
            "/api/music-experience/favorites/toggle",
            json={"track_id": "trk_fav_1", "is_favorite": False},
        )
        self.assertEqual(r_rem.status_code, 200)
        self.assertFalse(r_rem.json()["is_favorite"])
        self.assertEqual(r_rem.json()["state"]["favorites"], [])

        # Repetir eliminación explícita sigue dejando vacío
        r_rem2 = self.client.put("/api/music-experience/favorites/trk_fav_1", json={"is_favorite": False})
        self.assertEqual(r_rem2.status_code, 200)
        self.assertFalse(r_rem2.json()["is_favorite"])
        self.assertEqual(r_rem2.json()["state"]["favorites"], [])

    def test_10_duplicate_idempotent_requests_never_flip_favorite_off(self):
        # 5 solicitudes duplicadas con is_favorite=True deben dejar la canción SIEMPRE en Favoritos
        for _ in range(5):
            r = self.client.post(
                "/api/music-experience/favorites/toggle",
                json={"track_id": "trk_fav_1", "is_favorite": True},
            )
            self.assertEqual(r.status_code, 200)
            self.assertTrue(r.json()["is_favorite"])
            self.assertEqual(r.json()["state"]["favorites"], ["trk_fav_1"])

        # Confirmar también que sin is_favorite (cliente legacy) conserva toggle compatible
        r_legacy_off = self.client.post("/api/music-experience/favorites/toggle", json={"track_id": "trk_fav_1"})
        self.assertEqual(r_legacy_off.status_code, 200)
        self.assertFalse(r_legacy_off.json()["is_favorite"])
        self.assertEqual(r_legacy_off.json()["state"]["favorites"], [])

    def test_13_14_15_17_drive_sync_stale_backup_restart_and_durable_removal(self):
        t0 = 10000.0
        # 1. Usuario agrega trk_fav_1 en t0+100
        with patch("music_experience.time.time", return_value=t0 + 100):
            r_add = self.client.post(
                "/api/music-experience/favorites/toggle",
                json={"track_id": "trk_fav_1", "is_favorite": True},
            )
            self.assertEqual(r_add.status_code, 200)

        # 2. Simular sincronización hacia Google Drive (capturar JSON subido)
        uploaded = {}

        async def fake_upload(filename, content_bytes, mime_type, folder_id):
            uploaded["filename"] = filename
            uploaded["payload"] = json.loads(content_bytes.decode("utf-8"))
            return "drv_mx_file_123"

        orig_disable = os.environ.pop("RODRIX_DISABLE_GDRIVE_NETWORK", None)
        orig_last_ts = rodrix_app._LAST_MUSIC_EXP_DRIVE_SYNC_TS
        orig_hydrated = rodrix_app._MUSIC_EXP_CLOUD_HYDRATED
        try:
            rodrix_app._LAST_MUSIC_EXP_DRIVE_SYNC_TS = 0.0
            rodrix_app._MUSIC_EXP_CLOUD_HYDRATED = True
            with patch.object(rodrix_app, "gdrive_get_access_token", new=AsyncMock(return_value="mock_tok")), \
                 patch.object(rodrix_app, "gdrive_upload_or_update", side_effect=fake_upload):
                synced = asyncio.run(rodrix_app.gdrive_sync_music_experience_to_cloud(force=True))
            self.assertTrue(synced)
            self.assertEqual(uploaded["filename"], music_experience.MUSIC_EXPERIENCE_FILE)
            self.assertEqual(uploaded["payload"]["alice@example.com"]["favorites"], ["trk_fav_1"])
        finally:
            rodrix_app._LAST_MUSIC_EXP_DRIVE_SYNC_TS = orig_last_ts
            rodrix_app._MUSIC_EXP_CLOUD_HYDRATED = orig_hydrated
            if orig_disable is not None:
                os.environ["RODRIX_DISABLE_GDRIVE_NETWORK"] = orig_disable

        # 3. Simular recuperación de un respaldo DESACTUALIZADO de Google Drive (t0 + 10 con favorites=[])
        stale_cloud_snapshot = {
            "alice@example.com": {
                "version": 2,
                "revision": 1,
                "owner_email": "alice@example.com",
                "updated_at": t0 + 10,
                "favorites_updated_at": t0 + 10,
                "favorites": [],
                "playlists": [],
                "history": [],
                "playback_state": {},
            }
        }
        self.real_store.merge_cloud_snapshot(stale_cloud_snapshot)
        st_after_stale = self.real_store.get_user_state("alice@example.com")
        self.assertEqual(st_after_stale["favorites"], ["trk_fav_1"])

        # 4. Simular REINICIO del backend (nueva instancia MusicExperienceStore sobre mismo SQLite + sobre SQLite limpio rehidratado desde Drive)
        restarted_store_same_db = music_experience.MusicExperienceStore(
            lambda: self.db_path, json_file_path=self.json_path
        )
        self.assertEqual(restarted_store_same_db.get_user_state("alice@example.com")["favorites"], ["trk_fav_1"])

        fresh_db = os.path.join(self.tmpdir.name, "ephemeral_render_reboot.db")
        fresh_json = os.path.join(self.tmpdir.name, "ephemeral_render_reboot.json")
        rebooted_store = music_experience.MusicExperienceStore(lambda: fresh_db, json_file_path=fresh_json)
        rebooted_store.merge_cloud_snapshot(uploaded["payload"])
        self.assertEqual(rebooted_store.get_user_state("alice@example.com")["favorites"], ["trk_fav_1"])

        # 5. Eliminación DURABLE de favorito en t0+500: respaldo antiguo (t0+100 con trk_fav_1) NO debe resucitarlo
        with patch("music_experience.time.time", return_value=t0 + 500):
            r_del = self.client.post(
                "/api/music-experience/favorites/toggle",
                json={"track_id": "trk_fav_1", "is_favorite": False},
            )
            self.assertEqual(r_del.status_code, 200)
            self.assertEqual(r_del.json()["state"]["favorites"], [])

        # Fusionar el snapshot antiguo que aún tenía trk_fav_1 (t0+100 < t0+500)
        self.real_store.merge_cloud_snapshot(uploaded["payload"])
        self.assertEqual(self.real_store.get_user_state("alice@example.com")["favorites"], [])

        # Y tras reinicio sobre el mismo SQLite sigue eliminado
        restarted_after_del = music_experience.MusicExperienceStore(
            lambda: self.db_path, json_file_path=self.json_path
        )
        self.assertEqual(restarted_after_del.get_user_state("alice@example.com")["favorites"], [])

    def test_16_strict_user_isolation_and_unauthenticated_protection(self):
        # Alice marca trk_fav_1
        r_a = self.client.post(
            "/api/music-experience/favorites/toggle",
            json={"track_id": "trk_fav_1", "is_favorite": True},
        )
        self.assertEqual(r_a.status_code, 200)

        # Cambiar a Bob: no ve favoritos de Alice y recibe 403 al intentar marcar pista privada de Alice
        self.active_user = "bob@example.com"
        st_bob = self.client.get("/api/music-experience/state").json()["state"]
        self.assertEqual(st_bob["favorites"], [])

        r_forbid = self.client.put("/api/music-experience/favorites/trk_fav_1", json={"is_favorite": True})
        self.assertEqual(r_forbid.status_code, 403)

        # Bob sí puede marcar su propia pista sin afectar a Alice
        r_bob_own = self.client.put("/api/music-experience/favorites/trk_priv_bob", json={"is_favorite": True})
        self.assertEqual(r_bob_own.status_code, 200)
        self.assertEqual(r_bob_own.json()["state"]["favorites"], ["trk_priv_bob"])

        self.active_user = "alice@example.com"
        self.assertEqual(self.client.get("/api/music-experience/state").json()["state"]["favorites"], ["trk_fav_1"])

        # Sin sesión -> 401
        rodrix_app.app.dependency_overrides.clear()
        unauth = TestClient(rodrix_app.app)
        self.assertEqual(unauth.put("/api/music-experience/favorites/trk_fav_1", json={"is_favorite": True}).status_code, 401)


class TestFavoritesFrontendAndNativeCoexistence(unittest.TestCase):
    """Pruebas reales en Node sobre RodrixMusicExperience + GlobalAudioController extraídos de index.html."""

    @classmethod
    def setUpClass(cls):
        with open(INDEX_HTML_PATH, "r", encoding="utf-8") as f:
            cls.html = f.read()

    def test_06_07_08_09_10_11_12_18_19_20_frontend_favorites_end_to_end_in_node(self):
        mx_js = _extract_iife_js(self.html, "RodrixMusicExperience")
        ctrl_js = _extract_iife_js(self.html, "GlobalAudioController")

        node_script = (
            """
const listeners = {};
const elements = {};
function makeClassList() {
  return {
    _set: new Set(),
    add(...cs) { cs.forEach(c => this._set.add(c)); },
    remove(...cs) { cs.forEach(c => this._set.delete(c)); },
    toggle(c, f) {
      if (f === undefined) { if (this._set.has(c)) this._set.delete(c); else this._set.add(c); }
      else if (f) this._set.add(c);
      else this._set.delete(c);
    },
    contains(c) { return this._set.has(c); }
  };
}
function makeEl(id) {
  if (!elements[id]) {
    elements[id] = {
      id,
      style: {},
      dataset: {},
      attrs: {},
      className: '',
      innerHTML: '',
      textContent: '',
      value: '',
      disabled: false,
      children: [],
      classList: makeClassList(),
      addEventListener(ev, fn) { (listeners[id + ':' + ev] ||= []).push(fn); },
      setAttribute(k, v) { this.attrs[k] = String(v); },
      getAttribute(k) { return this.attrs[k] ?? null; },
      removeAttribute(k) { delete this.attrs[k]; if (k === 'src') this.src = ''; },
      querySelector(sel) {
        if (sel === '.fav-btn') return this._favBtn || null;
        if (sel === 'i') return this._icon || null;
        return null;
      },
      querySelectorAll() { return []; },
      appendChild(ch) { this.children.push(ch); return ch; },
      removeChild(ch) { const i = this.children.indexOf(ch); if (i >= 0) this.children.splice(i, 1); },
      get firstChild() { return this.children[0] || null; },
      getBoundingClientRect() { return { left: 0, width: 100 }; },
      pause() { audioPauseCalls++; },
      load() {},
      play() { audioPlayCalls++; return Promise.resolve(); },
      buffered: { length: 0 },
      currentTime: 0,
      duration: 210,
      volume: 0.9,
      muted: false,
      src: ''
    };
  }
  return elements[id];
}

let audioPlayCalls = 0;
let audioPauseCalls = 0;
let toasts = [];
const tracks = [
  { id: 't1', title: 'Sublime Gracia', duration: 210, image_url: '' },
  { id: 't2', title: 'Castillo Fuerte', duration: 195, image_url: '' },
  { id: 't3', title: 'Santo Santo', duration: 180, image_url: '' }
];

// Crear tarjetas DOM reales con .fav-btn e icono <i>
const trackCards = tracks.map(t => {
  const card = makeEl('card_' + t.id);
  card.dataset.id = t.id;
  const favBtn = makeEl('favbtn_' + t.id);
  const icon = makeEl('favicon_' + t.id);
  favBtn._icon = icon;
  card._favBtn = favBtn;
  return card;
});

const libList = makeEl('libList');
libList._allTracks = tracks;
libList._tracks = tracks;

global.window = global;
global.window.addEventListener = () => {};
global.location = { origin: 'https://rodrix-music-creator.onrender.com' };
Object.defineProperty(global, 'navigator', {
  value: { onLine: true, mediaSession: { setActionHandler(){}, setPositionState(){} } },
  configurable: true
});
global.MediaMetadata = function(o) { return o; };
const storeMap = new Map();
global.localStorage = {
  getItem: k => storeMap.has(k) ? storeMap.get(k) : null,
  setItem: (k, v) => storeMap.set(k, String(v)),
  removeItem: k => storeMap.delete(k)
};
global.showToast = (msg, kind) => { toasts.push({ msg, kind }); };
global.previewUrl = t => '/api/audio_file/' + t.id;
global.$ = id => makeEl(id);
global.document = {
  readyState: 'complete',
  hidden: false,
  body: makeEl('body'),
  activeElement: null,
  getElementById: id => makeEl(id),
  createElement: tag => makeEl('dyn_' + tag + '_' + Math.random()),
  querySelectorAll: sel => {
    if (sel === '.track[data-id]') return trackCards;
    return [];
  },
  addEventListener: () => {}
};

// Mock fetch programable para simular idempotencia, fuera de orden, fallos de red y recarga
let fetchLog = [];
let serverFavs = [];
let serverRev = 1;
let serverFavTs = 1000;
let failNextFav = false;
let holdSlowStateResolve = null;

global.fetch = (url, opts = {}) => {
  const method = (opts.method || 'GET').toUpperCase();
  const bodyObj = opts.body ? JSON.parse(opts.body) : null;
  fetchLog.push({ url, method, body: bodyObj });

  if (url === '/api/music-experience/state') {
    if (holdSlowStateResolve === 'HOLD') {
      // Simular GET /state lento que responde con snapshot antiguo (rev 1, favorites: [])
      return new Promise(resolve => {
        holdSlowStateResolve = () => resolve({
          ok: true,
          status: 200,
          json: () => Promise.resolve({
            status: 'success',
            state: {
              revision: 1,
              favorites_updated_at: 1000,
              favorites: [],
              playlists: [],
              history: [],
              playback_state: {}
            }
          })
        });
      });
    }
    return Promise.resolve({
      ok: true,
      status: 200,
      json: () => Promise.resolve({
        status: 'success',
        state: {
          revision: serverRev,
          favorites_updated_at: serverFavTs,
          favorites: [...serverFavs],
          playlists: [],
          history: [],
          playback_state: {}
        }
      })
    });
  }

  if (url === '/api/music-experience/favorites/toggle') {
    if (failNextFav) {
      failNextFav = false;
      return Promise.resolve({ ok: false, status: 500, json: () => Promise.resolve({ detail: 'Simulated 500' }) });
    }
    const tid = String(bodyObj.track_id);
    const desired = typeof bodyObj.is_favorite === 'boolean' ? bodyObj.is_favorite : !serverFavs.includes(tid);
    serverFavs = serverFavs.filter(x => x !== tid);
    if (desired) serverFavs.unshift(tid);
    serverRev++;
    serverFavTs += 10;
    return Promise.resolve({
      ok: true,
      status: 200,
      json: () => Promise.resolve({
        status: 'success',
        is_favorite: desired,
        state: {
          revision: serverRev,
          favorites_updated_at: serverFavTs,
          favorites: [...serverFavs],
          playlists: [],
          history: [],
          playback_state: {}
        }
      })
    });
  }

  if (url === '/api/music-experience/history') {
    // Simular respuesta de historial con snapshot más viejo que favoritos
    return Promise.resolve({
      ok: true,
      status: 200,
      json: () => Promise.resolve({
        status: 'success',
        state: {
          revision: Math.max(1, serverRev - 1),
          favorites_updated_at: 1000,
          favorites: [],
          playlists: [],
          history: [{ track_id: bodyObj.track_id, played_at: '2026-12-02T00:00:00Z', position_sec: 0 }],
          playback_state: {}
        }
      })
    });
  }

  return Promise.resolve({ ok: true, status: 200, json: () => Promise.resolve({ status: 'success' }) });
};

// Mock AndroidMediaBridge (Prueba 18, 19, 20)
let nativePauseCalls = 0;
let nativeStopCalls = 0;
global.AndroidMediaBridge = {
  isAvailable: () => true,
  isEngineReady: () => true,
  getStateJson: () => '',
  loadQueueAndPlay: () => {},
  syncQueuePreservingCurrent: () => {},
  play: () => {},
  pause: () => { nativePauseCalls++; },
  seekTo: () => {},
  playIndex: () => {},
  next: () => {},
  previous: () => {},
  setShuffle: () => {},
  setRepeatMode: () => {},
  setVolume: () => {},
  setSleepTimer: () => {},
  stopAndClear: () => { nativeStopCalls++; }
};
"""
            + mx_js
            + "\n"
            + ctrl_js
            + """
async function runAll() {
  GlobalAudioController.init();

  // Iniciar reproducción en t1 + fijar posición y temporizador (Pruebas 18, 19, 20)
  GlobalAudioController.playTrack(tracks[0], tracks);
  GlobalAudioController.setSleepTimer('duration', 15);
  GlobalAudioController._onNativeState({
    seq: 1, status: 'playing', trackId: 't1', currentTimeSec: 48.2, durationSec: 210,
    queueIndex: 0, controllerConnected: true, foregroundActive: true
  });
  const beforeFavQueue = GlobalAudioController.getState().queue.map(x => x.id);
  const beforeFavTime = GlobalAudioController.getCurrentTime();
  const beforeFavTimer = GlobalAudioController.getState().sleepTimer.mode;

  // Prueba 11 (out-of-order): disparar GET /state lento que responderá vacío DESPUÉS de marcar favorito
  holdSlowStateResolve = 'HOLD';
  const slowStatePromise = RodrixMusicExperience.loadStateFromServer();

  // Prueba 1 + 9 + 10: marcar favorito (y doble clic inmediato <220ms debe deduplicarse sin invertir)
  const pFav1 = RodrixMusicExperience.toggleFavorite('t1');
  const pFavDouble = RodrixMusicExperience.toggleFavorite('t1'); // doble disparo <220ms
  await Promise.all([pFav1, pFavDouble]);

  // Resolver la respuesta lenta y antigua (rev=1, favorites=[]) -> NO debe desmarcar t1!
  holdSlowStateResolve();
  await slowStatePromise;
  const favAfterOutOfOrder = RodrixMusicExperience.isFavorite('t1');

  // Prueba 10b: repetir setFavorite('t1', true) explícitamente (idempotente) -> sigue en Favoritos
  await RodrixMusicExperience.setFavorite('t1', true);
  const favAfterDuplicateSet = RodrixMusicExperience.isFavorite('t1');

  // Verificar payload explícito enviado ({ track_id: 't1', is_favorite: true })
  const favPosts = fetchLog.filter(x => x.url === '/api/music-experience/favorites/toggle');
  const allPostsExplicitTrue = favPosts.every(x => x.body && x.body.track_id === 't1' && x.body.is_favorite === true);

  // Prueba 9: verificar sincronización de corazones en TODAS las vistas
  const cardT1Fav = elements['favbtn_t1'].classList.contains('is-fav');
  const wsFavActive = elements['wsFavBtn'].classList.contains('mx-fav-active');
  const miniFavActive = elements['gplayerFavBtn'].classList.contains('mx-fav-active');
  const expFavActive = elements['gplayerExpFavBtn'].classList.contains('mx-fav-active');
  const countFavBadge = elements['mxCountFavorites'].textContent;

  // Prueba 19 + 20: marcar favorito NO pausó audio ni alteró cola, posición ni temporizador
  const stillPlayingAfterFav = GlobalAudioController.isPlaying();
  const afterFavQueue = GlobalAudioController.getState().queue.map(x => x.id);
  const afterFavTime = GlobalAudioController.getCurrentTime();
  const afterFavTimer = GlobalAudioController.getState().sleepTimer.mode;

  // Prueba 18: múltiples eventos _onNativeState de ExoPlayer (5s, 30s, 120s) NO modifican favoritos
  GlobalAudioController._onNativeState({ seq: 2, status: 'playing', trackId: 't1', currentTimeSec: 53.0, durationSec: 210 });
  GlobalAudioController._onNativeState({ seq: 3, status: 'playing', trackId: 't1', currentTimeSec: 78.0, durationSec: 210 });
  GlobalAudioController._onNativeState({ seq: 4, status: 'playing', trackId: 't1', currentTimeSec: 168.0, durationSec: 210 });
  const favAfterNativeTicks = RodrixMusicExperience.isFavorite('t1');

  // Prueba 7: cambiar a canción t2 mantiene t1 como favorita y refleja corazón vacío para t2 en reproductor
  GlobalAudioController._onNativeState({ seq: 5, status: 'playing', trackId: 't2', currentTimeSec: 1.0, durationSec: 195 });
  const t1StillFavAfterSwitch = RodrixMusicExperience.isFavorite('t1');
  const wsFavOnT2 = elements['wsFavBtn'].classList.contains('mx-fav-active');

  // Prueba 8: cambiar entre secciones (favorites -> playlists -> history -> all) mantiene t1 favorita
  RodrixMusicExperience.setActiveTab('favorites');
  const favPanelRows = elements['mxFavoritesList'].children.length;
  RodrixMusicExperience.setActiveTab('playlists');
  RodrixMusicExperience.setActiveTab('history');
  RodrixMusicExperience.setActiveTab('all');
  const favAfterTabs = RodrixMusicExperience.isFavorite('t1');

  // Prueba 12: error de conexión/HTTP 500 al marcar t2 revierte limpiamente t2 SIN tocar t1
  failNextFav = true;
  await RodrixMusicExperience.setFavorite('t2', true);
  const t2RevertedOnErr = !RodrixMusicExperience.isFavorite('t2');
  const t1IntactOnErr = RodrixMusicExperience.isFavorite('t1');
  const errToastShown = toasts.some(x => x.kind === 'err');

  // Prueba 6: recarga simulada (loadStateFromServer desde estado confirmado en servidor) conserva t1
  await RodrixMusicExperience.loadStateFromServer();
  const favAfterReload = RodrixMusicExperience.isFavorite('t1');

  // Prueba 5: quitar t1 explícitamente
  await RodrixMusicExperience.setFavorite('t1', false);
  const favAfterExplicitRemove = RodrixMusicExperience.isFavorite('t1');

  process.stdout.write(JSON.stringify({
    favAfterOutOfOrder,
    favAfterDuplicateSet,
    allPostsExplicitTrue,
    favPostsCount: favPosts.length,
    hearts: { cardT1Fav, wsFavActive, miniFavActive, expFavActive, countFavBadge },
    playbackUntouched: {
      stillPlayingAfterFav,
      nativePauseCalls,
      nativeStopCalls,
      queueSame: JSON.stringify(beforeFavQueue) === JSON.stringify(afterFavQueue),
      timeSame: beforeFavTime === afterFavTime,
      timerSame: beforeFavTimer === afterFavTimer
    },
    favAfterNativeTicks,
    t1StillFavAfterSwitch,
    wsFavOnT2,
    favPanelRows,
    favAfterTabs,
    t2RevertedOnErr,
    t1IntactOnErr,
    errToastShown,
    favAfterReload,
    favAfterExplicitRemove
  }));
  process.exit(0);
}
runAll().catch(err => { console.error(err); process.exit(1); });
"""
        )

        proc = subprocess.run(
            ["node"],
            input=node_script,
            capture_output=True,
            text=True,
            encoding="utf-8",
            timeout=20,
        )
        if proc.returncode != 0:
            self.fail(f"Node test failed (rc={proc.returncode}): {proc.stderr}")
        out = json.loads(proc.stdout)

        self.assertTrue(out["favAfterOutOfOrder"])
        self.assertTrue(out["favAfterDuplicateSet"])
        self.assertTrue(out["allPostsExplicitTrue"])
        self.assertEqual(out["favPostsCount"], 2)  # 1 del toggle (doble clic deduplicado) + 1 del setFavorite idempotente
        self.assertTrue(out["hearts"]["cardT1Fav"])
        self.assertTrue(out["hearts"]["wsFavActive"])
        self.assertTrue(out["hearts"]["miniFavActive"])
        self.assertTrue(out["hearts"]["expFavActive"])
        self.assertEqual(out["hearts"]["countFavBadge"], "1")
        self.assertTrue(out["playbackUntouched"]["stillPlayingAfterFav"])
        self.assertEqual(out["playbackUntouched"]["nativePauseCalls"], 0)
        self.assertEqual(out["playbackUntouched"]["nativeStopCalls"], 0)
        self.assertTrue(out["playbackUntouched"]["queueSame"])
        self.assertTrue(out["playbackUntouched"]["timeSame"])
        self.assertTrue(out["playbackUntouched"]["timerSame"])
        self.assertTrue(out["favAfterNativeTicks"])
        self.assertTrue(out["t1StillFavAfterSwitch"])
        self.assertFalse(out["wsFavOnT2"])
        self.assertEqual(out["favPanelRows"], 1)
        self.assertTrue(out["favAfterTabs"])
        self.assertTrue(out["t2RevertedOnErr"])
        self.assertTrue(out["t1IntactOnErr"])
        self.assertTrue(out["errToastShown"])
        self.assertTrue(out["favAfterReload"])
        self.assertFalse(out["favAfterExplicitRemove"])


if __name__ == "__main__":
    unittest.main()
