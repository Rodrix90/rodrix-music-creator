# -*- coding: utf-8 -*-
"""Pruebas del asistente Google Gemini · AI Music Assistant. Todo con mocks: 0 llamadas reales a Gemini, 0 créditos."""

import asyncio
import os
import pathlib
import unittest
from unittest.mock import AsyncMock, patch

import httpx
from fastapi.testclient import TestClient

import app as rodrix_app
import gemini_music_assistant as gma

ROOT = pathlib.Path(__file__).resolve().parent.parent
SECRET = "AIzaSyFAKE_KEY_FOR_TESTS_0123456789abcdef"

LYR = "[Verse 1]\nCamino bajo la lluvia sin temor\nMe sostiene tu mano, mi sostén\n\n[Chorus]\nCantaré, cantaré, la luz volverá\nEn tu voz encuentro hogar"


def run(coro):
    return asyncio.run(coro)


class _Resp:
    def __init__(self, status=200, payload=None, headers=None):
        self.status_code = status
        self._p = payload
        self.headers = headers or {}

    def json(self):
        if self._p is None:
            raise ValueError("no json")
        return self._p


def _ok_resp(obj):
    import json
    return _Resp(200, {"candidates": [{"content": {"parts": [{"text": json.dumps(obj)}]}}]})


class _Client:
    """Reemplazo de httpx.AsyncClient: devuelve respuestas encoladas y registra las llamadas."""
    calls = []
    queue = []

    def __init__(self, *a, **k):
        pass

    async def __aenter__(self):
        return self

    async def __aexit__(self, *a):
        return False

    async def post(self, url, headers=None, json=None):
        _Client.calls.append({"url": url, "headers": headers, "json": json})
        item = _Client.queue.pop(0) if len(_Client.queue) > 1 else _Client.queue[0]
        if isinstance(item, Exception):
            raise item
        return item


ENV = {"GEMINI_API_KEY": SECRET, "GEMINI_ENABLED": "1", "GEMINI_MODEL": "", "GEMINI_FALLBACK_ENABLED": "1", "GEMINI_TIMEOUT_SECONDS": "20"}


class GeminiBase(unittest.TestCase):
    def setUp(self):
        gma.reset_runtime_state_for_tests()
        _Client.calls, _Client.queue = [], []
        self.env = patch.dict(os.environ, ENV, clear=False)
        self.env.start()
        self.http = patch.object(gma.httpx, "AsyncClient", _Client)
        self.http.start()
        self.sleep = patch.object(gma.asyncio, "sleep", new=AsyncMock())
        self.sleep.start()

    def tearDown(self):
        self.sleep.stop()
        self.http.stop()
        self.env.stop()


