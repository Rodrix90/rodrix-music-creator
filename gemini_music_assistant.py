# -*- coding: utf-8 -*-
"""
RODRIX MUSIC STUDIO — Google Gemini · AI Music Assistant (Prompt Lyrics / Prompt Style).

Motor textual principal (0 créditos UdioAPI, nunca genera audio, nunca usa proveedores
externos no autorizados como Pollinations o Groq).
La API Key vive exclusivamente en el backend (variable de entorno) y nunca se expone.

Variables de entorno:
  GEMINI_API_KEY            clave de Google AI Studio (obligatoria para habilitar)
  GEMINI_MODEL              modelo principal (por defecto `gemini-3.5-flash-lite`)
  GEMINI_ENABLED            "0"/"false" para deshabilitar explícitamente
  GEMINI_TIMEOUT_SECONDS    timeout por solicitud (5–90, por defecto 40)
  GEMINI_FALLBACK_ENABLED   "0"/"false" para impedir respaldo local (por defecto activo)
"""

from __future__ import annotations

import asyncio
import json
import os
import re
import time
from typing import Any, Dict, List, Optional, Tuple

import httpx

DEFAULT_MODEL = "gemini-3.5-flash-lite"
# Modelos Gemini Flash estables verificados en nivel gratuito (Free of charge en ai.google.dev/gemini-api/docs/pricing)
# usados únicamente como respaldo interno ante HTTP 503 (saturación temporal) o 404 del modelo primario.
FREE_FLASH_FALLBACK_MODELS = (
    "gemini-3.5-flash-lite",
    "gemini-3.6-flash",
    "gemini-2.5-flash-lite",
)
API_BASE = "https://generativelanguage.googleapis.com/v1beta/models"

LYRICS_MAX_CHARS = 5000
TITLE_MAX_CHARS = 100
STYLE_MAX_CHARS = 1000
MINIMAX_LYRICS_MAX_CHARS = 3000

ENGINE_LIMITS: Dict[str, Dict[str, Any]] = {
    "udio_suno_v6": {"name": "Suno V6", "style_max": 1000, "lyrics_max": 5000, "supports_tags": True},
    "udio_suno_v6_mini": {"name": "Suno V6 Mini", "style_max": 1000, "lyrics_max": 5000, "supports_tags": True},
    "udio_suno_v6_wild": {"name": "Suno V6 Wild", "style_max": 1000, "lyrics_max": 5000, "supports_tags": True},
    "udio_minimax_music": {"name": "MiniMax Music 2.5", "style_max": 1000, "lyrics_max": 3000, "supports_tags": False},
}
DEFAULT_ENGINE = "udio_suno_v6"

USER_LIMIT_PER_WINDOW = 12
USER_WINDOW_SEC = 600
MAX_CONCURRENT_GLOBAL = 3


class GeminiError(Exception):
    """Error controlado del asistente. `code` es estable para la UI y las pruebas."""

    def __init__(
        self,
        code: str,
        message: str,
        http_status: int = 503,
        retry_after: Optional[int] = None,
        provider_detail: str = "",
    ):
        super().__init__(message)
        self.code = code
        self.message = message
        self.http_status = http_status
        self.retry_after = retry_after
        self.provider_detail = provider_detail


def _truthy(v: str, default: bool) -> bool:
    s = (v or "").strip().lower()
    if not s:
        return default
    return s not in ("0", "false", "no", "off")


def get_config() -> Dict[str, Any]:
    try:
        timeout = float(os.environ.get("GEMINI_TIMEOUT_SECONDS", "40") or 40)
    except Exception:
        timeout = 40.0
    return {
        "api_key_present": bool(os.environ.get("GEMINI_API_KEY", "").strip()),
        "enabled_flag": _truthy(os.environ.get("GEMINI_ENABLED", ""), True),
        "model": (os.environ.get("GEMINI_MODEL", "").strip() or os.environ.get("GEMINI_LYRICS_MODEL", "").strip() or DEFAULT_MODEL),
        "timeout": max(5.0, min(90.0, timeout)),
        "fallback_enabled": _truthy(os.environ.get("GEMINI_FALLBACK_ENABLED", ""), True),
    }


