# -*- coding: utf-8 -*-
"""
Suite integral de pruebas para RODRIX MUSIC STUDIO 3.0.0:
  - Fase 1: Rodrix Hi-Fi (Sección 38) — FFprobe, EBU R128 LUFS, True Peak, waveform,
    espectro FFT, espectrograma PNG, clasificación estricta de procedencia, preservación
    inmutable del original, masterización multipaso + dithering, A/B loudness-matched,
    streaming Range 206, archivos corruptos, protección SSRF, cliente WAV UdioAPI (0 créditos).
  - Fase 2: Rodrix Album Studio (Sección 39) — CRUD proyectos, pistas referenciadas,
    reordenamiento, portadas locales y subidas (hasta 3000×3000 con honestidad nativa/reescalada),
    análisis conjunto, masterización de álbum, exportación ZIP + playlist M3U8, aislamiento usuarios.
  - Fase 3: Mi Discografía (Sección 40) — perfiles artísticos privados, publicación interna,
    inmutabilidad de ediciones anteriores, linaje de ediciones, filtros/ordenamiento/estadísticas,
    archivado y borrado seguro preservando canciones originales, recuperación tras reinicio.
  - Fase 4: Consolidación RODRIX MUSIC STUDIO 3.0.0 (Sección 41-42) — dashboard, navegación
    agrupada, versionado 3.0.0, 0 regresiones, sintaxis JS validada.

NOTA: Utiliza fixtures de audio generados localmente con FFmpeg en directorio temporal aislado.
      No altera canciones reales de usuarios ni consume créditos de UdioAPI.
"""

import asyncio
import io
import json
import os
import shutil
import subprocess
import tempfile
import unittest
import zipfile
from pathlib import Path
from unittest.mock import patch

os.environ.setdefault("RODRIX_DISABLE_GDRIVE_NETWORK", "1")

from fastapi.testclient import TestClient
from PIL import Image

import album_export_engine as alb_exp
import app as rodrix_app
import hifi_audio_engine as hifi
import studio_store

REPO_ROOT = Path(__file__).resolve().parent.parent


def _gen_sine_audio(out_path: str, freq: int = 440, dur: float = 2.0, sr: int = 44100, codec: str = "pcm_s16le", extra=None):
    cmd = [
        hifi.FFMPEG_BIN, "-y", "-v", "error",
        "-f", "lavfi", "-i", f"sine=frequency={freq}:sample_rate={sr}:duration={dur}",
        "-f", "lavfi", "-i", f"sine=frequency={freq + 110}:sample_rate={sr}:duration={dur}",
        "-filter_complex", "[0:a][1:a]amerge=inputs=2,volume=2.5[a]",
        "-map", "[a]",
        "-ar", str(sr),
        "-c:a", codec,
    ]
    if extra:
        cmd.extend(extra)
    cmd.append(out_path)
    subprocess.run(cmd, check=True, stdout=subprocess.PIPE, stderr=subprocess.PIPE, timeout=30)


