# -*- coding: utf-8 -*-
"""
RODRIX MUSIC STUDIO — RODRIX MULTI-ENGINE ARCHITECTURE
======================================================
Arquitectura modular y extensible de generación musical multimotor.

Principios de diseño:
- Preserva 100% intacto el motor por defecto actual (UdioAPI Pro v2 / Suno V6 `chirp-v6`)
  para no alterar costos ni comportamiento sin acción explícita del usuario.
- Cada proveedor cuenta con un adaptador independiente con verificación estricta de
  credenciales, matriz de compatibilidad de 15 parámetros, tarifas documentadas y
  clasificación honesta de formatos y procedencia sonora para Rodrix Hi-Fi.
- Nunca expone claves API al frontend, nunca simula motores como operativos cuando
  faltan credenciales y nunca hace fallback silencioso a un motor más costoso.
"""

from __future__ import annotations

import asyncio
import base64
import datetime
import hashlib
import logging
import os
import time
import uuid
from abc import ABC, abstractmethod
from typing import Any, Callable, Dict, List, Optional, Tuple

import httpx

logger = logging.getLogger("rodrix.multi_engine")

DEFAULT_ENGINE_ID = "udio_suno_v6"

# Estados estandarizados de disponibilidad
STATUS_AVAILABLE = "available"
STATUS_REQUIRES_API_KEY = "requires_api_key"
STATUS_REQUIRES_CONFIG = "requires_configuration"
STATUS_UNAVAILABLE = "unavailable"
STATUS_TEMP_OFFLINE = "temporarily_offline"

STATUS_LABELS_ES = {
    STATUS_AVAILABLE: "Disponible",
    STATUS_REQUIRES_API_KEY: "Requiere API Key",
    STATUS_REQUIRES_CONFIG: "Requiere configuración",
    STATUS_UNAVAILABLE: "No disponible",
    STATUS_TEMP_OFFLINE: "Temporalmente fuera de servicio",
}

SUBJECTIVE_RATING_CRITERIA = (
    ("realismo_vocal", "Realismo vocal"),
    ("pronunciacion", "Pronunciación"),
    ("armonias", "Armonías"),
    ("realismo_instrumental", "Realismo instrumental"),
    ("fidelidad_estilo", "Fidelidad al estilo"),
    ("calidad_mezcla", "Calidad de mezcla"),
    ("creatividad", "Creatividad"),
    ("resultado_general", "Resultado general"),
)

# Caché en memoria (30s) para consultas de saldo de solo lectura (0 créditos consumidos)
_BALANCE_CACHE: Dict[str, Tuple[float, Dict[str, Any]]] = {}
_BALANCE_TTL_SEC = 30.0


def _now_iso() -> str:
    return datetime.datetime.now(datetime.timezone.utc).isoformat()


def _udio_compat_matrix(
    *,
    audio_reference: bool = True,
    instrumental: bool = True,
    extend_song: bool = True,
    duration_target: bool = True,
    lyrics_required: bool = False,
    lyrics_max_chars: int = 5000,
    style_max_chars: int = 1000,
    result_count: int = 2,
    notes_override: Optional[Dict[str, str]] = None,
) -> Dict[str, Dict[str, Any]]:
    matrix = {
        "prompt_lyrics": {
            "supported": True,
            "mode": "required" if lyrics_required else "native",
            "max_chars": lyrics_max_chars,
            "note": (
                f"Obligatorio (10 a {lyrics_max_chars} caracteres)."
                if lyrics_required
                else f"Admite letra personalizada hasta {lyrics_max_chars} caracteres."
            ),
        },
        "prompt_style": {
            "supported": True,
            "mode": "native",
            "max_chars": style_max_chars,
            "note": f"Estilo musical descriptivo hasta {style_max_chars} caracteres.",
        },
        "title": {
            "supported": True,
            "mode": "native",
            "max_chars": 80,
            "note": "Título de la obra (hasta 80 caracteres en proveedor; 100 en biblioteca).",
        },
        "bpm": {
            "supported": True,
            "mode": "descriptive_only",
            "note": "Se envía como instrucción descriptiva en el estilo; no garantiza BPM exacto al milisegundo.",
        },
        "key": {
            "supported": True,
            "mode": "descriptive_only",
            "note": "Instrucción descriptiva de tonalidad; el modelo puede variar la afinación final.",
        },
        "chord_progression": {
            "supported": True,
            "mode": "descriptive_only",
            "note": "Guía armónica descriptiva vía STYLE FINAL; no ejecuta secuenciador MIDI exacto.",
        },
        "virtual_studio": {
            "supported": True,
            "mode": "via_style_prompt",
            "note": "Los 45 perfiles de Estudio Virtual se inyectan como directrices tímbricas en STYLE FINAL.",
        },
        "chord_assistant": {
            "supported": True,
            "mode": "via_style_prompt",
            "note": "Integrado mediante limpieza de acordes en letra e inyección armónica descriptiva.",
        },
        "style_final": {
            "supported": True,
            "mode": "native",
            "note": "Sincronizado íntegramente con el pipeline de compactación prioritaria.",
        },
        "audio_reference": {
            "supported": audio_reference,
            "mode": "native" if audio_reference else "unsupported",
            "note": (
                "Compatible con Upload & Cover (MP3/WAV/M4A hasta 8 minutos)."
                if audio_reference
                else "No admitido por este motor; quitá el audio de referencia antes de generar."
            ),
        },
        "instrumental": {
            "supported": instrumental,
            "mode": "native" if instrumental else "unsupported",
            "note": (
                "Soporta generación 100% instrumental mediante make_instrumental."
                if instrumental
                else "Este motor exige letra de 10 a 3.000 caracteres y no admite modo instrumental puro sin letra."
            ),
        },
        "extend_song": {
            "supported": extend_song,
            "mode": "native" if extend_song else "unsupported",
            "note": (
                "Admite extensión de pistas mediante /api/v2/extend."
                if extend_song
                else "Extensión nativa no disponible en este motor."
            ),
        },
        "mastering": {
            "supported": True,
            "mode": "post_download_hifi",
            "note": "Compatible con Masterización profesional y Rodrix Hi-Fi tras la descarga.",
        },
        "duration": {
            "supported": duration_target,
            "mode": "target_range" if duration_target else "model_determined",
            "min_sec": 10 if duration_target else None,
            "max_sec": 360 if duration_target else None,
            "note": (
                "Duración objetivo opcional entre 10 s y 360 s (orientativa según la letra)."
                if duration_target
                else "Duración determinada automáticamente por el motor según la letra."
            ),
        },
        "result_count": {
            "supported": True,
            "mode": "fixed",
            "count": result_count,
            "note": f"Devuelve {result_count} {'canciones' if result_count != 1 else 'canción'} por solicitud.",
        },
    }
    if notes_override:
        for k, note in notes_override.items():
            if k in matrix:
                matrix[k]["note"] = note
    return matrix


# ==============================================================================
# CATÁLOGO CENTRALIZADO Y VERIFICADO DE MOTORES (RODRIX MULTI-ENGINE)
# ==============================================================================