def _candidate_models(primary: str) -> List[str]:
    out = [primary]
    for m in FREE_FLASH_FALLBACK_MODELS:
        if m not in out:
            out.append(m)
    return out


_STATE: Dict[str, Any] = {
    "last_success_at": 0.0,
    "last_model_used": "",
    "last_latency_ms": 0,
    "last_http_status": 0,
    "last_error_code": "",
    "last_error_detail": "",
    "last_error_at": 0.0,
    "rate_limited_until": 0.0,
    "last_engine_used": "",
}
_USER_CALLS: Dict[str, List[float]] = {}
_IN_FLIGHT: set = set()
_GLOBAL_SEM = asyncio.Semaphore(MAX_CONCURRENT_GLOBAL)


def reset_runtime_state_for_tests() -> None:
    _STATE.update({
        "last_success_at": 0.0,
        "last_model_used": "",
        "last_latency_ms": 0,
        "last_http_status": 0,
        "last_error_code": "",
        "last_error_detail": "",
        "last_error_at": 0.0,
        "rate_limited_until": 0.0,
        "last_engine_used": "",
    })
    _USER_CALLS.clear()
    _IN_FLIGHT.clear()


def _sanitize_error_detail(text: str) -> str:
    s = re.sub(r"AIza[0-9A-Za-z_\-]{16,}", "[REDACTED_KEY]", str(text or ""))
    s = re.sub(r"key=[^&\s\"']+", "key=[REDACTED]", s, flags=re.IGNORECASE)
    return re.sub(r"\s+", " ", s).strip()[:240]


def _extract_google_error_detail(resp: httpx.Response) -> str:
    try:
        j = resp.json()
        err = j.get("error") if isinstance(j, dict) else None
        if isinstance(err, dict):
            st = str(err.get("status") or "").strip()
            msg = str(err.get("message") or "").strip()
            return _sanitize_error_detail(f"{st}: {msg}" if st and msg else (msg or st))
    except Exception:
        pass
    try:
        return _sanitize_error_detail(getattr(resp, "text", "") or "")
    except Exception:
        return ""


def get_status() -> Dict[str, Any]:
    """Estado honesto y diferenciado (nunca marca conectado sin respuesta real exitosa)."""
    cfg = get_config()
    now = time.time()
    err_recent = _STATE["last_error_at"] > _STATE["last_success_at"] and (now - _STATE["last_error_at"] < 300)
    ec = _STATE["last_error_code"]

    if not cfg["enabled_flag"]:
        state, label = "disabled", "Gemini deshabilitado"
    elif not cfg["api_key_present"]:
        state, label = "not_configured", "Gemini no configurado"
    elif _STATE["rate_limited_until"] > now:
        state, label = "rate_limited", "Cuota agotada"
    elif _STATE["last_engine_used"] == "fallback" and _STATE["last_error_at"] >= _STATE["last_success_at"]:
        state, label = "fallback_active", "Motor local de respaldo activo"
    elif err_recent and ec == "auth":
        state, label = "auth", "API Key inválida"
    elif err_recent and ec == "model_unavailable":
        state, label = "model_unavailable", "Modelo no disponible"
    elif err_recent and ec in ("overloaded", "unavailable", "timeout"):
        state, label = "overloaded", "Modelo temporalmente saturado"
    elif _STATE["last_success_at"] > 0:
        state, label = "available", "Gemini conectado y operativo"
    else:
        state, label = "configured", "Gemini configurado (sin verificar)"

    return {
        "state": state,
        "label": label,
        "provider": "Google Gemini · AI Music Assistant",
        "model": _STATE["last_model_used"] or cfg["model"],
        "configured_model": cfg["model"],
        "configured": cfg["api_key_present"] and cfg["enabled_flag"],
        "verified": _STATE["last_success_at"] > 0,
        "fallback_enabled": cfg["fallback_enabled"],
        "retry_after_sec": max(0, int(_STATE["rate_limited_until"] - now)) if state == "rate_limited" else 0,
        "last_http_status": _STATE["last_http_status"],
        "last_latency_ms": _STATE["last_latency_ms"],
        "last_error_code": _STATE["last_error_code"],
        "last_error_detail": _STATE["last_error_detail"],
        "free_tier_note": (
            "Nivel gratuito de Gemini API: el contenido enviado puede usarse por Google para mejorar sus productos. "
            "No ingreses información privada ni confidencial."
        ),
    }


