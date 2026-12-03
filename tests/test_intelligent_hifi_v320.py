# -*- coding: utf-8 -*-
"""
Suite de pruebas — RODRIX MUSIC STUDIO 3.2.0 (Intelligent Hi-Fi Production).

Cubre:
  - Perfiles de producción y directivas adaptadas (presupuesto de caracteres, sin contradicciones).
  - Smart Audio Analysis + Adaptive Mastering sobre 14 fixtures SINTÉTICOS (no son canciones reales).
  - Validación sobre audio local real existente en tracks_storage/ (0 créditos, solo lectura).
  - Compuerta de rechazo, original inmutable y bypass.
  - cache_track_audio: nunca recomprime el original (>14.5 MB crea copia `_stream.mp3` separada).
  - Endpoints /api/production/* e /api/hifi/tracks/{id}/optimize|adaptive-status|preferred-version.
  - Persistencia (preferencias, corridas adaptativas, snapshot Drive).
  - Android: AudioEffect/Offload/versionCode en fuentes y Gradle.
Nunca consume créditos de UdioAPI ni llama a servicios de pago.
"""

import asyncio
import hashlib
import os
import pathlib
import shutil
import subprocess
import tempfile
import unittest
from unittest.mock import AsyncMock, patch

from fastapi.testclient import TestClient

import app as rodrix_app
import hifi_audio_engine as hifi
import intelligent_production_engine as iprod
import studio_store

ROOT = pathlib.Path(__file__).resolve().parent.parent


