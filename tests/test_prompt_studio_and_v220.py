# -*- coding: utf-8 -*-
"""
Suite de pruebas unitarias, de integración (con mocks del proveedor LLM explícitamente
etiquetados) y de contrato UI para RODRIX MUSIC CREATOR 2.2.1:
  - Compositor Automático de Letras (IA generativa: letra completa + título + regeneración)
  - Prompt Style preservado intacto (Motor Semántico Musical Local + STYLE FINAL)
  - Eliminación completa de Melodías MIDI & Himnario en UI, frontend y backend
  - Versión centralizada 2.2.1 (/api/version, /api/health y modal Mi Perfil)
  - 0 créditos UdioAPI consumidos y cero exposición de secretos

NOTA: Las pruebas reales en vivo contra el proveedor generativo (sin mocks) se ejecutan
por separado en el evaluador real de la Sección 13 y se informan independientemente.
"""

import asyncio
import json
import os
import re
import subprocess
import unittest
from pathlib import Path
from unittest.mock import AsyncMock, patch

os.environ.setdefault("RODRIX_DISABLE_GDRIVE_NETWORK", "1")

from fastapi.testclient import TestClient

import app as rodrix_app
import lyrics_composer_engine as lce
import prompt_studio_engine as pse

REPO_ROOT = Path(__file__).resolve().parent.parent
INDEX_HTML_PATH = REPO_ROOT / "index.html"

SAMPLE_MOCK_COMPOSED_SONG = {
    "title": "Faro de Misericordia",
    "lyrics": (
        "[Verse 1]\n"
        "Cuando el viento apaga mi canción,\n"
        "y en la sombra busca paz mi voz,\n"
        "tu fidelidad me encuentra aquí,\n"
        "como un fuego que me vuelve a ti.\n\n"
        "[Chorus]\n"
        "Tu amor de Dios me sostiene hoy,\n"
        "tu misericordia guía a donde voy.\n"
        "Cantará mi alma con gratitud,\n"
        "eres mi refugio y mi plenitud.\n\n"
        "[Bridge]\n"
        "Aunque cambien cielos y mareas,\n"
        "tu promesa permanece entera.\n\n"
        "[Final Chorus]\n"
        "Tu amor de Dios me sostiene hoy,\n"
        "tu misericordia guía a donde voy."
    ),
    "prompt": "",
    "language": "es",
    "char_count": 0,
    "title_char_count": 21,
    "engine": "generative_lyrics_composer",
    "engine_label": "Pollinations Generative AI (openai)",
    "provider": "pollinations",
    "model": "openai",
    "variation": 0,
    "required_words": [],
    "missing_required_words": [],
    "trimmed_for_udio_limit": False,
    "udio_max_chars": 5000,
    "zero_udio_credits": True,
}
SAMPLE_MOCK_COMPOSED_SONG["prompt"] = SAMPLE_MOCK_COMPOSED_SONG["lyrics"]
SAMPLE_MOCK_COMPOSED_SONG["char_count"] = len(SAMPLE_MOCK_COMPOSED_SONG["lyrics"])