def _check_user_budget(user: str) -> None:
    now = time.time()
    calls = [t for t in _USER_CALLS.get(user, []) if now - t < USER_WINDOW_SEC]
    if len(calls) >= USER_LIMIT_PER_WINDOW:
        wait = int(USER_WINDOW_SEC - (now - calls[0])) + 1
        _USER_CALLS[user] = calls
        raise GeminiError("user_rate_limited", f"Alcanzaste el límite de {USER_LIMIT_PER_WINDOW} solicitudes por {USER_WINDOW_SEC // 60} minutos. Reintentá en {wait}s.", 429, wait)
    calls.append(now)
    _USER_CALLS[user] = calls


async def _call_gemini_json(
    system_prompt: str,
    user_prompt: str,
    schema: Dict[str, Any],
    temperature: float = 0.8,
    max_tokens: int = 2600,
) -> Tuple[Dict[str, Any], str, int]:
    """
    Llama a Gemini `generateContent` con salida estructurada JSON.
    Ante HTTP 503/5xx aplica backoff exponencial (0.8s, 1.6s) y, si persiste,
    evalúa el siguiente modelo Gemini Flash estable del nivel gratuito.
    Devuelve `(objeto_json, modelo_usado, latencia_ms)`.
    """
    cfg = get_config()
    if not cfg["enabled_flag"]:
        raise GeminiError("disabled", "Gemini está deshabilitado en el servidor.", 503)
    if not cfg["api_key_present"]:
        raise GeminiError("not_configured", "Gemini no está configurado en el servidor (falta GEMINI_API_KEY).", 503)
    if _STATE["rate_limited_until"] > time.time():
        raise GeminiError("rate_limited", "Cuota de Gemini agotada temporalmente. Reintentá en unos segundos.", 429, int(_STATE["rate_limited_until"] - time.time()) + 1)

    api_key = os.environ.get("GEMINI_API_KEY", "").strip()
    body = {
        "systemInstruction": {"parts": [{"text": system_prompt}]},
        "contents": [{"role": "user", "parts": [{"text": user_prompt}]}],
        "generationConfig": {
            "temperature": max(0.2, min(1.2, temperature)),
            "maxOutputTokens": max_tokens,
            "responseMimeType": "application/json",
            "responseSchema": schema,
        },
    }

    models_to_try = _candidate_models(cfg["model"])
    last_exc: Optional[GeminiError] = None
    t0 = time.monotonic()

    async with _GLOBAL_SEM:
        async with httpx.AsyncClient(timeout=httpx.Timeout(cfg["timeout"], connect=10.0)) as client:
            for m_idx, model_name in enumerate(models_to_try):
                url = f"{API_BASE}/{model_name}:generateContent"
                max_attempts = 2 if m_idx == 0 else 1
                for attempt in range(max_attempts):
                    try:
                        resp = await client.post(
                            url,
                            headers={"x-goog-api-key": api_key, "Content-Type": "application/json"},
                            json=body,
                        )
                    except (httpx.TimeoutException, httpx.NetworkError):
                        last_exc = GeminiError("timeout", "Gemini no respondió a tiempo.", 504)
                        _STATE.update(last_http_status=504, last_error_code="timeout", last_error_detail="Timeout/red", last_error_at=time.time())
                        if attempt + 1 < max_attempts:
                            await asyncio.sleep(0.8 * (2 ** attempt))
                            continue
                        break

                    sc = resp.status_code
                    _STATE["last_http_status"] = sc
                    if sc == 200:
                        obj = _extract_json(resp)
                        lat_ms = int((time.monotonic() - t0) * 1000)
                        return obj, model_name, lat_ms

                    detail = _extract_google_error_detail(resp)
                    if sc == 429:
                        retry = 30
                        try:
                            retry = int(float(resp.headers.get("retry-after", "30")))
                        except Exception:
                            pass
                        _STATE.update(
                            rate_limited_until=time.time() + max(5, min(300, retry)),
                            last_error_code="rate_limited",
                            last_error_detail=detail,
                            last_error_at=time.time(),
                        )
                        raise GeminiError("rate_limited", "Cuota de Gemini agotada temporalmente.", 429, retry, detail)
                    if sc in (401, 403):
                        _STATE.update(last_error_code="auth", last_error_detail=detail, last_error_at=time.time())
                        raise GeminiError("auth", f"API Key de Gemini inválida o sin permisos (HTTP {sc}).", 503, provider_detail=detail)
                    if sc == 400:
                        _STATE.update(last_error_code="bad_request", last_error_detail=detail, last_error_at=time.time())
                        raise GeminiError("bad_request", f"Gemini rechazó la solicitud (HTTP 400): {detail or 'parámetros inválidos'}", 502, provider_detail=detail)
                    if sc == 404:
                        last_exc = GeminiError("model_unavailable", f"El modelo Gemini «{model_name}» no está disponible.", 503, provider_detail=detail)
                        _STATE.update(last_error_code="model_unavailable", last_error_detail=detail, last_error_at=time.time())
                        break
                    if sc == 503 or 500 <= sc < 600:
                        code = "overloaded" if sc == 503 else "unavailable"
                        msg = (
                            f"El modelo Gemini ({model_name}) está temporalmente saturado (HTTP 503)."
                            if sc == 503 else f"Gemini respondió HTTP {sc}."
                        )
                        last_exc = GeminiError(code, msg, 503, provider_detail=detail)
                        _STATE.update(last_error_code=code, last_error_detail=detail, last_error_at=time.time())
                        if attempt + 1 < max_attempts:
                            await asyncio.sleep(0.8 * (2 ** attempt))
                            continue
                        break
                    raise GeminiError("unavailable", f"Respuesta inesperada de Gemini (HTTP {sc}).", 503, provider_detail=detail)

    raise last_exc or GeminiError("overloaded", "Gemini no disponible temporalmente.", 503)