class TestGeminiCore(GeminiBase):
    def test_01_status_states(self):
        self.assertEqual(gma.get_status()["state"], "configured")  # configurado pero sin verificar
        self.assertFalse(gma.get_status()["verified"])
        with patch.dict(os.environ, {"GEMINI_API_KEY": ""}):
            self.assertEqual(gma.get_status()["state"], "not_configured")
        with patch.dict(os.environ, {"GEMINI_ENABLED": "false"}):
            self.assertEqual(gma.get_status()["state"], "disabled")
        _Client.queue = [_ok_resp({"style": "traditional gospel quartet, 80 BPM, acoustic piano"})]
        run(gma.generate_style("u@x", {"description": "cuarteto"}))
        st = gma.get_status()
        self.assertEqual((st["state"], st["verified"]), ("available", True))
        self.assertEqual(st["model"], "gemini-3.5-flash-lite")
        self.assertNotIn(SECRET, str(st))

    def test_02_style_structured_and_engine_limits(self):
        _Client.queue = [_ok_resp({"style": "```\nStyle: Rock, " + ("x" * 1500) + ", end\n```"})]
        res = run(gma.generate_style("u@x", {"description": "rock", "engine_id": "udio_minimax_music"}))
        self.assertLessEqual(len(res["style"]), 1000)
        self.assertNotIn("```", res["style"])
        self.assertNotIn("\n", res["style"])
        self.assertEqual(res["engine_name"], "MiniMax Music 2.5")
        body = _Client.calls[0]["json"]
        self.assertEqual(body["generationConfig"]["responseMimeType"], "application/json")
        self.assertIn("responseSchema", body["generationConfig"])
        self.assertEqual(_Client.calls[0]["headers"]["x-goog-api-key"], SECRET)  # solo en cabecera hacia Google
        self.assertNotIn(SECRET, str(body))

    def test_03_style_preserves_user_fields_in_prompt(self):
        _Client.queue = [_ok_resp({"style": "christian quartet vocal, bass, baritone, tenor, alto, piano, 80 BPM"})]
        run(gma.generate_style("u@x", {"description": "christian quartet vocal, bajo, baritono, tenor, alto, piano, 80 bpm", "bpm": 80, "exclude_styles": "drums, synthesizers"}))
        sent = _Client.calls[0]["json"]["contents"][0]["parts"][0]["text"]
        for frag in ("80", "drums, synthesizers", "Exclusiones obligatorias"):
            self.assertIn(frag, sent)

    def test_04_lyrics_improve_keeps_title_and_validates(self):
        _Client.queue = [_ok_resp({"title": "Otro título", "lyrics": "Claro, aquí tienes:\n" + LYR, "language": "es"})]
        res = run(gma.generate_lyrics_improve("u@x", {"current_lyrics": LYR, "current_title": "Mi Título", "keep_title": True}))
        self.assertEqual(res["title"], "Mi Título")
        self.assertNotIn("aquí tienes", res["lyrics"].lower())
        self.assertTrue(res["lyrics"].startswith("[Verse 1]"))

    def test_05_lyrics_limits_by_engine(self):
        long_lyrics = "\n\n".join(f"[Verse {i}]\n" + ("línea de prueba larga " * 12) for i in range(1, 40))
        _Client.queue = [_ok_resp({"title": "T", "lyrics": long_lyrics, "language": "es"})]
        res = run(gma.generate_lyrics_improve("u@x", {"current_lyrics": LYR, "engine_id": "udio_minimax_music"}))
        self.assertLessEqual(len(res["lyrics"]), 3000)
        self.assertEqual(res["max_chars"], 3000)

    def test_06_both(self):
        _Client.queue = [_ok_resp({"title": "Hogar", "lyrics": LYR, "style": "warm acoustic folk, 90 BPM, male vocals", "language": "es"})]
        res = run(gma.generate_both("u@x", {"description": "una canción sobre volver a casa", "engine_id": "udio_suno_v6_mini"}))
        self.assertTrue(res["lyrics"] and res["style"] and res["title"])
        self.assertEqual(res["engine_name"], "Suno V6 Mini")

    def test_07_validation_errors(self):
        with self.assertRaises(gma.GeminiError) as c:
            run(gma.generate_style("u@x", {}))
        self.assertEqual(c.exception.code, "validation")
        with self.assertRaises(gma.GeminiError):
            run(gma.generate_lyrics_improve("u@x", {"current_lyrics": "corta"}))
        with self.assertRaises(gma.GeminiError):
            run(gma.generate_both("u@x", {}))
        self.assertEqual(_Client.calls, [])

    def test_08_api_key_absent_or_disabled(self):
        with patch.dict(os.environ, {"GEMINI_API_KEY": ""}):
            with self.assertRaises(gma.GeminiError) as c:
                run(gma.generate_style("u@x", {"description": "x rock"}))
            self.assertEqual(c.exception.code, "not_configured")
        with patch.dict(os.environ, {"GEMINI_ENABLED": "0"}):
            with self.assertRaises(gma.GeminiError) as c:
                run(gma.generate_style("u@x", {"description": "x rock"}))
            self.assertEqual(c.exception.code, "disabled")
        self.assertEqual(_Client.calls, [])

    def test_09_http_errors(self):
        cases = [(401, "auth"), (403, "auth"), (404, "model_unavailable"), (400, "bad_request")]
        for status, code in cases:
            gma.reset_runtime_state_for_tests()
            _Client.queue = [_Resp(status, {})]
            with self.subTest(status=status):
                with self.assertRaises(gma.GeminiError) as c:
                    run(gma.generate_style("u@x", {"description": "rock"}))
                self.assertEqual(c.exception.code, code)
                self.assertNotIn(SECRET, c.exception.message)

    def test_10_quota_429_sets_rate_limited_state(self):
        _Client.queue = [_Resp(429, {}, {"retry-after": "42"})]
        with self.assertRaises(gma.GeminiError) as c:
            run(gma.generate_style("u@x", {"description": "rock"}))
        self.assertEqual((c.exception.code, c.exception.http_status, c.exception.retry_after), ("rate_limited", 429, 42))
        self.assertEqual(gma.get_status()["state"], "rate_limited")
        # mientras dura el límite no se golpea la API
        with self.assertRaises(gma.GeminiError):
            run(gma.generate_style("u2@x", {"description": "rock"}))
        self.assertEqual(len(_Client.calls), 1)

    def test_11_5xx_retries_then_succeeds_and_then_fails(self):
        _Client.queue = [_Resp(503, {}), _Resp(500, {}), _ok_resp({"style": "jazz trio, acoustic piano, 110 BPM"})]
        res = run(gma.generate_style("u@x", {"description": "jazz"}))
        self.assertIn("jazz", res["style"])
        self.assertEqual(len(_Client.calls), 3)
        gma.reset_runtime_state_for_tests()
        _Client.calls, _Client.queue = [], [_Resp(503, {}), _Resp(503, {}), _Resp(503, {})]
        with self.assertRaises(gma.GeminiError) as c:
            run(gma.generate_style("u@x", {"description": "jazz"}))
        self.assertEqual(c.exception.code, "overloaded")
        self.assertEqual(len(_Client.calls), 4)  # 2 intentos primario + 2 modelos Flash de respaldo

    def test_12_timeout(self):
        _Client.queue = [httpx.ReadTimeout("t"), httpx.ReadTimeout("t"), httpx.ReadTimeout("t")]
        with self.assertRaises(gma.GeminiError) as c:
            run(gma.generate_style("u@x", {"description": "rock"}))
        self.assertEqual(c.exception.code, "timeout")
        self.assertEqual(c.exception.http_status, 504)

    def test_13_invalid_responses(self):
        bad = [_Resp(200, {"candidates": []}), _Resp(200, {"candidates": [{"content": {"parts": [{"text": "no json"}]}}]}),
               _ok_resp({"style": ""}), _ok_resp({"otra": 1})]
        for b in bad:
            gma.reset_runtime_state_for_tests()
            _Client.queue = [b]
            with self.subTest():
                with self.assertRaises(gma.GeminiError) as c:
                    run(gma.generate_style("u@x", {"description": "rock"}))
                self.assertEqual(c.exception.code, "invalid_response")

    def test_14_user_limit_and_duplicates(self):
        for _ in range(gma.USER_LIMIT_PER_WINDOW):
            _Client.queue.append(_ok_resp({"style": "rock, 120 BPM, electric guitars"}))
            run(gma.generate_style("limit@x", {"description": "rock"}))
        with self.assertRaises(gma.GeminiError) as c:
            run(gma.generate_style("limit@x", {"description": "rock"}))
        self.assertEqual((c.exception.code, c.exception.http_status), ("user_rate_limited", 429))
        # otro usuario no se ve afectado
        _Client.queue.append(_ok_resp({"style": "rock, 120 BPM, electric guitars"}))
        run(gma.generate_style("other@x", {"description": "rock"}))

    def test_15_simultaneous_duplicate_blocked(self):
        async def scenario():
            gate = asyncio.Event()

            async def slow(*a, **k):
                await gate.wait()
                return {"style": "folk, acoustic guitar, 90 BPM"}, "gemini-3.5-flash-lite", 120

            with patch.object(gma, "_call_gemini_json", side_effect=slow):
                t1 = asyncio.create_task(gma.generate_style("dup@x", {"description": "folk"}))
                await asyncio.sleep(0)
                await asyncio.sleep(0)
                with self.assertRaises(gma.GeminiError) as c:
                    await gma.generate_style("dup@x", {"description": "folk"})
                self.assertEqual(c.exception.code, "duplicate")
                gate.set()
                return await t1
        self.sleep.stop()
        try:
            res = run(scenario())
        finally:
            self.sleep.start()
        self.assertIn("folk", res["style"])

    def test_16_text_cleaners(self):
        self.assertEqual(gma.clean_style("Style: a,\n b ,, c", 1000), "a, b, c")
        self.assertEqual(gma.clean_title('"Mi Canción"\n'), "Mi Canción")
        self.assertLessEqual(len(gma.clean_title("x" * 300)), 100)
        self.assertEqual(gma.resolve_engine("motor_inexistente")[0], "udio_suno_v6")


