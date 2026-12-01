"""
Suite de pruebas automatizadas para la mejora de interpretación armónica del
«Asistente de Acordes, Tablatura & Cancionero» (RODRIX MUSIC CREATOR 4.0).

Verifica (100% offline, 0 créditos UdioAPI):
1. Reconocimiento dinámico de cualquier familia de acordes complejos, tensiones, alteraciones e inversiones.
2. Notación anglosajona y latina + protección contra falsos positivos en español/inglés.
3. Posición respecto de la letra (acordes arriba de palabras, intercalados en paréntesis y corchetes).
4. Formato Markdown, negritas, cursivas, código, encabezados, citas y tablaturas TAB.
5. Secciones musicales, deduplicación de secciones repetidas e instrucciones de producción (fade out, etc.).
6. Transposición sin simplificación de acordes complejos.
7. Compactación estricta de STYLE FINAL (<= 1.000 chars), prioridad del prompt libre y condición inicial 0/1.000.
8. Paridad exacta byte a byte entre /api/preview_parameters y run_transform_task (payload UdioAPI simulado).
9. Paridad real entre el motor JavaScript de index.html (ejecutado en Node) y chord_harmony_parser.py,
   verificando además que el box visual HTML no fue modificado.
"""

import json
import os
import re
import subprocess
import sys
import unittest
from unittest.mock import AsyncMock, MagicMock, patch

os.environ["RODRIX_DISABLE_GDRIVE_NETWORK"] = "1"

REPO_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if REPO_DIR not in sys.path:
    sys.path.insert(0, REPO_DIR)

import httpx  # noqa: E402
import app  # noqa: E402
import chord_harmony_parser as chp  # noqa: E402


EXAMPLE_ABOVE_LYRICS = """Cmaj7              Am7
Andad en el Espíritu hoy
Dm7                  G7
Sin buscar lo que es de la carne"""

EXAMPLE_SECTIONS_PARENS = """[Verse 1]
(Cmaj7 - Am7 - Dm7 - G7) Andad en el Espíritu hoy
(Em7 - A7 - Dmaj7 - D/F#) Sin buscar lo que es de la carne

[Chorus]
(Gmaj7 - D/F# - Em7 - Bm7) Amor, gozo y paz en mi ser
(Cmaj7 - G/B - Am7 - D7) Paciencia, benignidad y bondad

[Fade Out]
(5 second fade out)"""