def _extract_json(resp: httpx.Response) -> Dict[str, Any]:
    try:
        data = resp.json()
        cands = data.get("candidates") or []
        if not cands:
            raise ValueError("sin candidatos")
        parts = (cands[0].get("content") or {}).get("parts") or []
        text = "".join(str(p.get("text") or "") for p in parts).strip()
        text = re.sub(r"^```(?:json)?\s*|\s*```$", "", text, flags=re.IGNORECASE).strip()
        obj = json.loads(text)
        if not isinstance(obj, dict):
            raise ValueError("no es objeto")
        return obj
    except Exception:
        _STATE.update(last_error_code="invalid_response", last_error_detail="JSON inválido o incompleto", last_error_at=time.time())
        raise GeminiError("invalid_response", "Gemini devolvió una respuesta inválida o incompleta.", 502)


async def probe_gemini_live() -> Dict[str, Any]:
    """
    Diagnóstico en vivo (solo lectura + ping mínimo):
      1. Lista modelos Flash disponibles para la API Key en `/v1beta/models`.
      2. Ejecuta una solicitud mínima de texto estructurado para confirmar estado operativo y latencia.
    Nunca expone la API Key.
    """
    cfg = get_config()
    if not cfg["api_key_present"] or not cfg["enabled_flag"]:
        return {"ok": False, "status": get_status(), "available_flash_models": []}
    api_key = os.environ.get("GEMINI_API_KEY", "").strip()
    flash_models: List[str] = []
    list_http = 0
    list_err = ""
    async with httpx.AsyncClient(timeout=httpx.Timeout(15.0, connect=8.0)) as client:
        try:
            r = await client.get(API_BASE, headers={"x-goog-api-key": api_key})
            list_http = r.status_code
            if r.status_code == 200:
                for m in (r.json().get("models") or []):
                    name = str(m.get("name") or "").replace("models/", "")
                    methods = m.get("supportedGenerationMethods") or []
                    if "flash" in name.lower() and "generateContent" in methods:
                        flash_models.append(name)
            else:
                list_err = _extract_google_error_detail(r)
        except Exception as e:
            list_err = _sanitize_error_detail(type(e).__name__)

    ping_ok = False
    ping_model = ""
    ping_ms = 0
    ping_error = ""
    try:
        obj, ping_model, ping_ms = await _call_gemini_json(
            "Responde solo JSON.",
            "Devuelve ok=true.",
            {"type": "OBJECT", "properties": {"ok": {"type": "BOOLEAN"}}, "required": ["ok"]},
            temperature=0.2,
            max_tokens=40,
        )
        ping_ok = bool(obj.get("ok") is True)
        if ping_ok:
            _ok(ping_model, ping_ms)
    except GeminiError as ge:
        ping_error = f"{ge.code} (HTTP {ge.http_status}): {ge.provider_detail or ge.message}"

    return {
        "ok": ping_ok,
        "models_list_http": list_http,
        "models_list_error": list_err,
        "available_flash_models": sorted(flash_models)[:20],
        "ping_model": ping_model,
        "ping_latency_ms": ping_ms,
        "ping_error": ping_error,
        "status": get_status(),
    }


