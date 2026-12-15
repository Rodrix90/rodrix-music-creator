# -*- coding: utf-8 -*-
"""
RODRIX MUSIC CREATOR 2.2.1 — COMPOSITOR AUTOMÁTICO DE LETRAS CON IA GENERATIVA

Motor real de composición de letras musicales originales y títulos coherentes
utilizando modelos de lenguaje generativos (LLM) mediante REST asíncrono (`httpx`),
sin consumir créditos de UdioAPI y sin exponer credenciales.

Cadena de proveedores con prioridad costo cero:
  1. Google Gemini API (`GEMINI_API_KEY`, capa gratuita Google AI Studio — gemini-2.5-flash).
  2. Groq API (`GROQ_API_KEY`, capa gratuita Groq Cloud — llama-3.3-70b-versatile).
  3. OpenRouter API (`OPENROUTER_API_KEY`, modelos gratuitos/configurados).
  4. OpenAI API (`OPENAI_API_KEY`, gpt-4o-mini).
  5. Pollinations Generative Text API (costo cero sin tarjeta: `text.pollinations.ai/openai`,
     modelo `openai` en tier anónimo, o `gen.pollinations.ai/v1/chat/completions` si se
     configura `POLLINATIONS_API_KEY`).

Reglas estrictas de ingeniería:
- Genera SIEMPRE una letra completa y original lista para cantar + un título independiente
  (nunca instrucciones descriptivas sobre cómo escribir una canción).
- Nunca simula IA generativa con plantillas estáticas ni versos predefinidos.
- Nunca utiliza UdioAPI ni consume créditos musicales.
- Nunca expone API Keys en frontend, respuestas HTTP ni logs.
- Respeta el límite real de UdioAPI (5.000 caracteres para letra, 100 para título) sin
  cortar versos arbitrariamente.
"""

from __future__ import annotations

import asyncio
import json
import os
import re
import secrets
import unicodedata
from typing import Any, Dict, List, Optional, Tuple

import httpx

import prompt_studio_engine as pse

UDIO_LYRICS_MAX_CHARS = 5000
UDIO_LYRICS_COMFORT_CHARS = 3400
UDIO_TITLE_MAX_CHARS = 100

DEFAULT_GEMINI_MODEL = "gemini-3.5-flash-lite"  # gemini-2.5-flash está deprecado (redirige a este modelo)
DEFAULT_GROQ_MODEL = "llama-3.3-70b-versatile"
DEFAULT_OPENROUTER_MODEL = "meta-llama/llama-3.3-70b-instruct:free"
DEFAULT_OPENAI_MODEL = "gpt-4o-mini"
DEFAULT_POLLINATIONS_MODEL = "openai"

REQUEST_TIMEOUT_SEC = 42.0


class LyricsComposerError(Exception):
    """Error base del compositor de letras."""


class LyricsComposerValidationError(LyricsComposerError):
    """Error de validación en los parámetros proporcionados por el usuario."""


class LyricsComposerUnavailableError(LyricsComposerError):
    """Error cuando ningún proveedor generativo está disponible o responde correctamente."""


class LyricsComposerRateLimitError(LyricsComposerUnavailableError):
    """Error cuando el proveedor generativo alcanzó su límite temporal de frecuencia."""

    def __init__(self, message: str, retry_after_sec: int = 45):
        super().__init__(message)
        self.retry_after_sec = retry_after_sec


def _clean_space(text: Any) -> str:
    return re.sub(r"\s+", " ", str(text or "")).strip()


def _strip_accents(text: str) -> str:
    return "".join(
        ch for ch in unicodedata.normalize("NFKD", str(text or ""))
        if not unicodedata.combining(ch)
    )


def _normalize_language(lang_req: str, context_text: str) -> str:
    low = _clean_space(lang_req).lower()
    if low in ("es", "espanol", "español", "spanish"):
        return "es"
    if low in ("en", "ingles", "inglés", "english"):
        return "en"
    if low in ("pt", "portugues", "portugués", "portuguese"):
        return "pt"
    return pse._detect_text_language(context_text)


def _language_display_name(lang_code: str) -> str:
    return {
        "es": "Español",
        "en": "English",
        "pt": "Português",
    }.get(lang_code, "Español")


def _extract_required_words(description: str, explicit_raw: str) -> List[str]:
    items: List[str] = []
    if explicit_raw:
        items.extend(re.split(r"\s*[,;\n]+\s*", explicit_raw))
    if description:
        items.extend(pse._extract_required_words_from_text(description))
    return pse._dedupe_preserve(items)


def _looks_like_provider_error_text(raw: str) -> bool:
    low = _strip_accents(raw or "").lower()
    error_markers = (
        "the api key used for this",
        "free limit reached",
        "rate limit exceeded",
        "too many requests",
        "quota exceeded",
        "valid api key is required",
        "invalid key credentials",
    )
    return any(m in low for m in error_markers)


