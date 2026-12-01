# -*- coding: utf-8 -*-
"""
RODRIX MUSIC CREATOR 4.0 — SUITE INTEGRAL RODRIX MUSIC EXPERIENCE & BACKGROUND PLAYBACK
Valida (con 0 llamadas a UdioAPI / 0 créditos consumidos):
1. Playlists CRUD por referencia (sin duplicar ni eliminar archivos originales).
2. Favoritos (toggle, sincronización y persistencia).
3. Historial («Escuchadas recientemente», anti-duplicación Play/Pausa y limpieza no destructiva).
4. Memoria de reproducción (sin escrituras constantes a Google Drive).
5. Aislamiento estricto por usuario y control de autenticación (401/403/404).
6. Streaming HTTP Range 206 Partial Content y PWA manifest + íconos.
7. Lógica frontend real ejecutada en Node (Cola, Shuffle + A continuación, Repeat,
   Temporizador absoluto + Fin de canción, Memoria sin auto-play, Puente nativo Android sin audio doble).
8. Integridad nativa AndroidX Media3 en rodrix-android (ExoPlayer, MediaSessionService,
   FOREGROUND_SERVICE_MEDIA_PLAYBACK, AudioFocus, BecomingNoisy, Cookie scoping).
9. Protección de créditos UdioAPI (0 llamadas) y ausencia de FluidSynth/SF2.
"""

import json
import os
import re
import subprocess
import tempfile
import unittest
from unittest.mock import patch

from fastapi.testclient import TestClient

import app as rodrix_app
import music_experience

BASE_DIR = os.path.abspath(os.path.join(os.path.dirname(__file__), ".."))
INDEX_HTML_PATH = os.path.join(BASE_DIR, "index.html")
ANDROID_DIR = os.path.abspath(os.path.join(BASE_DIR, "..", "rodrix-android"))


def _extract_controller_js(html: str) -> str:
    m = re.search(
        r"(window\.GlobalAudioController\s*=\s*\(function\(\)\s*\{[\s\S]*?\}\)\(\);)",
        html,
    )
    if not m:
        raise AssertionError("No se encontró window.GlobalAudioController en index.html")
    return m.group(1)