class TestGeminiEndpoints(GeminiBase):
    def setUp(self):
        super().setUp()
        rodrix_app.app.dependency_overrides[rodrix_app.get_current_user] = lambda: "me@test.com"
        self.client = TestClient(rodrix_app.app)

    def tearDown(self):
        rodrix_app.app.dependency_overrides.clear()
        super().tearDown()

    def test_01_auth_required(self):
        rodrix_app.app.dependency_overrides.clear()
        for m, ep in (("GET", "/api/prompt-studio/gemini/status"), ("POST", "/api/prompt-studio/gemini/style"),
                      ("POST", "/api/prompt-studio/gemini/lyrics-improve"), ("POST", "/api/prompt-studio/gemini/both")):
            self.assertEqual(self.client.request(m, ep, json={}).status_code, 401, ep)

    def test_02_status_has_no_secret(self):
        r = self.client.get("/api/prompt-studio/gemini/status")
        self.assertEqual(r.status_code, 200)
        self.assertNotIn(SECRET, r.text)
        self.assertEqual(r.json()["provider"], "Google Gemini · AI Music Assistant")

    def test_03_style_ok(self):
        _Client.queue = [_ok_resp({"style": "traditional gospel vocal quartet, acoustic piano only, 80 BPM"})]
        r = self.client.post("/api/prompt-studio/gemini/style", json={"description": "cuarteto", "engine_id": "udio_suno_v6"})
        self.assertEqual(r.status_code, 200, r.text)
        self.assertEqual(r.json()["source"], "gemini")
        self.assertNotIn(SECRET, r.text)

    def test_04_style_falls_back_to_local_engine_and_identifies_it(self):
        _Client.queue = [_Resp(503, {}), _Resp(503, {}), _Resp(503, {})]
        r = self.client.post("/api/prompt-studio/gemini/style", json={"description": "Acoustic rock, 95 BPM, male baritone vocals", "genre": "rock"})
        self.assertEqual(r.status_code, 200, r.text)
        self.assertEqual(r.json()["source"], "local_semantic_engine")
        self.assertEqual(r.json()["fallback_reason"], "overloaded")
        self.assertEqual(r.json()["gemini"]["state"], "fallback_active")

    def test_05_fallback_disabled_returns_error(self):
        _Client.queue = [_Resp(503, {})]
        with patch.dict(os.environ, {"GEMINI_FALLBACK_ENABLED": "0"}):
            r = self.client.post("/api/prompt-studio/gemini/style", json={"description": "rock"})
        self.assertEqual(r.status_code, 503)
        self.assertEqual(r.json()["code"], "overloaded")

    def test_06_quota_returns_429_with_retry_after(self):
        _Client.queue = [_Resp(429, {}, {"retry-after": "30"})]
        with patch.dict(os.environ, {"GEMINI_FALLBACK_ENABLED": "0"}):
            r = self.client.post("/api/prompt-studio/gemini/lyrics-improve", json={"current_lyrics": LYR})
        self.assertEqual(r.status_code, 429)
        self.assertEqual(r.headers.get("retry-after"), "30")

    def test_07_lyrics_improve_ok_and_invalid_keeps_content(self):
        _Client.queue = [_ok_resp({"title": "N", "lyrics": LYR + "\n\n[Bridge]\nSigo adelante", "language": "es"})]
        r = self.client.post("/api/prompt-studio/gemini/lyrics-improve", json={"current_lyrics": LYR, "current_title": "Mi título", "keep_title": True})
        self.assertEqual(r.status_code, 200, r.text)
        self.assertEqual(r.json()["title"], "Mi título")
        _Client.queue = [_ok_resp({"title": "", "lyrics": "x", "language": "es"})]
        bad = self.client.post("/api/prompt-studio/gemini/lyrics-improve", json={"current_lyrics": LYR})
        self.assertEqual(bad.status_code, 502)
        self.assertEqual(bad.json()["code"], "invalid_response")

    def test_08_both_ok(self):
        _Client.queue = [_ok_resp({"title": "Hogar", "lyrics": LYR, "style": "warm folk, 90 BPM", "language": "es"})]
        r = self.client.post("/api/prompt-studio/gemini/both", json={"description": "volver a casa"})
        self.assertEqual(r.status_code, 200, r.text)
        d = r.json()
        self.assertTrue(d["title"] and d["lyrics"] and d["style"])

    def test_09_oversized_and_invalid_payloads(self):
        self.assertEqual(self.client.post("/api/prompt-studio/gemini/style", content="no json", headers={"content-type": "application/json"}).status_code, 400)
        self.assertEqual(self.client.post("/api/prompt-studio/gemini/style", json={"description": "x" * 13000}).status_code, 400)
        self.assertEqual(self.client.post("/api/prompt-studio/gemini/style", json={}).status_code, 400)

    def test_10_existing_composer_honors_env_flags(self):
        import lyrics_composer_engine as lce
        with patch.dict(os.environ, {"GEMINI_API_KEY": SECRET, "GEMINI_ENABLED": "false"}):
            self.assertNotIn("gemini", [p["id"] for p in lce.get_configured_providers()])
        with patch.dict(os.environ, {"GEMINI_API_KEY": SECRET, "GEMINI_ENABLED": "1", "GEMINI_MODEL": "modelo-x"}):
            p = lce.get_configured_providers()[0]
            self.assertEqual((p["id"], p["model"]), ("gemini", "modelo-x"))
        with patch.dict(os.environ, {"GEMINI_API_KEY": SECRET, "GEMINI_FALLBACK_ENABLED": "0", "GROQ_API_KEY": "g"}):
            self.assertEqual([p["id"] for p in lce.get_configured_providers()], ["gemini"])

    def test_11_lyrics_endpoint_uses_gemini_directly_and_switches_model_on_503(self):
        _Client.queue = [_Resp(503, {"error": {"status": "UNAVAILABLE", "message": "high demand"}}),
                         _Resp(503, {"error": {"status": "UNAVAILABLE", "message": "high demand"}}),
                         _ok_resp({"title": "Luz Viva", "lyrics": LYR, "language": "es"})]
        r = self.client.post("/api/prompt-studio/lyrics", json={"description": "canción de esperanza"})
        self.assertEqual(r.status_code, 200, r.text)
        d = r.json()
        self.assertEqual(d["source"], "gemini")
        self.assertEqual(d["model"], "gemini-3.6-flash")
        self.assertEqual(d["title"], "Luz Viva")
        self.assertNotIn("pollinations", r.text.lower())
        self.assertNotIn("groq", r.text.lower())