ENGINE_CATALOG: List[Dict[str, Any]] = [
    {
        "engine_id": "udio_suno_v6",
        "is_default": True,
        "commercial_name": "Suno V6",
        "short_label": "Suno V6 (Motor actual)",
        "badge_tag": "Motor actual · Por defecto",
        "version": "chirp-v6",
        "provider_id": "udioapi_pro",
        "provider_name": "UdioAPI Pro v2",
        "model_id": "chirp-v6",
        "icon": "ph-sparkle",
        "accent_color": "#818CF8",
        "required_env_vars": ["UDIO_API_KEY"],
        "requires_extra_config": False,
        "description": (
            "Motor principal activo por defecto en RODRIX MUSIC STUDIO mediante UdioAPI Pro v2. "
            "Equilibrio contrastado entre realismo vocal, arreglos completos y compatibilidad integral "
            "con letras personalizadas en español, coro congregacional y Upload & Cover."
        ),
        "excels_at": [
            "Realismo vocal y expresividad en voz solista o coro",
            "Armonías vocales y coros gospel / congregacionales",
            "Arreglos instrumentales completos y coherencia de canción",
            "Modo Custom con letra extensa (hasta 5.000 caracteres) y Upload & Cover",
        ],
        "suggested_genres": ["Gospel", "Worship", "Rock clásico", "Pop", "Soul", "Baladas", "Alabanza"],
        "vocal_quality": "Alta expresividad vocal; admite preferencia masculina, femenina o aleatoria",
        "instrumental_traits": "Banda completa, teclados, guitarras, cuerdas y batería acústica/electrónica",
        "composition_capabilities": "Canciones completas con secciones [Verse], [Chorus], [Bridge], instrumental y audio de referencia",
        "audio_formats": ["MP3 (nativo del feed)", "WAV opcional vía /api/v2/wav/generate (costo adicional)"],
        "native_format": "mp3",
        "supports_direct_wav": False,
        "supports_provider_wav_addon": True,
        "max_duration_sec": 360,
        "duration_label": "Hasta ~6 min (objetivo 10–360 s en Custom Mode)",
        "supports_custom_lyrics": True,
        "supports_audio_reference": True,
        "supports_instrumental": True,
        "results_per_request": 2,
        "pricing": {
            "billing_unit": "request",
            "credits_per_request": 12,
            "credits_per_song": 6.0,
            "usd_per_request_min": 0.08,
            "usd_per_request_max": 0.12,
            "usd_per_song_min": 0.04,
            "usd_per_song_max": 0.06,
            "usd_note": "Basado en planes oficiales UdioAPI Pro ($10/1.200 cr a $50/7.500 cr).",
            "wav_addon_note": "Conversión WAV posterior vía /api/v2/wav/generate consume créditos adicionales de UdioAPI (tarifa no desglosada en /pricing; clasificado como 'WAV entregado por el proveedor').",
            "supports_balance_query": True,
            "source_doc": "https://udioapi.pro/docs/v2-generate",
        },
        "compatibility": _udio_compat_matrix(
            audio_reference=True,
            instrumental=True,
            extend_song=True,
            duration_target=True,
            lyrics_required=False,
            lyrics_max_chars=5000,
            style_max_chars=1000,
            result_count=2,
        ),
    },
    {
        "engine_id": "udio_suno_v6_mini",
        "is_default": False,
        "commercial_name": "Suno V6 Mini",
        "short_label": "Suno V6 Mini (Económico)",
        "badge_tag": "10 cr · Rápido",
        "version": "chirp-v6-mini",
        "provider_id": "udioapi_pro",
        "provider_name": "UdioAPI Pro v2",
        "model_id": "chirp-v6-mini",
        "icon": "ph-lightning",
        "accent_color": "#34D399",
        "required_env_vars": ["UDIO_API_KEY"],
        "requires_extra_config": False,
        "description": (
            "Variante liviana y más económica de la familia V6 en UdioAPI Pro v2. "
            "Ideal para prototipado ágil, borradores de arreglos y pruebas iterativas de estilos "
            "manteniendo el mismo contrato de letra personalizada y 2 versiones por solicitud."
        ),
        "excels_at": [
            "Generación de borradores rápidos con menor consumo de créditos (10 cr)",
            "Pruebas comparativas de estilos y estructuras musicales",
            "Experimentación de menor costo manteniendo 2 canciones por solicitud",
            "Composición completa compatible con Upload & Cover",
        ],
        "suggested_genres": ["Pop", "Acústico", "Demos Worship", "Folk", "Indie", "Maquetas"],
        "vocal_quality": "Clara y funcional para maquetas y producción ligera",
        "instrumental_traits": "Arreglos directos con respuesta ágil y menor densidad tímbrica que V6",
        "composition_capabilities": "Canciones completas, modo instrumental y audio de referencia hasta 8 min",
        "audio_formats": ["MP3 (nativo del feed)", "WAV opcional vía /api/v2/wav/generate (costo adicional)"],
        "native_format": "mp3",
        "supports_direct_wav": False,
        "supports_provider_wav_addon": True,
        "max_duration_sec": 360,
        "duration_label": "Hasta ~6 min (objetivo 10–360 s en Custom Mode)",
        "supports_custom_lyrics": True,
        "supports_audio_reference": True,
        "supports_instrumental": True,
        "results_per_request": 2,
        "pricing": {
            "billing_unit": "request",
            "credits_per_request": 10,
            "credits_per_song": 5.0,
            "usd_per_request_min": 0.067,
            "usd_per_request_max": 0.10,
            "usd_per_song_min": 0.033,
            "usd_per_song_max": 0.05,
            "usd_note": "10 créditos por solicitud (2 canciones = 5 cr/canción) en planes oficiales UdioAPI Pro.",
            "wav_addon_note": "WAV posterior opcional vía /api/v2/wav/generate consume créditos adicionales.",
            "supports_balance_query": True,
            "source_doc": "https://udioapi.pro/docs/v2-generate",
        },
        "compatibility": _udio_compat_matrix(
            audio_reference=True,
            instrumental=True,
            extend_song=True,
            duration_target=True,
            lyrics_required=False,
            lyrics_max_chars=5000,
            style_max_chars=1000,
            result_count=2,
        ),
    },
    {
        "engine_id": "udio_suno_v6_wild",
        "is_default": False,
        "commercial_name": "Suno V6 Wild",
        "short_label": "Suno V6 Wild (Creativo)",
        "badge_tag": "12 cr · Experimental",
        "version": "chirp-v6-wild",
        "provider_id": "udioapi_pro",
        "provider_name": "UdioAPI Pro v2",
        "model_id": "chirp-v6-wild",
        "icon": "ph-flame",
        "accent_color": "#F59E0B",
        "required_env_vars": ["UDIO_API_KEY"],
        "requires_extra_config": False,
        "description": (
            "Variante creativa/experimental de la serie chirp-v6 en UdioAPI Pro v2, orientada a "
            "fusiones de géneros, arreglos menos predecibles y combinaciones instrumentales originales."
        ),
        "excels_at": [
            "Fusión de géneros y texturas sonoras híbridas",
            "Arreglos poco convencionales con mayor libertad creativa",
            "Experimentación tímbrica y dinámicas inesperadas",
            "Misma tarifa que Suno V6 (12 créditos = 2 canciones)",
        ],
        "suggested_genres": ["Fusión", "Rock progresivo", "Electrónica orgánica", "Cinemático", "Indie experimental"],
        "vocal_quality": "Expresiva con mayor variabilidad interpretativa",
        "instrumental_traits": "Combinaciones instrumentales menos rígidas y contrastes dinámicos amplios",
        "composition_capabilities": "Canciones completas, modo instrumental y Upload & Cover con mayor libertad",
        "audio_formats": ["MP3 (nativo del feed)", "WAV opcional vía /api/v2/wav/generate (costo adicional)"],
        "native_format": "mp3",
        "supports_direct_wav": False,
        "supports_provider_wav_addon": True,
        "max_duration_sec": 360,
        "duration_label": "Hasta ~6 min (objetivo 10–360 s en Custom Mode)",
        "supports_custom_lyrics": True,
        "supports_audio_reference": True,
        "supports_instrumental": True,
        "results_per_request": 2,
        "pricing": {
            "billing_unit": "request",
            "credits_per_request": 12,
            "credits_per_song": 6.0,
            "usd_per_request_min": 0.08,
            "usd_per_request_max": 0.12,
            "usd_per_song_min": 0.04,
            "usd_per_song_max": 0.06,
            "usd_note": "12 créditos por solicitud (2 canciones = 6 cr/canción) con la misma API Key UdioAPI.",
            "wav_addon_note": "WAV posterior opcional vía /api/v2/wav/generate consume créditos adicionales.",
            "supports_balance_query": True,
            "source_doc": "https://udioapi.pro/docs/v2-generate",
        },
        "compatibility": _udio_compat_matrix(
            audio_reference=True,
            instrumental=True,
            extend_song=True,
            duration_target=True,
            lyrics_required=False,
            lyrics_max_chars=5000,
            style_max_chars=1000,
            result_count=2,
        ),
    },
    {
        "engine_id": "udio_minimax_music",
        "is_default": False,
        "commercial_name": "MiniMax Music 2.5",
        "short_label": "MiniMax Music 2.5 (vía UdioAPI)",
        "badge_tag": "30 cr · MP3 256 kbps",
        "version": "minimax-music-2.5",
        "provider_id": "udioapi_pro",
        "provider_name": "UdioAPI Pro v2 (MiniMax)",
        "model_id": "minimax-music-2.5",
        "icon": "ph-waveform",
        "accent_color": "#38BDF8",
        "required_env_vars": ["UDIO_API_KEY"],
        "requires_extra_config": False,
        "description": (
            "Motor MiniMax Music 2.5 integrado oficialmente bajo la misma cuenta UdioAPI Pro v2 "
            "(/api/v2/minimax/generate). Entrega audio MP3 configurable hasta 256 kbps / 44.1 kHz "
            "y exige letra entre 10 y 3.000 caracteres."
        ),
        "excels_at": [
            "Disponible con tu misma clave UDIO_API_KEY sin nuevas suscripciones",
            "Control directo de bitrate (256 kbps) y frecuencia de muestreo (44.1 kHz)",
            "Producciones vocales orquestales y pop moderno con letra estructurada",
            "Alternativa de arquitectura distinta para comparar contra la familia chirp-v6",
        ],
        "suggested_genres": ["Pop orquestal", "Balada cinematográfica", "R&B", "Soundtrack vocal", "Worship moderno"],
        "vocal_quality": "Voz enfocada en fraseo melódico limpio (requiere letra obligatoria)",
        "instrumental_traits": "Mezcla pulida de estudio; admite prompts descriptivos detallados",
        "composition_capabilities": "Texto + letra obligatoria (10–3.000 chars); sin audio de referencia ni modo instrumental puro",
        "audio_formats": ["MP3 hasta 256 kbps / 44.1 kHz"],
        "native_format": "mp3",
        "supports_direct_wav": False,
        "supports_provider_wav_addon": False,
        "max_duration_sec": 240,
        "duration_label": "Determinada por la estructura de la letra (~2–4 min)",
        "supports_custom_lyrics": True,
        "supports_audio_reference": False,
        "supports_instrumental": False,
        "results_per_request": 1,
        "pricing": {
            "billing_unit": "request",
            "credits_per_request": 30,
            "credits_per_song": 30.0,
            "usd_per_request_min": 0.20,
            "usd_per_request_max": 0.30,
            "usd_per_song_min": 0.20,
            "usd_per_song_max": 0.30,
            "usd_note": "Tarifa oficial verificada en udioapi.pro/docs/v2-minimax-generate: 30 créditos por solicitud (1 canción).",
            "wav_addon_note": "No cuenta con conversión WAV directa en el endpoint MiniMax; se entrega en MP3 256 kbps.",
            "supports_balance_query": True,
            "source_doc": "https://udioapi.pro/docs/v2-minimax-generate",
        },
        "compatibility": _udio_compat_matrix(
            audio_reference=False,
            instrumental=False,
            extend_song=False,
            duration_target=False,
            lyrics_required=True,
            lyrics_max_chars=3000,
            style_max_chars=1000,
            result_count=1,
        ),
    },
    {
        "engine_id": "google_lyria_3_pro",
        "is_default": False,
        "commercial_name": "Google Lyria 3 Pro",
        "short_label": "Google Lyria 3 Pro (Gemini API)",
        "badge_tag": "Gemini API · $0.08/canción",
        "version": "lyria-3-pro-preview",
        "provider_id": "google_gemini",
        "provider_name": "Google Gemini API",
        "model_id": "lyria-3-pro-preview",
        "icon": "ph-planet",
        "accent_color": "#60A5FA",
        "required_env_vars": ["GEMINI_API_KEY"],
        "requires_extra_config": False,
        "description": (
            "Modelo generativo musical de Google accesible mediante Gemini API (lyria-3-pro-preview). "
            "Diseñado para interpretar prompts detallados de estilo y estructura, generando canciones "
            "completas de hasta ~3 minutos en MP3 estéreo con marca de procedencia SynthID."
        ),
        "excels_at": [
            "Interpretación de instrucciones musicales detalladas y descriptivas",
            "Coherencia estructural (intro, verso, estribillo, puente) hasta ~3 minutos",
            "Soporte para voz y letra integradas en el prompt o modo instrumental",
            "Integración directa mediante variable de entorno GEMINI_API_KEY",
        ],
        "suggested_genres": ["Indie Pop", "Cinemático", "Acústico", "Orquestal", "Ambient", "Baladas"],
        "vocal_quality": "Generación vocal integrada según instrucciones (sujeta a evaluación directa en tu cuenta)",
        "instrumental_traits": "Arreglos coherentes con marca de agua SynthID embebida por Google",
        "composition_capabilities": "Canciones completas hasta ~3 min desde prompt + letra; sin Upload & Cover",
        "audio_formats": ["MP3 estéreo (44.1 kHz, SynthID)"],
        "native_format": "mp3",
        "supports_direct_wav": False,
        "supports_provider_wav_addon": False,
        "max_duration_sec": 184,
        "duration_label": "Hasta ~3 minutos (184 s)",
        "supports_custom_lyrics": True,
        "supports_audio_reference": False,
        "supports_instrumental": True,
        "results_per_request": 1,
        "pricing": {
            "billing_unit": "request",
            "credits_per_request": None,
            "credits_per_song": None,
            "usd_per_request_min": 0.08,
            "usd_per_request_max": 0.08,
            "usd_per_song_min": 0.08,
            "usd_per_song_max": 0.08,
            "usd_note": "Tarifa oficial documentada Gemini API (preview pago): ~$0.08 USD por canción (1 resultado).",
            "wav_addon_note": "Lyria 3 Pro entrega MP3 estéreo; para WAV 48 kHz nativo instrumental usar Google Lyria 2.",
            "supports_balance_query": False,
            "source_doc": "https://ai.google.dev/",
        },
        "compatibility": _udio_compat_matrix(
            audio_reference=False,
            instrumental=True,
            extend_song=False,
            duration_target=False,
            lyrics_required=False,
            lyrics_max_chars=3000,
            style_max_chars=1000,
            result_count=1,
            notes_override={
                "prompt_lyrics": "Se incorpora junto con el estilo en el prompt estructurado para Lyria 3 Pro.",
            },
        ),
    },
    {
        "engine_id": "google_lyria_2",
        "is_default": False,
        "commercial_name": "Google Lyria 2 (WAV Instrumental)",
        "short_label": "Google Lyria 2 (Vertex AI WAV 48kHz)",
        "badge_tag": "Vertex AI · WAV 48 kHz",
        "version": "lyria-002",
        "provider_id": "google_vertex",
        "provider_name": "Google Cloud Vertex AI",
        "model_id": "lyria-002",
        "icon": "ph-waves",
        "accent_color": "#2DD4BF",
        "required_env_vars": ["GOOGLE_CLOUD_PROJECT", "VERTEX_AI_ACCESS_TOKEN"],
        "requires_extra_config": True,
        "description": (
            "Modelo GA de Google en Vertex AI especializado en pasajes instrumentales en formato "
            "WAV 48 kHz nativo (~32,8 s por clip) con soporte explícito de negative_prompt."
        ),
        "excels_at": [
            "Entrega nativa en audio/wav 48 kHz sin compresión lossy previa",
            "Pistas instrumentales, fondos de oración y texturas cinematográficas",
            "Soporte de exclusiones mediante negative_prompt",
            "Trazabilidad verificable como WAV nativo en Rodrix Hi-Fi",
        ],
        "suggested_genres": ["Instrumental", "Ambient", "Piano de oración", "Orquestal", "Bandasonora"],
        "vocal_quality": "No genera voz cantada ni admite letras (exclusivamente instrumental)",
        "instrumental_traits": "Alta limpieza instrumental en WAV 48 kHz (~32,8 segundos por clip)",
        "composition_capabilities": "Clips instrumentales ~32,8 s en inglés (en-us) con negative_prompt",
        "audio_formats": ["WAV PCM 48 kHz nativo"],
        "native_format": "wav",
        "supports_direct_wav": True,
        "supports_provider_wav_addon": False,
        "max_duration_sec": 33,
        "duration_label": "~32,8 segundos por clip (instrumental)",
        "supports_custom_lyrics": False,
        "supports_audio_reference": False,
        "supports_instrumental": True,
        "results_per_request": 1,
        "pricing": {
            "billing_unit": "clip_30s",
            "credits_per_request": None,
            "credits_per_song": None,
            "usd_per_request_min": 0.06,
            "usd_per_request_max": 0.06,
            "usd_per_song_min": 0.06,
            "usd_per_song_max": 0.06,
            "usd_note": "Tarifa oficial Vertex AI: $0.06 USD por cada 30 segundos generados (WAV 48 kHz).",
            "wav_addon_note": "WAV 48 kHz incluido de fábrica sin recargo adicional.",
            "supports_balance_query": False,
            "source_doc": "https://cloud.google.com/vertex-ai/generative-ai/docs/music/generate-music",
        },
        "compatibility": {
            **_udio_compat_matrix(
                audio_reference=False,
                instrumental=True,
                extend_song=False,
                duration_target=False,
                lyrics_required=False,
                lyrics_max_chars=0,
                style_max_chars=1000,
                result_count=1,
            ),
            "prompt_lyrics": {
                "supported": False,
                "mode": "unsupported",
                "max_chars": 0,
                "note": "Lyria 2 (lyria-002) es 100% instrumental y no canta letras personalizadas.",
            },
            "instrumental": {
                "supported": True,
                "mode": "forced_only",
                "note": "Solo genera música instrumental (~32,8 s en WAV 48 kHz).",
            },
        },
    },
    {
        "engine_id": "elevenlabs_music",
        "is_default": False,
        "commercial_name": "Eleven Music",
        "short_label": "Eleven Music (ElevenLabs)",
        "badge_tag": "PCM 44.1kHz · $0.15/min",
        "version": "music_v1",
        "provider_id": "elevenlabs",
        "provider_name": "ElevenLabs API",
        "model_id": "music_v1",
        "icon": "ph-sliders-horizontal",
        "accent_color": "#A78BFA",
        "required_env_vars": ["ELEVENLABS_API_KEY"],
        "requires_extra_config": False,
        "description": (
            "API musical oficial de ElevenLabs (POST /v1/music). Destaca por su control preciso de "
            "duración, soporte multilingüe y opción de salida PCM 44.1 kHz (en planes Pro o superiores) "
            "para integrarse directamente con Rodrix Hi-Fi."
        ),
        "excels_at": [
            "Formatos PCM 44.1 kHz (plan Pro+) o MP3 44.1 kHz 192 kbps (plan Creator+)",
            "Control explícito de duración objetivo (music_length_ms) y modo instrumental",
            "Producción multilingüe y planes de composición estructurados",
            "Consulta de cuota de créditos en tiempo real vía /v1/user/subscription",
        ],
        "suggested_genres": ["Pop", "Soul", "Acústico", "Worship", "Electrónica", "Cinemático"],
        "vocal_quality": "Alta definición vocal y pronunciación multilingüe (requiere plan pago para derechos comerciales)",
        "instrumental_traits": "Separación limpia y salida PCM opcional sin recompresión MP3 en plan Pro+",
        "composition_capabilities": "Texto/letra, modo instrumental y duración controlada en ms; sin audio de referencia",
        "audio_formats": ["MP3 44.1 kHz (128–192 kbps)", "PCM 44.1 kHz WAV (requiere plan Pro+ en ElevenLabs)"],
        "native_format": "mp3",
        "supports_direct_wav": True,
        "supports_provider_wav_addon": False,
        "max_duration_sec": 300,
        "duration_label": "Configurable (10 s a 300 s vía music_length_ms)",
        "supports_custom_lyrics": True,
        "supports_audio_reference": False,
        "supports_instrumental": True,
        "results_per_request": 1,
        "pricing": {
            "billing_unit": "minute",
            "credits_per_request": 2700,
            "credits_per_song": 2700.0,
            "credits_per_minute": 900,
            "usd_per_minute": 0.15,
            "usd_per_request_min": 0.15,
            "usd_per_request_max": 0.45,
            "usd_per_song_min": 0.15,
            "usd_per_song_max": 0.45,
            "usd_note": "~900 créditos/min (~$0.15 USD/min; ~2.700 cr / ~$0.45 USD para una pista de 3 min).",
            "wav_addon_note": "Salida PCM 44.1 kHz (WAV) disponible sin cargo por archivo adicional, sujeta a suscripción Pro o superior en ElevenLabs.",
            "supports_balance_query": True,
            "source_doc": "https://elevenlabs.io/docs/api-reference/music",
        },
        "compatibility": _udio_compat_matrix(
            audio_reference=False,
            instrumental=True,
            extend_song=False,
            duration_target=True,
            lyrics_required=False,
            lyrics_max_chars=4000,
            style_max_chars=1000,
            result_count=1,
            notes_override={
                "duration": "Duración configurable mediante music_length_ms (por defecto 120–180 s).",
            },
        ),
    },
    {
        "engine_id": "mureka_o2",
        "is_default": False,
        "commercial_name": "Mureka O2",
        "short_label": "Mureka O2 (MusiCoT)",
        "badge_tag": "Mureka API · ~$0.06/req",
        "version": "mureka-o2",
        "provider_id": "mureka",
        "provider_name": "Mureka API",
        "model_id": "mureka-o2",
        "icon": "ph-music-notes-plus",
        "accent_color": "#EC4899",
        "required_env_vars": ["MUREKA_API_KEY"],
        "requires_extra_config": False,
        "description": (
            "Modelo Mureka O2 con planificación estructural MusiCoT vía api.mureka.ai. "
            "Orientado al desarrollo melódico, arreglos progresivos y generación de 2 variantes "
            "por solicitud desde letra y prompt de estilo."
        ),
        "excels_at": [
            "Planificación de estructura musical (MusiCoT: verso, estribillo, puente)",
            "Desarrollo melódico y armonías progresivas",
            "2 variantes de canción por solicitud (~$0.06 USD total / ~$0.03 por pista)",
            "Compatible con letra personalizada (hasta 3.000 chars) y modo instrumental",
        ],
        "suggested_genres": ["Pop", "R&B", "Baladas", "Rock melódico", "Acoustic", "Worship"],
        "vocal_quality": "Voz cantada melódica multilingüe",
        "instrumental_traits": "Arreglos estructurados con transiciones claras entre secciones",
        "composition_capabilities": "Letra personalizada + estilo, modo instrumental y extensión/stems en plataforma Mureka",
        "audio_formats": ["MP3 (salida estándar de generación)", "WAV disponible en exportación de stems Mureka"],
        "native_format": "mp3",
        "supports_direct_wav": False,
        "supports_provider_wav_addon": False,
        "max_duration_sec": 240,
        "duration_label": "Canciones completas (~2–4 min)",
        "supports_custom_lyrics": True,
        "supports_audio_reference": False,
        "supports_instrumental": True,
        "results_per_request": 2,
        "pricing": {
            "billing_unit": "request",
            "credits_per_request": 6,
            "credits_per_song": 3.0,
            "usd_per_request_min": 0.06,
            "usd_per_request_max": 0.06,
            "usd_per_song_min": 0.03,
            "usd_per_song_max": 0.03,
            "usd_note": "Referencia documentada: ~6 créditos (~$0.06 USD) por solicitud (2 canciones = ~$0.03/pista).",
            "wav_addon_note": "La generación estándar entrega MP3; WAV está reservado a endpoints de stems separados en Mureka.",
            "supports_balance_query": False,
            "source_doc": "https://platform.mureka.ai/docs",
        },
        "compatibility": _udio_compat_matrix(
            audio_reference=False,
            instrumental=True,
            extend_song=True,
            duration_target=False,
            lyrics_required=False,
            lyrics_max_chars=3000,
            style_max_chars=1000,
            result_count=2,
        ),
    },
]