class TestChordHarmonyAssistant(unittest.IsolatedAsyncioTestCase):

    def test_01_dynamic_complex_chords_anglo_and_unicode(self):
        """Admite cualquier familia armónica, tensiones, alteraciones, inversiones y símbolos Unicode sin simplificar."""
        cases = {
            "Cmaj7": "Cmaj7",
            "Am7": "Am7",
            "Dm7": "Dm7",
            "G7": "G7",
            "D/F#": "D/F#",
            "G/B": "G/B",
            "Bm7b5": "Bm7b5",
            "F#dim7": "F#dim7",
            "G#dim7": "G#dim7",
            "Cmaj9": "Cmaj9",
            "G13": "G13",
            "Dsus4": "Dsus4",
            "Cadd9": "Cadd9",
            "G7b9#5": "G7b9#5",
            "G7(#9,b13)": "G7(#9,b13)",
            "C7alt": "C7alt",
            "Cmaj13": "Cmaj13",
            "Dm11": "Dm11",
            "Am(maj7)": "Am(maj7)",
            "C6/9": "C6/9",
            "E7b9b13": "E7b9b13",
            "F#m7(b5)": "F#m7(b5)",
            "Abmaj9#11": "Abmaj9#11",
            "Bb13sus4": "Bb13sus4",
            "G7b9#5/B": "G7b9#5/B",
            "C+7": "C+7",
            "Eaug": "Eaug",
            "Bø7": "Bm7b5",
            "F#°7": "F#dim7",
            "CΔ7": "Cmaj7",
            "D-9": "Dm9",
            "Eb♯9".replace("♯", "#"): "Eb#9",
            "D♭maj7": "Dbmaj7",
            "F♯m7/C♯": "F#m7/C#",
        }
        for raw, expected in cases.items():
            parsed = chp.parse_chord_token(raw)
            self.assertIsNotNone(parsed, f"Debe reconocer acorde complejo: {raw}")
            self.assertEqual(parsed["canonical"], expected, f"Debe preservar exactamente {raw} -> {expected}")

    def test_02_latin_notation_and_prose_false_positive_protection(self):
        """Reconoce notación latina completa y rechaza palabras comunes en español/inglés."""
        latin_cases = {
            "Domaj7": "Cmaj7",
            "Lam7": "Am7",
            "Rem7": "Dm7",
            "Sol7": "G7",
            "Re/Fa#": "D/F#",
            "Sol/Si": "G/B",
            "Sim7b5": "Bm7b5",
            "Fa#dim7": "F#dim7",
            "Sol#dim7": "G#dim7",
            "Domaj9": "Cmaj9",
            "Sol13": "G13",
            "Resus4": "Dsus4",
            "Doadd9": "Cadd9",
            "Sol7b9#5": "G7b9#5",
            "Sibmaj7": "Bbmaj7",
            "Fam7/Mib": "Fm7/Eb",
            "SOL7/SI": "G7/B",
            "Do#m9": "C#m9",
        }
        for raw, expected in latin_cases.items():
            parsed = chp.parse_chord_token(raw)
            self.assertIsNotNone(parsed, f"Debe reconocer acorde latino: {raw}")
            self.assertEqual(parsed["canonical"], expected)

        # Palabras reales en español/inglés que NUNCA deben interpretarse como acordes
        prose_words = [
            "Solo", "Amen", "Amén", "Ama", "Andad", "Espíritu", "Familia",
            "Solamente", "Donde", "Dios", "Amor", "Alma", "Cama", "Dime",
            "Fama", "Gama", "Baja", "la", "mi", "si", "sol", "do", "re", "fa",
            "a", "am", "de", "el", "en", "es", "al", "Santo", "Gloria", "Aleluya",
        ]
        for w in prose_words:
            self.assertIsNone(chp.parse_chord_token(w), f"Falso positivo de acorde en palabra: {w}")

        # Letra pura sin acordes (incluyendo 'La', 'Si', 'Mi', 'A', 'Solo', 'Amén')
        pure_lyrics = (
            "[Verse 1]\n"
            "La paz de Dios llena mi alma\n"
            "Si buscas a mi Señor con fe\n"
            "Solo tú eres Santo\n"
            "Amén (Aleluya)"
        )
        res = chp.extract_and_clean_lyrics_harmony(pure_lyrics)
        self.assertFalse(res["has_chords"])
        self.assertEqual(res["harmony_clauses"], [])
        self.assertEqual(res["clean_lyrics"], pure_lyrics)

    def test_03_chords_above_lyrics_position_alignment_and_separation(self):
        """Interpreta acordes encima de la letra, asocia su posición a palabras y limpia la letra."""
        res = chp.parse_song_chords_and_lyrics(EXAMPLE_ABOVE_LYRICS)
        self.assertTrue(res["hasChords"])
        self.assertEqual(res["totalChords"], 4)
        self.assertEqual(
            res["cleanLyrics"],
            "Andad en el Espíritu hoy\nSin buscar lo que es de la carne",
        )
        phrases = res["sectionEntries"][0]["phrases"]
        self.assertEqual(len(phrases), 2)
        self.assertEqual(phrases[0]["chords"], ["Cmaj7", "Am7"])
        self.assertEqual(phrases[0]["lyric"], "Andad en el Espíritu hoy")
        self.assertEqual(phrases[0]["placements"][0]["word"], "Andad")
        self.assertEqual(phrases[0]["placements"][1]["word"], "Espíritu")
        self.assertEqual(phrases[1]["chords"], ["Dm7", "G7"])
        self.assertEqual(phrases[1]["lyric"], "Sin buscar lo que es de la carne")
        self.assertIn("Cmaj7-Am7; Dm7-G7", res["styleDescription"])
        # No inventa tiempos ni compases
        self.assertNotRegex(res["styleDescription"], r"\b\d+\s*(?:beats?|bars?|compases)\b")

    def test_04_parenthesized_progressions_sections_and_production_cues(self):
        """Interpreta progresiones en paréntesis, secciones numeradas y cues como (5 second fade out)."""
        res = chp.parse_song_chords_and_lyrics(EXAMPLE_SECTIONS_PARENS)
        self.assertTrue(res["hasChords"])
        self.assertEqual(res["totalChords"], 16)

        # Letra limpia: sin acordes y sin '(5 second fade out)' cantable
        self.assertNotIn("Cmaj7", res["cleanLyrics"])
        self.assertNotIn("D/F#", res["cleanLyrics"])
        self.assertNotIn("5 second fade out", res["cleanLyrics"])
        self.assertIn("[Verse 1]", res["cleanLyrics"])
        self.assertIn("Andad en el Espíritu hoy", res["cleanLyrics"])
        self.assertIn("[Chorus]", res["cleanLyrics"])
        self.assertIn("Paciencia, benignidad y bondad", res["cleanLyrics"])
        self.assertIn("[Fade Out]", res["cleanLyrics"])

        # Progresión estructurada por secciones preservando inversiones y extensiones
        desc = res["styleDescription"]
        self.assertIn("Verse 1: Cmaj7-Am7-Dm7-G7; Em7-A7-Dmaj7-D/F#", desc)
        self.assertIn("Chorus: Gmaj7-D/F#-Em7-Bm7; Cmaj7-G/B-Am7-D7", desc)
        self.assertIn("5-second fade out", desc)
        self.assertIn("D/F#", res["slashChords"])
        self.assertIn("G/B", res["slashChords"])
        self.assertIn("5-second fade out", res["productionCues"])

        # Paréntesis anidados en acordes complejos + ad-lib vocal preservado en letra
        nested = (
            "[Bridge]\n"
            "(Cmaj9 - Bm7(b5) - E7(b9,#5) - Am11) Santo eres Tú (Aleluya)\n"
            "(F#dim7 - G#dim7 - Am7 - G13) Por siempre reinarás (ritardando)"
        )
        res_nested = chp.parse_song_chords_and_lyrics(nested)
        self.assertIn("Bm7(b5)", res_nested["styleDescription"])
        self.assertIn("E7(b9,#5)", res_nested["styleDescription"])
        self.assertIn("F#dim7-G#dim7-Am7-G13", res_nested["styleDescription"])
        self.assertIn("ritardando", res_nested["productionCues"])
        self.assertIn("(Aleluya)", res_nested["cleanLyrics"])
        self.assertNotIn("ritardando", res_nested["cleanLyrics"])
        self.assertNotIn("Bm7(b5)", res_nested["cleanLyrics"])

    def test_05_markdown_inline_brackets_tab_and_section_deduplication(self):
        """Soporta Markdown, corchetes inline, TAB de guitarra y deduplica secciones repetidas idénticas."""
        md_song = """### **[Intro]** `Cmaj9` - `Dsus4` - `Cadd9`
e|---0---3---0---|
B|---1---3---3---|

**Verse 1:**
> **(Cmaj7 - Am7 - Dm7 - G7b9#5)** _Andad en el Espíritu hoy_

**Chorus:**
**Gmaj7**   **D/F#**   **Em7**   **Bm7b5**
Amor, gozo y paz en mi ser

**Verse 2:**
**(Cmaj7 - Am7 - Dm7 - G7b9#5)** Camina siempre en su verdad

**Chorus:**
[Gmaj7] Amor, [D/F#] gozo y [Em7] paz en [Bm7b5] mi ser

**Chorus:**
Gmaj7  D/F#  Em7  Bm7b5
Amor, gozo y paz en mi ser"""
        res = chp.parse_song_chords_and_lyrics(md_song)
        self.assertTrue(res["hasChords"])
        # TAB y Markdown y acordes removidos de la letra limpia
        self.assertNotIn("e|---", res["cleanLyrics"])
        self.assertNotIn("G7b9#5", res["cleanLyrics"])
        self.assertNotIn("Bm7b5", res["cleanLyrics"])
        self.assertNotIn("**", res["cleanLyrics"])
        self.assertIn("Andad en el Espíritu hoy", res["cleanLyrics"])
        self.assertIn("Camina siempre en su verdad", res["cleanLyrics"])

        # Deduplicación: Verse 1 y Verse 2 idénticos -> 'Verse 1&2'; 3 Chorus idénticos -> 1 sola entrada 'Chorus'
        desc = res["styleDescription"]
        self.assertIn("Intro: Cmaj9-Dsus4-Cadd9", desc)
        self.assertIn("Verse 1&2: Cmaj7-Am7-Dm7-G7b9#5", desc)
        self.assertEqual(desc.count("Chorus: Gmaj7-D/F#-Em7-Bm7b5"), 1)

    def test_06_transpose_preserves_complex_extensions_alterations_and_cues(self):
        """Transponer +2 semitonos conserva extensiones, alteraciones, inversiones, letra y cues."""
        src = (
            "[Verse 1]\n"
            "(Cmaj9 - Bm7b5 - E7b9#5 - Am7) Andad en el Espíritu\n"
            "D/F#         G13\n"
            "Amor y paz\n"
            "[Fade Out]\n"
            "(5 second fade out)"
        )
        up2 = chp.transpose_song_text(src, 2)
        self.assertIn("(Dmaj9 - C#m7b5 - F#7b9#5 - Bm7) Andad en el Espíritu", up2)
        self.assertIn("E/G#", up2)
        self.assertIn("A13", up2)
        self.assertIn("(5 second fade out)", up2)
        self.assertIn("Amor y paz", up2)

    def test_07_style_final_compaction_priority_and_parenthesized_comma_chords(self):
        """Respeta <= 1.000 chars, prioridad del prompt libre y no fractura acordes como G7(#9,b13)."""
        user_prompt = (
            "Balada argentina contemporánea de autor grabada en estudio analógico con guitarras limpias arpegiadas, "
            "piano acústico cálido, bajo eléctrico con dedos y dinámica progresiva íntima en las estrofas hasta un "
            "estribillo amplio con respiración natural de sala y mezcla transparente de alta fidelidad."
        )
        song = (
            "[Verse 1]\n"
            "(Cmaj9 - Bm7b5 - E7(#9,b13) - Am9) Frase uno\n"
            "(Dm11 - G7b9#5 - Cmaj7#11 - D/F#) Frase dos\n"
            "[Chorus]\n"
            "(Gmaj9 - D/F# - Em11 - Bm7) Frase tres\n"
            "(Cmaj7 - G/B - Am9 - D13sus4) Frase cuatro\n"
            "[Bridge]\n"
            "(F#dim7 - G#dim7 - Am7 - Fmaj7#11) Frase cinco\n"
            "[Fade Out]\n"
            "(5 second fade out)"
        )
        parsed = chp.parse_song_chords_and_lyrics(song)
        resolved = app.resolve_final_udio_style_pipeline(
            style=user_prompt,
            final_lyrics=parsed["cleanLyrics"],
            title="Test Armonia",
            is_instrumental=False,
            is_auto_lyrics=False,
            norm_lyrics_mode="manual",
            exclude_styles="",
            vocal_gender="random",
            target_bpm=125,
            hihat_mode="8th",
            active_preset="",
            studio_selections={"drums": "bonham", "guitars": "gilmour_black_strat", "basses": "auto", "keyboards": "auto", "consoles": "auto", "microphones": "auto"},
            style_context={
                "user_prompt": user_prompt,
                "rhythm_type": "libre",
                "harmony_clauses": parsed["styleClauses"],
                "selected_instruments": [],
                "selected_instrument_ids": [],
                "explicit_flags": {"bpm": False, "hihat": False, "crash_toms": False, "splash_ride": False, "tom_grooves": False, "bass_slap": False, "bass_pickup": False, "instruments": False, "rhythm": False, "vocal_gender": False},
            },
        )
        final_style = resolved["clean_positive_style"]
        self.assertLessEqual(len(final_style), 1000)
        # Prompt libre preservado 100%
        self.assertIn(user_prompt, final_style)
        # Acorde con coma interna NO fracturado
        self.assertIn("E7(#9,b13)", final_style)
        self.assertIn("G7b9#5", final_style)
        self.assertIn("Bm7b5", final_style)
        self.assertIn("D/F#", final_style)
        self.assertIn("5-second fade out", final_style)

        # Escenario extremo: prompt de 760 chars + progresión muy larga -> <= 1000 chars sin cortar acordes a medias
        long_prompt = ("Rock melódico argentino analógico de estudio con guitarras orgánicas y gran dinámica. " * 9)[:760].strip()
        long_sections = "\n".join(
            f"[Verse {i}]\n(Cmaj9 - Bm7b5 - E7b9#5 - Am9) Linea A{i}\n(F#dim7 - G#dim7 - Dm11 - G13) Linea B{i}"
            for i in range(1, 7)
        )
        parsed_long = chp.parse_song_chords_and_lyrics(long_sections)
        res_tight = app.resolve_final_udio_style_pipeline(
            style=long_prompt,
            final_lyrics=parsed_long["cleanLyrics"],
            title="Test Tight",
            is_instrumental=False,
            is_auto_lyrics=False,
            norm_lyrics_mode="manual",
            exclude_styles="",
            vocal_gender="random",
            target_bpm=125,
            hihat_mode="8th",
            active_preset="",
            studio_selections={"drums": "auto", "guitars": "auto", "basses": "auto", "keyboards": "auto", "consoles": "auto", "microphones": "auto"},
            style_context={
                "user_prompt": long_prompt,
                "rhythm_type": "libre",
                "harmony_clauses": parsed_long["styleClauses"],
                "selected_instruments": [],
                "selected_instrument_ids": [],
                "explicit_flags": {"bpm": False, "hihat": False, "crash_toms": False, "splash_ride": False, "tom_grooves": False, "bass_slap": False, "bass_pickup": False, "instruments": False, "rhythm": False, "vocal_gender": False},
            },
        )
        tight_style = res_tight["clean_positive_style"]
        self.assertLessEqual(len(tight_style), 1000)
        self.assertIn(long_prompt, tight_style)
        # No debe terminar con un acorde cortado a la mitad
        self.assertFalse(tight_style.endswith("("))
        self.assertFalse(tight_style.endswith("/"))

    async def test_08_exact_preview_vs_generation_parity_and_clean_zero_start(self):
        """
        Verifica:
        A) Inicio limpio sin acordes: /api/preview_parameters devuelve 0 / 1.000 (style == '').
        B) Acordes vía harmony_clauses (sincronización automática): preview style == Udio payload style.
        C) Acordes pegados directamente en lyrics (paréntesis + secciones + Fade Out):
           preview style == Udio payload style AND Udio lyrics llegan 100% limpias sin acordes ni '(5 second fade out)'.
        D) Acordes ya inyectados en style: no se duplican aunque también haya acordes en lyrics.
        """
        empty_ctx = {
            "user_prompt": "",
            "rhythm_type": "libre",
            "harmony_clauses": [],
            "selected_instruments": [],
            "selected_instrument_ids": [],
            "explicit_flags": {"bpm": False, "hihat": False, "crash_toms": False, "splash_ride": False, "tom_grooves": False, "bass_slap": False, "bass_pickup": False, "instruments": False, "rhythm": False, "vocal_gender": False},
        }
        transport = httpx.ASGITransport(app=app.app)
        app.app.dependency_overrides[app.get_current_user] = lambda: "rodryandy@gmail.com"
        try:
            async with httpx.AsyncClient(transport=transport, base_url="https://rodrix.example") as client:
                # A) Inicio limpio -> 0 / 1.000
                r0 = await client.post("/api/preview_parameters", data={
                    "style": "",
                    "lyrics": "",
                    "title": "",
                    "include_lyrics": "true",
                    "style_context_json": json.dumps(empty_ctx),
                })
                self.assertEqual(r0.status_code, 200)
                j0 = r0.json()
                self.assertEqual(j0["style_full_preview"], "")
                self.assertEqual(j0["style_length"], 0)
                self.assertEqual(j0["style_available_chars"], 1000)

                # Helper para capturar payload real enviado a UdioAPI (0 créditos, mock httpx + UdioProEngine real)
                async def _run_mocked_generation(style_str, lyrics_str, style_ctx):
                    captured = []

                    async def _fake_post(url, json=None, headers=None, **kwargs):
                        captured.append(dict(json or {}))
                        resp = MagicMock()
                        resp.status_code = 200
                        resp.text = '{"code": 200, "data": {"work_id": "mock_chord_wid"}}'
                        resp.json.return_value = {"code": 200, "data": {"work_id": "mock_chord_wid"}}
                        return resp

                    async def _fake_get(url, headers=None, **kwargs):
                        resp = MagicMock()
                        resp.status_code = 200
                        resp.json.return_value = {
                            "code": 200,
                            "data": {
                                "status": "SUCCESS",
                                "response_data": [{
                                    "id": "mock_chord_track",
                                    "title": "Andad en el Espíritu",
                                    "audio_url": "https://cdn.example/mock.mp3",
                                    "duration": 180,
                                    "status": "SUCCESS",
                                }],
                            },
                        }
                        return resp

                    mock_http = AsyncMock()
                    mock_http.post = AsyncMock(side_effect=_fake_post)
                    mock_http.get = AsyncMock(side_effect=_fake_get)
                    task_id = "test_chord_parity_task"
                    app.TASKS[task_id] = {"id": task_id, "status": "IN_PROGRESS", "logs": "", "owner_email": "rodryandy@gmail.com"}

                    with patch("httpx.AsyncClient") as client_cls, \
                         patch.object(app, "gdrive_sync_generation_tasks_to_cloud", AsyncMock(return_value={"file_id": "drv_ok"})), \
                         patch.object(app, "save_library_atomic", MagicMock()), \
                         patch.object(app, "gdrive_upload_track_audio", AsyncMock(return_value={"file_id": "drv_ok"})), \
                         patch.object(app, "gdrive_sync_library_to_cloud", AsyncMock(return_value=True)):
                        client_cls.return_value.__aenter__.return_value = mock_http
                        await app.run_transform_task(
                            task_id=task_id,
                            style=style_str,
                            lyrics=lyrics_str,
                            title="Andad en el Espíritu",
                            audio_content=None,
                            audio_filename=None,
                            ignore_audio=True,
                            include_lyrics=True,
                            bypass_copyright=False,
                            exclude_styles="",
                            vocal_gender="random",
                            weirdness=50,
                            style_influence=50,
                            audio_influence=25,
                            model="chirp-v6",
                            target_bpm=125,
                            hihat_mode="8th",
                            active_preset="",
                            lyrics_mode="custom",
                            studio_selections={"drums": "auto", "guitars": "auto", "basses": "auto", "keyboards": "auto", "consoles": "auto", "microphones": "auto"},
                            style_context=style_ctx,
                        )
                    self.assertEqual(len(captured), 1)
                    return captured[0]

                # B) Acordes vía harmony_clauses (modo sincronización automática)
                parsed_ex2 = chp.parse_song_chords_and_lyrics(EXAMPLE_SECTIONS_PARENS)
                ctx_b = dict(empty_ctx, user_prompt="Balada cálida de adoración", harmony_clauses=parsed_ex2["styleClauses"])
                r_prev_b = await client.post("/api/preview_parameters", data={
                    "style": "Balada cálida de adoración",
                    "lyrics": parsed_ex2["cleanLyrics"],
                    "title": "Andad en el Espíritu",
                    "include_lyrics": "true",
                    "style_context_json": json.dumps(ctx_b),
                })
                self.assertEqual(r_prev_b.status_code, 200)
                prev_style_b = r_prev_b.json()["style_full_preview"]
                gen_b = await _run_mocked_generation("Balada cálida de adoración", parsed_ex2["cleanLyrics"], ctx_b)
                self.assertEqual(prev_style_b, gen_b["style"])
                self.assertIn("Verse 1: Cmaj7-Am7-Dm7-G7; Em7-A7-Dmaj7-D/F#", gen_b["style"])
                self.assertIn("Chorus: Gmaj7-D/F#-Em7-Bm7; Cmaj7-G/B-Am7-D7", gen_b["style"])
                self.assertIn("5-second fade out", gen_b["style"])

                # C) Acordes pegados directamente en lyrics (limpieza defensiva en backend)
                ctx_c = dict(empty_ctx, user_prompt="Worship acústico íntimo")
                r_prev_c = await client.post("/api/preview_parameters", data={
                    "style": "Worship acústico íntimo",
                    "lyrics": EXAMPLE_SECTIONS_PARENS,
                    "title": "Andad en el Espíritu",
                    "include_lyrics": "true",
                    "style_context_json": json.dumps(ctx_c),
                })
                self.assertEqual(r_prev_c.status_code, 200)
                prev_style_c = r_prev_c.json()["style_full_preview"]
                gen_c = await _run_mocked_generation("Worship acústico íntimo", EXAMPLE_SECTIONS_PARENS, dict(ctx_c))
                self.assertEqual(prev_style_c, gen_c["style"])
                self.assertIn("Verse 1: Cmaj7-Am7-Dm7-G7; Em7-A7-Dmaj7-D/F#", gen_c["style"])
                self.assertIn("5-second fade out", gen_c["style"])
                # La letra enviada a Udio NO contiene acordes ni '(5 second fade out)'
                self.assertNotIn("Cmaj7", gen_c["prompt"])
                self.assertNotIn("D/F#", gen_c["prompt"])
                self.assertNotIn("5 second fade out", gen_c["prompt"])
                self.assertIn("Andad en el Espíritu hoy", gen_c["prompt"])

                # D) Acordes inyectados manualmente en style + también presentes en lyrics -> sin duplicación
                injected_style = f"Worship acústico íntimo, {parsed_ex2['styleDescription']}"
                ctx_d = dict(empty_ctx, user_prompt=injected_style)
                r_prev_d = await client.post("/api/preview_parameters", data={
                    "style": injected_style,
                    "lyrics": EXAMPLE_SECTIONS_PARENS,
                    "title": "Andad en el Espíritu",
                    "include_lyrics": "true",
                    "style_context_json": json.dumps(ctx_d),
                })
                self.assertEqual(r_prev_d.status_code, 200)
                prev_style_d = r_prev_d.json()["style_full_preview"]
                prev_tags_d = r_prev_d.json()["tags_preview"]
                self.assertEqual(prev_style_d.count("Verse 1: Cmaj7-Am7-Dm7-G7"), 1)
                gen_d = await _run_mocked_generation(injected_style, EXAMPLE_SECTIONS_PARENS, dict(ctx_d))
                self.assertEqual(prev_style_d, gen_d["style"])
                self.assertEqual(prev_tags_d, gen_d.get("tags", ""))
                self.assertEqual(gen_d.get("tags", ""), "")
        finally:
            app.app.dependency_overrides.pop(app.get_current_user, None)

    def test_09_frontend_js_parser_parity_and_unchanged_ui_box(self):
        """Ejecuta el código JS real de index.html en Node y verifica paridad con Python y caja HTML intacta."""
        with open(os.path.join(REPO_DIR, "index.html"), "r", encoding="utf-8") as f:
            html = f.read()

        # Confirmar que la estructura visual existente del box NO fue alterada
        for expected_ui in [
            'id="chordDetails"',
            '<span>🎸 Asistente de Acordes, Tablatura & Cancionero</span>',
            'id="chordInput"',
            'id="btnProcessChords"',
            'id="btnSendCleanLyrics"',
            'id="btnInjectChordsStyle"',
            'id="btnTransDown"',
            'id="detectedKeyDisplay"',
            'id="btnTransUp"',
            'id="chordSummaryBox"',
            'id="chkAutoApplyChords"',
        ]:
            self.assertIn(expected_ui, html)

        # Extraer el bloque del Asistente de Acordes de index.html y ejecutarlo en Node
        start_marker = "/* ---------- ASISTENTE DE ACORDES, TABLATURA & CANCIONERO ---------- */"
        end_marker = "let currentHarmonicAnalysis = null;"
        i_start = html.index(start_marker)
        i_end = html.index(end_marker)
        js_parser_code = html[i_start:i_end]

        node_runner = js_parser_code + r"""
const ex1 = `Cmaj7              Am7
Andad en el Espíritu hoy
Dm7                  G7
Sin buscar lo que es de la carne`;

const ex2 = `[Verse 1]
(Cmaj7 - Am7 - Dm7 - G7) Andad en el Espíritu hoy
(Em7 - A7 - Dmaj7 - D/F#) Sin buscar lo que es de la carne

[Chorus]
(Gmaj7 - D/F# - Em7 - Bm7) Amor, gozo y paz en mi ser
(Cmaj7 - G/B - Am7 - D7) Paciencia, benignidad y bondad

[Fade Out]
(5 second fade out)`;

const exLatin = `[Estrofa 1]
(Domaj7 - Lam7 - Rem7 - Sol7b9#5) Canto con fe
(Re/Fa# - Sol/Si - Sim7b5 - Fa#dim7) Toda mi vida`;

const out = {
  ex1: parseSongChordsAndLyrics(ex1),
  ex2: parseSongChordsAndLyrics(ex2),
  exLatin: parseSongChordsAndLyrics(exLatin),
  transposed: transposeSongText('(Cmaj9 - Bm7b5 - E7b9#5 - D/F#) Letra', 2),
  soloIsChord: isChordToken('Solo'),
  amenIsChord: isChordToken('Amen'),
  g7alt: normalizeChordToken('Sol7b9#5')
};
process.stdout.write(JSON.stringify(out));
"""
        proc = subprocess.run(
            ["node"],
            input=node_runner,
            capture_output=True,
            text=True,
            encoding="utf-8",
            check=True,
            timeout=20,
        )
        js_out = json.loads(proc.stdout)

        py_ex1 = chp.parse_song_chords_and_lyrics(EXAMPLE_ABOVE_LYRICS)
        py_ex2 = chp.parse_song_chords_and_lyrics(EXAMPLE_SECTIONS_PARENS)

        # Paridad exacta JS <-> Python en styleDescription, styleClauses y cleanLyrics
        self.assertEqual(js_out["ex1"]["styleDescription"], py_ex1["styleDescription"])
        self.assertEqual(js_out["ex1"]["cleanLyrics"], py_ex1["cleanLyrics"])
        self.assertEqual(js_out["ex2"]["styleDescription"], py_ex2["styleDescription"])
        self.assertEqual(js_out["ex2"]["styleClauses"], py_ex2["styleClauses"])
        self.assertEqual(js_out["ex2"]["cleanLyrics"], py_ex2["cleanLyrics"])
        self.assertEqual(js_out["ex2"]["detectedKey"], py_ex2["detectedKey"])
        self.assertEqual(js_out["ex2"]["productionCues"], py_ex2["productionCues"])
        self.assertIn("Verse 1: Cmaj7-Am7-Dm7-G7b9#5; D/F#-G/B-Bm7b5-F#dim7", js_out["exLatin"]["styleDescription"])
        self.assertEqual(js_out["transposed"], "(Dmaj9 - C#m7b5 - F#7b9#5 - E/G#) Letra")
        self.assertFalse(js_out["soloIsChord"])
        self.assertFalse(js_out["amenIsChord"])
        self.assertEqual(js_out["g7alt"], "G7b9#5")

    async def test_10_full_112_chord_composition_andad_en_el_espiritu(self):
        """
        Validación integral con la composición completa «Andad en el Espíritu» (caso de prueba):
        112 eventos de acordes, 28 frases, 8 secciones (7 con acordes + Fade Out), formato Markdown,
        prompts libres de 0/100/300/600/750 chars, aviso explícito de omisiones, paridad Preview==Generación
        y paridad exacta JS<->Python.
        """
        full_song = """**[Verse 1]** *(Cmaj7 - Am7 - Dm7 - G7)* Andad en el Espíritu hoy *(Em7 - A7 - Dmaj7 - D/F#)* Sin buscar lo que es de la carne *(Gm7 - C7 - Fmaj7 - Bm7b5)* Hay lucha entre el alma y su voz *(E7 - Am7 - D7 - Gmaj7)* Pero el Espíritu es quien me guía.

**[Bridge]** *(Cmaj7 - F#dim7 - Bm7 - E7)* No todo conviene hacer *(Am7 - D7 - Gmaj7 - D/F#)* No todo edifica al andar *(Em7 - A7 - Dm7 - G7)* Busco el bien del prójimo hoy *(Cmaj7 - G#dim7 - Am7 - D7)* Si vivo en el Espíritu, sigo su luz.

**[Chorus]** *(Gmaj7 - D/F# - Em7 - Bm7)* Amor, gozo y paz en mi ser *(Cmaj7 - G/B - Am7 - D7)* Paciencia, benignidad y bondad *(Gmaj7 - F#dim7 - Em7 - A7)* Fe, mansedumbre y templanza *(Am7 - D7 - Gmaj7 - D7)* Fruto que nace en el Espíritu.

**[Verse 2]** *(Cmaj7 - Am7 - Dm7 - G7)* Si vivimos por el Espíritu *(Em7 - A7 - Dmaj7 - D/F#)* Andemos también en su andar *(Gm7 - C7 - Fmaj7 - Bm7b5)* Dejando de lado el afán *(E7 - Am7 - D7 - Gmaj7)* Pensando en el otro primero.

**[Bridge]** *(Cmaj7 - F#dim7 - Bm7 - E7)* No todo conviene hacer *(Am7 - D7 - Gmaj7 - D/F#)* No todo edifica al andar *(Em7 - A7 - Dm7 - G7)* Busco el bien del prójimo hoy *(Cmaj7 - G#dim7 - Am7 - D7)* Si vivo en el Espíritu, sigo su luz.

**[Chorus]** *(Gmaj7 - D/F# - Em7 - Bm7)* Amor, gozo y paz en mi ser *(Cmaj7 - G/B - Am7 - D7)* Paciencia, benignidad y bondad *(Gmaj7 - F#dim7 - Em7 - A7)* Fe, mansedumbre y templanza *(Am7 - D7 - Gmaj7 - D7)* Fruto que nace en el Espíritu.

**[Outro]** *(Cmaj7 - Bm7 - Am7 - Gmaj7)* Amor, gozo y paz *(D/F# - Em7 - A7 - D7)* En el Espíritu andar *(Cmaj7 - F#dim7 - Gmaj7 - D/F#)* Amor, gozo y paz *(Em7 - Am7 - D7 - Gmaj7)* En el Espíritu andar.

**[Fade Out]** *(5 second fade out)*"""

        res = chp.parse_song_chords_and_lyrics(full_song)

        # 1) Conteos exactos
        self.assertEqual(res["totalChords"], 112)
        self.assertEqual(res["phraseCount"], 28)
        self.assertEqual(len(res["sectionEntries"]), 8)
        self.assertEqual(sum(1 for s in res["sectionEntries"] if s["phrases"]), 7)
        self.assertEqual(res["unrecognizedTokens"], [])
        self.assertEqual(
            res["sectionOrder"],
            ["Verse 1", "Bridge", "Chorus", "Verse 2", "Bridge", "Chorus", "Outro", "Fade Out"],
        )

        # 2) Acordes complejos e inversiones preservados sin simplificar
        desc = res["styleDescription"]
        for expected_chord in ["Cmaj7", "Dmaj7", "Fmaj7", "Gmaj7", "Bm7b5", "F#dim7", "G#dim7", "D/F#", "G/B"]:
            self.assertIn(expected_chord, desc)
        self.assertIn("Verse 1&2:", desc)
        self.assertIn("Form: Verse 1->Bridge->Chorus->Verse 2->Bridge->Chorus->Outro->Fade Out", desc)
        self.assertIn("5-second fade out", desc)
        self.assertLessEqual(len(desc), 600)

        # Verificar que al inyectar directo en #styleInput no dispara falso compás 1/2 ni duplicación
        injected_resolved = app.resolve_final_udio_style_pipeline(
            style=desc,
            final_lyrics=res["cleanLyrics"],
            title="Andad en el Espíritu",
            is_instrumental=False,
            is_auto_lyrics=False,
            norm_lyrics_mode="manual",
            exclude_styles="",
            vocal_gender="random",
            target_bpm=125,
            hihat_mode="8th",
            active_preset="",
            studio_selections={"drums": "auto", "guitars": "auto", "basses": "auto", "keyboards": "auto", "consoles": "auto", "microphones": "auto"},
            style_context={
                "user_prompt": desc,
                "rhythm_type": "libre",
                "harmony_clauses": res["styleClauses"],
                "selected_instruments": [],
                "selected_instrument_ids": [],
                "explicit_flags": {"bpm": False, "hihat": False, "crash_toms": False, "splash_ride": False, "tom_grooves": False, "bass_slap": False, "bass_pickup": False, "instruments": False, "rhythm": False, "vocal_gender": False},
            },
        )
        self.assertEqual(injected_resolved["clean_positive_style"], desc)
        self.assertNotIn("1/2 time signature", injected_resolved["clean_positive_style"].lower())
        self.assertEqual(injected_resolved["clean_positive_style"].count("Verse 1&2: Cmaj7-Am7-Dm7-G7"), 1)

        # 3) Asociación frase por frase y letra limpia sin símbolos armónicos ni cues
        self.assertEqual(res["sectionEntries"][0]["phrases"][0]["lyric"], "Andad en el Espíritu hoy")
        self.assertEqual(res["sectionEntries"][0]["phrases"][0]["chords"], ["Cmaj7", "Am7", "Dm7", "G7"])
        self.assertEqual(res["sectionEntries"][6]["phrases"][3]["lyric"], "En el Espíritu andar.")
        self.assertEqual(res["sectionEntries"][6]["phrases"][3]["chords"], ["Em7", "Am7", "D7", "Gmaj7"])
        for forbidden in ["Cmaj7", "Bm7b5", "F#dim7", "G#dim7", "D/F#", "G/B", "**", "*(", "5 second fade out"]:
            self.assertNotIn(forbidden, res["cleanLyrics"])
        self.assertEqual(res["cleanLyrics"].count("[Bridge]"), 2)
        self.assertEqual(res["cleanLyrics"].count("[Chorus]"), 2)

        # 4) Comportamiento con prompts libres de 0, 100, 300, 600 y 750 caracteres
        prose = (
            "Balada contemporánea argentina grabada en estudio analógico con guitarras limpias arpegiadas en las estrofas "
            "y acordes abiertos cálidos en el estribillo, piano acústico expresivo, bajo eléctrico melódico con dedos, "
            "batería acústica de sala mediana con redoblante seco y platillos suaves, órgano Hammond discreto en los "
            "crescendos del puente, dinámica progresiva desde un comienzo íntimo contemplativo hasta un final amplio, "
            "mezcla orgánica transparente y espacial de alta fidelidad con respiración natural de sala y claridad vocal "
            "equilibrada en cada frase, arreglos sutiles de cuerdas en los cierres armónicos y gran profundidad estéreo."
        )
        for p_len in (0, 100, 300, 600, 750):
            up = "" if p_len == 0 else prose[:p_len].rstrip(" ,")
            if p_len > 0 and len(up) < p_len:
                up = up + ("a" * (p_len - len(up)))
            resolved = app.resolve_final_udio_style_pipeline(
                style=up,
                final_lyrics=res["cleanLyrics"],
                title="Andad en el Espíritu",
                is_instrumental=False,
                is_auto_lyrics=False,
                norm_lyrics_mode="manual",
                exclude_styles="",
                vocal_gender="random",
                target_bpm=125,
                hihat_mode="8th",
                active_preset="",
                studio_selections={"drums": "auto", "guitars": "auto", "basses": "auto", "keyboards": "auto", "consoles": "auto", "microphones": "auto"},
                style_context={
                    "user_prompt": up,
                    "rhythm_type": "libre",
                    "harmony_clauses": res["styleClauses"],
                    "selected_instruments": [],
                    "selected_instrument_ids": [],
                    "explicit_flags": {"bpm": False, "hihat": False, "crash_toms": False, "splash_ride": False, "tom_grooves": False, "bass_slap": False, "bass_pickup": False, "instruments": False, "rhythm": False, "vocal_gender": False},
                },
            )
            sb = resolved["style_build"]
            st = resolved["clean_positive_style"]
            self.assertLessEqual(len(st), 1000)
            self.assertTrue(sb["user_prompt_preserved"])
            if up:
                self.assertIn(up, st)
            if p_len in (0, 100, 300):
                self.assertEqual(sb["style_breakdown"]["dropped_explicit_clauses"], [])
                self.assertIn("Outro: Cmaj7-Bm7-Am7-Gmaj7", st)
                self.assertIn("5-second fade out", st)
            else:
                # En 600 y 750 chars debe informar expresamente lo excluido por el límite de 1.000 caracteres
                self.assertGreater(len(sb["style_breakdown"]["dropped_explicit_clauses"]), 0)
                self.assertTrue(bool(sb.get("compaction_notice")))

        # 5) Paridad exacta JS (index.html en Node) <-> Python sobre la composición completa
        with open(os.path.join(REPO_DIR, "index.html"), "r", encoding="utf-8") as f:
            html = f.read()
        start_marker = "/* ---------- ASISTENTE DE ACORDES, TABLATURA & CANCIONERO ---------- */"
        end_marker = "let currentHarmonicAnalysis = null;"
        js_code = html[html.index(start_marker):html.index(end_marker)]
        runner = js_code + f"\nconst r = parseSongChordsAndLyrics({json.dumps(full_song)});\nprocess.stdout.write(JSON.stringify(r));\n"
        proc = subprocess.run(["node"], input=runner, capture_output=True, text=True, encoding="utf-8", check=True, timeout=20)
        js_res = json.loads(proc.stdout)
        self.assertEqual(js_res["totalChords"], 112)
        self.assertEqual(js_res["phraseCount"], 28)
        self.assertEqual(js_res["sectionOrder"], res["sectionOrder"])
        self.assertEqual(js_res["unrecognizedTokens"], [])
        self.assertEqual(js_res["cleanLyrics"], res["cleanLyrics"])
        self.assertEqual(js_res["styleDescription"], res["styleDescription"])
        self.assertEqual(js_res["styleClauses"], res["styleClauses"])

        # 6) Paridad exacta /api/preview_parameters == run_transform_task (0 créditos)
        ctx_full = {
            "user_prompt": "Balada cálida de adoración",
            "rhythm_type": "libre",
            "harmony_clauses": res["styleClauses"],
            "selected_instruments": [],
            "selected_instrument_ids": [],
            "explicit_flags": {"bpm": False, "hihat": False, "crash_toms": False, "splash_ride": False, "tom_grooves": False, "bass_slap": False, "bass_pickup": False, "instruments": False, "rhythm": False, "vocal_gender": False},
        }
        transport = httpx.ASGITransport(app=app.app)
        app.app.dependency_overrides[app.get_current_user] = lambda: "rodryandy@gmail.com"
        try:
            async with httpx.AsyncClient(transport=transport, base_url="https://rodrix.example") as client:
                r_prev = await client.post("/api/preview_parameters", data={
                    "style": "Balada cálida de adoración",
                    "lyrics": res["cleanLyrics"],
                    "title": "Andad en el Espíritu",
                    "include_lyrics": "true",
                    "style_context_json": json.dumps(ctx_full),
                })
                self.assertEqual(r_prev.status_code, 200)
                prev_style = r_prev.json()["style_full_preview"]

            captured = []

            async def _fake_post(url, json=None, headers=None, **kwargs):
                captured.append(dict(json or {}))
                resp = MagicMock()
                resp.status_code = 200
                resp.text = '{"code": 200, "data": {"work_id": "mock_full_112"}}'
                resp.json.return_value = {"code": 200, "data": {"work_id": "mock_full_112"}}
                return resp

            mock_http = AsyncMock()
            mock_http.post = AsyncMock(side_effect=_fake_post)
            task_id = "test_full_112_parity"
            app.TASKS[task_id] = {"id": task_id, "status": "IN_PROGRESS", "logs": "", "owner_email": "rodryandy@gmail.com"}
            with patch("httpx.AsyncClient") as client_cls, \
                 patch.object(app, "gdrive_sync_generation_tasks_to_cloud", AsyncMock(return_value={"file_id": "drv_ok"})), \
                 patch.object(app, "save_library_atomic", MagicMock()), \
                 patch.object(app, "gdrive_upload_track_audio", AsyncMock(return_value={"file_id": "drv_ok"})), \
                 patch.object(app, "gdrive_sync_library_to_cloud", AsyncMock(return_value=True)):
                client_cls.return_value.__aenter__.return_value = mock_http
                await app.run_transform_task(
                    task_id=task_id,
                    style="Balada cálida de adoración",
                    lyrics=res["cleanLyrics"],
                    title="Andad en el Espíritu",
                    audio_content=None,
                    audio_filename=None,
                    ignore_audio=True,
                    include_lyrics=True,
                    bypass_copyright=False,
                    exclude_styles="",
                    vocal_gender="random",
                    weirdness=50,
                    style_influence=50,
                    audio_influence=25,
                    model="chirp-v6",
                    target_bpm=125,
                    hihat_mode="8th",
                    active_preset="",
                    lyrics_mode="custom",
                    studio_selections={"drums": "auto", "guitars": "auto", "basses": "auto", "keyboards": "auto", "consoles": "auto", "microphones": "auto"},
                    style_context=ctx_full,
                )
            self.assertEqual(len(captured), 1)
            self.assertEqual(prev_style, captured[0]["style"])
            self.assertEqual(captured[0]["prompt"], res["cleanLyrics"])
        finally:
            app.app.dependency_overrides.pop(app.get_current_user, None)


if __name__ == "__main__":
    unittest.main()