def _looks_like_instructions_instead_of_lyrics(lyrics: str) -> bool:
    """Detecta si el modelo devolvió instrucciones descriptivas en lugar de una letra cantable."""
    txt = str(lyrics or "").strip()
    if not txt or len(txt) < 80 or _looks_like_provider_error_text(txt):
        return True
    lines = [ln.strip() for ln in txt.splitlines() if ln.strip()]
    has_section_tags = bool(
        re.search(
            r"^\s*\[(?:Intro|Verse|Verso|Estrofa|Pre-?Chorus|Pre-?Estribillo|Chorus|Estribillo|Coro|Bridge|Puente|Final\s+Chorus|Outro|Cierre|Hook|Rap)[^\]]*\]",
            txt,
            flags=re.IGNORECASE | re.MULTILINE,
        )
    )
    low_start = _strip_accents(txt[:240]).lower()
    instruction_openers = (
        "crear una cancion",
        "escribir una cancion",
        "componer una cancion",
        "desarrollar una estructura",
        "incorporar naturalmente las palabras",
        "utilizar un lenguaje",
        "create a song",
        "create an original song",
        "write a song about",
        "compose a song about",
        "develop a structure of",
        "naturally weave in the words",
    )
    if any(low_start.startswith(op) for op in instruction_openers):
        return True
    # Si son muy pocas líneas largas tipo párrafo prosaico sin etiquetas musicales
    if not has_section_tags and len(lines) <= 4 and max(len(l) for l in lines) > 160:
        return True
    return False


def _sanitize_title(raw_title: str, fallback_lang: str = "es") -> str:
    t = _clean_space(raw_title)
    t = re.sub(r"^(?:t[ií]tulo|title)\s*:\s*", "", t, flags=re.IGNORECASE)
    t = t.strip(" \"'«»“”*#_`[]()")
    t = re.sub(r"\s+", " ", t).strip()
    if len(t) > UDIO_TITLE_MAX_CHARS:
        t = t[:UDIO_TITLE_MAX_CHARS].rsplit(" ", 1)[0].strip(" ,;:-")
    if not t:
        return "Untitled Song" if fallback_lang == "en" else "Canción Original"
    return t


def _sanitize_lyrics(raw_lyrics: str, title: str = "") -> str:
    txt = str(raw_lyrics or "").replace("\r\n", "\n").replace("\r", "\n").strip()
    # Quitar cercas markdown si el LLM envolvió el texto
    txt = re.sub(r"^```(?:text|lyrics|markdown)?\s*\n", "", txt, flags=re.IGNORECASE)
    txt = re.sub(r"\n```\s*$", "", txt)
    # Normalizar saltos excesivos (máximo 1 línea en blanco entre estrofas)
    txt = re.sub(r"\n{3,}", "\n\n", txt).strip()
    # Si la primera línea repite literalmente el título (ej. "Título: ..." o "# Título"), quitarla
    lines = txt.splitlines()
    if lines and title:
        first_clean = re.sub(r"^[#*\-\s\"'«»]+|[#*\-\s\"'«»]+$", "", lines[0]).strip()
        first_no_prefix = re.sub(r"^(?:t[ií]tulo|title)\s*:\s*", "", first_clean, flags=re.IGNORECASE).strip()
        if _strip_accents(first_no_prefix).lower() == _strip_accents(title).lower():
            lines = lines[1:]
            while lines and not lines[0].strip():
                lines = lines[1:]
            txt = "\n".join(lines).strip()
    # Asegurar línea en blanco antes de cada etiqueta de sección (salvo la primera)
    txt = re.sub(r"([^\n])\n(\[(?:Intro|Verse|Verso|Pre-?Chorus|Chorus|Estribillo|Coro|Bridge|Puente|Final|Outro|Hook)[^\]]*\])", r"\1\n\n\2", txt, flags=re.IGNORECASE)
    return txt.strip()


def _trim_to_stanza_limit(lyrics: str, max_chars: int = UDIO_LYRICS_MAX_CHARS) -> str:
    """Recorta únicamente en límites completos de estrofa si excede el límite, nunca a mitad de verso."""
    if len(lyrics) <= max_chars:
        return lyrics
    stanzas = [s.strip() for s in re.split(r"\n\s*\n", lyrics) if s.strip()]
    kept: List[str] = []
    cur = 0
    for st in stanzas:
        sep = 2 if kept else 0
        if cur + sep + len(st) > max_chars:
            break
        kept.append(st)
        cur += sep + len(st)
    if kept:
        return "\n\n".join(kept).strip()
    # Último recurso: respetar límites completos de línea
    lines = lyrics.splitlines()
    kept_lines: List[str] = []
    cur = 0
    for ln in lines:
        sep = 1 if kept_lines else 0
        if cur + sep + len(ln) > max_chars:
            break
        kept_lines.append(ln)
        cur += sep + len(ln)
    return "\n".join(kept_lines).strip()