ENGINE_BY_ID: Dict[str, Dict[str, Any]] = {e["engine_id"]: e for e in ENGINE_CATALOG}

# Mapeo legacy de nombres de modelo `chirp-*` a `engine_id`
MODEL_TO_ENGINE_MAP: Dict[str, str] = {
    "chirp-v6": "udio_suno_v6",
    "chirp-v5": "udio_suno_v6",
    "chirp-v5-5": "udio_suno_v6",
    "chirp-v6-mini": "udio_suno_v6_mini",
    "chirp-v4-5": "udio_suno_v6_mini",
    "chirp-v4-5-plus": "udio_suno_v6_mini",
    "chirp-v4-5-all": "udio_suno_v6_mini",
    "chirp-v4": "udio_suno_v6_mini",
    "chirp-v4-0": "udio_suno_v6_mini",
    "chirp-v3-5": "udio_suno_v6_mini",
    "chirp-v6-wild": "udio_suno_v6_wild",
    "minimax-music-2.5": "udio_minimax_music",
    "lyria-3-pro-preview": "google_lyria_3_pro",
    "lyria-002": "google_lyria_2",
    "music_v1": "elevenlabs_music",
    "mureka-o2": "mureka_o2",
}


def resolve_engine_id(engine_id: Optional[str] = None, model: Optional[str] = None) -> str:
    """Resuelve el engine_id solicitado preservando compatibilidad total con model legacy (`chirp-*`)."""
    raw_eid = (engine_id or "").strip().lower()
    if raw_eid in ENGINE_BY_ID:
        return raw_eid
    raw_m = (model or "").strip().lower()
    if raw_m in MODEL_TO_ENGINE_MAP:
        return MODEL_TO_ENGINE_MAP[raw_m]
    return DEFAULT_ENGINE_ID


