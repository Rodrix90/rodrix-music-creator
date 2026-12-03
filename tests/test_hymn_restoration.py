# -*- coding: utf-8 -*-
"""
Suite de verificación de discontinuación definitiva del módulo
"Melodías MIDI & Himnario" y sus endpoints heredados (Hotfix 2.2.1).

Pruebas heredadas retiradas y motivo (Sección 11.6):
- test_restore_hymn_medium
- test_restore_hymn_gentle
- test_restore_hymn_empty
Todas correspondían exclusivamente al endpoint retirado `/api/hymn_production/restore`
y a la funcionalidad discontinuada "Melodías MIDI & Himnario". Se sustituyen por
pruebas que verifican la eliminación efectiva (HTTP 404) de todas las rutas exclusivas
del módulo retirado, preservando intactas las dependencias compartidas.
"""

import os
import unittest

os.environ.setdefault("RODRIX_DISABLE_GDRIVE_NETWORK", "1")

from fastapi.testclient import TestClient
from app import app


class TestMidiAndHymnDiscontinuation(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.client = TestClient(app)

    def test_retired_hymn_production_restore_returns_404(self):
        resp = self.client.post(
            "/api/hymn_production/restore",
            data={"title": "Probe"},
            files={"audio_file": ("probe.wav", b"RIFF", "audio/wav")},
        )
        self.assertEqual(resp.status_code, 404)

    def test_retired_scan_sheet_music_returns_404(self):
        resp = self.client.post("/api/scan_sheet_music")
        self.assertEqual(resp.status_code, 404)

    def test_retired_batch_endpoints_return_404(self):
        self.assertEqual(self.client.post("/api/batch_generate", json={"hymns": []}).status_code, 404)
        self.assertEqual(self.client.get("/api/batch_status/probe_id").status_code, 404)

    def test_retired_merge_continuous_album_returns_404(self):
        resp = self.client.post("/api/merge_continuous_album", json={"track_ids": []})
        self.assertEqual(resp.status_code, 404)

    def test_health_reports_midi_himnario_discontinued(self):
        resp = self.client.get("/api/health")
        self.assertEqual(resp.status_code, 200)
        data = resp.json()
        self.assertTrue(data.get("midi_himnario_discontinued"))


if __name__ == "__main__":
    unittest.main()
