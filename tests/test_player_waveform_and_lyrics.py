# -*- coding: utf-8 -*-
"""
RODRIX MUSIC CREATOR 4.0 — SUITE DE PRUEBAS DEL REPRODUCTOR DE BIBLIOTECA,
VISUALIZADOR DE ONDA REAL, LETRAS EN REPRODUCTOR EXPANDIDO Y DISEÑO RESPONSIVE UNIVERSAL.

Valida (100% offline, 0 créditos UdioAPI consumidos):
1. Persistencia segura de lyrics / is_instrumental / lyrics_mode sin mezclar nunca STYLE con LYRICS.
2. Recuperación de solo lectura de letras para pistas anteriores desde tareas confiables sin mutar metadatos.
3. Manejo de canciones instrumentales, sin letra disponible y protección ante corrupción legacy (lyrics == style).
4. Traducción dinámica de etiquetas estructurales en inglés/español y numeraciones arbitrarias (JS real en Node).
5. Preservación exacta del texto, saltos de línea, orden, repeticiones y limpieza Markdown solo en presentación.
6. Protección estricta contra XSS (HTML/JS inyectado en LYRICS nunca se ejecuta).
7. Arquitectura de visualizador unificado: único <audio>, sin ondas ficticias, barra alternativa real, HiDPI/DPR,
   ResizeObserver, Pointer Events, y estética unificada de .btn-play.
8. Diseño responsive universal: CSS Grid 3 zonas, safe-areas, dvh, clamp(), Container Queries y 0 regresiones.
"""

import json
import os
import subprocess
import unittest
from unittest.mock import patch, MagicMock, AsyncMock

os.environ.setdefault("RODRIX_DISABLE_GDRIVE_NETWORK", "1")

import httpx
import app

REPO_DIR = os.path.abspath(os.path.join(os.path.dirname(__file__), ".."))
INDEX_HTML_PATH = os.path.join(REPO_DIR, "index.html")


def _extract_lyrics_renderer_js(html: str) -> str:
    start = html.index("window.RodrixLyricsRenderer = (function()")
    end = html.index("window.RodrixWaveformEngine = (function()")
    return html[start:end]