_FENCE_RE = re.compile(r"```[a-z]*|```", re.IGNORECASE)
_ASSISTANT_PREFIX_RE = re.compile(r"^\s*(?:claro|por supuesto|aquí tienes|aqui tienes|here(?:'s| is)|sure|certainly)\b[^\n]*\n", re.IGNORECASE)


def clean_lyrics(text: str) -> str:
    t = _FENCE_RE.sub("", str(text or "")).replace("\r\n", "\n")
    t = _ASSISTANT_PREFIX_RE.sub("", t)
    t = re.sub(r"\*\*|__", "", t)
    t = re.sub(r"\n{3,}", "\n\n", t).strip()
    return t


def trim_lyrics(text: str, limit: int) -> str:
    if len(text) <= limit:
        return text
    blocks = re.split(r"\n\s*\n", text)
    out: List[str] = []
    total = 0
    for b in blocks:
        add = len(b) + (2 if out else 0)
        if total + add > limit:
            break
        out.append(b)
        total += add
    res = "\n\n".join(out).strip()
    return res if res else text[:limit].rsplit("\n", 1)[0].strip()


def clean_style(text: str, limit: int) -> str:
    t = _FENCE_RE.sub("", str(text or ""))
    t = re.sub(r"[\r\n]+", ", ", t)
    t = re.sub(r"^\s*(?:style|estilo)\s*:\s*", "", t, flags=re.IGNORECASE)
    t = re.sub(r"\s+", " ", t).strip().strip('"').strip()
    t = re.sub(r"\s*,(?:\s*,)*\s*", ", ", t).strip(" ,")
    if len(t) > limit:
        cut = t[:limit].rsplit(",", 1)[0].strip()
        t = cut or t[:limit].strip()
    return t


def clean_title(text: str) -> str:
    t = re.sub(r"[\r\n]+", " ", _FENCE_RE.sub("", str(text or ""))).strip().strip('"').strip()
    return re.sub(r"\s+", " ", t)[:TITLE_MAX_CHARS]


def resolve_engine(engine_id: Optional[str]) -> Tuple[str, Dict[str, Any]]:
    eid = str(engine_id or DEFAULT_ENGINE)
    if eid not in ENGINE_LIMITS:
        eid = DEFAULT_ENGINE
    return eid, ENGINE_LIMITS[eid]


def _c(v: Any, n: int = 600) -> str:
    return re.sub(r"\s+", " ", str(v or "")).strip()[:n]


LYRICIST_SYSTEM = (
    "Eres un compositor y letrista profesional. Escribes letras ORIGINALES, cantables y coherentes: "
    "métrica regular, rimas naturales (nunca forzadas), imágenes concretas, evolución emocional entre estrofas y "
    "estribillo memorable. Evitas clichés genéricos y repeticiones innecesarias. Usa SOLO estas etiquetas de sección "
    "en inglés entre corchetes cuando correspondan: [Intro] [Verse 1] [Pre-Chorus] [Chorus] [Verse 2] [Bridge] "
    "[Instrumental] [Final Chorus] [Outro]. No incluyas explicaciones, comentarios, notas del asistente ni Markdown. "
    "Respeta el idioma pedido para la letra. Devuelve únicamente el JSON del esquema solicitado."
)