class TestRodrixHiFiUnitAndEngines(unittest.TestCase):
    """Pruebas reales sobre FFprobe, FFmpeg, FFT, clasificación de procedencia y portadas (fixtures locales)."""

    @classmethod
    def setUpClass(cls):
        cls.tmpdir = tempfile.mkdtemp(prefix="rodrix_v3_hifi_unit_")
        cls.wav16 = os.path.join(cls.tmpdir, "fixture_16.wav")
        cls.wav24 = os.path.join(cls.tmpdir, "fixture_24.wav")
        cls.flac24 = os.path.join(cls.tmpdir, "fixture_24.flac")
        cls.mp3 = os.path.join(cls.tmpdir, "fixture.mp3")
        cls.corrupt = os.path.join(cls.tmpdir, "corrupt.wav")

        _gen_sine_audio(cls.wav16, 440, 2.0, 44100, "pcm_s16le")
        _gen_sine_audio(cls.wav24, 520, 2.0, 48000, "pcm_s24le")
        _gen_sine_audio(cls.flac24, 660, 2.0, 48000, "flac", ["-sample_fmt", "s32", "-bits_per_raw_sample", "24"])
        _gen_sine_audio(cls.mp3, 440, 2.0, 44100, "libmp3lame", ["-b:a", "192k"])
        Path(cls.corrupt).write_bytes(b"NOT_A_REAL_AUDIO_FILE_CORRUPTED_HEADER_0000" * 4)

    @classmethod
    def tearDownClass(cls):
        shutil.rmtree(cls.tmpdir, ignore_errors=True)

    def test_01_ffprobe_identifies_mp3_wav_flac_and_rejects_corrupt(self):
        m_mp3 = hifi.probe_audio_metadata(self.mp3)
        self.assertEqual(m_mp3["codec"], "mp3")
        self.assertEqual(m_mp3["sample_rate"], 44100)
        self.assertIsNone(m_mp3["bit_depth"])  # Nunca inventar profundidad de bits en códec con pérdida

        m_wav16 = hifi.probe_audio_metadata(self.wav16)
        self.assertEqual(m_wav16["codec"], "pcm_s16le")
        self.assertEqual(m_wav16["bit_depth"], 16)
        self.assertEqual(m_wav16["channels"], 2)

        m_wav24 = hifi.probe_audio_metadata(self.wav24)
        self.assertEqual(m_wav24["codec"], "pcm_s24le")
        self.assertEqual(m_wav24["sample_rate"], 48000)
        self.assertEqual(m_wav24["bit_depth"], 24)

        m_flac = hifi.probe_audio_metadata(self.flac24)
        self.assertEqual(m_flac["codec"], "flac")
        self.assertEqual(m_flac["bit_depth"], 24)

        with self.assertRaises(ValueError):
            hifi.probe_audio_metadata(self.corrupt)

    def test_02_strict_provenance_classification_never_overclaims_lossless(self):
        # Un WAV 24-bit/96kHz convertido desde un MP3 JAMÁS es 'verified_lossless_original'
        cat_w, _ = hifi.classify_provenance("pcm_s24le", "wav", origin="local_transcode", source_provenance="compressed_original")
        self.assertEqual(cat_w, "converted_wav")
        cat_f, _ = hifi.classify_provenance("flac", "flac", origin="local_transcode", source_provenance="compressed_original")
        self.assertEqual(cat_f, "converted_flac")
        # Un WAV del proveedor UdioAPI sin prueba de cadena pre-PCM es 'provider_wav'
        cat_p, _ = hifi.classify_provenance("pcm_s16le", "wav", origin="udio_wav_api")
        self.assertEqual(cat_p, "provider_wav")
        # MP3 del proveedor es 'compressed_original'
        cat_m, _ = hifi.classify_provenance("mp3", "mp3", origin="library")
        self.assertEqual(cat_m, "compressed_original")
        # Masterizado es 'professional_master'
        cat_ms, _ = hifi.classify_provenance("pcm_s24le", "wav", is_mastered=True)
        self.assertEqual(cat_ms, "professional_master")
        # Subida de usuario es 'user_audio'
        cat_u, _ = hifi.classify_provenance("flac", "flac", origin="user_upload")
        self.assertEqual(cat_u, "user_audio")

    def test_03_full_audio_analysis_lufs_true_peak_waveform_fft_spectrogram_and_sha256(self):
        res = asyncio.run(hifi.analyze_audio_file(self.wav16, asset_id="unit_test_asset_1", provenance_category="user_audio", generate_spectrogram=True))
        self.assertEqual(len(res["sha256"]), 64)
        self.assertIsNotNone(res["integrated_lufs"])
        self.assertIsNotNone(res["true_peak_dbtp"])
        self.assertIsNotNone(res["rms_db"])
        self.assertIsNotNone(res["dynamic_range_db"])
        self.assertEqual(len(res["waveform_peaks"]), 120)
        self.assertEqual(len(res["spectrum_bins"]), 32)
        self.assertTrue(any(p > 0.05 for p in res["waveform_peaks"]))
        self.assertTrue(os.path.exists(res["spectrogram_path"]))
        self.assertGreater(os.path.getsize(res["spectrogram_path"]), 1000)

    def test_04_mastering_preserves_original_and_applies_dithering_on_bit_reduction(self):
        orig_sha_before = hifi.compute_file_sha256(self.wav24)
        out_master = os.path.join(self.tmpdir, "master_16.wav")
        res = asyncio.run(
            hifi.render_mastered_audio(
                source_path=self.wav24,
                output_path=out_master,
                profile_id="streaming_balanced",
                output_format="wav",
                target_bit_depth=16,
            )
        )
        # Original 100% inmutable
        self.assertEqual(hifi.compute_file_sha256(self.wav24), orig_sha_before)
        self.assertTrue(res["dithering_applied"])  # 24-bit -> 16-bit aplica dithering triangular
        self.assertEqual(res["meta"]["bit_depth"], 16)
        self.assertEqual(res["meta"]["sample_rate"], 48000)  # Frecuencia original preservada por defecto
        self.assertFalse(res["sample_rate_converted"])
        # Compensación A/B coherente
        ab = hifi.compute_ab_gain_compensation(-16.0, -14.0)
        self.assertTrue(ab["available"])
        self.assertEqual(ab["delta_lufs"], 2.0)
        self.assertEqual(ab["master_attenuation_db"], -2.0)

    def test_05_ssrf_url_guard_blocks_internal_hosts(self):
        for bad in ("http://127.0.0.1/a.wav", "http://localhost:8000/secret", "http://169.254.169.254/latest/meta-data/", "file:///etc/passwd"):
            ok, _ = hifi.is_safe_remote_url(bad)
            self.assertFalse(ok, f"SSRF guard should block {bad}")

    def test_06_cover_engine_3000px_template_and_honest_upscale_disclosure(self):
        tpl_res = alb_exp.render_template_cover("u1", "alb_cov_3k", "Álbum 3000", "Artista Test", "gold_worship", target_size=3000)
        self.assertEqual(tpl_res["output_width"], 3000)
        self.assertEqual(tpl_res["output_height"], 3000)
        self.assertFalse(tpl_res["is_upscaled"])
        self.assertTrue(os.path.exists(tpl_res["file_path"]))
        os.remove(tpl_res["file_path"])
        os.remove(tpl_res["thumb_path"])

        # Subir imagen pequeña de 300×300 pidiendo 1200×1200 debe marcar is_upscaled=True
        buf = io.BytesIO()
        Image.new("RGB", (300, 300), (40, 80, 140)).save(buf, format="JPEG")
        up_res = alb_exp.process_uploaded_cover(buf.getvalue(), "alb_up_small", target_size=1200)
        self.assertTrue(up_res["is_upscaled"])
        self.assertEqual(up_res["native_width"], 300)
        self.assertEqual(up_res["output_width"], 1200)
        self.assertIn("ampliada", up_res["resolution_disclosure"].lower())
        os.remove(up_res["file_path"])
        os.remove(up_res["thumb_path"])