def get_engine_spec(engine_id: Optional[str] = None, model: Optional[str] = None) -> Dict[str, Any]:
    eid = resolve_engine_id(engine_id, model)
    return dict(ENGINE_BY_ID[eid])


def evaluate_engine_availability(spec: Dict[str, Any]) -> Dict[str, Any]:
    """
    Evalúa en vivo el estado de disponibilidad de un motor sin exponer jamás valores de credenciales.
    """
    req_vars = list(spec.get("required_env_vars") or [])
    missing_vars = [v for v in req_vars if not os.environ.get(v, "").strip()]

    # Permitir deshabilitar temporalmente un motor vía variable de mantenimiento (p. ej. RODRIX_DISABLE_ENGINE_...)
    disable_flag = f"RODRIX_OFFLINE_{spec['engine_id'].upper()}"
    if os.environ.get(disable_flag, "").strip().lower() in ("1", "true", "yes"):
        return {
            "status": STATUS_TEMP_OFFLINE,
            "status_label": STATUS_LABELS_ES[STATUS_TEMP_OFFLINE],
            "can_generate": False,
            "missing_env_vars": missing_vars,
            "reason": "Motor marcado temporalmente fuera de servicio por mantenimiento.",
        }

    if not missing_vars:
        return {
            "status": STATUS_AVAILABLE,
            "status_label": STATUS_LABELS_ES[STATUS_AVAILABLE],
            "can_generate": True,
            "missing_env_vars": [],
            "reason": f"Operativo con credenciales configuradas en el servidor ({', '.join(req_vars)}).",
        }

    if spec.get("requires_extra_config") or len(req_vars) > 1:
        return {
            "status": STATUS_REQUIRES_CONFIG,
            "status_label": STATUS_LABELS_ES[STATUS_REQUIRES_CONFIG],
            "can_generate": False,
            "missing_env_vars": missing_vars,
            "reason": f"Requiere configurar variables de entorno en el servidor: {', '.join(missing_vars)}.",
        }

    return {
        "status": STATUS_REQUIRES_API_KEY,
        "status_label": STATUS_LABELS_ES[STATUS_REQUIRES_API_KEY],
        "can_generate": False,
        "missing_env_vars": missing_vars,
        "reason": f"Requiere configurar la variable de entorno {missing_vars[0]} en el servidor.",
    }


def list_all_engines_public() -> List[Dict[str, Any]]:
    """Devuelve el catálogo completo con estado real de disponibilidad y sin secretos."""
    result: List[Dict[str, Any]] = []
    for spec in ENGINE_CATALOG:
        avail = evaluate_engine_availability(spec)
        item = {
            **spec,
            "availability": avail,
            "status": avail["status"],
            "status_label": avail["status_label"],
            "can_generate": avail["can_generate"],
        }
        result.append(item)
    return result


