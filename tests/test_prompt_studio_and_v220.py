# -*- coding: utf-8 -*-
"""
Suite de pruebas unitarias, de integración y de contrato UI para
RODRIX MUSIC CREATOR 2.2.0:
  - Prompt Studio (Prompt Lyrics + Prompt Style + Presets + anti-contradicción + STYLE FINAL)
  - Navegación optimizada (Prompt agregado, Ajustes eliminado)
  - Limpieza de bloques redundantes en Crear (preservando funciones y diagnóstico Android)
  - Versión centralizada (/api/version, /api/health y modal Mi Perfil)
  - 0 créditos UdioAPI consumidos
"""

import json
import os
import re
import subprocess
import unittest
from pathlib import Path
from unittest.mock import patch

os.environ.setdefault("RODRIX_DISABLE_GDRIVE_NETWORK", "1")

from fastapi.testclient import TestClient

import app as rodrix_app
import prompt_studio_engine as pse

REPO_ROOT = Path(__file__).resolve().parent.parent
INDEX_HTML_PATH = REPO_ROOT / "index.html"


class TestPromptStudioEngineUnit(unittest.TestCase):
    def test_01_lyrics_worship_example_free_text_only(self):
        res = pse.generate_lyrics_prompt({
            "description": "Una canción que contenga Dios, alabanza y adoración, que hable de alabar a Dios y transmita esperanza"
        })
        prompt = res["prompt"]
        self.assertEqual(res["engine"], "local_semantic_musical_engine")
        self.assertEqual(res["language"], "es")
        self.assertIn("Dios", prompt)
        self.assertIn("alabanza", prompt.lower())
        self.assertIn("adoración", prompt.lower())
        self.assertIn("esperanza", prompt.lower())
        self.assertIn("estribillo", prompt.lower())
        self.assertLessEqual(res["char_count"], 3000)

    def test_02_lyrics_secular_non_religious_themes(self):
        res = pse.generate_lyrics_prompt({
            "description": "Una canción sobre recordar la infancia con mis amigos en el barrio y el valor de la amistad",
            "language": "es",
            "emotions": "nostalgia, alegría",
            "required_words": "barrio, amigos, recuerdos",
        })
        prompt = res["prompt"].lower()
        self.assertNotIn("dios", prompt)
        self.assertNotIn("cristiana", prompt)
        self.assertNotIn("congregacional", prompt)
        self.assertIn("barrio", prompt)
        self.assertIn("amigos", prompt)
        self.assertIn("recuerdos", prompt)
        self.assertEqual(res["detected_theme"], "storytelling")

    def test_03_lyrics_english_and_portuguese(self):
        res_en = pse.generate_lyrics_prompt({
            "description": "A song about overcoming fear and finding light after the storm",
            "language": "en",
            "required_words": "light, horizon",
        })
        self.assertEqual(res_en["language"], "en")
        self.assertIn("English", res_en["prompt"])
        self.assertIn("light", res_en["prompt"].lower())
        self.assertIn("horizon", res_en["prompt"].lower())

        res_pt = pse.generate_lyrics_prompt({
            "description": "Uma música de gratidão pela vida e pela família",
            "language": "pt",
        })
        self.assertEqual(res_pt["language"], "pt")
        self.assertIn("portugués", res_pt["prompt"].lower())

    def test_04_lyrics_regeneration_variants_distinct(self):
        base = {"description": "Una canción sobre un amor sincero que resiste el paso del tiempo"}
        v0 = pse.generate_lyrics_prompt({**base, "variation": 0})["prompt"]
        v1 = pse.generate_lyrics_prompt({**base, "variation": 1})["prompt"]
        v2 = pse.generate_lyrics_prompt({**base, "variation": 2})["prompt"]
        self.assertNotEqual(v0, v1)
        self.assertNotEqual(v1, v2)

    def test_05_lyrics_empty_raises_value_error(self):
        with self.assertRaises(ValueError):
            pse.generate_lyrics_prompt({})

    def test_06_style_1950s_rock_127bpm_gospel_analog_en_default(self):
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

    def test_07_style_spanish_and_auto_language(self):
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

    def test_08_style_anti_contradiction_solo_piano_no_drums_no_vocals(self):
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

    def test_09_style_anti_contradiction_digital_vs_analog_and_no_synths(self):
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

    def test_10_style_hard_length_cap_under_udio_limit(self):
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

    def test_11_presets_counts_and_structure(self):
        data = pse.get_prompt_studio_presets()
        self.assertEqual(data["engine"], "local_semantic_musical_engine")
        self.assertEqual(len(data["lyrics_presets"]), 9)
        self.assertEqual(len(data["style_presets"]), 14)
        self.assertEqual(data["limits"]["style_udio_max_chars"], 1000)