class TestRodrixMusicStudioEndToEndAPI(unittest.TestCase):
    """Pruebas de integración completas sobre FastAPI (aisladas en DB/directorio temporal, 0 créditos UdioAPI)."""

    @classmethod
    def setUpClass(cls):
        cls.tmpdir = tempfile.mkdtemp(prefix="rodrix_v3_api_")
        cls.db_path = os.path.join(cls.tmpdir, "studio_v3_test.db")
        cls.tracks_dir = os.path.join(cls.tmpdir, "tracks")
        os.makedirs(cls.tracks_dir, exist_ok=True)

        # Crear 2 canciones de prueba reales en el directorio temporal
        cls.t1_mp3 = os.path.join(cls.tracks_dir, "t_v3_01.mp3")
        cls.t2_mp3 = os.path.join(cls.tracks_dir, "t_v3_02.mp3")
        _gen_sine_audio(cls.t1_mp3, 440, 2.0, 44100, "libmp3lame", ["-b:a", "192k"])
        _gen_sine_audio(cls.t2_mp3, 550, 2.2, 44100, "libmp3lame", ["-b:a", "192k"])

        cls.mock_library = [
            {
                "id": "t_v3_01",
                "title": "Amanecer de Gracia",
                "duration": 2.0,
                "owner_email": "usera@rodrix.test",
                "audio_url": "/api/audio_file/t_v3_01",
                "lyrics": "[Verse 1]\nBrilla el alba sobre el mar.",
                "model": "chirp-v6",
            },
            {
                "id": "t_v3_02",
                "title": "Río de Paz",
                "duration": 2.2,
                "owner_email": "usera@rodrix.test",
                "audio_url": "/api/audio_file/t_v3_02",
                "lyrics": "[Chorus]\nCorre el río con serenidad.",
                "model": "chirp-v6",
            },
        ]

    @classmethod
    def tearDownClass(cls):
        shutil.rmtree(cls.tmpdir, ignore_errors=True)

    def setUp(self):
        self.prev_db_env = os.environ.get("RODRIX_DB_PATH")
        os.environ["RODRIX_DB_PATH"] = self.db_path
        self.prev_tracks_dir = rodrix_app.TRACKS_DIR
        self.prev_load_lib = rodrix_app.load_library
        # Guardar store aislado en la instancia real de STUDIO_STORE
        rodrix_app.STUDIO_STORE._initialized_paths.clear()
        rodrix_app.STUDIO_STORE.ensure_schema()

        # Copiar pistas fixture dentro de TRACKS_DIR actual para que _ensure_local_track_audio las encuentre sin alterar biblioteca real
        self.copied_fixtures = []
        for fn, src in (("t_v3_01.mp3", self.t1_mp3), ("t_v3_02.mp3", self.t2_mp3)):
            dst = os.path.join(rodrix_app.TRACKS_DIR, fn)
            shutil.copy2(src, dst)
            self.copied_fixtures.append(dst)

        self.active_user = "usera@rodrix.test"
        rodrix_app.app.dependency_overrides[rodrix_app.get_current_user] = lambda: self.active_user
        self.lib_patch = patch.object(rodrix_app, "load_library", return_value=list(self.mock_library))
        self.lib_patch.start()
        self.client = TestClient(rodrix_app.app)

    def tearDown(self):
        self.lib_patch.stop()
        rodrix_app.app.dependency_overrides.clear()
        for f in self.copied_fixtures:
            if os.path.exists(f):
                try:
                    os.remove(f)
                except Exception:
                    pass
        if self.prev_db_env is None:
            os.environ.pop("RODRIX_DB_PATH", None)
        else:
            os.environ["RODRIX_DB_PATH"] = self.prev_db_env

    def test_01_endpoints_require_auth(self):
        rodrix_app.app.dependency_overrides.clear()
        for meth, ep in (
            ("GET", "/api/studio/dashboard"),
            ("GET", "/api/hifi/tracks/t_v3_01"),
            ("GET", "/api/albums"),
            ("GET", "/api/discography"),
            ("GET", "/api/artists"),
        ):
            r = self.client.request(meth, ep)
            self.assertEqual(r.status_code, 401, f"{meth} {ep} must require auth")

    def test_02_hifi_full_flow_analyze_master_stream_range_download_and_isolation(self):
        # 1. Inspect track -> auto-registers immutable original MP3
        r_insp = self.client.get("/api/hifi/tracks/t_v3_01")
        self.assertEqual(r_insp.status_code, 200)
        d = r_insp.json()
        orig_id = d["original_asset_id"]
        self.assertTrue(orig_id)
        self.assertFalse(d["provider_wav_status"]["eligible"])  # Falta task_id/audio_id históricos

        # 2. Analyze real audio (FFprobe + EBU R128 + FFT + Spectrogram)
        r_an = self.client.post("/api/hifi/tracks/t_v3_01/analyze", json={"asset_id": orig_id})
        self.assertEqual(r_an.status_code, 200)
        an = r_an.json()["analysis"]
        self.assertIsNotNone(an["integrated_lufs"])
        self.assertEqual(len(an["waveform_peaks"]), 120)
        self.assertTrue(an["spectrogram_url"].endswith("/spectrogram"))

        # Spectrogram PNG accessible
        r_spec = self.client.get(an["spectrogram_url"])
        self.assertEqual(r_spec.status_code, 200)
        self.assertEqual(r_spec.headers.get("content-type"), "image/png")

        # 3. HTTP Range 206 streaming
        r_rng = self.client.get(f"/api/hifi/assets/{orig_id}/stream", headers={"Range": "bytes=0-1023"})
        self.assertEqual(r_rng.status_code, 206)
        self.assertEqual(len(r_rng.content), 1024)

        # 4. Single-track mastering (wait=True) -> creates independent master, preserves original
        r_mas = self.client.post(
            "/api/hifi/tracks/t_v3_01/master",
            json={"profile_id": "worship", "output_format": "wav", "wait": True},
        )
        self.assertEqual(r_mas.status_code, 200)
        job = r_mas.json()["job"]
        self.assertEqual(job["status"], "completed")
        master_id = job["result"]["master_asset_id"]
        self.assertNotEqual(master_id, orig_id)

        # Download converted WAV includes transparent disclosure header
        r_dl = self.client.get(f"/api/hifi/assets/{orig_id}/download?format=wav")
        self.assertEqual(r_dl.status_code, 200)
        self.assertEqual(r_dl.headers.get("x-rodrix-audio-provenance"), "converted_wav")
        self.assertEqual(r_dl.headers.get("x-rodrix-audio-conversion"), "true")

        # 5. Cross-user isolation: User B cannot see User A's assets or jobs
        self.active_user = "userb@rodrix.test"
        self.assertEqual(self.client.get(f"/api/hifi/assets/{master_id}/stream").status_code, 404)
        self.assertEqual(self.client.get(f"/api/hifi/mastering/jobs/{job['job_id']}").status_code, 404)

    def test_03_album_studio_and_discography_full_lifecycle_immutability_and_zip(self):
        # 1. Crear perfil artístico privado
        r_art = self.client.post("/api/artists", json={"artist_name": "Rodrix Ensemble", "genres": "Worship, Folk", "bio": "Proyecto musical original"})
        self.assertEqual(r_art.status_code, 200)
        artist_id = r_art.json()["artist"]["artist_id"]

        # 2. Crear álbum con 2 canciones referenciadas
        r_alb = self.client.post(
            "/api/albums",
            json={
                "title": "Alba Eterna",
                "primary_artist": "Rodrix Ensemble",
                "artist_profile_id": artist_id,
                "release_type": "album",
                "genre": "Worship",
                "year": 2026,
                "track_ids": ["t_v3_01", "t_v3_02"],
            },
        )
        self.assertEqual(r_alb.status_code, 200)
        alb = r_alb.json()["album"]
        alb_id = alb["album_id"]
        self.assertEqual(alb["track_count"], 2)
        at1, at2 = alb["tracks"][0]["album_track_id"], alb["tracks"][1]["album_track_id"]

        # 3. Reordenar pistas (invertir orden)
        r_re = self.client.put(f"/api/albums/{alb_id}/tracks/reorder", json={"ordered_album_track_ids": [at2, at1]})
        self.assertEqual(r_re.status_code, 200)
        self.assertEqual(r_re.json()["album"]["tracks"][0]["track_id"], "t_v3_02")

        # 4. Generar portada local con plantilla
        r_cov = self.client.post(f"/api/albums/{alb_id}/cover/template", json={"template_id": "studio_dark", "size": 800})
        self.assertEqual(r_cov.status_code, 200)
        cov_url = r_cov.json()["cover_url"]
        self.assertEqual(self.client.get(cov_url).status_code, 200)
        # Path traversal protection en covers
        self.assertIn(self.client.get("/api/studio/covers/..%2Fapp.py").status_code, (400, 404))

        # 5. Analizar álbum completo + masterización integral secuencial
        r_aan = self.client.post(f"/api/albums/{alb_id}/analyze")
        self.assertEqual(r_aan.status_code, 200)
        self.assertEqual(r_aan.json()["summary"]["tracks_analyzed"], 2)

        r_amas = self.client.post(f"/api/albums/{alb_id}/master", json={"profile_id": "master_natural", "output_format": "mp3", "wait": True})
        self.assertEqual(r_amas.status_code, 200)
        self.assertEqual(r_amas.json()["job"]["status"], "completed")

        # 6. Exportación ZIP streaming en disco + verificación de integridad ZIP y M3U8
        r_exp = self.client.post(
            f"/api/albums/{alb_id}/export",
            json={"format_mode": "original", "include_m3u8": True, "include_lyrics": True, "include_quality_report": True, "wait": True},
        )
        self.assertEqual(r_exp.status_code, 200)
        dl_url = r_exp.json()["job"]["download_url"]
        r_zip = self.client.get(dl_url)
        self.assertEqual(r_zip.status_code, 200)
        with zipfile.ZipFile(io.BytesIO(r_zip.content), "r") as zf:
            self.assertIsNone(zf.testzip())
            names = zf.namelist()
            self.assertIn("metadata.json", names)
            self.assertIn("tracklist.txt", names)
            self.assertIn("credits.txt", names)
            self.assertIn("technical_quality_report.json", names)
            self.assertIn("playlist.m3u8", names)
            self.assertTrue(any(n.startswith("01 - ") for n in names))
            self.assertTrue(any(n.startswith("02 - ") for n in names))
            m3u = zf.read("playlist.m3u8").decode("utf-8")
            self.assertIn("01 - ", m3u)

        # 7. Publicar Edición Original en Mi Discografía
        r_pub1 = self.client.post(f"/api/albums/{alb_id}/publish", json={"edition_type": "original", "edition_label": "Edición original"})
        self.assertEqual(r_pub1.status_code, 200)
        ed1_id = r_pub1.json()["edition"]["edition_id"]

        # 8. INMUTABILIDAD: editar el álbum y quitar una pista NO debe mutar la Edición Original publicada
        self.client.put(f"/api/albums/{alb_id}", json={"title": "Alba Eterna (Borrador Modificado)"})
        self.client.delete(f"/api/albums/{alb_id}/tracks/{at1}")
        r_ed1 = self.client.get(f"/api/discography/{ed1_id}")
        self.assertEqual(r_ed1.status_code, 200)
        self.assertEqual(r_ed1.json()["edition"]["title"], "Alba Eterna")
        self.assertEqual(len(r_ed1.json()["edition"]["snapshot"]["tracks"]), 2)

        # 9. Publicar segunda edición (Edición Remasterizada) con trazabilidad
        r_pub2 = self.client.post(
            f"/api/albums/{alb_id}/publish",
            json={"edition_type": "remastered", "edition_label": "Edición remasterizada", "parent_edition_id": ed1_id},
        )
        self.assertEqual(r_pub2.status_code, 200)
        ed2_id = r_pub2.json()["edition"]["edition_id"]
        self.assertEqual(r_pub2.json()["edition"]["version_number"], 2)
        r_ed2 = self.client.get(f"/api/discography/{ed2_id}")
        self.assertEqual(len(r_ed2.json()["related_editions"]), 2)

        # 10. Estadísticas reales de discografía y Dashboard principal
        r_st = self.client.get("/api/discography/stats")
        self.assertEqual(r_st.status_code, 200)
        self.assertGreaterEqual(r_st.json()["stats"]["albums_count"], 2)

        r_dash = self.client.get("/api/studio/dashboard")
        self.assertEqual(r_dash.status_code, 200)
        self.assertEqual(r_dash.json()["product"], "RODRIX MUSIC STUDIO")
        self.assertEqual(r_dash.json()["version"], "3.0.0")
        self.assertGreaterEqual(r_dash.json()["stats"]["published_productions"], 2)

        # 11. Duplicar proyecto, archivar edición y eliminar publicación interna preservando canciones
        r_dup = self.client.post(f"/api/albums/{alb_id}/duplicate", json={"title": "Alba Eterna Copia"})
        self.assertEqual(r_dup.status_code, 200)
        r_arch = self.client.put(f"/api/discography/{ed2_id}/status", json={"status": "archived"})
        self.assertEqual(r_arch.json()["edition"]["status"], "archived")
        r_del_ed = self.client.delete(f"/api/discography/{ed2_id}")
        self.assertTrue(r_del_ed.json()["original_tracks_preserved"])
        # Las canciones originales siguen intactas en Hi-Fi
        self.assertEqual(self.client.get("/api/hifi/tracks/t_v3_01").status_code, 200)

        # 12. Aislamiento entre usuarios en Album Studio y Mi Discografía
        self.active_user = "userb@rodrix.test"
        self.assertEqual(self.client.get(f"/api/albums/{alb_id}").status_code, 404)
        self.assertEqual(self.client.get(f"/api/discography/{ed1_id}").status_code, 404)
        self.assertEqual(self.client.get("/api/albums").json()["albums"], [])
        self.assertEqual(self.client.get("/api/discography").json()["editions"], [])

    def test_04_cloud_snapshot_anti_stale_merge_and_restart_recovery(self):
        # Simular trabajo interrumpido tras reinicio
        job = rodrix_app.STUDIO_STORE.create_mastering_job("usera@rodrix.test", "track", "t_v3_01", "master_natural", {}, [{"track_id": "t_v3_01"}])
        rodrix_app.STUDIO_STORE.update_mastering_job(job["job_id"], "usera@rodrix.test", status="running")
        recovered = rodrix_app.STUDIO_STORE.mark_interrupted_jobs_recoverable()
        self.assertGreaterEqual(recovered, 1)
        self.assertEqual(rodrix_app.STUDIO_STORE.get_mastering_job("usera@rodrix.test", job["job_id"])["status"], "interrupted")

        # Snapshot y anti-sobrescritura
        snap = rodrix_app.STUDIO_STORE.export_cloud_snapshot()
        self.assertEqual(snap["schema_version"], 3)
        res_merge = rodrix_app.STUDIO_STORE.merge_cloud_snapshot(snap)
        self.assertEqual(res_merge["merged"], 0)  # Nada más antiguo sobrescribe lo local