def _parse_json_composition(raw_output: str, lang: str) -> Tuple[str, str]:
    """Extrae (title, lyrics) de la salida JSON del LLM con tolerancia a markdown o texto estructurado."""
    raw = str(raw_output or "").strip()
    if not raw:
        return "", ""

    # 1. Intentar JSON directo o embebido en bloque ```json
    candidates = [raw]
    fenced = re.findall(r"```(?:json)?\s*(\{[\s\S]*?\})\s*```", raw, flags=re.IGNORECASE)
    candidates.extend(fenced)
    brace_match = re.search(r"\{[\s\S]*\}", raw)
    if brace_match:
        candidates.append(brace_match.group(0))

    for cand in candidates:
        try:
            obj = json.loads(cand)
            if isinstance(obj, dict):
                t = obj.get("title") or obj.get("titulo") or obj.get("song_title") or ""
                lyr = obj.get("lyrics") or obj.get("letra") or obj.get("song_lyrics") or ""
                if isinstance(lyr, list):
                    lyr = "\n".join(str(x) for x in lyr)
                if str(lyr).strip():
                    title = _sanitize_title(str(t), lang)
                    lyrics = _sanitize_lyrics(str(lyr), title)
                    return title, lyrics
        except Exception:
            continue

    # 2. Fallback si el modelo respondió texto plano con "Título:" + secciones [Verse 1]
    title_match = re.search(r"^(?:\*\*)?(?:T[ií]tulo|Title)(?:\*\*)?\s*:\s*(.+)$", raw, flags=re.IGNORECASE | re.MULTILINE)
    extracted_title = title_match.group(1).strip() if title_match else ""
    cleaned_body = raw
    if title_match:
        cleaned_body = (raw[:title_match.start()] + raw[title_match.end():]).strip()

    if re.search(r"\[(?:Verse|Verso|Chorus|Estribillo|Intro|Bridge|Puente)", cleaned_body, flags=re.IGNORECASE):
        if not extracted_title:
            first_non_tag = next(
                (ln.strip() for ln in cleaned_body.splitlines() if ln.strip() and not ln.strip().startswith("[")),
                "",
            )
            extracted_title = " ".join(first_non_tag.split()[:6]).rstrip(".,;:!?")
        title = _sanitize_title(extracted_title, lang)
        lyrics = _sanitize_lyrics(cleaned_body, title)
        return title, lyrics

    return "", ""


def _missing_required_words(lyrics: str, req_words: List[str]) -> List[str]:
    if not req_words:
        return []
    low_lyr = _strip_accents(lyrics).lower()
    missing: List[str] = []
    for w in req_words:
        norm_w = _strip_accents(w).lower().strip()
        if not norm_w:
            continue
        if norm_w not in low_lyr:
            missing.append(w)
    return missing