class TestPlayerWaveformAndLyrics(unittest.IsolatedAsyncioTestCase):

    @classmethod
    def setUpClass(cls):
        with open(INDEX_HTML_PATH, "r", encoding="utf-8") as f:
            cls.html = f.read()

    def test_01_backend_persisted_lyrics_resolution_never_mixes_style(self):
        """Verifica que _resolve_persisted_track_lyrics nunca usa STYLE como LYRICS en ningún modo."""
        style_prompt = "Warm acoustic worship ballad, Follow section-specific chord progressions: Verse 1: Cmaj7-Am7"
        user_lyrics = "[Verse 1]\nAndad en el Espíritu hoy\n\n[Chorus]\nAmor, gozo y paz"

        # Modo custom: preserva la letra original exacta del campo LYRICS
        ly, instr, mode = app._resolve_persisted_track_lyrics(
            {"id": "v1"},
            is_instrumental=False,
            is_auto_lyrics=False,
            custom_lyrics=user_lyrics,
            style_text=style_prompt,
        )
        self.assertEqual(ly, user_lyrics)
        self.assertFalse(instr)
        self.assertEqual(mode, "custom")

        # Modo instrumental: marca is_instrumental=True y nunca guarda el prompt STYLE
        ly_i, instr_i, mode_i = app._resolve_persisted_track_lyrics(
            {"id": "v2", "lyrics": style_prompt},
            is_instrumental=True,
            is_auto_lyrics=False,
            custom_lyrics="[Instrumental]",
            style_text=style_prompt,
        )
        self.assertEqual(ly_i, "")
        self.assertTrue(instr_i)
        self.assertEqual(mode_i, "instrumental")

        # Modo auto sin letra devuelta por proveedor: NO caer en STYLE
        ly_a, instr_a, mode_a = app._resolve_persisted_track_lyrics(
            {"id": "v3", "lyrics": style_prompt},
            is_instrumental=False,
            is_auto_lyrics=True,
            custom_lyrics=style_prompt,
            style_text=style_prompt,
        )
        self.assertEqual(ly_a, "")
        self.assertFalse(instr_a)
        self.assertEqual(mode_a, "auto")

        # Modo auto CON letra genuina devuelta por proveedor: conservarla
        ly_a2, instr_a2, mode_a2 = app._resolve_persisted_track_lyrics(
            {"id": "v4", "lyrics": "[Verse]\nCantando con alegría"},
            is_instrumental=False,
            is_auto_lyrics=True,
            custom_lyrics="",
            style_text=style_prompt,
        )
        self.assertEqual(ly_a2, "[Verse]\nCantando con alegría")
        self.assertFalse(instr_a2)
        self.assertEqual(mode_a2, "auto")

    def test_02_library_response_enrichment_readonly_and_safe(self):
        """Verifica enriquecimiento de solo lectura para pistas legacy sin mutar metadatos originales."""
        style_txt = "Pop rock cristiano moderno, 120 BPM, Fender Stratocaster"
        original_legacy_no_lyrics = {
            "id": "legacy_1",
            "title": "Himno Antiguo",
            "style": style_txt,
            "lyrics": "",
            "gdrive_id": "gd_abc123",
        }
        original_corrupt_style_in_lyrics = {
            "id": "legacy_corrupt",
            "title": "Pista Auto Legacy",
            "style": style_txt,
            "lyrics": style_txt,  # Corrupción histórica donde se guardó STYLE en lyrics
            "gdrive_id": "gd_def456",
        }
        original_instrumental = {
            "id": "legacy_instr",
            "title": "Oración de Piano",
            "style": "Solo grand piano warm reverb",
            "lyrics": "[Instrumental]",
        }

        reliable_index = {
            "legacy_1": {
                "lyrics": "[Verse 1]\nLetra recuperada de tarea confiable",
                "is_instrumental": False,
                "lyrics_mode": "custom",
            }
        }

        r1 = app._prepare_track_for_library_response(original_legacy_no_lyrics, reliable_index)
        self.assertEqual(r1["lyrics"], "[Verse 1]\nLetra recuperada de tarea confiable")
        # El diccionario original en disco NO debe haberse mutado
        self.assertEqual(original_legacy_no_lyrics["lyrics"], "")
        self.assertEqual(r1["gdrive_id"], "gd_abc123")

        # Si lyrics == style, la respuesta limpia lyrics a "" para jamás mostrar STYLE como letra
        r2 = app._prepare_track_for_library_response(original_corrupt_style_in_lyrics, {})
        self.assertEqual(r2["lyrics"], "")
        self.assertEqual(r2["style"], style_txt)
        self.assertEqual(original_corrupt_style_in_lyrics["lyrics"], style_txt)

        # Pista con [Instrumental] se marca como instrumental en vista de lectura
        r3 = app._prepare_track_for_library_response(original_instrumental, {})
        self.assertTrue(r3["is_instrumental"])

    async def test_03_api_library_returns_per_version_lyrics_without_mutating_storage(self):
        """Comprueba que /api/library devuelve la letra exacta asociada a cada versión de una canción."""
        fake_tracks = [
            {
                "id": "ver_a",
                "title": "Andad en el Espíritu (v1)",
                "audio_url": "/api/audio_file/ver_a",
                "style": "Follow section-specific chord progressions: Verse 1: Cmaj7-Am7",
                "lyrics": "[Verse 1]\nAndad en el Espíritu hoy",
                "is_instrumental": False,
            },
            {
                "id": "ver_b",
                "title": "Andad en el Espíritu (v2)",
                "audio_url": "/api/audio_file/ver_b",
                "style": "Follow section-specific chord progressions: Verse 1: Dmaj7-Bm7",
                "lyrics": "[Verse 1]\nSi vivimos por el Espíritu",
                "is_instrumental": False,
            },
        ]
        app.app.dependency_overrides[app.get_current_user] = lambda: "rodryandy@gmail.com"
        try:
            with patch.object(app, "load_library", return_value=fake_tracks), \
                 patch.object(app, "user_has_drive_permission", return_value=True), \
                 patch.object(app, "_build_reliable_task_lyrics_index", return_value={}):
                transport = httpx.ASGITransport(app=app.app)
                async with httpx.AsyncClient(transport=transport, base_url="https://rodrix.example") as client:
                    resp = await client.get("/api/library")
                    self.assertEqual(resp.status_code, 200)
                    tracks = resp.json()["tracks"]
                    by_id = {t["id"]: t for t in tracks}
                    self.assertEqual(by_id["ver_a"]["lyrics"], "[Verse 1]\nAndad en el Espíritu hoy")
                    self.assertEqual(by_id["ver_b"]["lyrics"], "[Verse 1]\nSi vivimos por el Espíritu")
        finally:
            app.app.dependency_overrides.pop(app.get_current_user, None)

    def test_04_js_lyrics_renderer_dynamic_tags_markdown_and_xss_safety(self):
        """Ejecuta window.RodrixLyricsRenderer en Node y valida etiquetas dinámicas, repeticiones, estados y XSS."""
        renderer_js = _extract_lyrics_renderer_js(self.html)
        node_script = (
            "const window = {};\n"
            + renderer_js
            + r"""
const R = window.RodrixLyricsRenderer;
const tagChecks = {
  intro: R.translateLyricSectionTag('[Intro]'),
  verse: R.translateLyricSectionTag('[Verse]'),
  verse1: R.translateLyricSectionTag('[Verse 1]'),
  verse2: R.translateLyricSectionTag('[Verse 2]'),
  verse3: R.translateLyricSectionTag('[Verse 3]'),
  verse4: R.translateLyricSectionTag('[Verse 4]'),
  preChorus: R.translateLyricSectionTag('[Pre-Chorus]'),
  chorus: R.translateLyricSectionTag('[Chorus]'),
  chorus2: R.translateLyricSectionTag('[Chorus 2]'),
  postChorus: R.translateLyricSectionTag('[Post-Chorus]'),
  bridge: R.translateLyricSectionTag('[Bridge]'),
  interlude: R.translateLyricSectionTag('[Interlude]'),
  instrumental: R.translateLyricSectionTag('[Instrumental]'),
  solo: R.translateLyricSectionTag('[Solo]'),
  guitarSolo: R.translateLyricSectionTag('[Guitar Solo]'),
  outro: R.translateLyricSectionTag('[Outro]'),
  ending: R.translateLyricSectionTag('[Ending]'),
  fadeOut: R.translateLyricSectionTag('[Fade Out]'),
  mdBold: R.translateLyricSectionTag('**[Bridge 2]**'),
  esEstrofa: R.translateLyricSectionTag('[Estrofa 2]'),
  esPuente: R.translateLyricSectionTag('[Puente]'),
  finalChorus: R.translateLyricSectionTag('[Final Chorus]')
};

const songState = R.resolveTrackLyricsState({
  id: 'song_1',
  title: 'Andad en el Espíritu',
  style: 'Follow section-specific chord progressions: Verse 1: Cmaj7-Am7',
  lyrics: '**[Verse 1]**\nAndad en el Espíritu hoy\nSin buscar lo que es de la carne\n\n[Chorus]\nAmor, gozo y paz\n\n[Bridge]\nNo todo conviene hacer\n\n[Chorus]\nAmor, gozo y paz\n\n[Fade Out]'
});

const instrState = R.resolveTrackLyricsState({
  id: 'song_instr',
  title: 'Oración Suave',
  style: 'Warm acoustic grand piano, 72 BPM',
  lyrics: '',
  is_instrumental: true
});

const styleLeakState = R.resolveTrackLyricsState({
  id: 'song_leak',
  title: 'Canción Legacy',
  style: 'Acoustic ballad, 80 BPM, warm guitar',
  lyrics: 'Acoustic ballad, 80 BPM, warm guitar'
});

const missingState = R.resolveTrackLyricsState({
  id: 'song_empty',
  title: 'Grabación Antigua',
  style: 'Worship rock, Fender Twin Reverb',
  lyrics: ''
});

const xssState = R.resolveTrackLyricsState({
  id: 'song_xss',
  title: 'Prueba Seguridad',
  style: 'Pop',
  lyrics: '[Verse 1]\n<script>window.__xss=1</script>\n<img src=x onerror="window.__xss=2">'
});

process.stdout.write(JSON.stringify({
  tagChecks, songState, instrState, styleLeakState, missingState, xssState
}));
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
        tc = out["tagChecks"]
        self.assertEqual(tc["intro"], "Introducción")
        self.assertEqual(tc["verse"], "Verso")
        self.assertEqual(tc["verse1"], "Verso 1")
        self.assertEqual(tc["verse2"], "Verso 2")
        self.assertEqual(tc["verse3"], "Verso 3")
        self.assertEqual(tc["verse4"], "Verso 4")
        self.assertEqual(tc["preChorus"], "Pre-coro")
        self.assertEqual(tc["chorus"], "Coro")
        self.assertEqual(tc["chorus2"], "Coro 2")
        self.assertEqual(tc["postChorus"], "Post-coro")
        self.assertEqual(tc["bridge"], "Puente")
        self.assertEqual(tc["interlude"], "Interludio")
        self.assertEqual(tc["instrumental"], "Instrumental")
        self.assertEqual(tc["solo"], "Solo instrumental")
        self.assertEqual(tc["guitarSolo"], "Solo instrumental (Guitarra)")
        self.assertEqual(tc["outro"], "Final")
        self.assertEqual(tc["ending"], "Final")
        self.assertEqual(tc["fadeOut"], "Desvanecimiento final")
        self.assertEqual(tc["mdBold"], "Puente 2")
        self.assertEqual(tc["esEstrofa"], "Estrofa 2")
        self.assertEqual(tc["esPuente"], "Puente")
        self.assertEqual(tc["finalChorus"], "Coro final")

        # Estructura preservada en orden exacto incluyendo repeticiones (2 Coros)
        ss = out["songState"]
        self.assertEqual(ss["mode"], "lyrics")
        self.assertEqual([b["heading"] for b in ss["blocks"]], ["Verso 1", "Coro", "Puente", "Coro", "Desvanecimiento final"])
        self.assertEqual(ss["blocks"][0]["stanzas"][0], ["Andad en el Espíritu hoy", "Sin buscar lo que es de la carne"])

        # Instrumental
        self.assertEqual(out["instrState"]["mode"], "instrumental")
        self.assertEqual(out["instrState"]["message"], "Canción instrumental")

        # Nunca mostrar STYLE cuando lyrics == style o cuando falta letra
        self.assertEqual(out["styleLeakState"]["mode"], "unavailable")
        self.assertEqual(out["styleLeakState"]["message"], "Letra no disponible")
        self.assertEqual(out["missingState"]["mode"], "unavailable")
        self.assertEqual(out["missingState"]["message"], "Letra no disponible")

        # XSS preservado como texto plano para textContent (sin ejecución)
        self.assertEqual(out["xssState"]["mode"], "lyrics")
        self.assertIn("<script>window.__xss=1</script>", out["xssState"]["blocks"][0]["stanzas"][0])

    def test_05_waveform_engine_architecture_and_responsive_contracts(self):
        """Verifica visualizador real sin ondas falsas, botón estilizado, safe-areas, ResizeObserver y Pointer Events."""
        # Botón Play/Pausa estilizado (no blanco nativo del navegador)
        self.assertIn(".btn-play{appearance:none", self.html)
        self.assertIn("linear-gradient(135deg,#6366F1,#4F46E5)", self.html)
        self.assertIn('id="wsExpandBtn"', self.html)
        self.assertIn('id="wsMuteBtn"', self.html)

        # Sección dedicada a Letra de la canción en el reproductor expandido
        self.assertIn('id="gplayerExpLyricsSection"', self.html)
        self.assertIn("<span>Letra de la canción</span>", self.html)
        self.assertIn('id="gplayerExpLyricsBody"', self.html)
        # Renderizado seguro: appendSafeFormattedLine usa createTextNode / textContent, nunca .innerHTML
        renderer_js = _extract_lyrics_renderer_js(self.html)
        self.assertIn("document.createTextNode", renderer_js)
        self.assertNotIn(".innerHTML", renderer_js)
        self.assertNotIn("insertAdjacentHTML", renderer_js)

        # Motor de forma de onda real: decodificación real, cache LRU, fallback a barra de progreso, DPR y ResizeObserver
        self.assertIn("window.RodrixWaveformEngine", self.html)
        self.assertIn("decodeAudioData", self.html)
        self.assertIn("window.devicePixelRatio", self.html)
        self.assertIn("new ResizeObserver", self.html)
        self.assertIn("window.PointerEvent", self.html)
        self.assertIn("setPointerCapture", self.html)
        self.assertIn("window.wavesurfer = adapter", self.html)
        # No debe usar t.style en gplayerExpDetails
        self.assertNotIn("const sub = t.style ||", self.html)

        # Mecanismos modernos de adaptación responsive universal
        self.assertIn("grid-template-areas:", self.html)
        self.assertIn("container-type:inline-size", self.html)
        self.assertIn("100dvh", self.html)
        self.assertIn("clamp(", self.html)
        self.assertIn("env(safe-area-inset-top", self.html)
        self.assertIn("env(safe-area-inset-bottom", self.html)
        self.assertIn("window.visualViewport", self.html)
        self.assertIn("orientationchange", self.html)


if __name__ == "__main__":
    unittest.main()