class TestStudio300FrontendContracts(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.html = (REPO_ROOT / "index.html").read_text(encoding="utf-8")
        cls.studio_js = (REPO_ROOT / "assets" / "studio_v3.js").read_text(encoding="utf-8")

    def test_01_branding_grouped_nav_and_zero_retired_modules(self):
        for marker in (
            "RODRIX MUSIC STUDIO",
            "Create · Produce · Master · Listen",
            'id="nav-dashboard"',
            'id="nav-hifi"',
            'id="nav-albums"',
            'id="nav-discography"',
            'id="view-dashboard"',
            'id="view-hifi"',
            'id="view-albums"',
            'id="view-discography"',
            'id="mxQualitySelect"',
            "/assets/studio_v3.css?v=3.0.0",
            "/assets/studio_v3.js?v=3.0.0",
        ):
            self.assertIn(marker, self.html, f"Falta marcador Studio 3.0: {marker}")

        for retired in ('id="nav-partituras"', 'id="nav-ajustes"', "Melodías MIDI", "Himnario"):
            self.assertNotIn(retired, self.html)

    def test_02_studio_v3_js_syntax_valid(self):
        proc = subprocess.run(["node", "--check", str(REPO_ROOT / "assets" / "studio_v3.js")], capture_output=True, text=True)
        self.assertEqual(proc.returncode, 0, proc.stderr)


if __name__ == "__main__":
    unittest.main(verbosity=2)