class TestRodrixMusicExperienceBackend(unittest.TestCase):
    def setUp(self):
        self.tmpdir = tempfile.TemporaryDirectory()
        self.db_path = os.path.join(self.tmpdir.name, "mx_test.db")
        self.json_path = os.path.join(self.tmpdir.name, "mx_test.json")
        self.store = music_experience.MusicExperienceStore(
            db_path_getter=lambda: self.db_path,
            json_file_path=self.json_path,
        )

        # Crear 3 pistas reales en disco temporal para probar referencias y streaming Range 206
        self.audio_a1 = os.path.join(self.tmpdir.name, "track_a1.mp3")
        self.audio_a2 = os.path.join(self.tmpdir.name, "track_a2.mp3")
        self.audio_b1 = os.path.join(self.tmpdir.name, "track_b1.mp3")
        for p, seed in [(self.audio_a1, b"ID3-A1-" * 60), (self.audio_a2, b"ID3-A2-" * 60), (self.audio_b1, b"ID3-B1-" * 60)]:
            with open(p, "wb") as f:
                f.write(seed)

        self.fake_library = [
            {
                "id": "trk_a1",
                "title": "Himno de Gracia",
                "duration": 185.0,
                "owner_email": "usera@example.com",
                "file": self.audio_a1,
                "image_url": "https://cdn.example.com/a1.jpg",
                "lyrics": "[Verse 1]\nSublime gracia del Señor",
            },
            {
                "id": "trk_a2",
                "title": "Paz en la Tormenta",
                "duration": 215.0,
                "owner_email": "usera@example.com",
                "file": self.audio_a2,
                "image_url": "https://cdn.example.com/a2.jpg",
                "lyrics": "[Chorus]\nPuedo tener paz en la tormenta",
            },
            {
                "id": "trk_b1",
                "title": "Canción Privada Usuario B",
                "duration": 140.0,
                "owner_email": "userb@example.com",
                "file": self.audio_b1,
                "image_url": "",
                "lyrics": "[Verse 1]\nPrivada de B",
            },
        ]

        self.active_user = "usera@example.com"
        self.drive_sync_calls = []

        self.p_store = patch.object(rodrix_app, "MUSIC_EXPERIENCE_STORE", self.store)
        self.p_lib = patch.object(rodrix_app, "load_library", side_effect=lambda: list(self.fake_library))
        self.p_drive_sync = patch.object(
            rodrix_app,
            "_schedule_music_experience_drive_sync",
            side_effect=lambda force=False: self.drive_sync_calls.append(force),
        )
        self.p_store.start()
        self.p_lib.start()
        self.p_drive_sync.start()

        rodrix_app.app.dependency_overrides[rodrix_app.get_current_user] = lambda: self.active_user
        self.client = TestClient(rodrix_app.app)

    def tearDown(self):
        rodrix_app.app.dependency_overrides.clear()
        self.p_store.stop()
        self.p_lib.stop()
        self.p_drive_sync.stop()
        self.tmpdir.cleanup()

    def test_01_playlists_crud_reference_only_and_non_destructive(self):
        # Crear playlist con 2 canciones
        res = self.client.post(
            "/api/music-experience/playlists",
            json={"name": "Adoración Matinal", "track_ids": ["trk_a1", "trk_a2"]},
        )
        self.assertEqual(res.status_code, 200)
        body = res.json()
        pl = body["playlist"]
        pl_id = pl["id"]
        st_pl = body["state"]["playlists"][0]
        self.assertEqual(st_pl["name"], "Adoración Matinal")
        self.assertEqual(st_pl["track_ids"], ["trk_a1", "trk_a2"])
        self.assertEqual(st_pl["track_count"], 2)
        self.assertAlmostEqual(st_pl["total_duration"], 400.0, places=1)
        self.assertEqual(st_pl["cover_url"], "https://cdn.example.com/a1.jpg")

        # Renombrar y reordenar
        res_upd = self.client.put(
            f"/api/music-experience/playlists/{pl_id}",
            json={"name": "Adoración Nocturna", "track_ids": ["trk_a2", "trk_a1"]},
        )
        self.assertEqual(res_upd.status_code, 200)
        st_pl2 = res_upd.json()["state"]["playlists"][0]
        self.assertEqual(st_pl2["name"], "Adoración Nocturna")
        self.assertEqual(st_pl2["track_ids"], ["trk_a2", "trk_a1"])

        # Quitar 1 pista (no destructivo)
        res_rm = self.client.delete(f"/api/music-experience/playlists/{pl_id}/tracks/trk_a2")
        self.assertEqual(res_rm.status_code, 200)
        self.assertEqual(res_rm.json()["state"]["playlists"][0]["track_ids"], ["trk_a1"])
        self.assertTrue(os.path.exists(self.audio_a2))

        # Reagregar múltiples canciones sin duplicar existentes
        res_add = self.client.post(
            f"/api/music-experience/playlists/{pl_id}/tracks",
            json={"track_ids": ["trk_a1", "trk_a2"]},
        )
        self.assertEqual(res_add.status_code, 200)
        self.assertEqual(res_add.json()["state"]["playlists"][0]["track_ids"], ["trk_a1", "trk_a2"])

        # Eliminar playlist: jamás toca archivos originales ni biblioteca
        res_del = self.client.delete(f"/api/music-experience/playlists/{pl_id}")
        self.assertEqual(res_del.status_code, 200)
        self.assertEqual(res_del.json()["state"]["playlists"], [])
        self.assertTrue(os.path.exists(self.audio_a1))
        self.assertTrue(os.path.exists(self.audio_a2))
        self.assertEqual(len(self.fake_library), 3)

    def test_02_favorites_toggle_and_persistence(self):
        r1 = self.client.post("/api/music-experience/favorites/toggle", json={"track_id": "trk_a1"})
        self.assertEqual(r1.status_code, 200)
        self.assertTrue(r1.json()["is_favorite"])
        self.assertEqual(r1.json()["state"]["favorites"], ["trk_a1"])

        # Persistencia al consultar estado
        r_state = self.client.get("/api/music-experience/state")
        self.assertEqual(r_state.status_code, 200)
        self.assertEqual(r_state.json()["state"]["favorites"], ["trk_a1"])

        # Toggle OFF
        r2 = self.client.post("/api/music-experience/favorites/toggle", json={"track_id": "trk_a1"})
        self.assertEqual(r2.status_code, 200)
        self.assertFalse(r2.json()["is_favorite"])
        self.assertEqual(r2.json()["state"]["favorites"], [])
        self.assertTrue(os.path.exists(self.audio_a1))

    def test_03_history_dedup_order_and_non_destructive_clear(self):
        # Primera reproducción de trk_a1
        r1 = self.client.post("/api/music-experience/history", json={"track_id": "trk_a1", "position_sec": 0})
        self.assertEqual(r1.status_code, 200)
        self.assertEqual(len(r1.json()["state"]["history"]), 1)

        # Re-registro inmediato de trk_a1 (simulando Play/Pausa) NO debe duplicar
        r2 = self.client.post("/api/music-experience/history", json={"track_id": "trk_a1", "position_sec": 12.5})
        self.assertEqual(r2.status_code, 200)
        hist = r2.json()["state"]["history"]
        self.assertEqual(len(hist), 1)
        self.assertAlmostEqual(hist[0]["position_sec"], 12.5, places=1)

        # Nueva canción trk_a2 pasa a la cabeza del historial cronológico
        r3 = self.client.post("/api/music-experience/history", json={"track_id": "trk_a2", "position_sec": 3.0})
        self.assertEqual(r3.status_code, 200)
        hist2 = r3.json()["state"]["history"]
        self.assertEqual([h["track_id"] for h in hist2], ["trk_a2", "trk_a1"])

        # Limpiar historial (no destructivo)
        r_clr = self.client.delete("/api/music-experience/history")
        self.assertEqual(r_clr.status_code, 200)
        self.assertEqual(r_clr.json()["state"]["history"], [])
        self.assertTrue(os.path.exists(self.audio_a1))
        self.assertTrue(os.path.exists(self.audio_a2))

    def test_04_playback_memory_saves_without_drive_spam(self):
        self.drive_sync_calls.clear()
        payload = {
            "track_id": "trk_a2",
            "position_sec": 64.25,
            "queue_ids": ["trk_a2", "trk_a1"],
            "active_playlist_id": None,
            "context_type": "library",
            "shuffle": True,
            "repeat_mode": "all",
            "volume": 0.75,
        }
        r = self.client.put("/api/music-experience/playback-state", json=payload)
        self.assertEqual(r.status_code, 200)
        # Guardar memoria de reproducción NO debe disparar escrituras a Google Drive
        self.assertEqual(len(self.drive_sync_calls), 0)

        r_get = self.client.get("/api/music-experience/state")
        ps = r_get.json()["state"]["playback_state"]
        self.assertEqual(ps["track_id"], "trk_a2")
        self.assertAlmostEqual(ps["position_sec"], 64.25, places=2)
        self.assertEqual(ps["queue_ids"], ["trk_a2", "trk_a1"])
        self.assertTrue(ps["shuffle"])
        self.assertEqual(ps["repeat_mode"], "all")
        self.assertAlmostEqual(ps["volume"], 0.75, places=2)

    def test_05_strict_per_user_isolation_and_auth_enforcement(self):
        # User A crea una lista y un favorito
        res_a = self.client.post(
            "/api/music-experience/playlists",
            json={"name": "Lista Privada A", "track_ids": ["trk_a1"]},
        )
        pl_a_id = res_a.json()["playlist"]["id"]
        self.client.post("/api/music-experience/favorites/toggle", json={"track_id": "trk_a1"})

        # Cambiar a User B
        self.active_user = "userb@example.com"
        st_b = self.client.get("/api/music-experience/state").json()["state"]
        self.assertEqual(st_b["playlists"], [])
        self.assertEqual(st_b["favorites"], [])
        self.assertEqual(st_b["history"], [])

        # User B NO puede referenciar la pista privada trk_a1 de User A (403)
        r_forbid_fav = self.client.post("/api/music-experience/favorites/toggle", json={"track_id": "trk_a1"})
        self.assertEqual(r_forbid_fav.status_code, 403)

        r_forbid_pl = self.client.post(
            "/api/music-experience/playlists",
            json={"name": "Robo", "track_ids": ["trk_a1"]},
        )
        self.assertEqual(r_forbid_pl.status_code, 403)

        # User B NO puede modificar ni eliminar la lista de User A (404)
        r_forbid_del = self.client.delete(f"/api/music-experience/playlists/{pl_a_id}")
        self.assertEqual(r_forbid_del.status_code, 404)

        # Sin autenticación -> 401 en todos los endpoints protegidos
        rodrix_app.app.dependency_overrides.clear()
        unauth_client = TestClient(rodrix_app.app)
        self.assertEqual(unauth_client.get("/api/music-experience/state").status_code, 401)
        self.assertEqual(unauth_client.post("/api/music-experience/favorites/toggle", json={"track_id": "trk_a1"}).status_code, 401)
        self.assertEqual(unauth_client.post("/api/music-experience/playlists", json={"name": "X"}).status_code, 401)
        self.assertEqual(unauth_client.delete("/api/music-experience/history").status_code, 401)
        self.assertEqual(unauth_client.put("/api/music-experience/playback-state", json={"track_id": "trk_a1"}).status_code, 401)

    def test_06_http_range_streaming_and_pwa_manifest(self):
        # Crear pista > 1000 bytes en TRACKS_DIR temporal para validar HTTP Range 206
        track_file = os.path.join(self.tmpdir.name, "trk_a1.mp3")
        with open(track_file, "wb") as f:
            f.write(b"ID3-RANGE-AUDIO-" * 128)  # 2048 bytes

        with patch.object(rodrix_app, "TRACKS_DIR", self.tmpdir.name):
            # Usuario sin permiso central de lectura -> 403
            r_no_perm = self.client.get("/api/audio_file/trk_a1", headers={"Range": "bytes=0-63"})
            self.assertEqual(r_no_perm.status_code, 403)

            # Usuario autorizado -> 206 Partial Content (streaming estable para ExoPlayer / seek)
            with patch.object(rodrix_app, "user_has_drive_permission", return_value=True):
                r_range = self.client.get("/api/audio_file/trk_a1", headers={"Range": "bytes=0-63"})
                self.assertEqual(r_range.status_code, 206)
                self.assertEqual(len(r_range.content), 64)
                self.assertIn("bytes 0-63/2048", r_range.headers.get("content-range", ""))

        # Manifest PWA y activos
        r_man = self.client.get("/manifest.webmanifest")
        self.assertEqual(r_man.status_code, 200)
        self.assertIn("application/manifest+json", r_man.headers.get("content-type", ""))
        man = r_man.json()
        self.assertEqual(man.get("display"), "standalone")
        icon_srcs = [ic.get("src") for ic in man.get("icons", [])]
        self.assertIn("/assets/icons/icon-192.png", icon_srcs)
        self.assertIn("/assets/icons/icon-512.png", icon_srcs)

        r_ic192 = self.client.get("/assets/icons/icon-192.png")
        r_ic512 = self.client.get("/assets/icons/icon-512.png")
        self.assertEqual(r_ic192.status_code, 200)
        self.assertEqual(r_ic512.status_code, 200)

        # Sin sesión -> /api/audio_file devuelve 401
        rodrix_app.app.dependency_overrides.clear()
        unauth_client = TestClient(rodrix_app.app)
        self.assertEqual(unauth_client.get("/api/audio_file/trk_a1").status_code, 401)


