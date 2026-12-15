# -*- coding: utf-8 -*-
"""
RODRIX MUSIC STUDIO — Google Gemini · AI Music Assistant (Prompt Lyrics / Prompt Style).

Capa de texto únicamente (0 créditos UdioAPI, nunca genera audio ni usa servicios de audio).
La API Key vive solo en el backend (variable de entorno) y nunca aparece en respuestas ni logs.

Configuración (entorno):
  GEMINI_API_KEY            clave de Google AI Studio (sin ella la integración queda deshabilitada)
  GEMINI_MODEL              modelo (por defecto `gemini-3.5-flash-lite`: nivel gratuito vigente según
                            https://ai.google.dev/gemini-api/docs/pricing; reemplaza al deprecado gemini-2.5-flash)
  GEMINI_ENABLED            "0"/"false" para apagarla explícitamente
  GEMINI_TIMEOUT_SECONDS    timeout por solicitud (5–90, por defecto 40)
  GEMINI_FALLBACK_ENABLED   "0"/"false" para impedir motores alternativos (por defecto activo)

Transporte: REST oficial `generateContent` con `responseMimeType=application/json` + `responseSchema`
(salida estructurada), vía httpx (ya dependencia del proyecto; no agrega paquetes a Render).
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
API_BASE = "https://generativelanguage.googleapis.com/v1beta/models"

LYRICS_MAX_CHARS = 5000
TITLE_MAX_CHARS = 100
STYLE_MAX_CHARS = 1000
MINIMAX_LYRICS_MAX_CHARS = 3000

# Límites verificados en la documentación vigente de UdioAPI Pro v2 (2026-12).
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

    def __init__(self, code: str, message: str, http_status: int = 503, retry_after: Optional[int] = None):
        super().__init__(message)
        self.code = code
        self.message = message
        self.http_status = http_status
        self.retry_after = retry_after


# ---------------------------------------------------------------------------------------------
# Configuración y estado (sin secretos)
# ---------------------------------------------------------------------------------------------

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


_STATE: Dict[str, Any] = {
    "last_success_at": 0.0,
    "last_error_code": "",
    "last_error_at": 0.0,
    "rate_limited_until": 0.0,
    "last_engine_used": "",
}
_USER_CALLS: Dict[str, List[float]] = {}
_IN_FLIGHT: set = set()
_GLOBAL_SEM = asyncio.Semaphore(MAX_CONCURRENT_GLOBAL)


def reset_runtime_state_for_tests() -> None:
    _STATE.update({"last_success_at": 0.0, "last_error_code": "", "last_error_at": 0.0, "rate_limited_until": 0.0, "last_engine_used": ""})
    _USER_CALLS.clear()
    _IN_FLIGHT.clear()


def get_status() -> Dict[str, Any]:
    """Estado honesto: `available` solo tras al menos una respuesta válida real; antes es `configured`."""
    cfg = get_config()
    now = time.time()
    if not cfg["enabled_flag"]:
        state, label = "disabled", "Gemini deshabilitado (GEMINI_ENABLED)"
    elif not cfg["api_key_present"]:
        state, label = "not_configured", "Gemini no configurado"
    elif _STATE["rate_limited_until"] > now:
        state, label = "rate_limited", "Límite temporal alcanzado"
    elif _STATE["last_engine_used"] == "fallback" and _STATE["last_error_at"] >= _STATE["last_success_at"]:
        state, label = "fallback_active", "Motor alternativo activo"
    elif _STATE["last_error_code"] in ("unavailable", "timeout") and _STATE["last_error_at"] > _STATE["last_success_at"] and now - _STATE["last_error_at"] < 300:
        state, label = "unavailable", "Servicio temporalmente no disponible"
    elif _STATE["last_success_at"] > 0:
        state, label = "available", "Gemini disponible"
    else:
        state, label = "configured", "Gemini configurado (sin verificar)"
    return {
        "state": state,
        "label": label,
        "provider": "Google Gemini · AI Music Assistant",
        "model": cfg["model"],
        "configured": cfg["api_key_present"] and cfg["enabled_flag"],
        "verified": _STATE["last_success_at"] > 0,
        "fallback_enabled": cfg["fallback_enabled"],
        "retry_after_sec": max(0, int(_STATE["rate_limited_until"] - now)) if state == "rate_limited" else 0,
        "free_tier_note": (
            "Nivel gratuito de Gemini API: según los términos de Google, el contenido enviado puede usarse para "
            "mejorar sus productos. No ingreses información privada ni confidencial. Una suscripción Google AI Pro "
            "no equivale a cuota de Gemini API."
        ),
    }


# ---------------------------------------------------------------------------------------------
# Control de uso por usuario y duplicados
# ---------------------------------------------------------------------------------------------

def _check_user_budget(user: str) -> None:
    now = time.time()
    calls = [t for t in _USER_CALLS.get(user, []) if now - t < USER_WINDOW_SEC]
    if len(calls) >= USER_LIMIT_PER_WINDOW:
        wait = int(USER_WINDOW_SEC - (now - calls[0])) + 1
        _USER_CALLS[user] = calls
        raise GeminiError("user_rate_limited", f"Alcanzaste el límite de {USER_LIMIT_PER_WINDOW} solicitudes por {USER_WINDOW_SEC // 60} minutos. Reintentá en {wait}s.", 429, wait)
    calls.append(now)
    _USER_CALLS[user] = calls


# ---------------------------------------------------------------------------------------------
# Llamada a Gemini (salida estructurada)
# ---------------------------------------------------------------------------------------------

def _sanitize_for_log(text: str) -> str:
    s = re.sub(r"AIza[0-9A-Za-z_\-]{20,}", "[KEY]", str(text or ""))
    return s[:160]


async def _call_gemini_json(system_prompt: str, user_prompt: str, schema: Dict[str, Any], temperature: float = 0.8, max_tokens: int = 2600) -> Dict[str, Any]:
    cfg = get_config()
    if not cfg["enabled_flag"]:
        raise GeminiError("disabled", "Gemini está deshabilitado en el servidor.", 503)
    if not cfg["api_key_present"]:
        raise GeminiError("not_configured", "Gemini no está configurado en el servidor (falta GEMINI_API_KEY).", 503)
    if _STATE["rate_limited_until"] > time.time():
        raise GeminiError("rate_limited", "Gemini alcanzó su límite temporal. Reintentá en unos segundos.", 429, int(_STATE["rate_limited_until"] - time.time()) + 1)

    api_key = os.environ.get("GEMINI_API_KEY", "").strip()
    url = f"{API_BASE}/{cfg['model']}:generateContent"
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
    last_exc: Optional[GeminiError] = None
    async with _GLOBAL_SEM:
        async with httpx.AsyncClient(timeout=httpx.Timeout(cfg["timeout"], connect=10.0)) as client:
            for attempt in range(3):
                try:
                    resp = await client.post(url, headers={"x-goog-api-key": api_key, "Content-Type": "application/json"}, json=body)
                except (httpx.TimeoutException, httpx.NetworkError) as e:
                    last_exc = GeminiError("timeout", "Gemini no respondió a tiempo.", 504)
                    _STATE.update(last_error_code="timeout", last_error_at=time.time())
                    if attempt < 2:
                        await asyncio.sleep(1.0 * (attempt + 1))
                        continue
                    raise last_exc
                sc = resp.status_code
                if sc == 200:
                    return _extract_json(resp)
                if sc == 429:
                    retry = 30
                    try:
                        retry = int(float(resp.headers.get("retry-after", "30")))
                    except Exception:
                        pass
                    _STATE.update(rate_limited_until=time.time() + max(5, min(300, retry)), last_error_code="rate_limited", last_error_at=time.time())
                    raise GeminiError("rate_limited", "Cuota de Gemini agotada o límite por minuto alcanzado.", 429, retry)
                if sc in (401, 403):
                    _STATE.update(last_error_code="auth", last_error_at=time.time())
                    raise GeminiError("auth", "Gemini rechazó la credencial configurada en el servidor (HTTP %d)." % sc, 503)
                if sc == 404:
                    _STATE.update(last_error_code="model_unavailable", last_error_at=time.time())
                    raise GeminiError("model_unavailable", f"El modelo Gemini «{cfg['model']}» no está disponible.", 503)
                if sc == 400:
                    _STATE.update(last_error_code="bad_request", last_error_at=time.time())
                    raise GeminiError("bad_request", "Gemini rechazó la solicitud (HTTP 400).", 502)
                if 500 <= sc < 600:
                    last_exc = GeminiError("unavailable", f"Gemini respondió HTTP {sc}.", 503)
                    _STATE.update(last_error_code="unavailable", last_error_at=time.time())
                    if attempt < 2:
                        await asyncio.sleep(1.5 * (attempt + 1))
                        continue
                    raise last_exc
                raise GeminiError("unavailable", f"Respuesta inesperada de Gemini (HTTP {sc}).", 503)
    raise last_exc or GeminiError("unavailable", "Gemini no disponible.", 503)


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
        _STATE.update(last_error_code="invalid_response", last_error_at=time.time())
        raise GeminiError("invalid_response", "Gemini devolvió una respuesta inválida o incompleta.", 502)


# ---------------------------------------------------------------------------------------------
# Validación / limpieza de resultados
# ---------------------------------------------------------------------------------------------

_FENCE_RE = re.compile(r"```[a-z]*|```", re.IGNORECASE)
_ASSISTANT_PREFIX_RE = re.compile(r"^\s*(?:claro|por supuesto|aquí tienes|aqui tienes|here(?:'s| is)|sure|certainly)\b[^\n]*\n", re.IGNORECASE)
_ALLOWED_TAG_RE = re.compile(r"^\[(?:Intro|Verse(?: \d+)?|Pre-Chorus|Chorus|Bridge|Instrumental|Final Chorus|Outro|Hook|Interlude)\]$", re.IGNORECASE)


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


# ---------------------------------------------------------------------------------------------
# Prompts
# ---------------------------------------------------------------------------------------------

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
    cur = str(d.get("current_lyrics") or "").strip()[:LYRICS_MAX_CHARS]
    if mode == "improve" and cur:
        lines.append(
            "\nMEJORA esta letra manteniendo su tema, historia e identidad (no la reemplaces por otra canción): refina métrica, rimas, "
            "imágenes, coherencia y estructura; devuelve la letra completa mejorada.\nLETRA ACTUAL:\n" + cur
        )
    return "\n".join(lines)


def _lang_name(code: str) -> str:
    return {"es": "Español", "en": "English", "pt": "Português"}.get(str(code or "").lower()[:2], "el mismo idioma de la descripción del usuario")


# ---------------------------------------------------------------------------------------------
# Operaciones públicas
# ---------------------------------------------------------------------------------------------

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


def _ok() -> None:
    _STATE.update(last_success_at=time.time(), last_error_code="", last_engine_used="gemini")


async def generate_style(user: str, data: Dict[str, Any], improve: bool = False) -> Dict[str, Any]:
    eid, lim = resolve_engine(data.get("engine_id"))
    if not any(_c(data.get(k)) for k in ("description", "genre", "subgenre", "current_style", "additional_instructions", "bpm", "guitar", "piano", "vocal_type")):
        raise GeminiError("validation", "Describí el estilo deseado o completá algún campo antes de generar.", 400)
    if improve and not _c(data.get("current_style"), 1000):
        raise GeminiError("validation", "No hay un Style para mejorar.", 400)

    async def run():
        brief = _style_brief(data, lim["style_max"], lim["name"], "improve" if improve else "new")
        obj = await _call_gemini_json(PRODUCER_SYSTEM, brief, SCHEMA_STYLE, temperature=0.6, max_tokens=700)
        style = clean_style(obj.get("style"), lim["style_max"])
        if len(style) < 8:
            raise GeminiError("invalid_response", "Gemini devolvió un Style vacío o demasiado corto.", 502)
        _ok()
        return {
            "style": style, "prompt": style, "char_count": len(style), "max_chars": lim["style_max"],
            "engine_id": eid, "engine_name": lim["name"], "source": "gemini", "model": get_config()["model"],
            "improved": bool(improve), "zero_udio_credits": True,
            "note": "Descripción textual: el motor musical interpreta el prompt; no garantiza BPM, tonalidad ni calidad Hi-Fi exactos.",
        }
    return await _guarded(user, "style", run)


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
        obj = await _call_gemini_json(LYRICIST_SYSTEM, _lyrics_brief(data, lang, "improve", limit), SCHEMA_LYRICS, temperature=0.75, max_tokens=3400)
        lyrics = clean_lyrics(obj.get("lyrics"))
        if len(lyrics) < 40:
            raise GeminiError("invalid_response", "Gemini devolvió una letra vacía o incompleta; se conservó tu letra.", 502)
        lyrics = trim_lyrics(lyrics, limit)
        title = prev_title if keep_title else (clean_title(obj.get("title")) or prev_title)
        _ok()
        return {
            "title": title, "lyrics": lyrics, "prompt": lyrics, "language": str(obj.get("language") or "")[:20],
            "char_count": len(lyrics), "max_chars": limit, "engine_id": eid, "engine_name": lim["name"],
            "source": "gemini", "model": get_config()["model"], "improved": True, "zero_udio_credits": True,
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
        obj = await _call_gemini_json(system, brief, SCHEMA_BOTH, temperature=0.85, max_tokens=4000)
        lyrics = trim_lyrics(clean_lyrics(obj.get("lyrics")), lyr_limit)
        style = clean_style(obj.get("style"), lim["style_max"])
        if len(lyrics) < 40 or len(style) < 8:
            raise GeminiError("invalid_response", "Gemini devolvió un resultado incompleto; no se modificó nada.", 502)
        _ok()
        return {
            "title": clean_title(obj.get("title")), "lyrics": lyrics, "style": style,
            "language": str(obj.get("language") or "")[:20],
            "lyrics_char_count": len(lyrics), "lyrics_max_chars": lyr_limit,
            "style_char_count": len(style), "style_max_chars": lim["style_max"],
            "engine_id": eid, "engine_name": lim["name"], "source": "gemini", "model": get_config()["model"],
            "zero_udio_credits": True,
        }
    return await _guarded(user, "both", run)


def note_fallback_used() -> None:
    _STATE["last_engine_used"] = "fallback"
    if not _STATE["last_error_at"]:
        _STATE["last_error_at"] = time.time()