def validate_generation_request(
    engine_id: str,
    *,
    is_instrumental: bool = False,
    is_auto_lyrics: bool = False,
    lyrics: str = "",
    style: str = "",
    has_audio_reference: bool = False,
    target_duration_sec: Optional[int] = None,
) -> Tuple[bool, List[str], List[str]]:
    """
    Valida compatibilidad y disponibilidad de un motor ANTES de consumir créditos o contactar APIs.
    Devuelve (ok, blocking_errors, non_blocking_warnings).
    """
    if engine_id not in ENGINE_BY_ID:
        return False, [f"Motor musical '{engine_id}' no reconocido."], []

    spec = ENGINE_BY_ID[engine_id]
    avail = evaluate_engine_availability(spec)
    errors: List[str] = []
    warnings: List[str] = []

    if not avail["can_generate"]:
        errors.append(
            f"El motor '{spec['commercial_name']}' no está operativo ({avail['status_label']}): {avail['reason']}"
        )
        return False, errors, warnings

    compat = spec.get("compatibility") or {}

    if has_audio_reference and not (compat.get("audio_reference") or {}).get("supported", False):
        errors.append(
            f"{spec['commercial_name']} no admite audio de referencia (Upload & Cover). "
            "Quitá el archivo de audio de referencia o elegí Suno V6 / V6 Mini / V6 Wild."
        )

    if is_instrumental and not (compat.get("instrumental") or {}).get("supported", False):
        errors.append(
            f"{spec['commercial_name']} no admite modo instrumental puro sin letra. "
            "Ingresá una letra (10–3.000 caracteres) o seleccioná un motor compatible con instrumental."
        )

    lyrics_meta = compat.get("prompt_lyrics") or {}
    clean_lyr = (lyrics or "").strip()

    if not lyrics_meta.get("supported", True) and not is_instrumental and clean_lyr and clean_lyr.lower() != "[instrumental]":
        errors.append(
            f"{spec['commercial_name']} es exclusivamente instrumental y no canta letras personalizadas. "
            "Marcá la casilla Instrumental o elegí un motor con soporte vocal."
        )

    if lyrics_meta.get("mode") == "required":
        if len(clean_lyr) < 10:
            errors.append(
                f"{spec['commercial_name']} exige una letra personalizada de al menos 10 caracteres (actual: {len(clean_lyr)})."
            )
        max_c = int(lyrics_meta.get("max_chars") or 3000)
        if len(clean_lyr) > max_c:
            errors.append(
                f"{spec['commercial_name']} admite hasta {max_c} caracteres de letra (actual: {len(clean_lyr)})."
            )
    elif clean_lyr and not is_instrumental and not is_auto_lyrics:
        max_c = int(lyrics_meta.get("max_chars") or 5000)
        if len(clean_lyr) > max_c:
            errors.append(
                f"La letra supera el límite de {max_c} caracteres para {spec['commercial_name']} ({len(clean_lyr)} caracteres)."
            )

    if target_duration_sec is not None and target_duration_sec > 0:
        dur_meta = compat.get("duration") or {}
        if not dur_meta.get("supported", False):
            warnings.append(
                f"{spec['commercial_name']} no acepta parámetro de duración objetivo; el motor determinará la duración."
            )
        else:
            min_s = int(dur_meta.get("min_sec") or 10)
            max_s = int(dur_meta.get("max_sec") or 360)
            if target_duration_sec < min_s or target_duration_sec > max_s:
                warnings.append(
                    f"La duración objetivo ({target_duration_sec} s) se ajustará al rango admitido ({min_s}–{max_s} s)."
                )

    return len(errors) == 0, errors, warnings


def estimate_generation_cost(
    engine_ids: List[str],
    *,
    duration_minutes: float = 3.0,
    include_wav: bool = False,
) -> Dict[str, Any]:
    """
    Calcula el desglose transparente de costo por solicitud y por canción para 1 o más motores.
    """
    items: List[Dict[str, Any]] = []
    total_udio_credits = 0
    total_usd_min = 0.0
    total_usd_max = 0.0
    total_songs = 0
    has_unpriced_wav = False

    for raw_eid in engine_ids:
        eid = resolve_engine_id(raw_eid)
        spec = ENGINE_BY_ID[eid]
        avail = evaluate_engine_availability(spec)
        pricing = spec.get("pricing") or {}
        results_n = int(spec.get("results_per_request") or 1)
        total_songs += results_n

        cr_req = pricing.get("credits_per_request")
        cr_song = pricing.get("credits_per_song")
        usd_min = pricing.get("usd_per_request_min")
        usd_max = pricing.get("usd_per_request_max")

        if pricing.get("billing_unit") == "minute":
            mins = max(0.5, min(5.0, float(duration_minutes or 3.0)))
            cr_req = int(round((pricing.get("credits_per_minute") or 900) * mins))
            cr_song = float(cr_req)
            u_min = round((pricing.get("usd_per_minute") or 0.15) * mins, 3)
            usd_min = u_min
            usd_max = u_min

        if spec["provider_id"] == "udioapi_pro" and isinstance(cr_req, (int, float)):
            total_udio_credits += int(cr_req)

        if isinstance(usd_min, (int, float)):
            total_usd_min += float(usd_min)
        if isinstance(usd_max, (int, float)):
            total_usd_max += float(usd_max)

        wav_note = pricing.get("wav_addon_note") or ""
        if include_wav and spec.get("supports_provider_wav_addon"):
            has_unpriced_wav = True

        items.append({
            "engine_id": eid,
            "commercial_name": spec["commercial_name"],
            "version": spec["version"],
            "provider_id": spec["provider_id"],
            "provider_name": spec["provider_name"],
            "model_id": spec["model_id"],
            "can_generate": avail["can_generate"],
            "status": avail["status"],
            "status_label": avail["status_label"],
            "results_per_request": results_n,
            "credits_per_request": cr_req,
            "credits_per_song": cr_song,
            "usd_per_request_min": round(float(usd_min), 4) if usd_min is not None else None,
            "usd_per_request_max": round(float(usd_max), 4) if usd_max is not None else None,
            "usd_per_song_min": round(float(usd_min) / results_n, 4) if usd_min is not None and results_n else None,
            "usd_per_song_max": round(float(usd_max) / results_n, 4) if usd_max is not None and results_n else None,
            "usd_note": pricing.get("usd_note", ""),
            "wav_addon_note": wav_note,
            "supports_direct_wav": bool(spec.get("supports_direct_wav")),
            "supports_provider_wav_addon": bool(spec.get("supports_provider_wav_addon")),
        })

    return {
        "engines": items,
        "engine_count": len(items),
        "total_expected_songs": total_songs,
        "total_udio_credits": total_udio_credits,
        "total_usd_min": round(total_usd_min, 3),
        "total_usd_max": round(total_usd_max, 3),
        "wav_addon_extra_note": (
            "Los WAV opcionales vía UdioAPI (/api/v2/wav/generate) conllevan créditos adicionales que se confirman por pista en Rodrix Hi-Fi."
            if has_unpriced_wav
            else ""
        ),
    }


async def query_provider_balances(*, force_refresh: bool = False) -> Dict[str, Any]:
    """
    Consulta saldo disponible en proveedores con endpoint oficial de solo lectura (0 créditos consumidos).
    Nunca expone API keys.
    """
    now = time.time()
    out: Dict[str, Any] = {}

    # 1. UdioAPI Pro v2 — GET https://udioapi.pro/api/v2/credits
    udio_key = os.environ.get("UDIO_API_KEY", "").strip()
    if udio_key:
        cached = _BALANCE_CACHE.get("udioapi_pro")
        if cached and not force_refresh and (now - cached[0]) < _BALANCE_TTL_SEC:
            out["udioapi_pro"] = cached[1]
        else:
            bal: Dict[str, Any] = {
                "provider_id": "udioapi_pro",
                "provider_name": "UdioAPI Pro v2",
                "supported": True,
                "configured": True,
                "ok": False,
                "credits": None,
                "used_credits": None,
                "checked_at": _now_iso(),
            }
            try:
                async with httpx.AsyncClient(timeout=10.0) as client:
                    r = await client.get(
                        "https://udioapi.pro/api/v2/credits",
                        headers={"Authorization": f"Bearer {udio_key}"},
                    )
                if r.status_code == 200:
                    j = r.json()
                    data = j.get("data") if isinstance(j.get("data"), dict) else j
                    bal["ok"] = True
                    bal["credits"] = data.get("credits")
                    bal["used_credits"] = data.get("used_credits")
                else:
                    bal["error"] = f"HTTP {r.status_code}"
            except Exception as e:
                bal["error"] = str(e)[:120]
            _BALANCE_CACHE["udioapi_pro"] = (now, bal)
            out["udioapi_pro"] = bal
    else:
        out["udioapi_pro"] = {
            "provider_id": "udioapi_pro",
            "provider_name": "UdioAPI Pro v2",
            "supported": True,
            "configured": False,
            "ok": False,
            "credits": None,
        }

    # 2. ElevenLabs — GET https://api.elevenlabs.io/v1/user/subscription
    el_key = os.environ.get("ELEVENLABS_API_KEY", "").strip()
    if el_key:
        cached = _BALANCE_CACHE.get("elevenlabs")
        if cached and not force_refresh and (now - cached[0]) < _BALANCE_TTL_SEC:
            out["elevenlabs"] = cached[1]
        else:
            bal_el: Dict[str, Any] = {
                "provider_id": "elevenlabs",
                "provider_name": "ElevenLabs API",
                "supported": True,
                "configured": True,
                "ok": False,
                "credits": None,
                "tier": None,
                "checked_at": _now_iso(),
            }
            try:
                async with httpx.AsyncClient(timeout=10.0) as client:
                    r = await client.get(
                        "https://api.elevenlabs.io/v1/user/subscription",
                        headers={"xi-api-key": el_key},
                    )
                if r.status_code == 200:
                    j = r.json()
                    limit = j.get("character_limit")
                    used = j.get("character_count")
                    bal_el["ok"] = True
                    bal_el["tier"] = j.get("tier")
                    if isinstance(limit, (int, float)) and isinstance(used, (int, float)):
                        bal_el["credits"] = max(0, int(limit - used))
                        bal_el["used_credits"] = int(used)
                else:
                    bal_el["error"] = f"HTTP {r.status_code}"
            except Exception as e:
                bal_el["error"] = str(e)[:120]
            _BALANCE_CACHE["elevenlabs"] = (now, bal_el)
            out["elevenlabs"] = bal_el
    else:
        out["elevenlabs"] = {
            "provider_id": "elevenlabs",
            "provider_name": "ElevenLabs API",
            "supported": True,
            "configured": False,
            "ok": False,
            "credits": None,
        }

    # Proveedores sin endpoint público de saldo
    for pid, pname, envk in [
        ("google_gemini", "Google Gemini API", "GEMINI_API_KEY"),
        ("google_vertex", "Google Cloud Vertex AI", "VERTEX_AI_ACCESS_TOKEN"),
        ("mureka", "Mureka API", "MUREKA_API_KEY"),
    ]:
        out[pid] = {
            "provider_id": pid,
            "provider_name": pname,
            "supported": False,
            "configured": bool(os.environ.get(envk, "").strip()),
            "ok": False,
            "credits": None,
            "note": "El proveedor gestiona facturación directa y no expone consulta de saldo por API.",
        }

    return out