def _sha256(path: str) -> str:
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for chunk in iter(lambda: f.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


def _ffmpeg(args, out_path):
    cmd = [hifi.FFMPEG_BIN, "-y", "-v", "error"] + args + [out_path]
    subprocess.run(cmd, check=True, stdout=subprocess.PIPE, stderr=subprocess.PIPE, timeout=90)


def _stereo_noise(color="pink", amp=0.12, dur=4):
    """Dos fuentes de ruido independientes fusionadas en estéreo real."""
    return [
        "-f", "lavfi", "-i", f"anoisesrc=color={color}:amplitude={amp}:duration={dur}:seed=11:sample_rate=44100",
        "-f", "lavfi", "-i", f"anoisesrc=color={color}:amplitude={amp}:duration={dur}:seed=23:sample_rate=44100",
        "-filter_complex", "[0:a][1:a]amerge=inputs=2[a]", "-map", "[a]",
    ]


def make_fixture(kind: str, out_dir: str) -> str:
    """Genera uno de los 14 fixtures sintéticos de la Sección 42. Devuelve la ruta."""
    wav = os.path.join(out_dir, f"{kind}.wav")
    pcm = ["-c:a", "pcm_s16le", "-ar", "44100"]
    if kind == "balanced":
        _ffmpeg(_stereo_noise("pink", 0.12) + pcm, wav)
    elif kind == "excess_highs":
        _ffmpeg(
            _stereo_noise("pink", 0.05)[:-4]
            + ["-filter_complex", "[0:a][1:a]amerge=inputs=2,highpass=f=6500,volume=6[a]", "-map", "[a]"]
            + pcm, wav,
        )
    elif kind == "repetitive_sharp_transients":
        _ffmpeg(
            ["-f", "lavfi", "-i",
             "aevalsrc='if(lt(mod(t,0.125),0.012),0.9*(random(0)*2-1),0.0)|if(lt(mod(t,0.125),0.012),0.9*(random(1)*2-1),0.0)':d=4:s=44100",
             "-af", "highpass=f=7000"] + pcm, wav,
        )
    elif kind == "stereo_imbalance":
        _ffmpeg(
            _stereo_noise("pink", 0.12)[:-4]
            + ["-filter_complex", "[0:a][1:a]amerge=inputs=2,pan=stereo|c0=c0|c1=0.18*c1[a]", "-map", "[a]"]
            + pcm, wav,
        )
    elif kind == "excess_bass":
        _ffmpeg(
            ["-f", "lavfi", "-i", "sine=frequency=55:duration=4:sample_rate=44100",
             "-ac", "2", "-af", "volume=0.7"] + pcm, wav,
        )
    elif kind == "clipping":
        _ffmpeg(
            ["-f", "lavfi", "-i", "sine=frequency=440:duration=4:sample_rate=44100",
             "-ac", "2", "-af", "volume=4.0:precision=float"] + pcm, wav,
        )
    elif kind == "dynamic":
        _ffmpeg(
            ["-f", "lavfi", "-i", "sine=frequency=330:duration=6:sample_rate=44100",
             "-ac", "2", "-af", "volume='if(lt(mod(t,2),1),0.8,0.02)':eval=frame"] + pcm, wav,
        )
    elif kind == "overcompressed":
        _ffmpeg(
            _stereo_noise("pink", 0.5)[:-4]
            + ["-filter_complex", "[0:a][1:a]amerge=inputs=2,acompressor=threshold=0.01:ratio=20:attack=1:release=20,alimiter=limit=0.95[a]", "-map", "[a]"]
            + pcm, wav,
        )
    elif kind == "mono":
        _ffmpeg(["-f", "lavfi", "-i", "anoisesrc=color=pink:amplitude=0.12:duration=4:seed=5:sample_rate=44100", "-ac", "1"] + pcm, wav)
    elif kind == "stereo":
        _ffmpeg(_stereo_noise("brown", 0.2) + pcm, wav)
    elif kind == "silence":
        _ffmpeg(["-f", "lavfi", "-i", "anullsrc=channel_layout=stereo:sample_rate=44100", "-t", "3"] + pcm, wav)
    elif kind == "mp3":
        p = os.path.join(out_dir, "fx.mp3")
        _ffmpeg(_stereo_noise("pink", 0.12) + ["-c:a", "libmp3lame", "-b:a", "192k"], p)
        return p
    elif kind == "wav":
        _ffmpeg(_stereo_noise("pink", 0.12) + pcm, wav)
    elif kind == "flac":
        p = os.path.join(out_dir, "fx.flac")
        _ffmpeg(_stereo_noise("pink", 0.12) + ["-c:a", "flac"], p)
        return p
    else:
        raise ValueError(kind)
    return wav


FIXTURE_KINDS = [
    "balanced", "excess_highs", "repetitive_sharp_transients", "stereo_imbalance", "excess_bass",
    "clipping", "dynamic", "overcompressed", "mono", "stereo", "silence", "mp3", "wav", "flac",
]


class TestProductionProfilesAndDirectives(unittest.TestCase):
    def test_01_five_profiles_and_default(self):
        ids = [p["id"] for p in iprod.list_production_profiles()]
        self.assertEqual(
            set(ids), {"standard", "hifi_natural", "studio_reference", "audiophile_premium", "vintage_analog"}
        )
        self.assertEqual(iprod.DEFAULT_PRODUCTION_PROFILE, "hifi_natural")
        std = iprod.get_production_profile("standard")
        self.assertFalse(std["auto_optimize_default"])
        # Perfil desconocido cae de forma segura en el valor por defecto
        self.assertIn(iprod.get_production_profile("no_existe")["id"], ids)

    def test_02_standard_adds_no_directives(self):
        res = iprod.build_production_directives_for_style(
            profile_id="standard", style_text="gospel worship", available_char_budget=200
        )
        self.assertFalse((res.get("directives") or res.get("text") or "").strip())

    def test_03_directives_respect_budget_and_instrumental(self):
        res = iprod.build_production_directives_for_style(
            profile_id="hifi_natural", style_text="solo piano ballad", is_instrumental=True, available_char_budget=120
        )
        text = (res.get("directives") or res.get("text") or "")
        self.assertLessEqual(len(text), 120)
        low = text.lower()
        self.assertNotIn("vocal", low)  # no contradice el pedido instrumental
        zero = iprod.build_production_directives_for_style(
            profile_id="hifi_natural", style_text="rock", available_char_budget=0
        )
        self.assertEqual((zero.get("directives") or zero.get("text") or "").strip(), "")


class TestSmartAnalysisFixtures(unittest.IsolatedAsyncioTestCase):
    """14 fixtures sintéticos. Son señales generadas con FFmpeg, NO canciones reales."""

    @classmethod
    def setUpClass(cls):
        cls.tmp = tempfile.mkdtemp(prefix="rodrix_v320_fx_")
        cls.files = {k: make_fixture(k, cls.tmp) for k in FIXTURE_KINDS}

    @classmethod
    def tearDownClass(cls):
        shutil.rmtree(cls.tmp, ignore_errors=True)

    async def _run(self, kind, **kw):
        src = self.files[kind]
        before_hash = _sha256(src)
        out_dir = os.path.join(self.tmp, f"out_{kind}")
        res = await iprod.run_adaptive_mastering(src, out_dir, profile_id=kw.pop("profile_id", "hifi_natural"), **kw)
        # Invariante universal: el original jamás se modifica
        self.assertEqual(before_hash, _sha256(src), f"El original {kind} fue modificado")
        return res

    async def test_01_all_fixtures_original_untouched_and_invariants(self):
        for kind in FIXTURE_KINDS:
            with self.subTest(kind=kind):
                res = await self._run(kind)
                self.assertIn(res["decision"], {"optimized", "keep_original", "rejected_keep_original", "bypass"})
                self.assertIn(res["recommended_version"], {"original", "optimized"})
                self.assertTrue(res["status_message"])
                if res["decision"] == "optimized":
                    self.assertTrue(os.path.exists(res["output_path"]))
                    self.assertTrue(res["validation"]["passed"])
                    b = res["before_analysis"]["base"]
                    a = res["after_analysis"]["base"]
                    self.assertAlmostEqual(float(b["duration_sec"]), float(a["duration_sec"]), delta=0.15)
                    self.assertEqual(int(b["channels"]), int(a["channels"]))
                    self.assertEqual(int(b["sample_rate"]), int(a["sample_rate"]))
                    if a.get("true_peak_dbtp") is not None:
                        self.assertLessEqual(float(a["true_peak_dbtp"]), -0.5)
                else:
                    self.assertFalse(res.get("output_path"))

    async def test_02_silence_never_processed(self):
        res = await self._run("silence")
        self.assertNotEqual(res["decision"], "optimized")
        codes = [f["code"] for f in res["before_analysis"]["diagnosis"]["findings"]]
        self.assertIn("silent_or_near_silent", codes)

    async def test_03_bypass_keeps_original(self):
        res = await self._run("excess_highs", force_bypass=True)
        self.assertEqual(res["recommended_version"], "original")
        self.assertFalse(res.get("output_path"))

    async def test_04_standard_profile_never_processes(self):
        for kind in ("excess_highs", "repetitive_sharp_transients", "balanced"):
            res = await self._run(kind, profile_id="standard")
            self.assertNotEqual(res["decision"], "optimized", kind)

    async def test_05_analysis_structure_and_no_instrument_claims(self):
        bundle = await iprod.smart_analyze_audio(self.files["repetitive_sharp_transients"])
        self.assertTrue({"base", "smart", "diagnosis"}.issubset(bundle.keys()))
        blob = str(bundle["diagnosis"]).lower()
        self.assertNotIn("hi-hat detectado", blob)
        self.assertNotIn("hihat detectado", blob)
        self.assertTrue(bundle["diagnosis"]["findings"])

    async def test_06_excess_highs_and_transients_flagged_more_than_balanced(self):
        bal = await iprod.smart_analyze_audio(self.files["balanced"])
        hi = await iprod.smart_analyze_audio(self.files["excess_highs"])
        tr = await iprod.smart_analyze_audio(self.files["repetitive_sharp_transients"])
        self.assertGreaterEqual(hi["diagnosis"]["actionable_count"], bal["diagnosis"]["actionable_count"])
        self.assertGreaterEqual(tr["diagnosis"]["actionable_count"], bal["diagnosis"]["actionable_count"])
        self.assertTrue(hi["diagnosis"]["actionable_count"] + tr["diagnosis"]["actionable_count"] > 0)

    async def test_07_rejection_gate_removes_degraded_output(self):
        before = await iprod.smart_analyze_audio(self.files["balanced"])
        degraded = {
            "base": dict(before["base"], true_peak_dbtp=0.5, clipping_events=500),
            "smart": before["smart"],
            "diagnosis": before["diagnosis"],
        }
        val = iprod.validate_before_vs_after(before, degraded, {"corrections": []})
        self.assertFalse(val["passed"])


class TestRealLocalAudio(unittest.IsolatedAsyncioTestCase):
    """Audio real preexistente (solo lectura, 0 créditos)."""

    async def test_01_real_tracks_smart_analysis_and_original_integrity(self):
        tdir = ROOT / "tracks_storage"
        cands = []
        if tdir.is_dir():
            cands = sorted(
                [p for p in tdir.iterdir() if p.suffix.lower() in (".wav", ".mp3") and "_stream" not in p.name],
                key=lambda p: p.stat().st_size,
            )[:3]
        if not cands:
            self.skipTest("No hay audio real local en tracks_storage/")
        for p in cands:
            with self.subTest(file=p.name):
                before_hash = _sha256(str(p))
                with tempfile.TemporaryDirectory() as td:
                    res = await iprod.run_adaptive_mastering(str(p), td, profile_id="hifi_natural")
                self.assertEqual(before_hash, _sha256(str(p)))
                self.assertIn(res["decision"], {"optimized", "keep_original", "rejected_keep_original"})
                self.assertIn("findings", res["before_analysis"]["diagnosis"])


class TestCacheTrackAudioNonDestructive(unittest.IsolatedAsyncioTestCase):
    async def test_oversize_original_preserved_with_separate_stream_copy(self):
        with tempfile.TemporaryDirectory() as td:
            fixture = os.path.join(td, "fixture.wav")
            _ffmpeg(["-f", "lavfi", "-i", "sine=frequency=440:duration=100:sample_rate=44100", "-ac", "2", "-c:a", "pcm_s16le"], fixture)
            with open(fixture, "rb") as source:
                payload = source.read()
            expected = hashlib.sha256(payload).hexdigest()

            class _Resp:
                status_code = 200
                async def aiter_bytes(self, n):
                    for i in range(0, len(payload), n):
                        yield payload[i:i + n]
                async def __aenter__(self): return self
                async def __aexit__(self, *a): return False

            class _Client:
                def __init__(self, *a, **k): pass
                async def __aenter__(self): return self
                async def __aexit__(self, *a): return False
                def stream(self, *a, **k): return _Resp()

            async def fake_enforce(path, **kwargs):
                out = os.path.join(td, "converted.mp3")
                _ffmpeg(["-i", path, "-c:a", "libmp3lame", "-b:a", "128k"], out)
                os.replace(out, path)

            with patch.object(rodrix_app, "TRACKS_DIR", td), \
                 patch.object(rodrix_app.httpx, "AsyncClient", _Client), \
                 patch.object(rodrix_app, "enforce_max_file_size_mp3", side_effect=fake_enforce):
                url = await rodrix_app.cache_track_audio("big_one", "https://example.invalid/a.mp3")
            self.assertEqual(url, "/api/audio_file/big_one")
            orig = os.path.join(td, "big_one.mp3")
            self.assertEqual(_sha256(orig), expected, "El original fue recomprimido/modificado")
            # The download cache preserves original bytes; the owner-scoped streaming
            # stage runs separately once ownership is established (Phase 2B2).
            import rodrix_streaming_assets as streaming
            from rodrix_playback_variants import playback_variants
            self.assertGreater(os.path.getsize(orig), streaming.MAX_BYTES)
            store = studio_store.StudioStore(lambda: os.path.join(td, "contract.sqlite"), os.path.join(td, "contract-backup.json"))
            store.ensure_schema()
            owner = "regression@example.invalid"
            track = {"id":"big_one", "owner_email":owner, "audio_url":url}
            asset = await streaming.register_streaming(store, owner, track, orig, os.path.join(td,"streaming"))
            self.assertIsNotNone(asset)
            self.assertEqual(asset["role"], "streaming")
            self.assertEqual(asset["codec"], "mp3")
            self.assertLessEqual(asset["size_bytes"], streaming.MAX_BYTES)
            self.assertNotEqual(os.path.realpath(asset["local_path"]), os.path.realpath(orig))
            self.assertEqual(_sha256(asset["local_path"]), asset["sha256"])
            self.assertEqual(os.path.basename(asset["local_path"]), asset["sha256"]+".mp3")
            original = store.get_audio_asset(owner, asset["source_asset_id"])
            self.assertEqual(original["sha256"], expected)
            self.assertEqual(_sha256(orig), expected)
            self.assertEqual(playback_variants(store, owner, track, "streaming")["streaming"], "/api/hifi/assets/"+asset["asset_id"]+"/stream")
            self.assertIsNone(store.get_audio_asset("other@example.invalid", asset["asset_id"]))
            again=await streaming.register_streaming(store, owner, track, orig, os.path.join(td,"streaming"))
            self.assertEqual(again["asset_id"],asset["asset_id"])


class TestStoreAndEndpoints(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.tmpdir = tempfile.mkdtemp(prefix="rodrix_v320_api_")
        cls.db_path = os.path.join(cls.tmpdir, "studio_v320_test.db")
        cls.src = os.path.join(cls.tmpdir, "t_v320_01.mp3")
        _ffmpeg(_stereo_noise("pink", 0.15, 3) + ["-c:a", "libmp3lame", "-b:a", "192k"], cls.src)
        cls.library = [{
            "id": "t_v320_01", "title": "Prueba 320", "duration": 3.0,
            "owner_email": "usera@rodrix.test", "audio_url": "/api/audio_file/t_v320_01",
            "model": "chirp-v6", "style": "gospel worship",
        }]

    @classmethod
    def tearDownClass(cls):
        shutil.rmtree(cls.tmpdir, ignore_errors=True)

    def setUp(self):
        self.prev_db_env = os.environ.get("RODRIX_DB_PATH")
        os.environ["RODRIX_DB_PATH"] = self.db_path
        rodrix_app.STUDIO_STORE._initialized_paths.clear()
        rodrix_app.STUDIO_STORE.ensure_schema()
        self.dst = os.path.join(rodrix_app.TRACKS_DIR, "t_v320_01.mp3")
        shutil.copy2(self.src, self.dst)
        rodrix_app.app.dependency_overrides[rodrix_app.get_current_user] = lambda: "usera@rodrix.test"
        self.lib_patch = patch.object(rodrix_app, "load_library", return_value=list(self.library))
        self.lib_patch.start()
        self.client = TestClient(rodrix_app.app)

    def tearDown(self):
        self.lib_patch.stop()
        rodrix_app.app.dependency_overrides.clear()
        if os.path.exists(self.dst):
            os.remove(self.dst)
        if self.prev_db_env is None:
            os.environ.pop("RODRIX_DB_PATH", None)
        else:
            os.environ["RODRIX_DB_PATH"] = self.prev_db_env

    def test_01_endpoints_require_auth(self):
        rodrix_app.app.dependency_overrides.clear()
        for meth, ep in (
            ("GET", "/api/production/profiles"),
            ("PUT", "/api/production/preferences"),
            ("POST", "/api/production/preview-directives"),
            ("POST", "/api/hifi/tracks/t_v320_01/optimize"),
            ("GET", "/api/hifi/tracks/t_v320_01/adaptive-status"),
            ("PUT", "/api/hifi/tracks/t_v320_01/preferred-version"),
        ):
            r = self.client.request(meth, ep, json={})
            self.assertEqual(r.status_code, 401, ep)

    def test_02_profiles_and_preferences_roundtrip(self):
        r = self.client.get("/api/production/profiles")
        self.assertEqual(r.status_code, 200)
        j = r.json()
        self.assertEqual(j["default_profile"], "hifi_natural")
        self.assertEqual(len(j["profiles"]), 5)
        self.assertTrue(j["preferences"]["external_eq_compat"])
        self.assertFalse(j["preferences"]["direct_audio_mode"])

        r2 = self.client.put("/api/production/preferences", json={
            "default_profile": "studio_reference", "auto_optimize": False,
            "direct_audio_mode": True, "external_eq_compat": False, "playback_mode": "original",
        })
        self.assertEqual(r2.status_code, 200)
        p = self.client.get("/api/production/profiles").json()["preferences"]
        self.assertEqual(p["default_profile"], "studio_reference")
        self.assertFalse(p["auto_optimize"])
        self.assertTrue(p["direct_audio_mode"])
        self.assertFalse(p["external_eq_compat"])
        self.assertEqual(p["playback_mode"], "original")
        # Perfil inválido no se persiste
        self.client.put("/api/production/preferences", json={"default_profile": "hacker"})
        p2 = self.client.get("/api/production/profiles").json()["preferences"]
        self.assertEqual(p2["default_profile"], "studio_reference")

    def test_03_preview_directives(self):
        r = self.client.post("/api/production/preview-directives", json={
            "profile_id": "hifi_natural", "style": "classic rock", "available_char_budget": 150,
        })
        self.assertEqual(r.status_code, 200)
        self.assertTrue(r.json()["ok"])

    def test_04_optimize_zero_credit_original_preserved_and_status(self):
        before = _sha256(self.dst)
        with patch.object(rodrix_app, "enforce_max_file_size_mp3", new=AsyncMock()):
            r = self.client.post("/api/hifi/tracks/t_v320_01/optimize", json={"profile_id": "hifi_natural"})
        self.assertEqual(r.status_code, 200, r.text)
        j = r.json()
        self.assertTrue(j["ok"])
        self.assertIn(j["run"]["decision"], {"optimized", "keep_original", "rejected_keep_original"})
        self.assertEqual(before, _sha256(self.dst))
        st = self.client.get("/api/hifi/tracks/t_v320_01/adaptive-status").json()
        self.assertEqual(st["run"]["track_id"], "t_v320_01")
        # Preferencia A/B
        bad = self.client.put("/api/hifi/tracks/t_v320_01/preferred-version", json={"preference": "xyz"})
        self.assertEqual(bad.status_code, 400)
        ok = self.client.put("/api/hifi/tracks/t_v320_01/preferred-version", json={"preference": "original"})
        self.assertEqual(ok.status_code, 200)
        self.assertEqual(ok.json()["run"]["user_preferred_version"], "original")
        det = self.client.get("/api/hifi/tracks/t_v320_01")
        self.assertEqual(det.status_code, 200)
        self.assertIn("production_profiles", det.json())

    def test_05_version_and_health(self):
        self.assertEqual(self.client.get("/api/version").json()["web_version"], '3.3.0')
        h = self.client.get("/api/health").json()
        self.assertTrue(h["intelligent_production"]["enabled"])

    def test_06_drive_snapshot_contains_v320_tables(self):
        self.client.put("/api/production/preferences", json={"default_profile": "vintage_analog"})
        snap = rodrix_app.STUDIO_STORE.export_cloud_snapshot()
        blob = str(snap)
        self.assertIn("vintage_analog", blob)
        res = rodrix_app.STUDIO_STORE.merge_cloud_snapshot(snap)
        self.assertIsNotNone(res)


class TestAndroidSourcesAndFrontend(unittest.TestCase):
    def test_01_gradle_version_and_signing(self):
        g = (ROOT / "android" / "app" / "build.gradle").read_text(encoding="utf-8")
        self.assertIn("versionCode 5", g)
        self.assertIn('versionName "2.3.0"', g)
        self.assertIn("signingConfigs.debug", g)

    def test_02_service_announces_audio_session_and_disables_offload(self):
        svc = (ROOT / "android/app/src/main/java/com/rodrix/musiccreator/RodrixPlaybackService.java").read_text(encoding="utf-8")
        self.assertIn("onAudioSessionIdChanged", svc)
        self.assertIn("AUDIO_OFFLOAD_MODE_DISABLED", svc)
        mgr = (ROOT / "android/app/src/main/java/com/rodrix/musiccreator/RodrixAudioEffectSessionManager.java").read_text(encoding="utf-8")
        self.assertIn("ACTION_OPEN_AUDIO_EFFECT_CONTROL_SESSION", mgr)
        self.assertIn("ACTION_CLOSE_AUDIO_EFFECT_CONTROL_SESSION", mgr)
        self.assertIn("sessionId > 0", mgr)

    def test_03_bridge_methods(self):
        ma = (ROOT / "android/app/src/main/java/com/rodrix/musiccreator/MainActivity.java").read_text(encoding="utf-8")
        for name in ("setExternalEqCompatibility", "setDirectAudioMode", "getAudioDiagnosticsJson"):
            self.assertIn(name, ma)

    def test_04_frontend_wiring(self):
        html = (ROOT / "index.html").read_text(encoding="utf-8")
        js = (ROOT / "assets" / "studio_v3.js").read_text(encoding="utf-8")
        css = (ROOT / "assets" / "studio_v3.css").read_text(encoding="utf-8")
        self.assertIn('id="productionQualityHost"', html)
        self.assertIn("studio_v3.js?v=3.2.0", html)
        self.assertIn("appendToFormData(fd)", html)
        self.assertIn("window.RodrixIntelligentProduction = (function", js)
        self.assertIn("Optimizar calidad sonora", js)
        self.assertIn("Compatibilidad con ecualizadores externos (Poweramp EQ)", js)
        self.assertIn("No garantiza reproducción bit-perfect", js)
        self.assertIn(".prod-card", css)

    def test_05_honesty_no_bitperfect_claims(self):
        js = (ROOT / "assets" / "studio_v3.js").read_text(encoding="utf-8")
        low = js.lower()
        self.assertNotIn("bit-perfect garantizado", low)
        self.assertNotIn("hi-res garantizado", low)

    def test_06_apk_backend_constants(self):
        self.assertEqual(rodrix_app.RODRIX_WEB_VERSION, '3.3.0')
        self.assertEqual(rodrix_app.RODRIX_APK_VERSION_NAME, '2.3.0')
        self.assertEqual(rodrix_app.RODRIX_APK_VERSION_CODE, 5)


if __name__ == "__main__":
    unittest.main()