class TestPromptStyleEnginePreserved(unittest.TestCase):
    """Verifica que Prompt Style (2.2.0) permanece intacto y sin regresiones en 2.2.1."""

    def test_01_style_1950s_rock_127bpm_gospel_analog_en_default(self):
        res = pse.generate_style_prompt({
            "description": "Rock de los años 50, 127 BPM, con armonías vocales, voz gospel y sonido analógico"
        })
        prompt = res["prompt"]
        low = prompt.lower()
        self.assertEqual(res["output_language"], "en")
        self.assertEqual(res["detected_bpm"], 127)
        self.assertEqual(res["detected_era"], "1950s")
        self.assertIn("1950s", low)
        self.assertIn("127 bpm", low)
        self.assertIn("gospel", low)
        self.assertIn("harmon", low)
        self.assertTrue("analog" in low or "vintage" in low)
        self.assertLessEqual(res["char_count"], pse.MAX_STYLE_PROMPT_CHARS)
        self.assertLessEqual(res["char_count"], 1000)

    def test_02_style_spanish_and_auto_language(self):
        res_es = pse.generate_style_prompt({
            "description": "Rock de los años 50, 127 BPM, con armonías vocales, voz gospel y sonido analógico",
            "output_language": "es",
        })
        self.assertEqual(res_es["output_language"], "es")
        self.assertIn("127 BPM", res_es["prompt"])
        self.assertNotIn("1950s rock and roll vintage de los años 50", res_es["prompt"].lower())

        res_auto = pse.generate_style_prompt({
            "description": "Balada cálida con piano acústico y cuerdas suaves",
            "output_language": "auto",
        })
        self.assertEqual(res_auto["output_language"], "es")

    def test_03_style_anti_contradiction_solo_piano_no_drums_no_vocals(self):
        res = pse.generate_style_prompt({
            "description": "Balada cinematográfica solo piano y chelo, sin batería y sin voz",
            "output_language": "en",
        })
        low = res["prompt"].lower()
        self.assertIn("drums", res["exclusions_applied"])
        self.assertIn("vocals", res["exclusions_applied"])
        self.assertIn("solo_arrangement", res["exclusions_applied"])
        self.assertNotIn("drum", low)
        self.assertNotIn("lead vocal", low)
        self.assertNotIn("choir", low)
        self.assertNotIn("harmon", low)
        self.assertNotIn("brass", low)
        self.assertIn("piano", low)
        self.assertIn("cello", low)
        self.assertIn("no vocals", low)
        self.assertIn("instrumental", low)

    def test_04_style_anti_contradiction_digital_vs_analog_and_no_synths(self):
        res_dig = pse.generate_style_prompt({
            "description": "Modern pop 118 BPM, digital clean production, sin sonido analógico",
            "aesthetic": "digital",
            "output_language": "en",
        })
        low_dig = res_dig["prompt"].lower()
        self.assertIn("analog", res_dig["exclusions_applied"])
        self.assertNotIn("analog", low_dig)
        self.assertNotIn("tape", low_dig)

        res_ns = pse.generate_style_prompt({
            "description": "Folk acústico íntimo con guitarra acústica y violín, sin sintetizadores",
            "output_language": "en",
        })
        low_ns = res_ns["prompt"].lower()
        self.assertIn("synth", res_ns["exclusions_applied"])
        self.assertNotIn("synth", low_ns)
        self.assertNotIn("pad", low_ns)

    def test_05_style_hard_length_cap_under_udio_limit(self):
        stuffed = {
            "description": "1970s soul funk gospel live band with horns, rich arrangements, and warm concert hall energy",
            "genre": "Soul Funk Gospel",
            "subgenre": "1970s Classic Analog Soul Revival",
            "era": "1970s",
            "bpm": 108,
            "vocal_type": "powerful soulful gospel lead vocals with soaring emotional phrasing",
            "vocal_format": "lead_and_choir",
            "vocal_harmonies": "lush four-part stacked vocal harmonies and tight call-and-response",
            "backing_vocals": "full energetic church choir backing vocals",
            "guitar": "clean rhythmic Stratocaster funk electric guitar with wah accents",
            "bass": "deep syncopated vintage Fender Precision electric bass groove",
            "drums": "tight dry acoustic studio drum kit with crisp snare and live tambourine",
            "piano": "percussive Fender Rhodes electric piano and bright acoustic upright piano",
            "organ": "warm Hammond B3 organ with spinning Leslie rotary speaker",
            "extra_instruments": "brass horn section, trumpet, tenor saxophone, congas, handclaps",
            "time_signature": "4/4",
            "musical_key": "Eb Major",
            "chord_progression": "gospel-infused seventh and ninth chord progressions with uplifting turnarounds",
            "dynamics": "expressive groove building into triumphant brass and choir climaxes",
            "atmosphere": "joyful vintage studio live room energy",
            "production_type": "authentic 1970s analog multitrack studio production",
            "sound_quality": "warm rich hi-fi analog tape clarity",
            "aesthetic": "analog",
            "mix_characteristics": "balanced punchy analog mix with wide stereo brass and present lead vocal",
            "structure": "intro groove, verse, pre-chorus, explosive chorus, bridge, horn solo, double chorus",
            "additional_instructions": "natural human timing, organic live band chemistry",
            "output_language": "en",
        }
        res = pse.generate_style_prompt(stuffed)
        self.assertLessEqual(res["char_count"], pse.MAX_STYLE_PROMPT_CHARS)
        self.assertLessEqual(len(res["prompt"]), 1000)

    def test_06_presets_counts_and_structure(self):
        data = pse.get_prompt_studio_presets()
        self.assertEqual(data["engine"], "local_semantic_musical_engine")
        self.assertEqual(len(data["lyrics_presets"]), 9)
        self.assertEqual(len(data["style_presets"]), 14)
        self.assertEqual(data["limits"]["style_udio_max_chars"], 1000)