# ==============================================================================
# ADAPTADORES INDEPENDIENTES POR PROVEEDOR (RODRIX MULTI-ENGINE)
# ==============================================================================

class ProviderAdapterError(Exception):
    def __init__(self, code: str, message: str, raw_details: Optional[Dict[str, Any]] = None):
        self.code = code
        self.message = message
        self.raw_details = raw_details or {}
        super().__init__(f"[{code}] {message}")


class BaseMultiEngineAdapter(ABC):
    provider_id: str = ""

    @abstractmethod
    async def generate(
        self,
        *,
        task_id: str,
        engine_spec: Dict[str, Any],
        title: str,
        style: str,
        lyrics: str,
        is_instrumental: bool,
        is_auto_lyrics: bool,
        exclude_styles: str,
        vocal_gender: str,
        target_duration_sec: Optional[int],
        upload_url: Optional[str],
        tracks_dir: str,
        log_msg: Callable[[str], None],
        is_task_cancelled: Callable[[], bool],
        on_work_id: Optional[Callable[[str], None]] = None,
        extra_payload: Optional[Dict[str, Any]] = None,
    ) -> List[Dict[str, Any]]:
        """
        Devuelve lista normalizada de pistas:
        [{
            'id': str,
            'audio_id': str,
            'title': str,
            'audio_url': str | None,
            'local_audio_path': str | None,
            'audio_format': 'mp3' | 'wav',
            'image_url': str | None,
            'duration': float,
            'status': 'SUCCESS',
            'model_reported': str,
            'credits_consumed': int | float | None,
            'provenance_hint': str,
        }]
        """


class UdioMiniMaxAdapter(BaseMultiEngineAdapter):
    """Adaptador real para MiniMax Music 2.5 a través de UdioAPI Pro v2 (/api/v2/minimax/generate)."""

    provider_id = "udioapi_pro"

    async def generate(
        self,
        *,
        task_id: str,
        engine_spec: Dict[str, Any],
        title: str,
        style: str,
        lyrics: str,
        is_instrumental: bool,
        is_auto_lyrics: bool,
        exclude_styles: str,
        vocal_gender: str,
        target_duration_sec: Optional[int],
        upload_url: Optional[str],
        tracks_dir: str,
        log_msg: Callable[[str], None],
        is_task_cancelled: Callable[[], bool],
        on_work_id: Optional[Callable[[str], None]] = None,
        extra_payload: Optional[Dict[str, Any]] = None,
    ) -> List[Dict[str, Any]]:
        api_key = os.environ.get("UDIO_API_KEY", "").strip()
        if not api_key:
            raise ProviderAdapterError("ERR_AUTH_OR_CREDITS", "Falta configurar UDIO_API_KEY en el servidor.")

        clean_lyr = (lyrics or "").strip()
        if len(clean_lyr) < 10 or len(clean_lyr) > 3000:
            raise ProviderAdapterError(
                "ERR_VALIDATION_SCHEMA",
                f"MiniMax Music 2.5 exige letra entre 10 y 3.000 caracteres (recibido: {len(clean_lyr)}).",
            )

        headers = {"Authorization": f"Bearer {api_key}", "Content-Type": "application/json"}
        body = {
            "prompt": (style or title or "Polished studio song")[:1000],
            "lyrics": clean_lyr,
            "bitrate": 256000,
            "sample_rate": 44100,
            "public": False,
        }
        log_msg("MiniMax Music 2.5 (UdioAPI): enviando solicitud POST /api/v2/minimax/generate (30 créditos)...")
        async with httpx.AsyncClient(timeout=60.0) as client:
            r = await client.post("https://udioapi.pro/api/v2/minimax/generate", json=body, headers=headers)
        if r.status_code in (401, 402):
            raise ProviderAdapterError("ERR_AUTH_OR_CREDITS", f"UdioAPI MiniMax rechazó credenciales o saldo (HTTP {r.status_code}): {r.text[:300]}")
        if r.status_code != 200:
            raise ProviderAdapterError("ERR_VALIDATION_SCHEMA", f"UdioAPI MiniMax devolvió HTTP {r.status_code}: {r.text[:300]}")

        rj = r.json()
        data = rj.get("data") if isinstance(rj.get("data"), dict) else {}
        work_id = str(data.get("task_id") or rj.get("workId") or "").strip()
        if not work_id:
            raise ProviderAdapterError("ERR_VALIDATION_SCHEMA", f"MiniMax no devolvió task_id válido: {rj}")
        if on_work_id:
            on_work_id(work_id)
        log_msg(f"MiniMax Work ID asignado: {work_id}. Iniciando sondeo /api/v2/minimax/feed...")

        elapsed = 0
        max_poll = 900
        async with httpx.AsyncClient(timeout=30.0) as client:
            while elapsed < max_poll:
                if is_task_cancelled():
                    return []
                try:
                    rs = await client.get(f"https://udioapi.pro/api/v2/minimax/feed?workId={work_id}", headers=headers)
                    if rs.status_code == 200:
                        sj = rs.json()
                        sd = sj.get("data") if isinstance(sj.get("data"), dict) else {}
                        st = str(sd.get("status") or sj.get("status") or "").upper()
                        if st in ("SUCCESS", "COMPLETED"):
                            consumed = sd.get("consumed_credits", 30)
                            # Extraer URL(s) de audio del bloque de respuesta
                            items = sd.get("response_data") or sd.get("tracks") or sd.get("audios") or []
                            if isinstance(items, dict):
                                items = [items]
                            if not items and (sd.get("audio_url") or sd.get("url")):
                                items = [sd]
                            out: List[Dict[str, Any]] = []
                            for idx, it in enumerate(items):
                                if not isinstance(it, dict):
                                    continue
                                aurl = it.get("audio_url") or it.get("url") or it.get("audio")
                                if not aurl:
                                    continue
                                tid = str(it.get("id") or f"{work_id}_{idx + 1}")
                                out.append({
                                    "id": tid,
                                    "audio_id": str(it.get("audio_id") or tid),
                                    "title": it.get("title") or title,
                                    "audio_url": aurl,
                                    "local_audio_path": None,
                                    "audio_format": "mp3",
                                    "image_url": it.get("image_url") or it.get("cover_url"),
                                    "duration": float(it.get("duration") or 0),
                                    "status": "SUCCESS",
                                    "model_reported": str(it.get("model_name") or "minimax-music-2.5"),
                                    "credits_consumed": consumed,
                                    "provenance_hint": "compressed_original",
                                })
                            return out
                        elif st in ("FAILED", "ERROR"):
                            err = sd.get("error_message") or sd.get("fail_message") or "MiniMax reportó fallo interno."
                            raise ProviderAdapterError("ERR_INTERNAL_WORKER_FAILURE", str(err), {"work_id": work_id, "response": sj})
                except ProviderAdapterError:
                    raise
                except Exception as pe:
                    log_msg(f"Aviso transitorio de sondeo MiniMax: {pe}")
                await asyncio.sleep(6)
                elapsed += 6

        raise ProviderAdapterError("ERR_PROCESSING_TIMEOUT", f"MiniMax tarea {work_id} sigue en proceso tras {elapsed}s.", {"work_id": work_id, "is_pending_verification": True})