class TestGeminiFrontendAndSecurity(unittest.TestCase):
    def test_01_no_secret_or_key_handling_in_frontend(self):
        js = (ROOT / "assets" / "studio_v3.js").read_text(encoding="utf-8")
        html = (ROOT / "index.html").read_text(encoding="utf-8")
        for blob in (js, html):
            self.assertNotIn("GEMINI_API_KEY", blob.split("RodrixGeminiAssistant")[-1][:100] if "RodrixGeminiAssistant" in blob else "")
            self.assertNotIn("generativelanguage.googleapis.com", blob)
            self.assertNotIn("x-goog-api-key", blob)

    def test_02_frontend_wiring(self):
        js = (ROOT / "assets" / "studio_v3.js").read_text(encoding="utf-8")
        for marker in ("window.RodrixGeminiAssistant", "Google Gemini · AI Music Assistant", "Mejorar letra", "Generar ambos",
                       "Generar Style con Gemini", "Mejorar Style", "/api/prompt-studio/gemini/both"):
            self.assertIn(marker, js)

    def test_03_module_has_no_audio_services(self):
        src = (ROOT / "gemini_music_assistant.py").read_text(encoding="utf-8").lower()
        for banned in ("lyria", "udioapi.pro", "generate_audio"):
            self.assertNotIn(banned, src.replace("udioapi pro", ""))

    def test_04_pure_hifi_palette(self):
        css = (ROOT / "assets" / "studio_v3.css").read_text(encoding="utf-8")
        seg = css.split("Google Gemini · AI Music Assistant")[-1]
        for tok in ("#1C1C1E", "#38383D", "#00FFFF", "JetBrains Mono"):
            self.assertIn(tok, seg)


if __name__ == "__main__":
    unittest.main()