def _build_composer_messages(
    payload: Dict[str, Any],
    song_lang: str,
    req_words: List[str],
    strict_correction: Optional[str] = None,
) -> Tuple[str, str]:
    description = _clean_space(payload.get("description"))
    theme = _clean_space(payload.get("theme"))
    emotions = _clean_space(payload.get("emotions"))
    main_message = _clean_space(payload.get("main_message"))
    perspective = _clean_space(payload.get("perspective") or "auto").lower()
    poetic_depth = _clean_space(payload.get("poetic_depth") or "balanced").lower()
    rhyme_type = _clean_space(payload.get("rhyme_type") or "natural").lower()
    structure = _clean_space(payload.get("structure") or "")
    genre = _clean_space(payload.get("genre") or "")
    duration_hint = _clean_space(payload.get("duration_hint") or "")
    additional = _clean_space(payload.get("additional_instructions"))
    previous_lyrics = str(payload.get("previous_lyrics") or "").strip()
    previous_title = _clean_space(payload.get("previous_title") or "")
    keep_title = bool(payload.get("keep_title"))
    try:
        variation = max(0, int(payload.get("variation") or 0))
    except Exception:
        variation = 0

    lang_name = _language_display_name(song_lang)

    perspective_map = {
        "first_person": "Primera persona (yo / mi)",
        "first_plural": "Primera persona plural / comunitaria (nosotros / nuestro)",
        "second_person": "Segunda persona (tú / vos / usted)",
        "third_person": "Tercera persona (relato narrativo)",
        "dialogue": "Diálogo entre dos voces",
    }
    depth_map = {
        "direct": "Directa, cotidiana, sincera y muy fácil de cantar",
        "balanced": "Equilibrada, emotiva, poética y accesible",
        "deep": "Profunda, evocadora y cargada de emoción genuina",
        "metaphorical": "Rica en metáforas visuales, imágenes sensoriales y lirismo",
    }
    rhyme_map = {
        "natural": "Rimas naturales y fluidas, nunca forzadas",
        "consonant": "Rimas consonantes musicales con cadencia clara",
        "assonant": "Rimas asonantes sutiles y orgánicas",
        "abab": "Esquema de rima alternada ABAB musical",
        "free": "Verso libre expresivo con fuerte ritmo melódico",
    }
    structure_map = {
        "worship": "[Verse 1], [Pre-Chorus], [Chorus], [Verse 2], [Pre-Chorus], [Chorus], [Bridge], [Final Chorus]",
        "standard": "[Verse 1], [Pre-Chorus], [Chorus], [Verse 2], [Chorus], [Bridge], [Final Chorus]",
        "ballad": "[Verse 1], [Chorus], [Verse 2], [Chorus], [Bridge], [Outro]",
        "anthem": "[Intro], [Verse 1], [Pre-Chorus], [Chorus], [Verse 2], [Chorus], [Bridge], [Final Chorus]",
        "storytelling": "[Verse 1], [Chorus], [Verse 2], [Chorus], [Verse 3], [Bridge], [Outro]",
    }

    creative_angles = [
        "Enfoque cálido y cercano, con imágenes memorables y un estribillo pegadizo desde la primera escucha.",
        "Enfoque cinematográfico y poético, arrancando con una escena concreta y creciendo en intensidad hacia el puente.",
        "Enfoque confesional e íntimo en las estrofas que se abre en un estribillo amplio, luminoso y coreable.",
        "Enfoque rítmico y dinámico, con fraseo ágil, contrastes expresivos y un gancho melódico completamente fresco.",
        "Enfoque narrativo con evolución temporal clara entre el inicio, el giro del puente y el cierre emocional.",
    ]
    angle_hint = creative_angles[(variation + secrets.randbelow(len(creative_angles))) % len(creative_angles)]

    system_prompt = (
        "Eres un compositor profesional de canciones musicales originales con dominio de métrica, "
        "cadencia cantable, rima natural, desarrollo narrativo y profundidad emocional.\n"
        "REGLAS ABSOLUTAS:\n"
        "1. TU ÚNICA TAREA es INVENTAR Y ESCRIBIR DIRECTAMENTE la letra completa de una canción original "
        "y un título original coherente.\n"
        "2. NUNCA escribas instrucciones, resúmenes ni prompts sobre cómo crear la canción (PROHIBIDO "
        "empezar con 'Crear una canción...', 'Escribir una letra...', 'Desarrollar una estructura...').\n"
        "3. Usa etiquetas de estructura musical en corchetes en líneas independientes, por ejemplo: "
        "[Verse 1], [Pre-Chorus], [Chorus], [Verse 2], [Bridge], [Final Chorus] (o la estructura que pida el usuario).\n"
        "4. Separa cada sección con una línea en blanco. Cada verso debe sonar natural al cantarse, "
        "sin clichés forzados, sin repeticiones mecánicas ni sustituciones artificiales.\n"
        "5. NO incluyas el título dentro del campo `lyrics`; el título va únicamente en `title`.\n"
        "6. Mantén la letra completa por debajo de 3.200 caracteres (máximo absoluto 4.800 caracteres) "
        "para compatibilidad directa con generación musical (UdioAPI).\n"
        "7. Respeta fielmente la temática del usuario (sea cristiana/adoración, amor, desamor, amistad, "
        "infancia, superación, humor, fiesta o cualquier tema libre) sin agregar elementos religiosos ni "
        "ajenos si el usuario no los solicitó.\n"
        "8. Responde EXCLUSIVAMENTE con un objeto JSON válido (sin texto antes ni después, sin bloques markdown) "
        "con exactamente estas dos claves:\n"
        '{"title": "Título original de la canción", "lyrics": "[Verse 1]\\n..."}'
    )

    brief_lines: List[str] = [
        f"Idioma obligatorio de la letra y el título: {lang_name}.",
    ]
    if description:
        brief_lines.append(f"Solicitud principal del usuario: {description}")
    if theme:
        brief_lines.append(f"Tema principal: {theme}")
    if req_words:
        brief_lines.append(
            f"Palabras OBLIGATORIAS que deben aparecer de forma natural en la letra: {', '.join(req_words)}"
        )
    if emotions:
        brief_lines.append(f"Emociones que debe transmitir: {emotions}")
    if main_message:
        brief_lines.append(f"Mensaje central: {main_message}")
    if genre:
        brief_lines.append(f"Género o estilo musical de referencia (para ritmo y métrica): {genre}")
    if perspective in perspective_map:
        brief_lines.append(f"Perspectiva narrativa: {perspective_map[perspective]}")
    if poetic_depth in depth_map:
        brief_lines.append(f"Profundidad poética: {depth_map[poetic_depth]}")
    if rhyme_type in rhyme_map:
        brief_lines.append(f"Tipo de rima: {rhyme_map[rhyme_type]}")
    if structure:
        struct_desc = structure_map.get(structure.lower(), structure)
        brief_lines.append(f"Estructura musical solicitada: {struct_desc}")
    else:
        brief_lines.append(
            "Estructura musical recomendada: [Verse 1], [Pre-Chorus], [Chorus], [Verse 2], [Pre-Chorus], [Chorus], [Bridge], [Final Chorus]."
        )
    if duration_hint:
        brief_lines.append(f"Duración aproximada deseada: {duration_hint} (ajusta cantidad de versos coherentemente).")
    if additional:
        brief_lines.append(f"Instrucciones adicionales del usuario: {additional}")

    brief_lines.append(f"Dirección creativa sugerida: {angle_hint}")

    if variation > 0 or previous_lyrics:
        brief_lines.append(
            "REGENERACIÓN CREATIVA OBLIGATORIA: Compón una canción COMPLETAMENTE NUEVA y diferente "
            "a la anterior. Cambia radicalmente los versos, las imágenes poéticas, las rimas, el "
            "enfoque narrativo y la frase gancho del estribillo (NO te limites a cambiar unas pocas palabras)."
        )
        if previous_title and not keep_title:
            brief_lines.append(f"Inventa un TÍTULO NUEVO y diferente al anterior ('{previous_title}').")
        elif previous_title and keep_title:
            brief_lines.append(f"Conserva exactamente este título solicitado por el usuario: '{previous_title}'.")
        if previous_lyrics:
            snippet = previous_lyrics[:650].replace("\n", " / ")
            brief_lines.append(f"Referencia de la versión anterior QUE NO DEBES REPETIR NI PARAFRASEAR: {snippet}")

    if strict_correction:
        brief_lines.append(f"CORRECCIÓN IMPORTANTE: {strict_correction}")

    return system_prompt, "\n".join(brief_lines)