class TestRodrixMusicExperienceFrontendAndAndroid(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        with open(INDEX_HTML_PATH, "r", encoding="utf-8") as f:
            cls.html = f.read()

    def test_07_frontend_shuffle_queue_timer_memory_and_bridge_in_node(self):
        controller_js = _extract_controller_js(self.html)
        node_script = (
            """
const listeners = {};
let audioPlayCalls = 0;
let audioPauseCalls = 0;

function makeEl(id) {
  const el = {
    id: id || '',
    tagName: 'DIV',
    style: {},
    dataset: {},
    classList: {
      _set: new Set(),
      add(...c) { c.forEach(x => this._set.add(x)); },
      remove(...c) { c.forEach(x => this._set.delete(x)); },
      toggle(c, f) { if (f === undefined) { if (this._set.has(c)) this._set.delete(c); else this._set.add(c); } else if (f) this._set.add(c); else this._set.delete(c); },
      contains(c) { return this._set.has(c); }
    },
    children: [],
    childNodes: [],
    get firstChild() { return this.children[0] || null; },
    appendChild(c) { this.children.push(c); this.childNodes.push(c); return c; },
    removeChild(c) { const i = this.children.indexOf(c); if (i >= 0) this.children.splice(i, 1); const j = this.childNodes.indexOf(c); if (j >= 0) this.childNodes.splice(j, 1); },
    setAttribute() {},
    removeAttribute() {},
    addEventListener(ev, fn) { (listeners[id + ':' + ev] = listeners[id + ':' + ev] || []).push(fn); },
    getBoundingClientRect() { return { left: 0, width: 200 }; },
    textContent: '',
    value: '',
    disabled: false
  };
  return el;
}

const elMap = {};
const audioEl = makeEl('globalAudioElement');
audioEl.src = '';
audioEl.volume = 0.9;
audioEl.currentTime = 0;
audioEl.duration = 200;
audioEl.paused = true;
audioEl.muted = false;
audioEl.load = () => {};
audioEl.play = () => { audioPlayCalls++; audioEl.paused = false; (listeners['globalAudioElement:play'] || []).forEach(fn => fn()); return Promise.resolve(); };
audioEl.pause = () => { audioPauseCalls++; audioEl.paused = true; (listeners['globalAudioElement:pause'] || []).forEach(fn => fn()); };
elMap['globalAudioElement'] = audioEl;

global.window = global;
global.location = { origin: 'https://rodrix-music-creator.onrender.com' };
global.MediaMetadata = function(obj) { Object.assign(this, obj); };
const mediaSessionState = { metadata: null, playbackState: 'none', actions: {} };
Object.defineProperty(global, 'navigator', {
  value: {
    onLine: true,
    mediaSession: {
      set metadata(v) { mediaSessionState.metadata = v; },
      get metadata() { return mediaSessionState.metadata; },
      set playbackState(v) { mediaSessionState.playbackState = v; },
      get playbackState() { return mediaSessionState.playbackState; },
      setActionHandler(k, fn) { mediaSessionState.actions[k] = fn; },
      setPositionState() {}
    }
  },
  configurable: true
});
const storageMap = new Map();
global.localStorage = {
  getItem: k => storageMap.has(k) ? storageMap.get(k) : null,
  setItem: (k, v) => storageMap.set(k, String(v)),
  removeItem: k => storageMap.delete(k)
};
global.fetch = () => Promise.resolve({ ok: true, json: () => Promise.resolve({ status: 'success' }) });
global.showToast = () => {};
global.previewUrl = t => '/api/audio_file/' + t.id;
global.document = {
  hidden: false,
  readyState: 'complete',
  body: makeEl('body'),
  activeElement: null,
  getElementById(id) { if (!elMap[id]) elMap[id] = makeEl(id); return elMap[id]; },
  createElement(tag) { const e = makeEl(''); e.tagName = tag.toUpperCase(); return e; },
  querySelectorAll() { return []; },
  addEventListener() {}
};
global.window.addEventListener = () => {};
global.RodrixMusicExperience = {
  recordHistoryCalls: [],
  recordHistory(id, pos) { this.recordHistoryCalls.push({ id, pos }); },
  syncPlayerFavoriteButtons() {},
  clearLocalCache() {}
};
"""
            + controller_js
            + """
global.GlobalAudioController.init();
const tracks = [
  { id: 't1', title: 'Uno', duration: 180 },
  { id: 't2', title: 'Dos', duration: 190 },
  { id: 't3', title: 'Tres', duration: 200 },
  { id: 't4', title: 'Cuatro', duration: 210 },
  { id: 't5', title: 'Cinco', duration: 220 }
];

// 1. Play + PlayNext + Shuffle preservando actual y manual Up-Next + Restaurar orden original
GlobalAudioController.playTrack(tracks[0], tracks, { contextType: 'library', contextLabel: 'Biblioteca' });
GlobalAudioController.playNext(tracks[4]); // t5 inmediatamente después de t1
const afterPlayNext = GlobalAudioController.getState().queue.map(x => x.id);

GlobalAudioController.toggleShuffle(true);
const shuffledIds = GlobalAudioController.getState().queue.map(x => x.id);
const shuffleCurrentKept = (shuffledIds[0] === 't1');
const shuffleUpNextKept = (shuffledIds[1] === 't5');

GlobalAudioController.toggleShuffle(false);
const restoredIds = GlobalAudioController.getState().queue.map(x => x.id);

// 2. Repeat cycle
GlobalAudioController.toggleRepeat();
const rep1 = GlobalAudioController.getState().repeatMode;
GlobalAudioController.toggleRepeat();
const rep2 = GlobalAudioController.getState().repeatMode;
GlobalAudioController.toggleRepeat();
const rep3 = GlobalAudioController.getState().repeatMode;

// 3. Sleep Timer end_of_track pauses without advancing
GlobalAudioController.setSleepTimer('end_of_track', 0);
const beforeEndId = GlobalAudioController.getTrackId();
(listeners['globalAudioElement:ended'] || []).forEach(fn => fn());
const afterEndId = GlobalAudioController.getTrackId();
const afterEndStatus = GlobalAudioController.getState().status;
const afterEndQueueLen = GlobalAudioController.getState().queue.length;

// 4. Close cleans MediaSession
GlobalAudioController.close();
const closedMeta = mediaSessionState.metadata;
const closedPb = mediaSessionState.playbackState;
const closedTrackId = GlobalAudioController.getTrackId();

// 5. Restore playback memory WITHOUT auto-play
const playsBeforeRestore = audioPlayCalls;
const restoredOk = GlobalAudioController.restorePlaybackMemory({
  track_id: 't3',
  position_sec: 47.5,
  queue_ids: ['t3', 't4', 't5'],
  shuffle: false,
  repeat_mode: 'all',
  volume: 0.65,
  updated_at: Date.now() / 1000 + 10
}, tracks);
const restoredState = GlobalAudioController.getState();
const playsAfterRestore = audioPlayCalls;

// 6. Native AndroidMediaBridge guarantees ZERO WebView audioEl.play() calls
GlobalAudioController.close();
let nativeLoadCalls = 0;
let nativeStopCalls = 0;
global.AndroidMediaBridge = {
  isAvailable: () => true,
  loadQueueAndPlay: () => { nativeLoadCalls++; },
  play: () => {},
  pause: () => {},
  seekTo: () => {},
  setShuffle: () => {},
  setRepeatMode: () => {},
  setVolume: () => {},
  setSleepTimer: () => {},
  stopAndClear: () => { nativeStopCalls++; }
};
const webPlaysBeforeNative = audioPlayCalls;
GlobalAudioController.playTrack(tracks[1], tracks);
const webPlaysAfterNative = audioPlayCalls;
GlobalAudioController.close();

process.stdout.write(JSON.stringify({
  afterPlayNext,
  shuffleCurrentKept,
  shuffleUpNextKept,
  restoredIds,
  repeats: [rep1, rep2, rep3],
  sleepEndOfTrack: { beforeEndId, afterEndId, afterEndStatus, afterEndQueueLen },
  closed: { closedMeta, closedPb, closedTrackId },
  memory: {
    restoredOk,
    trackId: restoredState.track ? restoredState.track.id : null,
    pos: restoredState.currentTime,
    status: restoredState.status,
    restoredPending: restoredState.restoredPending,
    noAutoPlay: (playsBeforeRestore === playsAfterRestore)
  },
  nativeBridge: {
    nativeLoadCalls,
    nativeStopCalls,
    zeroDualPlayback: (webPlaysBeforeNative === webPlaysAfterNative)
  }
}));
process.exit(0);
"""
        )

        proc = subprocess.run(
            ["node"],
            input=node_script,
            capture_output=True,
            text=True,
            encoding="utf-8",
            check=True,
            timeout=20,
        )
        out = json.loads(proc.stdout)

        self.assertEqual(out["afterPlayNext"][:2], ["t1", "t5"])
        self.assertTrue(out["shuffleCurrentKept"])
        self.assertTrue(out["shuffleUpNextKept"])
        self.assertEqual(out["restoredIds"], ["t1", "t2", "t3", "t4", "t5"])
        self.assertEqual(out["repeats"], ["all", "one", "none"])

        # Temporizador fin de canción pausa sin avanzar ni borrar la cola
        self.assertEqual(out["sleepEndOfTrack"]["beforeEndId"], "t1")
        self.assertEqual(out["sleepEndOfTrack"]["afterEndId"], "t1")
        self.assertEqual(out["sleepEndOfTrack"]["afterEndStatus"], "paused")
        self.assertEqual(out["sleepEndOfTrack"]["afterEndQueueLen"], 5)

        # Cierre limpia MediaSession
        self.assertIsNone(out["closed"]["closedMeta"])
        self.assertEqual(out["closed"]["closedPb"], "none")
        self.assertIsNone(out["closed"]["closedTrackId"])

        # Memoria de reproducción restaura SIN auto-play
        self.assertTrue(out["memory"]["restoredOk"])
        self.assertEqual(out["memory"]["trackId"], "t3")
        self.assertAlmostEqual(out["memory"]["pos"], 47.5, places=1)
        self.assertEqual(out["memory"]["status"], "paused")
        self.assertTrue(out["memory"]["restoredPending"])
        self.assertTrue(out["memory"]["noAutoPlay"])

        # Puente nativo Android: 0 reproducciones simultáneas en WebView
        self.assertEqual(out["nativeBridge"]["nativeLoadCalls"], 1)
        self.assertEqual(out["nativeBridge"]["nativeStopCalls"], 1)
        self.assertTrue(out["nativeBridge"]["zeroDualPlayback"])

    def test_08_android_media3_background_playback_integrity(self):
        if not os.path.exists(ANDROID_DIR):
            self.skipTest("Carpeta rodrix-android no presente en este entorno")

        with open(os.path.join(ANDROID_DIR, "app", "build.gradle"), "r", encoding="utf-8") as f:
            gradle = f.read()
        with open(os.path.join(ANDROID_DIR, "app", "src", "main", "AndroidManifest.xml"), "r", encoding="utf-8") as f:
            manifest = f.read()
        with open(
            os.path.join(ANDROID_DIR, "app", "src", "main", "java", "com", "rodrix", "musiccreator", "RodrixPlaybackService.java"),
            "r",
            encoding="utf-8",
        ) as f:
            service = f.read()
        with open(
            os.path.join(ANDROID_DIR, "app", "src", "main", "java", "com", "rodrix", "musiccreator", "MainActivity.java"),
            "r",
            encoding="utf-8",
        ) as f:
            activity = f.read()

        self.assertIn("androidx.media3:media3-exoplayer", gradle)
        self.assertIn("androidx.media3:media3-session", gradle)
        self.assertIn("androidx.media3:media3-common", gradle)

        self.assertIn("FOREGROUND_SERVICE_MEDIA_PLAYBACK", manifest)
        self.assertIn("POST_NOTIFICATIONS", manifest)
        self.assertIn("WAKE_LOCK", manifest)
        self.assertIn(".RodrixPlaybackService", manifest)
        self.assertIn('android:foregroundServiceType="mediaPlayback"', manifest)
        self.assertIn("androidx.media3.session.MediaSessionService", manifest)

        self.assertIn("extends MediaSessionService", service)
        self.assertIn("setHandleAudioBecomingNoisy(true)", service)
        self.assertIn("setWakeMode(C.WAKE_MODE_NETWORK)", service)
        self.assertIn("shouldAttachSessionCookie", service)

        self.assertIn("AndroidMediaBridge", activity)
        self.assertIn("AndroidApp", activity)
        self.assertIn("shareAudiosJson", activity)

    def test_09_zero_udioapi_credit_calls_and_no_fluidsynth(self):
        with open(os.path.join(BASE_DIR, "music_experience.py"), "r", encoding="utf-8") as f:
            mx_py = f.read()
        self.assertNotIn("udioapi.pro", mx_py.lower())
        self.assertNotIn("fluidsynth", mx_py.lower())
        self.assertNotIn("sf2", mx_py.lower())


if __name__ == "__main__":
    unittest.main()