class GoogleLyria3Adapter(BaseMultiEngineAdapter):
    """Adaptador real para Google Lyria 3 Pro (lyria-3-pro-preview) vía Gemini REST API."""

    provider_id = "google_gemini"

    async def generate(
        self,
        *,
        task_id: str,
        engine_spec: Dict[str, Any],
        title: str,
        style: str,
        lyrics: str,
        is_instrumental: bool,
        is_auto_lyrics: bool,
        exclude_styles: str,
        vocal_gender: str,
        target_duration_sec: Optional[int],
        upload_url: Optional[str],
        tracks_dir: str,
        log_msg: Callable[[str], None],
        is_task_cancelled: Callable[[], bool],
        on_work_id: Optional[Callable[[str], None]] = None,
        extra_payload: Optional[Dict[str, Any]] = None,
    ) -> List[Dict[str, Any]]:
        api_key = os.environ.get("GEMINI_API_KEY", "").strip()
        if not api_key:
            raise ProviderAdapterError("ERR_AUTH_OR_CREDITS", "Falta configurar GEMINI_API_KEY para Google Lyria 3 Pro.")

        model_id = engine_spec.get("model_id", "lyria-3-pro-preview")
        prompt_parts = [f"Title: {title}", f"Musical Style: {style}"]
        if is_instrumental:
            prompt_parts.append("Mode: Strictly instrumental, no vocals.")
        elif lyrics and lyrics.strip() and not is_auto_lyrics:
            prompt_parts.append(f"Lyrics:\n{lyrics.strip()[:3000]}")
        if exclude_styles:
            prompt_parts.append(f"Avoid: {exclude_styles}")
        full_prompt = "\n".join(prompt_parts)

        url = f"https://generativelanguage.googleapis.com/v1beta/models/{model_id}:generateContent"
        body = {
            "contents": [{"role": "user", "parts": [{"text": full_prompt}]}],
            "generationConfig": {"responseModalities": ["AUDIO", "TEXT"]},
        }
        log_msg(f"Google Lyria 3 Pro: enviando solicitud a Gemini API ({model_id})...")
        async with httpx.AsyncClient(timeout=180.0) as client:
            r = await client.post(url, json=body, headers={"x-goog-api-key": api_key, "Content-Type": "application/json"})
        if r.status_code in (401, 403):
            raise ProviderAdapterError("ERR_AUTH_OR_CREDITS", f"Gemini API rechazó GEMINI_API_KEY o permisos para Lyria 3 Pro (HTTP {r.status_code}).")
        if r.status_code != 200:
            raise ProviderAdapterError("ERR_PROVIDER_NETWORK", f"Google Lyria 3 Pro devolvió HTTP {r.status_code}: {r.text[:350]}")

        rj = r.json()
        candidates = rj.get("candidates") or []
        audio_b64 = None
        mime = "audio/mpeg"
        for cand in candidates:
            parts = ((cand.get("content") or {}).get("parts") or [])
            for p in parts:
                inline = p.get("inlineData") or p.get("inline_data")
                if isinstance(inline, dict) and inline.get("data"):
                    m = str(inline.get("mimeType") or inline.get("mime_type") or "audio/mpeg")
                    if "audio" in m:
                        audio_b64 = inline["data"]
                        mime = m
                        break
            if audio_b64:
                break

        if not audio_b64:
            raise ProviderAdapterError("ERR_VALIDATION_SCHEMA", "Google Lyria 3 Pro no devolvió audio inline en la respuesta.")

        ext = "wav" if "wav" in mime.lower() else "mp3"
        tid = f"lyria3_{uuid.uuid4().hex[:12]}"
        os.makedirs(tracks_dir, exist_ok=True)
        out_path = os.path.join(tracks_dir, f"{tid}.{ext}")
        with open(out_path, "wb") as f:
            f.write(base64.b64decode(audio_b64))
        if on_work_id:
            on_work_id(tid)
        return [{
            "id": tid,
            "audio_id": tid,
            "title": title,
            "audio_url": f"/tracks/{tid}.{ext}",
            "local_audio_path": out_path,
            "audio_format": ext,
            "image_url": None,
            "duration": 0.0,
            "status": "SUCCESS",
            "model_reported": model_id,
            "credits_consumed": None,
            "provenance_hint": "verified_lossless_original" if ext == "wav" else "compressed_original",
        }]


class GoogleLyria2Adapter(BaseMultiEngineAdapter):
    """Adaptador real para Google Lyria 2 (lyria-002) en Vertex AI — WAV 48 kHz instrumental."""

    provider_id = "google_vertex"

    async def generate(
        self,
        *,
        task_id: str,
        engine_spec: Dict[str, Any],
        title: str,
        style: str,
        lyrics: str,
        is_instrumental: bool,
        is_auto_lyrics: bool,
        exclude_styles: str,
        vocal_gender: str,
        target_duration_sec: Optional[int],
        upload_url: Optional[str],
        tracks_dir: str,
        log_msg: Callable[[str], None],
        is_task_cancelled: Callable[[], bool],
        on_work_id: Optional[Callable[[str], None]] = None,
        extra_payload: Optional[Dict[str, Any]] = None,
    ) -> List[Dict[str, Any]]:
        project_id = os.environ.get("GOOGLE_CLOUD_PROJECT", "").strip()
        token = os.environ.get("VERTEX_AI_ACCESS_TOKEN", "").strip()
        location = os.environ.get("GOOGLE_CLOUD_LOCATION", "us-central1").strip() or "us-central1"
        if not project_id or not token:
            raise ProviderAdapterError("ERR_AUTH_OR_CREDITS", "Faltan GOOGLE_CLOUD_PROJECT y VERTEX_AI_ACCESS_TOKEN para Google Lyria 2.")

        url = f"https://{location}-aiplatform.googleapis.com/v1/projects/{project_id}/locations/{location}/publishers/google/models/lyria-002:predict"
        instance: Dict[str, Any] = {"prompt": (style or title)[:1000]}
        if exclude_styles:
            instance["negative_prompt"] = exclude_styles[:500]
        body = {"instances": [instance], "parameters": {"sample_count": 1}}

        log_msg("Google Lyria 2 (Vertex AI): solicitando WAV 48 kHz instrumental...")
        async with httpx.AsyncClient(timeout=120.0) as client:
            r = await client.post(url, json=body, headers={"Authorization": f"Bearer {token}", "Content-Type": "application/json"})
        if r.status_code in (401, 403):
            raise ProviderAdapterError("ERR_AUTH_OR_CREDITS", f"Vertex AI rechazó credenciales (HTTP {r.status_code}).")
        if r.status_code != 200:
            raise ProviderAdapterError("ERR_PROVIDER_NETWORK", f"Vertex AI Lyria 2 devolvió HTTP {r.status_code}: {r.text[:350]}")

        rj = r.json()
        preds = rj.get("predictions") or []
        audio_b64 = None
        if preds and isinstance(preds[0], dict):
            audio_b64 = preds[0].get("bytesBase64Encoded") or preds[0].get("audioContent")
        if not audio_b64:
            raise ProviderAdapterError("ERR_VALIDATION_SCHEMA", "Vertex AI Lyria 2 no devolvió bytesBase64Encoded.")

        tid = f"lyria2_{uuid.uuid4().hex[:12]}"
        os.makedirs(tracks_dir, exist_ok=True)
        out_path = os.path.join(tracks_dir, f"{tid}.wav")
        with open(out_path, "wb") as f:
            f.write(base64.b64decode(audio_b64))
        if on_work_id:
            on_work_id(tid)
        return [{
            "id": tid,
            "audio_id": tid,
            "title": title,
            "audio_url": f"/tracks/{tid}.wav",
            "local_audio_path": out_path,
            "audio_format": "wav",
            "image_url": None,
            "duration": 32.8,
            "status": "SUCCESS",
            "model_reported": "lyria-002",
            "credits_consumed": None,
            "provenance_hint": "verified_lossless_original",
        }]


class ElevenLabsMusicAdapter(BaseMultiEngineAdapter):
    """Adaptador real para ElevenLabs Eleven Music (POST https://api.elevenlabs.io/v1/music)."""

    provider_id = "elevenlabs"

    async def generate(
        self,
        *,
        task_id: str,
        engine_spec: Dict[str, Any],
        title: str,
        style: str,
        lyrics: str,
        is_instrumental: bool,
        is_auto_lyrics: bool,
        exclude_styles: str,
        vocal_gender: str,
        target_duration_sec: Optional[int],
        upload_url: Optional[str],
        tracks_dir: str,
        log_msg: Callable[[str], None],
        is_task_cancelled: Callable[[], bool],
        on_work_id: Optional[Callable[[str], None]] = None,
        extra_payload: Optional[Dict[str, Any]] = None,
    ) -> List[Dict[str, Any]]:
        api_key = os.environ.get("ELEVENLABS_API_KEY", "").strip()
        if not api_key:
            raise ProviderAdapterError("ERR_AUTH_OR_CREDITS", "Falta configurar ELEVENLABS_API_KEY.")

        req_fmt = (extra_payload or {}).get("eleven_output_format") or os.environ.get("ELEVENLABS_MUSIC_FORMAT", "mp3_44100_192")
        dur_ms = int(max(10, min(300, target_duration_sec or 120)) * 1000)

        prompt_parts = [f"Style: {style}"]
        if exclude_styles:
            prompt_parts.append(f"Avoid: {exclude_styles}")
        if not is_instrumental and lyrics and lyrics.strip() and not is_auto_lyrics:
            prompt_parts.append(f"Lyrics:\n{lyrics.strip()[:3800]}")
        body: Dict[str, Any] = {
            "prompt": "\n".join(prompt_parts),
            "music_length_ms": dur_ms,
            "force_instrumental": bool(is_instrumental),
            "model_id": engine_spec.get("model_id", "music_v1"),
        }
        url = f"https://api.elevenlabs.io/v1/music?output_format={req_fmt}"
        log_msg(f"Eleven Music: enviando solicitud POST /v1/music ({req_fmt}, {dur_ms // 1000}s)...")
        async with httpx.AsyncClient(timeout=240.0) as client:
            r = await client.post(url, json=body, headers={"xi-api-key": api_key, "Content-Type": "application/json"})
        if r.status_code in (401, 402, 403):
            raise ProviderAdapterError("ERR_AUTH_OR_CREDITS", f"ElevenLabs rechazó credenciales, plan o saldo (HTTP {r.status_code}): {r.text[:300]}")
        if r.status_code != 200:
            raise ProviderAdapterError("ERR_PROVIDER_NETWORK", f"Eleven Music devolvió HTTP {r.status_code}: {r.text[:300]}")

        is_pcm = req_fmt.startswith("pcm_")
        tid = f"elmusic_{uuid.uuid4().hex[:12]}"
        os.makedirs(tracks_dir, exist_ok=True)
        if is_pcm:
            # Envolver PCM 16-bit mono/estéreo en cabecera WAV estándar (o guardar raw si es WAV)
            raw_bytes = r.content
            out_path = os.path.join(tracks_dir, f"{tid}.wav")
            if raw_bytes[:4] == b"RIFF":
                with open(out_path, "wb") as f:
                    f.write(raw_bytes)
            else:
                import wave
                sr = int(req_fmt.split("_")[1]) if "_" in req_fmt and req_fmt.split("_")[1].isdigit() else 44100
                with wave.open(out_path, "wb") as wf:
                    wf.setnchannels(2)
                    wf.setsampwidth(2)
                    wf.setframerate(sr)
                    wf.writeframes(raw_bytes)
            ext = "wav"
            prov_hint = "verified_lossless_original"
        else:
            out_path = os.path.join(tracks_dir, f"{tid}.mp3")
            with open(out_path, "wb") as f:
                f.write(r.content)
            ext = "mp3"
            prov_hint = "compressed_original"

        if on_work_id:
            on_work_id(tid)
        est_cr = int(round((dur_ms / 60000.0) * 900))
        return [{
            "id": tid,
            "audio_id": tid,
            "title": title,
            "audio_url": f"/tracks/{tid}.{ext}",
            "local_audio_path": out_path,
            "audio_format": ext,
            "image_url": None,
            "duration": round(dur_ms / 1000.0, 2),
            "status": "SUCCESS",
            "model_reported": engine_spec.get("model_id", "music_v1"),
            "credits_consumed": est_cr,
            "provenance_hint": prov_hint,
        }]