PRODUCER_SYSTEM = (
    "Eres un productor musical, arreglista e ingeniero de sonido. Escribes un prompt de STYLE para un generador de música "
    "con IA: una sola línea, términos separados por comas, en inglés técnico musical, ordenados por prioridad: "
    "1) pedidos explícitos del usuario, 2) género/subgénero y época, 3) instrumentación, 4) voz, 5) BPM, compás, tonalidad y "
    "armonía, 6) dinámica/ambiente/producción. Conserva TODO lo que el usuario pidió sin cambiarlo ni contradecirlo, no "
    "agregues géneros ni instrumentos que no se pidieron, no repitas conceptos, no uses nombres de artistas ni marcas "
    "protegidas, no prometas calidad Hi-Fi ni resultados garantizados. Sin Markdown ni explicaciones. "
    "Devuelve únicamente el JSON del esquema solicitado."
)

SCHEMA_STYLE = {"type": "OBJECT", "properties": {"style": {"type": "STRING"}}, "required": ["style"]}
SCHEMA_LYRICS = {
    "type": "OBJECT",
    "properties": {"title": {"type": "STRING"}, "lyrics": {"type": "STRING"}, "language": {"type": "STRING"}},
    "required": ["title", "lyrics", "language"],
}
SCHEMA_BOTH = {
    "type": "OBJECT",
    "properties": {
        "title": {"type": "STRING"},
        "lyrics": {"type": "STRING"},
        "style": {"type": "STRING"},
        "language": {"type": "STRING"},
    },
    "required": ["title", "lyrics", "style", "language"],
}


def _style_brief(d: Dict[str, Any], limit: int, engine_name: str, mode: str) -> str:
    fields = [
        ("Descripción", "description"), ("Género", "genre"), ("Subgénero", "subgenre"), ("Época", "era"), ("BPM", "bpm"),
        ("Compás", "time_signature"), ("Tonalidad", "musical_key"), ("Progresión", "chord_progression"),
        ("Tipo de voz", "vocal_type"), ("Formato vocal", "vocal_format"), ("Armonías vocales", "vocal_harmonies"),
        ("Coros", "backing_vocals"), ("Guitarra", "guitar"), ("Bajo", "bass"), ("Batería", "drums"), ("Piano", "piano"),
        ("Órgano", "organ"), ("Otros instrumentos", "extra_instruments"), ("Dinámica", "dynamics"),
        ("Ambiente", "atmosphere"), ("Producción", "production_type"), ("Calidad sonora", "sound_quality"),
        ("Mezcla", "mix_characteristics"), ("Estructura", "structure"), ("Instrucciones adicionales", "additional_instructions"),
        ("Exclusiones obligatorias (NO incluir)", "exclude_styles"),
    ]
    lines = [f"Motor musical destino: {engine_name}. Máximo {limit} caracteres, idealmente menos de {int(limit * 0.8)}."]
    for label, key in fields:
        v = _c(d.get(key))
        if v:
            lines.append(f"- {label}: {v}")
    cur = _c(d.get("current_style"), 1000)
    if mode == "improve" and cur:
        lines.append(f"\nSTYLE ACTUAL A MEJORAR (conserva su identidad musical, corrige contradicciones y redundancias): {cur}")
    elif cur:
        lines.append(f"\nSTYLE previo (no copiar literalmente): {cur}")
    return "\n".join(lines)


def _lyrics_brief(d: Dict[str, Any], lang_hint: str, mode: str, lyric_limit: int) -> str:
    lines = [f"Idioma de la letra: {lang_hint}. Límite: {lyric_limit} caracteres (apunta a 1.400–3.000)."]
    for label, key in [("Descripción", "description"), ("Temática", "theme"), ("Género", "genre"), ("Emociones", "emotions"),
                       ("Mensaje principal", "main_message"), ("Palabras obligatorias", "required_words"),
                       ("Estructura pedida", "structure"), ("Instrucciones adicionales", "additional_instructions")]:
        v = _c(d.get(key))
        if v:
            lines.append(f"- {label}: {v}")
    cur = str(d.get("current_lyrics") or d.get("previous_lyrics") or "").strip()[:LYRICS_MAX_CHARS]
    if mode == "improve" and cur:
        lines.append(
            "\nMEJORA esta letra manteniendo su tema, historia e identidad (no la reemplaces por otra canción): refina métrica, rimas, "
            "imágenes, coherencia y estructura; devuelve la letra completa mejorada.\nLETRA ACTUAL:\n" + cur
        )
    elif mode == "new" and cur:
        lines.append("\nVersión anterior que NO debes repetir ni parafrasear:\n" + cur[:600])
    return "\n".join(lines)


