# -*- coding: utf-8 -*-
"""
Suite de pruebas automatizadas — RODRIX MUSIC STUDIO 3.1.0:
  - RODRIX Multi-Engine (catálogo, disponibilidad, compatibilidad de 15 parámetros,
    costos por solicitud/canción, saldo de solo lectura, adaptadores simulados sin consumo
    de créditos reales, comparador de motores con valoraciones subjetivas 1–5 estrellas,
    metadatos en Biblioteca / Rodrix Hi-Fi / Album Studio / Mi Discografía).
  - Fix Global Scroll Desktop (arquitectura CSS exclusivamente >= 761px preservando móvil).
"""

import asyncio
import base64
import io
import os
import pathlib
import tempfile
import unittest
import wave
from unittest.mock import AsyncMock, MagicMock, patch

from fastapi.testclient import TestClient

import app as rodrix_app
import multi_engine_registry as mengine
import studio_store


def _make_tiny_wav_bytes() -> bytes:
    buf = io.BytesIO()
    with wave.open(buf, "wb") as wf:
        wf.setnchannels(2)
        wf.setsampwidth(2)
        wf.setframerate(44100)
        wf.writeframes(b"\x00\x00" * 4410)  # ~0.05s
    return buf.getvalue()


class TestRodrixMultiEngineAndScrollV310(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.db_path = os.path.join(self._tmp.name, "studio_v310_test.db")
        self.tracks_dir = os.path.join(self._tmp.name, "tracks")
        os.makedirs(self.tracks_dir, exist_ok=True)
        self.test_store = studio_store.StudioStore(lambda: self.db_path, json_backup_path=os.path.join(self._tmp.name, "studio.json"))
        self.test_store.ensure_schema()

    def tearDown(self):
        self._tmp.cleanup()

    def test_01_catalog_completeness_defaults_and_honesty(self):
        engines = mengine.list_all_engines_public()
        eids = {e["engine_id"] for e in engines}
        expected = {
            "udio_suno_v6",
            "udio_suno_v6_mini",
            "udio_suno_v6_wild",
            "udio_minimax_music",
            "google_lyria_3_pro",
            "google_lyria_2",
            "elevenlabs_music",
            "mureka_o2",
        }
        self.assertTrue(expected.issubset(eids))

        # Motor por defecto preserva Suno V6 (chirp-v6) sin alterar costos previos
        defaults = [e for e in engines if e.get("is_default")]
        self.assertEqual(len(defaults), 1)
        self.assertEqual(defaults[0]["engine_id"], "udio_suno_v6")
        self.assertEqual(defaults[0]["model_id"], "chirp-v6")
        self.assertEqual(defaults[0]["pricing"]["credits_per_request"], 12)
        self.assertEqual(defaults[0]["results_per_request"], 2)
        self.assertEqual(defaults[0]["pricing"]["credits_per_song"], 6.0)

        # Verificar honestidad: BPM, tonalidad y progresión nunca prometen exactitud MIDI
        for e in engines:
            compat = e["compatibility"]
            self.assertEqual(compat["bpm"]["mode"], "descriptive_only")
            self.assertEqual(compat["key"]["mode"], "descriptive_only")
            self.assertEqual(compat["chord_progression"]["mode"], "descriptive_only")
            # Nunca exponer secretos en los metadatos públicos
            dumped = str(e)
            self.assertNotIn("AIza", dumped)
            self.assertNotIn("sk-", dumped)

    def test_02_availability_states_and_strict_compatibility_validation(self):
        with patch.dict(
            os.environ,
            {
                "UDIO_API_KEY": "test_udio_key_placeholder",
                "GEMINI_API_KEY": "",
                "ELEVENLABS_API_KEY": "",
                "MUREKA_API_KEY": "",
                "GOOGLE_CLOUD_PROJECT": "",
                "VERTEX_AI_ACCESS_TOKEN": "",
            },
            clear=False,
        ):
            engines = {e["engine_id"]: e for e in mengine.list_all_engines_public()}
            self.assertEqual(engines["udio_suno_v6"]["status"], mengine.STATUS_AVAILABLE)
            self.assertEqual(engines["udio_suno_v6_mini"]["status"], mengine.STATUS_AVAILABLE)
            self.assertEqual(engines["udio_suno_v6_wild"]["status"], mengine.STATUS_AVAILABLE)
            self.assertEqual(engines["udio_minimax_music"]["status"], mengine.STATUS_AVAILABLE)
            self.assertEqual(engines["google_lyria_3_pro"]["status"], mengine.STATUS_REQUIRES_API_KEY)
            self.assertEqual(engines["google_lyria_2"]["status"], mengine.STATUS_REQUIRES_CONFIG)
            self.assertEqual(engines["elevenlabs_music"]["status"], mengine.STATUS_REQUIRES_API_KEY)
            self.assertEqual(engines["mureka_o2"]["status"], mengine.STATUS_REQUIRES_API_KEY)

            # Bloquear generación con motor sin credenciales
            ok, errs, _ = mengine.validate_generation_request("elevenlabs_music", style="Pop")
            self.assertFalse(ok)
            self.assertTrue(any("ELEVENLABS_API_KEY" in x for x in errs))

            # Bloquear audio de referencia e instrumental en MiniMax Music 2.5
            ok_ref, errs_ref, _ = mengine.validate_generation_request(
                "udio_minimax_music", lyrics="Una letra valida de prueba larga", has_audio_reference=True
            )
            self.assertFalse(ok_ref)
            self.assertTrue(any("audio de referencia" in x.lower() for x in errs_ref))

            ok_ins, errs_ins, _ = mengine.validate_generation_request(
                "udio_minimax_music", is_instrumental=True, lyrics=""
            )
            self.assertFalse(ok_ins)
            self.assertTrue(any("instrumental" in x.lower() for x in errs_ins))

            # Permitir MiniMax con letra válida sin audio de referencia
            ok_mm, errs_mm, _ = mengine.validate_generation_request(
                "udio_minimax_music", is_instrumental=False, lyrics="[Verse]\nCantando con alegria y esperanza"
            )
            self.assertTrue(ok_mm, errs_mm)

        # Probar estado temporalmente fuera de servicio
        with patch.dict(os.environ, {"UDIO_API_KEY": "k", "RODRIX_OFFLINE_UDIO_SUNO_V6_WILD": "true"}, clear=False):
            st = mengine.evaluate_engine_availability(mengine.ENGINE_BY_ID["udio_suno_v6_wild"])
            self.assertEqual(st["status"], mengine.STATUS_TEMP_OFFLINE)
            self.assertFalse(st["can_generate"])

    def test_03_cost_estimator_per_request_vs_per_song_and_comparator_total(self):
        est = mengine.estimate_generation_cost(["udio_suno_v6", "udio_suno_v6_mini", "udio_minimax_music"], include_wav=True)
        self.assertEqual(est["engine_count"], 3)
        self.assertEqual(est["total_udio_credits"], 12 + 10 + 30)
        self.assertEqual(est["total_expected_songs"], 2 + 2 + 1)
        self.assertTrue(est["wav_addon_extra_note"])
        # Verificar diferenciación por solicitud vs por canción
        v6 = next(x for x in est["engines"] if x["engine_id"] == "udio_suno_v6")
        self.assertEqual(v6["credits_per_request"], 12)
        self.assertEqual(v6["credits_per_song"], 6.0)
        self.assertAlmostEqual(v6["usd_per_song_min"], v6["usd_per_request_min"] / 2.0, places=4)

    def test_04_simulated_adapters_zero_real_credits_and_lossless_wav_provenance(self):
        """Pruebas simuladas (mocks HTTP) de adaptadores externos: 0 créditos reales consumidos."""
        wav_b64 = base64.b64encode(_make_tiny_wav_bytes()).decode("ascii")

        # 1. Google Lyria 2 (Vertex AI) -> WAV 48 kHz verificado
        mock_resp_l2 = MagicMock(status_code=200)
        mock_resp_l2.json.return_value = {"predictions": [{"bytesBase64Encoded": wav_b64}]}

        class _FakeAsyncClient:
            def __init__(self, resp):
                self._resp = resp
            async def __aenter__(self):
                return self
            async def __aexit__(self, *a):
                return False
            async def post(self, *a, **kw):
                return self._resp
            async def get(self, *a, **kw):
                return self._resp

        with patch.dict(os.environ, {"GOOGLE_CLOUD_PROJECT": "demo-proj", "VERTEX_AI_ACCESS_TOKEN": "tok"}, clear=False):
            with patch("multi_engine_registry.httpx.AsyncClient", return_value=_FakeAsyncClient(mock_resp_l2)):
                tracks = asyncio.run(
                    mengine.GoogleLyria2Adapter().generate(
                        task_id="t_l2",
                        engine_spec=mengine.ENGINE_BY_ID["google_lyria_2"],
                        title="Oracion Instrumental",
                        style="Warm acoustic piano ambient",
                        lyrics="",
                        is_instrumental=True,
                        is_auto_lyrics=False,
                        exclude_styles="drums",
                        vocal_gender="random",
                        target_duration_sec=None,
                        upload_url=None,
                        tracks_dir=self.tracks_dir,
                        log_msg=lambda m: None,
                        is_task_cancelled=lambda: False,
                    )
                )
        self.assertEqual(len(tracks), 1)
        self.assertEqual(tracks[0]["audio_format"], "wav")
        self.assertEqual(tracks[0]["provenance_hint"], "verified_lossless_original")
        self.assertTrue(os.path.exists(tracks[0]["local_audio_path"]))

        # 2. Eleven Music (PCM WAV) -> WAV nativo
        mock_resp_el = MagicMock(status_code=200, content=_make_tiny_wav_bytes())
        with patch.dict(os.environ, {"ELEVENLABS_API_KEY": "el_tok"}, clear=False):
            with patch("multi_engine_registry.httpx.AsyncClient", return_value=_FakeAsyncClient(mock_resp_el)):
                tracks_el = asyncio.run(
                    mengine.ElevenLabsMusicAdapter().generate(
                        task_id="t_el",
                        engine_spec=mengine.ENGINE_BY_ID["elevenlabs_music"],
                        title="Canto HiFi",
                        style="Soul gospel",
                        lyrics="Verso de prueba",
                        is_instrumental=False,
                        is_auto_lyrics=False,
                        exclude_styles="",
                        vocal_gender="female",
                        target_duration_sec=60,
                        upload_url=None,
                        tracks_dir=self.tracks_dir,
                        log_msg=lambda m: None,
                        is_task_cancelled=lambda: False,
                        extra_payload={"eleven_output_format": "pcm_44100"},
                    )
                )
        self.assertEqual(len(tracks_el), 1)
        self.assertEqual(tracks_el[0]["audio_format"], "wav")
        self.assertEqual(tracks_el[0]["provenance_hint"], "verified_lossless_original")

        # 3. Consulta de saldo UdioAPI solo lectura (mock)
        mock_bal = MagicMock(status_code=200)
        mock_bal.json.return_value = {"code": 200, "data": {"credits": 320, "used_credits": 80}}
        mengine._BALANCE_CACHE.clear()
        with patch.dict(os.environ, {"UDIO_API_KEY": "u_tok", "ELEVENLABS_API_KEY": ""}, clear=False):
            with patch("multi_engine_registry.httpx.AsyncClient", return_value=_FakeAsyncClient(mock_bal)):
                bals = asyncio.run(mengine.query_provider_balances(force_refresh=True))
        self.assertTrue(bals["udioapi_pro"]["ok"])
        self.assertEqual(bals["udioapi_pro"]["credits"], 320)
        self.assertEqual(bals["udioapi_pro"]["used_credits"], 80)

    def test_05_comparator_persistence_ratings_isolation_and_drive_merge(self):
        u1 = "prod1@test.com"
        u2 = "prod2@test.com"
        comp = self.test_store.create_engine_comparison(
            u1,
            title="Worship V6 vs V6 Mini",
            prompt_style="Worship 74 BPM",
            prompt_lyrics="[Verse]\nLuz eterna",
            engine_ids=["udio_suno_v6", "udio_suno_v6_mini"],
            entries=[
                {"engine_id": "udio_suno_v6", "commercial_name": "Suno V6", "track_id": "t1", "status": "completed"},
                {"engine_id": "udio_suno_v6_mini", "commercial_name": "Suno V6 Mini", "track_id": "t2", "status": "completed"},
            ],
            status="ready",
        )
        # Aislamiento estricto por usuario
        self.assertIsNone(self.test_store.get_engine_comparison(u2, comp["comparison_id"]))

        # Valoraciones subjetivas 1..5 estrellas (ignora valores fuera de rango o criterios inválidos)
        rat = self.test_store.save_engine_rating(
            u1,
            comparison_id=comp["comparison_id"],
            engine_id="udio_suno_v6",
            track_id="t1",
            scores={
                "realismo_vocal": 5,
                "pronunciacion": 4,
                "armonias": 5,
                "realismo_instrumental": 4,
                "fidelidad_estilo": 5,
                "calidad_mezcla": 4,
                "creatividad": 4,
                "resultado_general": 5,
                "fake_auto_score": 99,
            },
            notes="Excelente coro congregacional",
        )
        self.assertEqual(rat["scores"]["realismo_vocal"], 5)
        self.assertNotIn("fake_auto_score", rat["scores"])

        # Snapshot cloud + fusión en segunda instancia SQLite
        snap = self.test_store.export_cloud_snapshot()
        db2 = os.path.join(self._tmp.name, "replica.db")
        store2 = studio_store.StudioStore(lambda: db2)
        store2.ensure_schema()
        res_m = store2.merge_cloud_snapshot(snap)
        self.assertGreaterEqual(res_m["merged"], 2)
        reloaded = store2.get_engine_comparison(u1, comp["comparison_id"])
        self.assertIsNotNone(reloaded)
        self.assertEqual(len(reloaded["ratings"]), 1)
        self.assertEqual(reloaded["ratings"][0]["scores"]["resultado_general"], 5)

    def test_06_rest_endpoints_auth_transform_block_and_multi_engine_album(self):
        fake_tracks = [
            {
                "id": "tr_v6",
                "title": "Himno V6",
                "model": "chirp-v6",
                "engine_id": "udio_suno_v6",
                "duration": 180,
                "owner_email": "me@test.com",
                "audio_url": "/api/audio_file/tr_v6",
            },
            {
                "id": "tr_el",
                "title": "Salmo Eleven",
                "model": "music_v1",
                "engine_id": "elevenlabs_music",
                "provider_id": "elevenlabs",
                "provider_name": "ElevenLabs API",
                "engine_requested": "Eleven Music",
                "original_format": "wav",
                "duration": 150,
                "owner_email": "me@test.com",
                "audio_url": "/api/audio_file/tr_el",
            },
        ]

        client = TestClient(rodrix_app.app)
        # Sin sesión -> 401
        self.assertEqual(client.get("/api/engines/catalog").status_code, 401)
        self.assertEqual(client.get("/api/engines/balance").status_code, 401)
        self.assertEqual(client.get("/api/engines/comparisons").status_code, 401)

        # Con sesión autenticada
        rodrix_app.app.dependency_overrides[rodrix_app.get_current_user] = lambda: "me@test.com"
        try:
            with (
                patch.object(rodrix_app, "load_library", return_value=fake_tracks),
                patch.object(rodrix_app, "user_has_drive_permission", return_value=True),
                patch.dict(os.environ, {"ELEVENLABS_API_KEY": "", "UDIO_API_KEY": "u_test"}, clear=False),
            ):
                rc = client.get("/api/engines/catalog")
                self.assertEqual(rc.status_code, 200)
                self.assertEqual(rc.json()["default_engine_id"], "udio_suno_v6")
                self.assertGreaterEqual(len(rc.json()["engines"]), 8)

                # Intentar generar en /api/transform con motor no configurado -> bloqueado HTTP 400 (nunca fallback!)
                rt = client.post(
                    "/api/transform",
                    data={
                        "title": "Prueba Bloqueo",
                        "style": "Worship",
                        "lyrics": "[Verse]\nPrueba bloqueada",
                        "engine_id": "elevenlabs_music",
                    },
                )
                self.assertEqual(rt.status_code, 400)
                self.assertIn("ELEVENLABS_API_KEY", rt.json()["detail"])

                # Comparador exige confirm_total_cost=true antes de lanzar tareas
                rcmp_bad = client.post(
                    "/api/engines/comparisons",
                    json={
                        "title": "Test Sin Confirmar",
                        "engine_ids": ["udio_suno_v6", "udio_suno_v6_mini"],
                        "launch_tasks": True,
                        "confirm_total_cost": False,
                    },
                )
                self.assertEqual(rcmp_bad.status_code, 400)

                # /api/library enriquece metadatos de motor para filtrado y Album Studio multimotor
                rl = client.get("/api/library")
                self.assertEqual(rl.status_code, 200)
                trks = rl.json()["tracks"]
                self.assertEqual(len(trks), 2)
                eids_found = {t["engine_id"] for t in trks}
                self.assertEqual(eids_found, {"udio_suno_v6", "elevenlabs_music"})

                # Versión 3.1.0 y bloque multi_engine en /api/health
                rv = client.get("/api/version")
                self.assertEqual(rv.json()["web_version"], "3.1.0")
                self.assertEqual(rv.json()["apk_version"], "2.1.0")
                rh = client.get("/api/health")
                self.assertTrue(rh.json()["multi_engine"]["enabled"])
                self.assertEqual(rh.json()["multi_engine"]["default_engine"], "udio_suno_v6")
        finally:
            rodrix_app.app.dependency_overrides.pop(rodrix_app.get_current_user, None)

    def test_07_desktop_scroll_fix_scoped_to_desktop_only_preserving_mobile(self):
        root = pathlib.Path(__file__).resolve().parent.parent
        css = (root / "assets" / "studio_v3.css").read_text(encoding="utf-8")
        html = (root / "index.html").read_text(encoding="utf-8")
        js = (root / "assets" / "studio_v3.js").read_text(encoding="utf-8")

        # Reglas de scroll desktop estrictamente dentro de @media (min-width: 761px)
        self.assertIn("@media (min-width: 761px)", css)
        self.assertIn("grid-template-rows: minmax(0, 1fr);", css)
        self.assertIn(".sidebar > .nav", css)
        self.assertIn("body.has-gplayer .center", css)
        self.assertIn("--gplayer-height", css)
        self.assertIn(".center::-webkit-scrollbar", css)

        # Móvil (@media (max-width: 760px)) preservado intacto en index.html
        self.assertIn("@media (max-width: 760px)", html)
        self.assertIn("RodrixDesktopScrollManager", js)
        self.assertIn("RodrixMultiEngine", js)
        self.assertIn('id="multiEngineHost"', html)
        self.assertIn('id="multiEngineComparatorHost"', html)
        self.assertIn('id="libFilterProvider"', html)
        self.assertIn('id="libFilterEngine"', html)
        self.assertIn('id="libFilterModel"', html)
        self.assertIn('id="libFilterQuality"', html)
        self.assertIn('id="libFilterFormat"', html)
        self.assertIn('id="libFilterDate"', html)


if __name__ == "__main__":
    unittest.main()