class MurekaAdapter(BaseMultiEngineAdapter):
    """Adaptador real para Mureka API (POST https://api.mureka.ai/v1/song/generate + polling)."""

    provider_id = "mureka"

    async def generate(
        self,
        *,
        task_id: str,
        engine_spec: Dict[str, Any],
        title: str,
        style: str,
        lyrics: str,
        is_instrumental: bool,
        is_auto_lyrics: bool,
        exclude_styles: str,
        vocal_gender: str,
        target_duration_sec: Optional[int],
        upload_url: Optional[str],
        tracks_dir: str,
        log_msg: Callable[[str], None],
        is_task_cancelled: Callable[[], bool],
        on_work_id: Optional[Callable[[str], None]] = None,
        extra_payload: Optional[Dict[str, Any]] = None,
    ) -> List[Dict[str, Any]]:
        api_key = os.environ.get("MUREKA_API_KEY", "").strip()
        if not api_key:
            raise ProviderAdapterError("ERR_AUTH_OR_CREDITS", "Falta configurar MUREKA_API_KEY.")

        headers = {"Authorization": f"Bearer {api_key}", "Content-Type": "application/json"}
        endpoint = (
            "https://api.mureka.ai/v1/instrumental/generate"
            if is_instrumental
            else "https://api.mureka.ai/v1/song/generate"
        )
        body: Dict[str, Any] = {
            "model": engine_spec.get("model_id", "mureka-o2"),
            "prompt": (style or title)[:1000],
        }
        if not is_instrumental:
            body["lyrics"] = (lyrics or "").strip()[:3000] if not is_auto_lyrics else ""
            body["stream"] = False

        log_msg(f"Mureka API: enviando solicitud a {endpoint} ({body['model']})...")
        async with httpx.AsyncClient(timeout=60.0) as client:
            r = await client.post(endpoint, json=body, headers=headers)
        if r.status_code in (401, 402, 403):
            raise ProviderAdapterError("ERR_AUTH_OR_CREDITS", f"Mureka rechazó credenciales o saldo (HTTP {r.status_code}).")
        if r.status_code != 200:
            raise ProviderAdapterError("ERR_PROVIDER_NETWORK", f"Mureka devolvió HTTP {r.status_code}: {r.text[:300]}")

        rj = r.json()
        work_id = str(rj.get("id") or rj.get("task_id") or "").strip()
        if not work_id:
            raise ProviderAdapterError("ERR_VALIDATION_SCHEMA", f"Mureka no devolvió id de tarea: {rj}")
        if on_work_id:
            on_work_id(work_id)

        query_base = (
            f"https://api.mureka.ai/v1/instrumental/query/{work_id}"
            if is_instrumental
            else f"https://api.mureka.ai/v1/song/query/{work_id}"
        )
        elapsed = 0
        async with httpx.AsyncClient(timeout=30.0) as client:
            while elapsed < 600:
                if is_task_cancelled():
                    return []
                rs = await client.get(query_base, headers=headers)
                if rs.status_code == 200:
                    sj = rs.json()
                    st = str(sj.get("status") or "").lower()
                    if st in ("succeeded", "completed", "success"):
                        choices = sj.get("choices") or sj.get("songs") or []
                        out: List[Dict[str, Any]] = []
                        for idx, ch in enumerate(choices):
                            if not isinstance(ch, dict):
                                continue
                            aurl = ch.get("url") or ch.get("audio_url")
                            if not aurl:
                                continue
                            tid = str(ch.get("id") or f"mureka_{work_id}_{idx + 1}")
                            out.append({
                                "id": tid,
                                "audio_id": tid,
                                "title": f"{title} ({idx + 1})" if len(choices) > 1 else title,
                                "audio_url": aurl,
                                "local_audio_path": None,
                                "audio_format": "mp3",
                                "image_url": ch.get("cover_url") or ch.get("image_url"),
                                "duration": float(ch.get("duration") or 0) / (1000.0 if float(ch.get("duration") or 0) > 1000 else 1.0),
                                "status": "SUCCESS",
                                "model_reported": str(sj.get("model") or body["model"]),
                                "credits_consumed": 6,
                                "provenance_hint": "compressed_original",
                            })
                        return out
                    elif st in ("failed", "timeouted", "cancelled", "error"):
                        raise ProviderAdapterError("ERR_INTERNAL_WORKER_FAILURE", str(sj.get("failed_reason") or "Mureka reportó error en generación."))
                await asyncio.sleep(6)
                elapsed += 6

        raise ProviderAdapterError("ERR_PROCESSING_TIMEOUT", f"Mureka tarea {work_id} sigue en progreso tras {elapsed}s.", {"work_id": work_id, "is_pending_verification": True})


ADAPTERS_BY_ENGINE_ID: Dict[str, BaseMultiEngineAdapter] = {
    "udio_minimax_music": UdioMiniMaxAdapter(),
    "google_lyria_3_pro": GoogleLyria3Adapter(),
    "google_lyria_2": GoogleLyria2Adapter(),
    "elevenlabs_music": ElevenLabsMusicAdapter(),
    "mureka_o2": MurekaAdapter(),
}


def get_adapter_for_engine(engine_id: str) -> Optional[BaseMultiEngineAdapter]:
    """Devuelve el adaptador específico para motores no-chirp (los motores chirp-v6 usan UdioProEngine existente)."""
    return ADAPTERS_BY_ENGINE_ID.get(engine_id)


def is_udio_chirp_engine(engine_id: str) -> bool:
    return engine_id in ("udio_suno_v6", "udio_suno_v6_mini", "udio_suno_v6_wild")


def enrich_track_engine_metadata(track: Dict[str, Any]) -> Dict[str, Any]:
    """
    Normaliza metadatos de motor en pistas nuevas e históricas sin alterar datos originales.
    Asegura compatibilidad inmediata en Biblioteca, Rodrix Hi-Fi, Album Studio y Mi Discografía.
    """
    if not isinstance(track, dict):
        return track
    out = dict(track)
    raw_model = str(out.get("model") or "").strip()
    raw_eid = str(out.get("engine_id") or "").strip()

    # Pistas especiales (voz en off / predicación)
    title_low = str(out.get("title") or "").lower()
    if not raw_eid and not raw_model and any(k in title_low for k in ("voz en off", "predicación", "predicacion")):
        out.setdefault("engine_id", "rodrix_voiceover")
        out.setdefault("engine_requested", "Voz en Off / Predicación")
        out.setdefault("engine_reported", "Voz en Off / Predicación")
        out.setdefault("provider_id", "rodrix_tts")
        out.setdefault("provider_name", "Rodrix Voz en Off")
        out.setdefault("model", "voiceover")
        out.setdefault("model_version", "tts")
        out.setdefault("original_format", "mp3")
        return out

    eid = resolve_engine_id(raw_eid or None, raw_model or None)
    spec = ENGINE_BY_ID.get(eid, ENGINE_BY_ID[DEFAULT_ENGINE_ID])

    out.setdefault("engine_id", eid)
    out.setdefault("engine_requested", spec["commercial_name"])
    out.setdefault("engine_reported", str(out.get("model_reported") or raw_model or spec["version"]))
    out.setdefault("provider_id", spec["provider_id"])
    out.setdefault("provider_name", spec["provider_name"])
    out.setdefault("model", raw_model or spec["model_id"])
    out.setdefault("model_version", spec["version"])
    out.setdefault("original_format", str(out.get("audio_format") or spec.get("native_format") or "mp3").lower())
    out.setdefault("audio_quality", out.get("provenance_category") or ("verified_lossless_original" if out["original_format"] == "wav" and spec.get("supports_direct_wav") else "compressed_original"))
    return out


def get_multi_engine_health_summary() -> Dict[str, Any]:
    """Resumen no sensible para /api/health."""
    engines = list_all_engines_public()
    available = [e["engine_id"] for e in engines if e["can_generate"]]
    needs_key = [e["engine_id"] for e in engines if e["status"] == STATUS_REQUIRES_API_KEY]
    needs_cfg = [e["engine_id"] for e in engines if e["status"] == STATUS_REQUIRES_CONFIG]
    return {
        "enabled": True,
        "default_engine": DEFAULT_ENGINE_ID,
        "total_engines": len(engines),
        "available_engines": available,
        "requires_api_key_engines": needs_key,
        "requires_configuration_engines": needs_cfg,
    }