def get_configured_providers() -> List[Dict[str, Any]]:
    """
    Devuelve la lista ordenada de proveedores generativos activos según variables de entorno,
    priorizando siempre soluciones de costo cero. Nunca incluye valores de API Keys.
    """
    providers: List[Dict[str, Any]] = []

    _gem_on = os.environ.get("GEMINI_ENABLED", "").strip().lower() not in ("0", "false", "no", "off")
    if _gem_on and os.environ.get("GEMINI_API_KEY", "").strip():
        providers.append({
            "id": "gemini",
            "label": "Google Gemini API (Free Tier)",
            "model": (os.environ.get("GEMINI_MODEL", "").strip() or os.environ.get("GEMINI_LYRICS_MODEL", DEFAULT_GEMINI_MODEL).strip() or DEFAULT_GEMINI_MODEL),
            "zero_cost": True,
            "requires_key": True,
        })

    if os.environ.get("GROQ_API_KEY", "").strip():
        providers.append({
            "id": "groq",
            "label": "Groq Cloud API (Free Tier)",
            "model": os.environ.get("GROQ_LYRICS_MODEL", DEFAULT_GROQ_MODEL).strip() or DEFAULT_GROQ_MODEL,
            "zero_cost": True,
            "requires_key": True,
        })

    if os.environ.get("OPENROUTER_API_KEY", "").strip():
        model_or = os.environ.get("OPENROUTER_LYRICS_MODEL", DEFAULT_OPENROUTER_MODEL).strip() or DEFAULT_OPENROUTER_MODEL
        providers.append({
            "id": "openrouter",
            "label": "OpenRouter API",
            "model": model_or,
            "zero_cost": ":free" in model_or,
            "requires_key": True,
        })

    if os.environ.get("OPENAI_API_KEY", "").strip():
        providers.append({
            "id": "openai",
            "label": "OpenAI API",
            "model": os.environ.get("OPENAI_LYRICS_MODEL", DEFAULT_OPENAI_MODEL).strip() or DEFAULT_OPENAI_MODEL,
            "zero_cost": False,
            "requires_key": True,
        })

    if os.environ.get("POLLINATIONS_LYRICS_DISABLED", "").strip() != "1":
        has_pol_key = bool(os.environ.get("POLLINATIONS_API_KEY", "").strip())
        providers.append({
            "id": "pollinations",
            "label": "Pollinations AI (Auth)" if has_pol_key else "Pollinations AI (Tier Gratuito)",
            "model": os.environ.get("POLLINATIONS_LYRICS_MODEL", DEFAULT_POLLINATIONS_MODEL).strip() or DEFAULT_POLLINATIONS_MODEL,
            "zero_cost": True,
            "requires_key": False,
            "authenticated": has_pol_key,
        })

    if os.environ.get("GEMINI_FALLBACK_ENABLED", "").strip().lower() in ("0", "false", "no", "off") and any(p["id"] == "gemini" for p in providers):
        providers = [p for p in providers if p["id"] == "gemini"]

    return providers