def _lang_name(code: str) -> str:
    return {"es": "Español", "en": "English", "pt": "Português"}.get(str(code or "").lower()[:2], "el mismo idioma de la descripción del usuario")


async def _guarded(user: str, op: str, coro_factory):
    key = f"{user}:{op}"
    if key in _IN_FLIGHT:
        raise GeminiError("duplicate", "Ya hay una solicitud igual en curso. Esperá a que termine.", 409)
    _check_user_budget(user)
    _IN_FLIGHT.add(key)
    try:
        return await coro_factory()
    finally:
        _IN_FLIGHT.discard(key)


def _ok(model_used: str, latency_ms: int) -> None:
    _STATE.update(
        last_success_at=time.time(),
        last_model_used=model_used,
        last_latency_ms=latency_ms,
        last_http_status=200,
        last_error_code="",
        last_error_detail="",
        last_engine_used="gemini",
    )


async def generate_style(user: str, data: Dict[str, Any], improve: bool = False) -> Dict[str, Any]:
    eid, lim = resolve_engine(data.get("engine_id"))
    if not any(_c(data.get(k)) for k in ("description", "genre", "subgenre", "current_style", "additional_instructions", "bpm", "guitar", "piano", "vocal_type")):
        raise GeminiError("validation", "Describí el estilo deseado o completá algún campo antes de generar.", 400)
    if improve and not _c(data.get("current_style"), 1000):
        raise GeminiError("validation", "No hay un Style para mejorar.", 400)

    async def run():
        brief = _style_brief(data, lim["style_max"], lim["name"], "improve" if improve else "new")
        obj, model_used, lat_ms = await _call_gemini_json(PRODUCER_SYSTEM, brief, SCHEMA_STYLE, temperature=0.6, max_tokens=700)
        style = clean_style(obj.get("style"), lim["style_max"])
        if len(style) < 8:
            raise GeminiError("invalid_response", "Gemini devolvió un Style vacío o demasiado corto.", 502)
        _ok(model_used, lat_ms)
        return {
            "style": style, "prompt": style, "char_count": len(style), "max_chars": lim["style_max"],
            "engine_id": eid, "engine_name": lim["name"], "source": "gemini", "model": model_used,
            "latency_ms": lat_ms, "improved": bool(improve), "zero_udio_credits": True,
            "note": "Descripción textual: el motor musical interpreta el prompt; no garantiza BPM, tonalidad ni calidad Hi-Fi exactos.",
        }
    return await _guarded(user, "style", run)


async def generate_lyrics(user: str, data: Dict[str, Any]) -> Dict[str, Any]:
    if not any(_c(data.get(k)) for k in ("description", "theme", "main_message", "emotions", "required_words", "genre", "additional_instructions")):
        raise GeminiError("validation", "Describí brevemente la canción antes de generar la letra.", 400)
    eid, lim = resolve_engine(data.get("engine_id"))
    limit = min(LYRICS_MAX_CHARS, lim["lyrics_max"])
    lang = _lang_name(str(data.get("language") or ""))
    prev_title = clean_title(data.get("previous_title") or data.get("current_title"))
    keep_title = bool(data.get("keep_title")) and bool(prev_title)

    async def run():
        obj, model_used, lat_ms = await _call_gemini_json(LYRICIST_SYSTEM, _lyrics_brief(data, lang, "new", limit), SCHEMA_LYRICS, temperature=0.9, max_tokens=3400)
        lyrics = clean_lyrics(obj.get("lyrics"))
        if len(lyrics) < 40:
            raise GeminiError("invalid_response", "Gemini devolvió una letra incompleta.", 502)
        lyrics = trim_lyrics(lyrics, limit)
        title = prev_title if keep_title else clean_title(obj.get("title"))
        _ok(model_used, lat_ms)
        return {
            "title": title, "lyrics": lyrics, "prompt": lyrics, "language": str(obj.get("language") or "es")[:20],
            "char_count": len(lyrics), "max_chars": limit, "title_char_count": len(title), "title_max_chars": TITLE_MAX_CHARS,
            "engine_id": eid, "engine_name": lim["name"], "source": "gemini", "provider": "gemini",
            "provider_label": "Google Gemini · AI Music Assistant", "model": model_used, "latency_ms": lat_ms,
            "engine_label": f"Google Gemini ({model_used}) · 0 créditos UdioAPI", "zero_udio_credits": True,
        }
    return await _guarded(user, "lyrics", run)