class TestV220EndpointsAndIntegration(unittest.TestCase):
    def setUp(self):
        self.client = TestClient(rodrix_app.app)
        self.test_user = {
            "email": "test.v220@rodrix.local",
            "name": "Tester v220",
            "is_admin": False,
            "drive_access": False,
        }

    def tearDown(self):
        rodrix_app.app.dependency_overrides.clear()

    def _auth(self):
        rodrix_app.app.dependency_overrides[rodrix_app.get_current_user] = lambda: self.test_user

    def test_01_version_and_health_endpoints(self):
        r_ver = self.client.get("/api/version")
        self.assertEqual(r_ver.status_code, 200)
        self.assertIn("no-store", r_ver.headers.get("cache-control", "").lower())
        ver = r_ver.json()
        self.assertEqual(ver["product"], "RODRIX MUSIC CREATOR")
        self.assertEqual(ver["web_version"], "2.2.0")
        self.assertEqual(ver["apk_version"], "2.1.0")
        self.assertEqual(ver["apk_version_code"], 3)
        self.assertEqual(ver["persistence_schema_version"], 2)
        self.assertTrue(ver["apk_available"])

        r_health = self.client.get("/api/health")
        self.assertEqual(r_health.status_code, 200)
        h = r_health.json()
        self.assertEqual(h["web_version"], "2.2.0")
        self.assertEqual(h["app_version"]["apk_version"], "2.1.0")
        self.assertTrue(h["prompt_studio"]["enabled"])
        self.assertEqual(h["prompt_studio"]["engine"], "local_semantic_musical_engine")
        self.assertTrue(h["music_experience"]["store_ready"])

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

    def test_03_prompt_studio_endpoints_authenticated_zero_udio_calls(self):
        self._auth()
        with patch.object(rodrix_app, "get_music_engine", side_effect=AssertionError("Udio engine must NEVER be called!")):
            r_pre = self.client.get("/api/prompt-studio/presets")
            self.assertEqual(r_pre.status_code, 200)
            self.assertEqual(len(r_pre.json()["lyrics_presets"]), 9)
            self.assertEqual(len(r_pre.json()["style_presets"]), 14)

            r_lyr = self.client.post("/api/prompt-studio/lyrics", json={
                "description": "Una canción que contenga Dios, alabanza y adoración, que hable de alabar a Dios y transmita esperanza"
            })
            self.assertEqual(r_lyr.status_code, 200)
            self.assertIn("Dios", r_lyr.json()["prompt"])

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

    def test_04_prompt_studio_validation_400_on_empty(self):
        self._auth()
        r_lyr = self.client.post("/api/prompt-studio/lyrics", json={"description": "   "})
        self.assertEqual(r_lyr.status_code, 400)
        r_sty = self.client.post("/api/prompt-studio/style", json={"description": ""})
        self.assertEqual(r_sty.status_code, 400)


class TestV220FrontendContracts(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.html = INDEX_HTML_PATH.read_text(encoding="utf-8")

    def test_01_sidebar_and_mobile_nav_have_prompt_and_no_ajustes(self):
        self.assertIn('id="nav-prompt"', self.html)
        self.assertIn('ph-magic-wand', self.html)
        self.assertIn('id="bnav-prompt"', self.html)
        self.assertIn('id="drawerPromptOption"', self.html)
        self.assertNotIn('id="nav-ajustes"', self.html)
        self.assertNotIn('id="bnav-ajustes"', self.html)
        self.assertNotIn("showView('ajustes')", self.html)

    def test_02_crear_view_cleaned_of_redundant_admin_and_account_cards(self):
        self.assertNotIn('id="adminSettingsCard"', self.html)
        self.assertNotIn('id="settingsUserAvatar"', self.html)
        self.assertNotIn('id="settingsUserName"', self.html)
        self.assertNotIn('id="settingsUserEmail"', self.html)
        self.assertNotIn('Cuenta Administrador', self.html)
        # Verificar que Masterización y Generar canción siguen presentes en view-crear
        self.assertIn('id="mastering"', self.html)
        self.assertIn('id="submitBtn"', self.html)

    def test_03_profile_modal_preserves_controls_and_adds_version_box(self):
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
        self.assertIn('id="profileProductTitle"', modal_html)
        self.assertIn('id="profileWebVersion"', modal_html)
        self.assertIn('id="profileAndroidVersionRow"', modal_html)
        self.assertIn('id="profileAndroidVersion"', modal_html)
        self.assertIn('href="/api/logout"', modal_html)
        # Verificar orden: Actualizar App -> profileVersionBox -> Cerrar sesión
        idx_refresh = modal_html.index('forceAppRefresh()')
        idx_ver = modal_html.index('id="profileVersionBox"')
        idx_logout = modal_html.index('href="/api/logout"')
        self.assertLess(idx_refresh, idx_ver)
        self.assertLess(idx_ver, idx_logout)

    def test_04_prompt_studio_markup_has_all_required_controls(self):
        for elem_id in [
            'id="view-prompt"',
            'id="psTabLyrics"',
            'id="psTabStyle"',
            'id="psPanelLyrics"',
            'id="psPanelStyle"',
            'id="psLyricsPresetsBar"',
            'id="psLyricsDesc"',
            'id="psLyricsGenBtn"',
            'id="psLyricsRegenBtn"',
            'id="psLyricsCopyBtn"',
            'id="psLyricsUseBtn"',
            'id="psLyricsClearBtn"',
            'id="psLyricsOutput"',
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
            'window.RodrixPromptStudio',
        ]:
            self.assertIn(elem_id, self.html, f"Falta elemento requerido: {elem_id}")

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