class TestLyricsComposerUnitMocked(unittest.TestCase):
    """Pruebas unitarias (MOCKED LLM) de la lógica y salvaguardas de lyrics_composer_engine.py."""

    def test_01_guardrail_rejects_descriptive_instructions_and_provider_errors(self):
        old_instruction_text = (
            "Crear una canción cristiana original de alabanza y adoración, centrada en glorificar a Dios "
            "con un enfoque bíblico y esperanzador. Desarrollar una estructura clara de versos y estribillo."
        )
        self.assertTrue(lce._looks_like_instructions_instead_of_lyrics(old_instruction_text))
        self.assertTrue(lce._looks_like_provider_error_text("The API key used for this request is invalid."))
        self.assertTrue(lce._looks_like_instructions_instead_of_lyrics("The API key used for this model is missing."))
        self.assertFalse(lce._looks_like_instructions_instead_of_lyrics(SAMPLE_MOCK_COMPOSED_SONG["lyrics"]))

    def test_02_stanza_trim_respects_udio_5000_char_limit_without_cutting_verses(self):
        stanza = "[Verse]\nLínea uno completa del verso musical,\nLínea dos que cierra la rima natural."
        long_song = "\n\n".join([f"{stanza} #{i}" for i in range(90)])
        self.assertGreater(len(long_song), 5000)
        trimmed = lce._trim_to_stanza_limit(long_song, max_chars=5000)
        self.assertLessEqual(len(trimmed), 5000)
        # Cada estrofa conservada debe terminar exactamente con el cierre completo de su última línea
        for block in trimmed.split("\n\n"):
            self.assertTrue(block.startswith("[Verse]\n"))
            self.assertIn("Línea dos que cierra la rima natural.", block)

    def test_03_parse_json_composition_strips_markdown_and_duplicate_title_line(self):
        raw_json = json.dumps({
            "title": "Amanecer de Gracia",
            "lyrics": "Amanecer de Gracia\n\n[Verse 1]\nDespierta el alba sobre el mar,\nla calma vuelve a respirar.",
        })
        title, lyrics = lce._parse_json_composition(f"```json\n{raw_json}\n```", "es")
        self.assertEqual(title, "Amanecer de Gracia")
        self.assertTrue(lyrics.startswith("[Verse 1]"))
        self.assertNotIn("Amanecer de Gracia", lyrics.splitlines()[0])

    def test_04_empty_payload_raises_validation_error(self):
        with self.assertRaises(lce.LyricsComposerValidationError):
            asyncio.run(lce.compose_original_lyrics({"description": "   "}))

    def test_05_compose_original_lyrics_mocked_provider_and_keep_title(self):
        fake_resp = json.dumps({
            "title": "Nuevo Título Inventado",
            "lyrics": SAMPLE_MOCK_COMPOSED_SONG["lyrics"],
        })
        with patch.object(lce, "_invoke_provider", new=AsyncMock(return_value=(fake_resp, "mock-llm-v1"))):
            res = asyncio.run(lce.compose_original_lyrics({
                "description": "Canción sobre el amor de Dios, su fidelidad y su misericordia",
                "previous_title": "Título Conservado por Usuario",
                "keep_title": True,
                "variation": 1,
            }))
        self.assertEqual(res["title"], "Título Conservado por Usuario")
        self.assertIn("[Verse 1]", res["lyrics"])
        self.assertIn("[Chorus]", res["lyrics"])
        self.assertEqual(res["prompt"], res["lyrics"])
        self.assertTrue(res["zero_udio_credits"])
        self.assertLessEqual(res["char_count"], 5000)

    def test_06_composer_status_never_exposes_api_keys(self):
        with patch.dict(os.environ, {"GEMINI_API_KEY": "AIzaSecretTestKey1234567890"}):
            status = lce.get_composer_status()
            serialized = json.dumps(status)
            self.assertNotIn("AIzaSecretTestKey1234567890", serialized)
            self.assertEqual(status["primary_provider"], "gemini")