def get_composer_status() -> Dict[str, Any]:
    """Telemetría segura (sin secretos) para /api/health y /api/prompt-studio/presets."""
    provs = get_configured_providers()
    primary = provs[0] if provs else None
    return {
        "enabled": bool(provs),
        "mode": "generative_llm",
        "primary_provider": primary["id"] if primary else None,
        "primary_model": primary["model"] if primary else None,
        "primary_label": primary["label"] if primary else "Sin proveedor configurado",
        "available_providers": [p["id"] for p in provs],
        "zero_udio_credits": True,
        "env_configured": {
            "GEMINI_API_KEY": bool(os.environ.get("GEMINI_API_KEY", "").strip()),
            "GROQ_API_KEY": bool(os.environ.get("GROQ_API_KEY", "").strip()),
            "OPENROUTER_API_KEY": bool(os.environ.get("OPENROUTER_API_KEY", "").strip()),
            "OPENAI_API_KEY": bool(os.environ.get("OPENAI_API_KEY", "").strip()),
            "POLLINATIONS_API_KEY": bool(os.environ.get("POLLINATIONS_API_KEY", "").strip()),
        },
        "limits": {
            "lyrics_max_chars": UDIO_LYRICS_MAX_CHARS,
            "lyrics_recommended_chars": UDIO_LYRICS_COMFORT_CHARS,
            "title_max_chars": UDIO_TITLE_MAX_CHARS,
        },
    }


async def _call_gemini(
    client: httpx.AsyncClient,
    model: str,
    system_prompt: str,
    user_prompt: str,
    temperature: float,
) -> Tuple[str, str]:
    api_key = os.environ.get("GEMINI_API_KEY", "").strip()
    url = f"https://generativelanguage.googleapis.com/v1beta/models/{model}:generateContent"
    body = {
        "system_instruction": {"parts": [{"text": system_prompt}]},
        "contents": [{"role": "user", "parts": [{"text": user_prompt}]}],
        "generationConfig": {
            "temperature": min(1.3, max(0.4, temperature)),
            "maxOutputTokens": 1800,
            "responseMimeType": "application/json",
        },
    }
    resp = await client.post(
        url,
        headers={"x-goog-api-key": api_key, "Content-Type": "application/json"},
        json=body,
    )
    if resp.status_code == 429:
        raise LyricsComposerRateLimitError("Gemini alcanzó su cuota por minuto; reintentá en unos segundos.", retry_after_sec=20)
    if resp.status_code in (401, 403):
        raise LyricsComposerUnavailableError("Gemini rechazó la credencial del servidor")
    if resp.status_code == 404:
        raise LyricsComposerUnavailableError("Modelo Gemini no disponible")
    if resp.status_code != 200:
        raise LyricsComposerUnavailableError(f"Gemini HTTP {resp.status_code}")
    data = resp.json()
    cands = data.get("candidates") or []
    if not cands:
        raise LyricsComposerUnavailableError("Gemini devolvió una respuesta vacía")
    parts = (cands[0].get("content") or {}).get("parts") or []
    text = "".join(str(p.get("text") or "") for p in parts).strip()
    if not text:
        raise LyricsComposerUnavailableError("Gemini devolvió texto vacío")
    return text, model


async def _call_openai_compatible(
    client: httpx.AsyncClient,
    url: str,
    model: str,
    system_prompt: str,
    user_prompt: str,
    temperature: float,
    api_key: str = "",
    extra_headers: Optional[Dict[str, str]] = None,
    seed: Optional[int] = None,
    use_json_format: bool = False,
) -> Tuple[str, str]:
    headers = {
        "Content-Type": "application/json",
        "User-Agent": "RodrixMusicCreator/2.2.1",
    }
    if api_key:
        headers["Authorization"] = f"Bearer {api_key}"
    if extra_headers:
        headers.update(extra_headers)

    body: Dict[str, Any] = {
        "model": model,
        "temperature": min(1.2, max(0.5, temperature)),
        "messages": [
            {"role": "system", "content": system_prompt},
            {"role": "user", "content": user_prompt},
        ],
    }
    if seed is not None:
        body["seed"] = int(seed)
    if use_json_format:
        body["response_format"] = {"type": "json_object"}

    resp = await client.post(url, headers=headers, json=body)
    if resp.status_code in (402, 429):
        retry_sec = 45
        try:
            err_body = resp.json()
            err_msg = str((err_body.get("error") or {}).get("message") or err_body.get("message") or "")
            m_sec = re.search(r"(\d+)\s*(?:s|sec|seconds?)", err_msg, flags=re.IGNORECASE)
            if m_sec:
                retry_sec = max(5, min(120, int(m_sec.group(1))))
        except Exception:
            err_msg = ""
        raise LyricsComposerRateLimitError(
            f"Límite temporal de frecuencia alcanzado ({retry_sec}s): {err_msg or f'HTTP {resp.status_code}'}",
            retry_after_sec=retry_sec,
        )
    if resp.status_code != 200:
        raise LyricsComposerUnavailableError(f"Proveedor HTTP {resp.status_code}")
    data = resp.json()
    choices = data.get("choices") or []
    if not choices:
        raise LyricsComposerUnavailableError("El proveedor generativo no devolvió opciones")
    msg = choices[0].get("message") or {}
    content = str(msg.get("content") or "").strip()
    if not content or _looks_like_provider_error_text(content):
        raise LyricsComposerUnavailableError("El proveedor generativo devolvió un aviso de cuota o contenido inválido")
    actual_model = str(data.get("model") or model).strip()
    return content, actual_model