async def generate_lyrics_improve(user: str, data: Dict[str, Any]) -> Dict[str, Any]:
    cur = str(data.get("current_lyrics") or "").strip()
    if len(cur) < 20:
        raise GeminiError("validation", "No hay una letra para mejorar (mínimo 20 caracteres).", 400)
    eid, lim = resolve_engine(data.get("engine_id"))
    limit = min(LYRICS_MAX_CHARS, lim["lyrics_max"])
    prev_title = clean_title(data.get("current_title"))
    keep_title = bool(data.get("keep_title")) and bool(prev_title)
    lang = _lang_name(str(data.get("language") or ""))

    async def run():
        obj, model_used, lat_ms = await _call_gemini_json(LYRICIST_SYSTEM, _lyrics_brief(data, lang, "improve", limit), SCHEMA_LYRICS, temperature=0.75, max_tokens=3400)
        lyrics = clean_lyrics(obj.get("lyrics"))
        if len(lyrics) < 40:
            raise GeminiError("invalid_response", "Gemini devolvió una letra vacía o incompleta; se conservó tu letra.", 502)
        lyrics = trim_lyrics(lyrics, limit)
        title = prev_title if keep_title else (clean_title(obj.get("title")) or prev_title)
        _ok(model_used, lat_ms)
        return {
            "title": title, "lyrics": lyrics, "prompt": lyrics, "language": str(obj.get("language") or "")[:20],
            "char_count": len(lyrics), "max_chars": limit, "engine_id": eid, "engine_name": lim["name"],
            "source": "gemini", "model": model_used, "latency_ms": lat_ms, "improved": True, "zero_udio_credits": True,
        }
    return await _guarded(user, "lyrics_improve", run)


async def generate_both(user: str, data: Dict[str, Any]) -> Dict[str, Any]:
    if not any(_c(data.get(k)) for k in ("description", "theme", "genre", "main_message", "emotions")):
        raise GeminiError("validation", "Describí la canción (tema, género o emoción) para generar Style y Letra juntos.", 400)
    eid, lim = resolve_engine(data.get("engine_id"))
    lyr_limit = min(LYRICS_MAX_CHARS, lim["lyrics_max"])
    lang = _lang_name(str(data.get("language") or ""))
    system = LYRICIST_SYSTEM + " Además produce el campo `style` siguiendo estas reglas de productor: " + PRODUCER_SYSTEM.split(": ", 1)[1]
    brief = _lyrics_brief(data, lang, "new", lyr_limit) + "\n\nSTYLE (inglés técnico, coherente con la letra):\n" + _style_brief(data, lim["style_max"], lim["name"], "new")

    async def run():
        obj, model_used, lat_ms = await _call_gemini_json(system, brief, SCHEMA_BOTH, temperature=0.85, max_tokens=4000)
        lyrics = trim_lyrics(clean_lyrics(obj.get("lyrics")), lyr_limit)
        style = clean_style(obj.get("style"), lim["style_max"])
        if len(lyrics) < 40 or len(style) < 8:
            raise GeminiError("invalid_response", "Gemini devolvió un resultado incompleto; no se modificó nada.", 502)
        _ok(model_used, lat_ms)
        return {
            "title": clean_title(obj.get("title")), "lyrics": lyrics, "style": style,
            "language": str(obj.get("language") or "")[:20],
            "lyrics_char_count": len(lyrics), "lyrics_max_chars": lyr_limit,
            "style_char_count": len(style), "style_max_chars": lim["style_max"],
            "engine_id": eid, "engine_name": lim["name"], "source": "gemini", "model": model_used,
            "latency_ms": lat_ms, "zero_udio_credits": True,
        }
    return await _guarded(user, "both", run)


def note_fallback_used() -> None:
    _STATE["last_engine_used"] = "fallback"
    if not _STATE["last_error_at"]:
        _STATE["last_error_at"] = time.time()