class TestV221EndpointsAndIntegration(unittest.TestCase):
    def setUp(self):
        self.client = TestClient(rodrix_app.app)
        self.test_user = {
            "email": "test.v221@rodrix.local",
            "name": "Tester v221",
            "is_admin": False,
            "drive_access": False,
        }

    def tearDown(self):
        rodrix_app.app.dependency_overrides.clear()

    def _auth(self):
        rodrix_app.app.dependency_overrides[rodrix_app.get_current_user] = lambda: self.test_user

    def test_01_version_and_health_endpoints_v221(self):
        r_ver = self.client.get("/api/version")
        self.assertEqual(r_ver.status_code, 200)
        self.assertIn("no-store", r_ver.headers.get("cache-control", "").lower())
        ver = r_ver.json()
        self.assertEqual(ver["product"], "RODRIX MUSIC STUDIO")
        self.assertEqual(ver["web_version"], "3.0.0")
        self.assertEqual(ver["apk_version"], "2.1.0")
        self.assertEqual(ver["apk_version_code"], 3)
        self.assertEqual(ver["persistence_schema_version"], 2)
        self.assertEqual(ver["studio_schema_version"], 3)
        self.assertTrue(ver["apk_available"])

        r_health = self.client.get("/api/health")
        self.assertEqual(r_health.status_code, 200)
        h = r_health.json()
        self.assertEqual(h["web_version"], "3.0.0")
        self.assertEqual(h["app_version"]["apk_version"], "2.1.0")
        self.assertTrue(h["prompt_studio"]["enabled"])
        self.assertEqual(h["prompt_studio"]["style_engine"], "local_semantic_musical_engine")
        self.assertTrue(h["prompt_studio"]["lyrics_composer"]["enabled"])
        self.assertTrue(h["midi_himnario_discontinued"])
        self.assertTrue(h["music_experience"]["store_ready"])
        self.assertTrue(h["music_studio"]["enabled"])
        self.assertTrue(h["music_studio"]["store_ready"])

    def test_02_prompt_studio_requires_authentication(self):
        self.assertEqual(self.client.get("/api/prompt-studio/presets").status_code, 401)
        self.assertEqual(
            self.client.post("/api/prompt-studio/lyrics", json={"description": "test"}).status_code,
            401,
        )
        self.assertEqual(
            self.client.post("/api/prompt-studio/style", json={"description": "rock"}).status_code,
            401,
        )

    def test_03_prompt_studio_endpoints_authenticated_zero_udio_calls_mocked_llm(self):
        self._auth()
        with (
            patch.object(rodrix_app, "get_music_engine", side_effect=AssertionError("Udio engine must NEVER be called!")),
            patch.object(lce, "compose_original_lyrics", new=AsyncMock(return_value=dict(SAMPLE_MOCK_COMPOSED_SONG))),
        ):
            r_pre = self.client.get("/api/prompt-studio/presets")
            self.assertEqual(r_pre.status_code, 200)
            pre = r_pre.json()
            self.assertEqual(len(pre["lyrics_presets"]), 9)
            self.assertEqual(len(pre["style_presets"]), 14)
            self.assertIn("lyrics_composer", pre)

            r_lyr = self.client.post("/api/prompt-studio/lyrics", json={
                "description": "Generá una canción que hable del amor de Dios, su fidelidad y su misericordia"
            })
            self.assertEqual(r_lyr.status_code, 200)
            lyr_data = r_lyr.json()
            self.assertEqual(lyr_data["title"], "Faro de Misericordia")
            self.assertIn("[Verse 1]", lyr_data["lyrics"])
            self.assertIn("[Chorus]", lyr_data["lyrics"])
            self.assertEqual(lyr_data["lyrics"], lyr_data["prompt"])
            self.assertFalse(lce._looks_like_instructions_instead_of_lyrics(lyr_data["lyrics"]))

            r_sty = self.client.post("/api/prompt-studio/style", json={
                "description": "Rock de los años 50, 127 BPM, con armonías vocales, voz gospel y sonido analógico"
            })
            self.assertEqual(r_sty.status_code, 200)
            sty_data = r_sty.json()
            self.assertEqual(sty_data["detected_bpm"], 127)
            self.assertLessEqual(len(sty_data["prompt"]), 1000)

            # Verificar compatibilidad real con /api/preview_parameters (Estudio Virtual + Acordes + STYLE FINAL)
            r_prev = self.client.post("/api/preview_parameters", data={
                "style": sty_data["prompt"],
                "style_context": json.dumps({
                    "bpm": 127,
                    "explicit_flags": {"bpm": True},
                    "studio_selections": {"guitarra": "gtr_gibson_lp"},
                    "harmony_clauses": ["Chord progression: C - Am - F - G"],
                }),
            })
            self.assertEqual(r_prev.status_code, 200)
            prev_data = r_prev.json()
            final_style = prev_data.get("style_full_preview") or ""
            self.assertTrue(len(final_style) > 20)
            self.assertLessEqual(len(final_style), 1000)
            self.assertIn("127", final_style)

    def test_04_prompt_studio_error_handling_400_429_503(self):
        self._auth()
        r_lyr_empty = self.client.post("/api/prompt-studio/lyrics", json={"description": "   "})
        self.assertEqual(r_lyr_empty.status_code, 400)

        r_sty_empty = self.client.post("/api/prompt-studio/style", json={"description": ""})
        self.assertEqual(r_sty_empty.status_code, 400)

        with patch.object(
            lce,
            "compose_original_lyrics",
            new=AsyncMock(side_effect=lce.LyricsComposerRateLimitError("Límite temporal de 45s", retry_after_sec=45)),
        ):
            r_429 = self.client.post("/api/prompt-studio/lyrics", json={"description": "Canción sobre la esperanza"})
            self.assertEqual(r_429.status_code, 429)
            self.assertEqual(r_429.headers.get("retry-after"), "45")
            self.assertIn("45", r_429.json().get("detail", ""))

        with patch.object(
            lce,
            "compose_original_lyrics",
            new=AsyncMock(side_effect=lce.LyricsComposerUnavailableError("Proveedor temporalmente no disponible")),
        ):
            r_503 = self.client.post("/api/prompt-studio/lyrics", json={"description": "Canción sobre la amistad"})
            self.assertEqual(r_503.status_code, 503)