async def _invoke_provider(
    client: httpx.AsyncClient,
    provider: Dict[str, Any],
    system_prompt: str,
    user_prompt: str,
    temperature: float,
    seed: int,
) -> Tuple[str, str]:
    pid = provider["id"]
    model = provider["model"]

    if pid == "gemini":
        return await _call_gemini(client, model, system_prompt, user_prompt, temperature)

    if pid == "groq":
        return await _call_openai_compatible(
            client,
            url="https://api.groq.com/openai/v1/chat/completions",
            model=model,
            system_prompt=system_prompt,
            user_prompt=user_prompt,
            temperature=temperature,
            api_key=os.environ.get("GROQ_API_KEY", "").strip(),
            seed=seed,
            use_json_format=True,
        )

    if pid == "openrouter":
        return await _call_openai_compatible(
            client,
            url="https://openrouter.ai/api/v1/chat/completions",
            model=model,
            system_prompt=system_prompt,
            user_prompt=user_prompt,
            temperature=temperature,
            api_key=os.environ.get("OPENROUTER_API_KEY", "").strip(),
            extra_headers={
                "HTTP-Referer": "https://rodrix-music-creator.onrender.com",
                "X-Title": "Rodrix Music Creator",
            },
            seed=seed,
        )

    if pid == "openai":
        return await _call_openai_compatible(
            client,
            url="https://api.openai.com/v1/chat/completions",
            model=model,
            system_prompt=system_prompt,
            user_prompt=user_prompt,
            temperature=temperature,
            api_key=os.environ.get("OPENAI_API_KEY", "").strip(),
            seed=seed,
            use_json_format=True,
        )

    if pid == "pollinations":
        pol_key = os.environ.get("POLLINATIONS_API_KEY", "").strip()
        url = (
            "https://gen.pollinations.ai/v1/chat/completions"
            if pol_key
            else "https://text.pollinations.ai/openai"
        )
        return await _call_openai_compatible(
            client,
            url=url,
            model=model,
            system_prompt=system_prompt,
            user_prompt=user_prompt,
            temperature=temperature,
            api_key=pol_key,
            seed=seed,
        )

    raise LyricsComposerUnavailableError(f"Proveedor desconocido: {pid}")