class TestV221FrontendContracts(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.html = INDEX_HTML_PATH.read_text(encoding="utf-8")

    def test_01_navigation_has_prompt_and_zero_midi_himnario_or_ajustes(self):
        self.assertIn('id="nav-prompt"', self.html)
        self.assertIn('ph-magic-wand', self.html)
        self.assertIn('id="bnav-prompt"', self.html)
        self.assertIn('id="drawerPromptOption"', self.html)
        for removed in (
            'id="nav-ajustes"',
            'id="bnav-ajustes"',
            "showView('ajustes')",
            'id="nav-partituras"',
            'id="bnav-partituras"',
            'id="view-partituras"',
            'id="loadedSkeletonBadge"',
            "Melodías MIDI",
            "Himnario",
            "showView('partituras')",
            "/api/scan_sheet_music",
            "/api/batch_generate",
            "/api/merge_continuous_album",
        ):
            self.assertNotIn(removed, self.html, f"Elemento retirado aún presente: {removed}")

    def test_02_crear_view_cleaned_and_has_live_lyrics_char_counter(self):
        self.assertNotIn('id="adminSettingsCard"', self.html)
        self.assertNotIn('id="settingsUserAvatar"', self.html)
        self.assertNotIn('Cuenta Administrador', self.html)
        self.assertIn('id="mastering"', self.html)
        self.assertIn('id="submitBtn"', self.html)
        self.assertIn('id="createLyricsCharCount"', self.html)
        self.assertIn('function updateCreateLyricsCharCount(', self.html)

    def test_03_profile_modal_preserves_controls_and_version_box(self):
        modal_match = re.search(
            r'id="profileModal".*?<!-- SISTEMA CENTRALIZADO DE DIÁLOGOS',
            self.html,
            flags=re.DOTALL,
        )
        self.assertIsNotNone(modal_match)
        modal_html = modal_match.group(0)
        self.assertIn('id="modalAdminAction"', modal_html)
        self.assertIn('id="modalAdminSupportSection"', modal_html)
        self.assertIn('forceAppRefresh()', modal_html)
        self.assertIn('id="androidDiagExportBtn"', modal_html)
        self.assertIn('id="profileVersionBox"', modal_html)
        self.assertIn('id="profileWebVersion"', modal_html)
        self.assertIn('id="profileAndroidVersion"', modal_html)
        self.assertIn('href="/api/logout"', modal_html)

    def test_04_prompt_lyrics_composer_and_prompt_style_controls(self):
        for marker in [
            'id="view-prompt"',
            'id="psTabLyrics"',
            'id="psTabStyle"',
            'id="psPanelLyrics"',
            'id="psPanelStyle"',
            "Compositor inteligente de letras",
            "Describí la canción que imaginás y generá una letra original completa",
            "GENERAR LETRA",
            "Regenerar letra",
            "Letra generada (editable)",
            'id="psLyricsPresetsBar"',
            'id="psLyricsDesc"',
            'id="psLyricsGenre"',
            'id="psLyricsDuration"',
            'id="psLyricsGenBtn"',
            'id="psLyricsRegenBtn"',
            'id="psLyricsClearBtn"',
            'id="psLyricsLoading"',
            'id="psLyricsErrorBox"',
            'id="psLyricsTitleOutput"',
            'id="psLyricsCopyTitleBtn"',
            'id="psLyricsKeepTitle"',
            'id="psLyricsOutput"',
            'id="psLyricsCopyBtn"',
            'id="psLyricsUseBtn"',
            'id="psStylePresetsBar"',
            'id="psStyleDesc"',
            'id="psStyleOutLang"',
            'id="psStyleBpm"',
            'id="psStyleGenBtn"',
            'id="psStyleRegenBtn"',
            'id="psStyleCopyBtn"',
            'id="psStyleUseBtn"',
            'id="psStyleClearBtn"',
            'id="psStyleOutput"',
            "copyTitle",
            "window.RodrixPromptStudio",
        ]:
            self.assertIn(marker, self.html, f"Falta marcador requerido v2.2.1: {marker}")

    def test_05_js_syntax_valid_via_node(self):
        script = (
            "const fs = require('fs');"
            "const html = fs.readFileSync(process.argv[1], 'utf8');"
            "const scripts = [...html.matchAll(/<script\\b[^>]*>([\\s\\S]*?)<\\/script>/gi)];"
            "for (const m of scripts) { if (m[1].trim()) new Function(m[1]); }"
            "console.log('OK:' + scripts.length);"
        )
        proc = subprocess.run(
            ["node", "-e", script, str(INDEX_HTML_PATH)],
            capture_output=True,
            text=True,
            check=False,
        )
        self.assertEqual(proc.returncode, 0, f"JS syntax error: {proc.stderr}")
        self.assertIn("OK:", proc.stdout)


if __name__ == "__main__":
    unittest.main(verbosity=2)