async def compose_original_lyrics(payload: Dict[str, Any]) -> Dict[str, Any]:
    """
    Compone una letra musical original completa + título coherente usando IA generativa real.
    0 créditos UdioAPI. No utiliza plantillas ni versos estáticos.
    """
    description = _clean_space(payload.get("description"))
    theme = _clean_space(payload.get("theme"))
    raw_req_words = _clean_space(payload.get("required_words"))
    emotions = _clean_space(payload.get("emotions"))
    main_message = _clean_space(payload.get("main_message"))
    additional = _clean_space(payload.get("additional_instructions"))
    previous_title = _clean_space(payload.get("previous_title") or "")
    keep_title = bool(payload.get("keep_title"))

    if not any([description, theme, raw_req_words, main_message, emotions, additional]):
        raise LyricsComposerValidationError(
            "Describí brevemente la canción que imaginás o elegí un preset rápido antes de generar la letra."
        )

    try:
        variation = max(0, int(payload.get("variation") or 0))
    except Exception:
        variation = 0

    song_lang = _normalize_language(
        str(payload.get("language") or "auto"),
        f"{description} {theme} {main_message} {raw_req_words}",
    )
    req_words = _extract_required_words(description, raw_req_words)

    providers = get_configured_providers()
    if not providers:
        raise LyricsComposerUnavailableError(
            "No hay un proveedor de IA generativa configurado en el servidor. "
            "Configurá GEMINI_API_KEY o GROQ_API_KEY en Render para habilitar el compositor."
        )

    temperature = 0.88 if variation == 0 else min(1.05, 0.94 + (variation % 3) * 0.04)
    seed = secrets.randbelow(899_999) + 100_000
    system_prompt, user_prompt = _build_composer_messages(payload, song_lang, req_words)

    errors_seen: List[str] = []
    rate_limit_hit: Optional[LyricsComposerRateLimitError] = None

    async with httpx.AsyncClient(timeout=httpx.Timeout(REQUEST_TIMEOUT_SEC, connect=12.0)) as client:
        for provider in providers:
            pid = provider["id"]
            # Hasta 2 intentos por proveedor ante errores transitorios (5xx) o corrección de formato
            current_user_prompt = user_prompt
            current_seed = seed
            for attempt in range(2):
                try:
                    raw_text, actual_model = await _invoke_provider(
                        client,
                        provider,
                        system_prompt,
                        current_user_prompt,
                        temperature,
                        current_seed,
                    )
                    title, lyrics = _parse_json_composition(raw_text, song_lang)

                    # Validar que realmente sean letras cantables y no instrucciones
                    if not lyrics or _looks_like_instructions_instead_of_lyrics(lyrics):
                        if attempt == 0:
                            current_seed = secrets.randbelow(899_999) + 100_000
                            _, current_user_prompt = _build_composer_messages(
                                payload,
                                song_lang,
                                req_words,
                                strict_correction=(
                                    "Tu respuesta anterior pareció una descripción o no tuvo estructura cantable. "
                                    "ESCRIBE AHORA DIRECTAMENTE LOS VERSOS Y ESTRIBILLO COMPLETOS con etiquetas "
                                    "[Verse 1], [Chorus], [Verse 2], [Bridge], [Final Chorus] en JSON válido."
                                ),
                            )
                            continue
                        raise LyricsComposerUnavailableError(
                            f"{pid} devolvió texto fuera de formato de canción"
                        )

                    # Verificar palabras obligatorias en el primer intento (sin reintentar en tier anónimo 45s)
                    missing_words = _missing_required_words(lyrics, req_words)
                    can_retry_quality = not (pid == "pollinations" and not provider.get("authenticated"))
                    if missing_words and attempt == 0 and can_retry_quality:
                        current_seed = secrets.randbelow(899_999) + 100_000
                        _, current_user_prompt = _build_composer_messages(
                            payload,
                            song_lang,
                            req_words,
                            strict_correction=(
                                f"Asegúrate de incluir de manera natural TODAS estas palabras obligatorias "
                                f"exactas en la letra: {', '.join(missing_words)}."
                            ),
                        )
                        continue

                    # Si excede el límite UdioAPI (5.000), condensar de manera coherente sin cortar versos
                    if len(lyrics) > UDIO_LYRICS_MAX_CHARS:
                        if attempt == 0 and can_retry_quality:
                            current_seed = secrets.randbelow(899_999) + 100_000
                            _, current_user_prompt = _build_composer_messages(
                                payload,
                                song_lang,
                                req_words,
                                strict_correction=(
                                    "La letra anterior superó el límite de UdioAPI. Compón una versión "
                                    "completa, coherente y más concisa (entre 1.200 y 2.600 caracteres) "
                                    "con todas sus secciones completas."
                                ),
                            )
                            continue
                        lyrics = _trim_to_stanza_limit(lyrics, UDIO_LYRICS_MAX_CHARS)

                    if keep_title and previous_title:
                        title = _sanitize_title(previous_title, song_lang)

                    return {
                        "title": title,
                        "lyrics": lyrics,
                        # Alias `prompt` mantenido únicamente por compatibilidad defensiva con clientes antiguos
                        "prompt": lyrics,
                        "char_count": len(lyrics),
                        "max_chars": UDIO_LYRICS_MAX_CHARS,
                        "title_char_count": len(title),
                        "title_max_chars": UDIO_TITLE_MAX_CHARS,
                        "language": song_lang,
                        "required_words": req_words,
                        "missing_required_words": _missing_required_words(lyrics, req_words),
                        "variation": variation,
                        "provider": pid,
                        "provider_label": provider["label"],
                        "model": actual_model,
                        "zero_cost_provider": bool(provider.get("zero_cost", False)),
                        "zero_udio_credits": True,
                        "engine": f"generative_llm:{pid}",
                        "engine_label": f"IA Generativa • {provider['label']} ({actual_model}) • 0 créditos UdioAPI",
                    }
                except LyricsComposerRateLimitError as rl_err:
                    rate_limit_hit = rl_err
                    errors_seen.append(f"{pid}: límite temporal ({rl_err.retry_after_sec}s)")
                    break
                except (httpx.TimeoutException, httpx.NetworkError) as net_err:
                    errors_seen.append(f"{pid}: tiempo de espera/red ({type(net_err).__name__})")
                    if attempt == 0:
                        await asyncio.sleep(1.0)
                        continue
                    break
                except LyricsComposerUnavailableError as prov_err:
                    errors_seen.append(f"{pid}: {prov_err}")
                    if attempt == 0 and ("502" in str(prov_err) or "503" in str(prov_err)):
                        await asyncio.sleep(1.5)
                        continue
                    break
                except Exception as exc:
                    errors_seen.append(f"{pid}: {type(exc).__name__}")
                    break

    if rate_limit_hit is not None and not any("HTTP 5" in e or "red" in e for e in errors_seen):
        raise LyricsComposerRateLimitError(
            f"El modo gratuito sin clave permite 1 composición cada {rate_limit_hit.retry_after_sec} segundos. "
            f"Esperá {rate_limit_hit.retry_after_sec}s para regenerar, o configurá una API Key gratuita "
            "(GEMINI_API_KEY o GROQ_API_KEY) en Render para generación inmediata.",
            retry_after_sec=rate_limit_hit.retry_after_sec,
        )

    raise LyricsComposerUnavailableError(
        "El servicio de composición con IA generativa no está disponible temporalmente. "
        "Reintentá en unos segundos (o configurá GEMINI_API_KEY / GROQ_API_KEY en Render para cuota dedicada). "
        f"Detalle: {'; '.join(errors_seen[:3]) if errors_seen else 'sin respuesta del proveedor'}"
    )
