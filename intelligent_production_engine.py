# -*- coding: utf-8 -*-
"""
RODRIX MUSIC STUDIO 3.2.0 — INTELLIGENT HI-FI PRODUCTION & ADAPTIVE MASTERING ENGINE
=====================================================================================
Filosofía: "El usuario crea música. RODRIX se ocupa de la calidad sonora."

Componentes:
1. Perfiles de Calidad de Producción (5 perfiles: Estándar, Hi-Fi Natural [predeterminado],
   Studio Reference, Audiophile Premium, Vintage Analog) con directivas adaptadas por género
   y presupuesto de caracteres priorizado compatible con RODRIX Multi-Engine.
2. Smart Audio Analysis: amplía `hifi_audio_engine.py` con análisis real de bandas
   (Sub, Bass, Low-Mid, Mid, 2–5 kHz, 5–8 kHz, 8–12 kHz, 12–16 kHz), energía Mid/Side,
   correlación estéreo, compatibilidad mono, análisis temporal de transitorios repetitivos
   en agudos (fatiga auditiva) y diagnóstico conservador de 11 categorías.
3. Rodrix Adaptive Mastering: cadena FFmpeg flotante interna conservadora y selectiva
   (solo actúa si existe evidencia técnica justificada), protección contra sobreprocesamiento
   y re-análisis obligatorio antes/después con rechazo automático de resultados degradados.
"""

from __future__ import annotations

import asyncio
import datetime
import math
import os
import re
import threading
import subprocess
import tempfile
import uuid
from typing import Any, Dict, List, Optional, Tuple

import hifi_audio_engine as hifi

ADAPTIVE_ALGORITHM_VERSION = "rodrix_adaptive_v1.2"
DEFAULT_PRODUCTION_PROFILE = "hifi_natural"

# ==============================================================================
# 1. PERFILES DE CALIDAD DE PRODUCCIÓN (FASE 1)
# ==============================================================================

PRODUCTION_PROFILES: Dict[str, Dict[str, Any]] = {
    "standard": {
        "id": "standard",
        "name": "Estándar",
        "short_desc": "Comportamiento original del motor musical sin directivas adicionales ni optimización adaptativa obligatoria.",
        "production_type": "Directo del motor (sin intervención adicional)",
        "auto_optimize_default": False,
        "target_lufs": None,
        "max_true_peak_dbtp": -1.0,
        "highlights": [
            "Preserva exactamente el comportamiento previo del motor seleccionado",
            "Sin directivas de ingeniería sonora añadidas a STYLE FINAL",
            "Conserva el archivo original sin procesamiento DSP automático",
        ],
        "motor_limitation_note": "El resultado depende íntegramente del balance nativo generado por el motor musical elegido.",
        "base_directive": "",
        "negative_hints": [],
    },
    "hifi_natural": {
        "id": "hifi_natural",
        "name": "Hi-Fi Natural",
        "short_desc": "Producción cálida, natural y equilibrada pensada para escucha placentera sin fatiga auditiva.",
        "production_type": "Natural equilibrado · Baja fatiga auditiva",
        "auto_optimize_default": True,
        "target_lufs": -14.0,
        "max_true_peak_dbtp": -1.0,
        "highlights": [
            "Voces naturales e instrumentos bien definidos",
            "Agudos suaves con hi-hat y platillos controlados",
            "Graves limpios, paneo moderado e imagen estéreo natural",
            "Dinámica preservada y baja fatiga auditiva",
        ],
        "motor_limitation_note": "Las directivas de mezcla son descriptivas: cada motor las interpreta según sus capacidades reales; el análisis adaptativo verifica y protege el resultado final.",
        "base_directive": (
            "natural professional studio production, balanced instrumental mix, "
            "smooth controlled cymbals and hi-hats, natural stereo placement, "
            "warm expressive vocals, controlled low end, smooth detailed highs, "
            "preserved musical dynamics, transparent mastering"
        ),
        "negative_hints": ["harsh treble", "piercing hi-hats", "exaggerated stereo panning", "overcompressed mix"],
    },
    "studio_reference": {
        "id": "studio_reference",
        "name": "Studio Reference",
        "short_desc": "Producción orientada a máxima claridad, separación instrumental, balance tonal y transparencia.",
        "production_type": "Referencia de estudio · Alta definición",
        "auto_optimize_default": True,
        "target_lufs": -14.0,
        "max_true_peak_dbtp": -1.0,
        "highlights": [
            "Separación instrumental precisa y balance tonal neutro",
            "Voces presentes con transitorios naturales",
            "Graves definidos e imagen estéreo coherente",
            "Masterización transparente sin coloración artificial",
        ],
        "motor_limitation_note": "Orientado a claridad descriptiva desde la generación y control técnico conservador posterior; no equivale a mezcla multipista manual.",
        "base_directive": (
            "studio reference mix, clear instrument separation, neutral tonal balance, "
            "present natural vocals, tight defined bass, natural crisp transients, "
            "controlled non-harsh treble, coherent stereo image, transparent mastering"
        ),
        "negative_hints": ["muddy mix", "harsh sibilance", "excessive limiting", "unbalanced stereo"],
    },
    "audiophile_premium": {
        "id": "audiophile_premium",
        "name": "Audiophile Premium",
        "short_desc": "Orientado a la máxima naturalidad tímbrica, profundidad sonora, microdinámica y escucha prolongada confortable.",
        "production_type": "Alta fidelidad perceptiva · Dinámica amplia (-16 LUFS ref.)",
        "auto_optimize_default": True,
        "target_lufs": -16.0,
        "max_true_peak_dbtp": -1.0,
        "highlights": [
            "Naturalidad tímbrica, profundidad espacial y microdinámica preservada",
            "Graves profundos y controlados; agudos detallados sin agresividad",
            "Imagen estéreo estable libre de saturación innecesaria",
            "Nota honesta: optimiza calidad perceptiva; no garantiza audio sin pérdidas ni Hi-Res",
        ],
        "motor_limitation_note": "Este perfil prioriza musicalidad y dinámica perceptiva; el formato final (MP3/WAV) depende estrictamente de la fuente que entregue el proveedor.",
        "base_directive": (
            "audiophile studio recording quality, lifelike timbral naturalness, "
            "deep controlled low end, silky detailed non-fatiguing highs, "
            "rich spatial depth, preserved microdynamics, stable coherent stereo imaging, "
            "zero harsh clipping"
        ),
        "negative_hints": ["brickwall compression", "ear fatigue", "shrill cymbals", "digital harshness"],
    },
    "vintage_analog": {
        "id": "vintage_analog",
        "name": "Vintage Analog",
        "short_desc": "Producción cálida inspirada en estudios analógicos clásicos con dinámica orgánica y agudos sedosos.",
        "production_type": "Calidez analógica orgánica (sin ruido artificial)",
        "auto_optimize_default": False,
        "target_lufs": -14.5,
        "max_true_peak_dbtp": -1.0,
        "highlights": [
            "Calidez tonal y dinámica musical orgánica",
            "Agudos suaves sin estridencia digital",
            "Saturación armónica moderada coherente con la época",
            "Sin ruido artificial, vinilo falso ni degradación por defecto",
        ],
        "motor_limitation_note": "Aplica directivas de carácter analógico cálido sin introducir hiss ni crujidos artificiales salvo pedido explícito del usuario.",
        "base_directive": (
            "warm analog studio production, organic musical dynamics, smooth silky high frequencies, "
            "natural woody instrument tone, gentle warm midrange, coherent natural stereo field, "
            "clean studio capture without artificial noise"
        ),
        "negative_hints": ["harsh digital highs", "artificial vinyl crackle", "excessive tape hiss", "sterile mix"],
    },
}

# Directivas contextuales adaptadas por género musical (Sección 7)
GENRE_PRODUCTION_ADAPTATIONS: Dict[str, Dict[str, str]] = {
    "gospel_worship": {
        "label": "Gospel y Worship",
        "directive": (
            "expressive natural lead and balanced congregation choir, integrated acoustic drums "
            "with smooth controlled cymbals, defined piano and organ, musical bass, natural reverb, "
            "coherent stereo stage, transparent mastering"
        ),
    },
    "classic_rock": {
        "label": "Rock clásico",
        "directive": (
            "full-bodied defined guitars, organic live drums with balanced non-piercing hi-hat, "
            "controlled bass guitar, moderate analog warmth, natural stereo panning, musical dynamics"
        ),
    },
    "acoustic": {
        "label": "Acústico",
        "directive": (
            "natural acoustic transients, warm resonant guitars, intimate realistic vocals, "
            "subtle understated percussion, natural room stereo image, minimal unobtrusive processing"
        ),
    },
    "jazz_soul": {
        "label": "Jazz y Soul",
        "directive": (
            "expressive wide dynamics, clear acoustic instrumentation, soft brushed smooth cymbals, "
            "controlled warm bass, natural intimate vocals, coherent acoustic space"
        ),
    },
    "electronic": {
        "label": "Música electrónica",
        "directive": (
            "tight controlled sub and bass, crisp non-fatiguing highs, punchy controlled transients, "
            "mono-compatible stereo image, clean headroom without clipping"
        ),
    },
}


def get_production_profile(profile_id: Optional[str]) -> Dict[str, Any]:
    pid = str(profile_id or DEFAULT_PRODUCTION_PROFILE).strip().lower()
    return dict(PRODUCTION_PROFILES.get(pid) or PRODUCTION_PROFILES[DEFAULT_PRODUCTION_PROFILE])


def list_production_profiles() -> List[Dict[str, Any]]:
    return [dict(PRODUCTION_PROFILES[k]) for k in ("standard", "hifi_natural", "studio_reference", "audiophile_premium", "vintage_analog")]


def detect_genre_family(style_text: str) -> str:
    s = (style_text or "").lower()
    if any(k in s for k in ("worship", "gospel", "alabanza", "adoracion", "adoración", "himno", "pentecostal", "coro congregacional", "iglesia")):
        return "gospel_worship"
    if any(k in s for k in ("classic rock", "rock clasico", "rock clásico", "hard rock", "blues rock", "rock argentino", "rock")):
        return "classic_rock"
    if any(k in s for k in ("acoustic", "acustico", "acústico", "folk", "unplugged", "solo piano", "piano de oracion", "piano de oración", "cantautor")):
        return "acoustic"
    if any(k in s for k in ("jazz", "soul", "neo-soul", "bossa", "swing", "r&b")):
        return "jazz_soul"
    if any(k in s for k in ("electronic", "electrónica", "electronica", "edm", "house", "techno", "synthwave", "trance", "dance")):
        return "electronic"
    return "general"


def build_production_directives_for_style(
    *,
    profile_id: Optional[str],
    style_text: str = "",
    is_instrumental: bool = False,
    engine_id: Optional[str] = None,
    available_char_budget: int = 240,
) -> Dict[str, Any]:
    """
    Construye directivas de producción adaptadas al perfil, género y presupuesto real de caracteres,
    sin imponer contradicciones (ej. sin mencionar platillos/voces cuando el usuario pidió solo piano o instrumental).
    """
    prof = get_production_profile(profile_id)
    if prof["id"] == "standard":
        return {
            "profile_id": "standard",
            "profile_name": prof["name"],
            "genre_family": detect_genre_family(style_text),
            "directive_text": "",
            "negative_hints": [],
            "truncated_for_budget": False,
            "engine_note": prof["motor_limitation_note"],
        }

    s_low = (style_text or "").lower()
    genre_family = detect_genre_family(style_text)
    is_solo_no_drums = any(
        k in s_low
        for k in ("sin bateria", "sin batería", "no drums", "solo piano", "piano de oracion", "piano de oración", "a cappella", "acappella")
    )

    clauses: List[str] = []
    if genre_family in GENRE_PRODUCTION_ADAPTATIONS:
        g_raw = GENRE_PRODUCTION_ADAPTATIONS[genre_family]["directive"]
        clauses.extend([c.strip() for c in g_raw.split(",") if c.strip()])

    # Agregar cláusulas distintivas del perfil evitando redundancia
    for c in [x.strip() for x in prof["base_directive"].split(",") if x.strip()]:
        if c.lower() not in {cl.lower() for cl in clauses}:
            clauses.append(c)

    # Filtro anti-contradicción (Sección 7)
    filtered: List[str] = []
    for cl in clauses:
        cl_l = cl.lower()
        if is_instrumental and any(w in cl_l for w in ("vocal", "choir", "coro", "voice", "singer")):
            continue
        if is_solo_no_drums and any(w in cl_l for w in ("drum", "cymbal", "hi-hat", "percussion", "bass guitar")):
            continue
        filtered.append(cl)

    # Priorizar y ajustar al presupuesto disponible sin cortar a mitad de frase
    max_chars = max(0, int(available_char_budget))
    chosen: List[str] = []
    used = 0
    truncated = False
    for cl in filtered:
        add_len = len(cl) + (2 if chosen else 0)
        if used + add_len <= max_chars:
            chosen.append(cl)
            used += add_len
        else:
            truncated = True
            break

    # Filtrar negative hints para no contradecir estilo
    neg_hints = [
        h for h in prof.get("negative_hints", [])
        if not (is_solo_no_drums and "hi-hat" in h.lower())
    ]

    return {
        "profile_id": prof["id"],
        "profile_name": prof["name"],
        "genre_family": genre_family,
        "genre_label": GENRE_PRODUCTION_ADAPTATIONS.get(genre_family, {}).get("label", "Producción General"),
        "directive_text": ", ".join(chosen),
        "negative_hints": neg_hints,
        "truncated_for_budget": truncated,
        "engine_id": engine_id or "udio_suno_v6",
        "engine_note": prof["motor_limitation_note"],
    }


# ==============================================================================
# 2. SMART AUDIO ANALYSIS (FASE 3 — ANÁLISIS ESPECTRAL, MID/SIDE Y FATIGA)
# ==============================================================================

BAND_DEFINITIONS: List[Tuple[str, str, float, float]] = [
    ("sub_20_80", "Sub (20–80 Hz)", 20.0, 80.0),
    ("bass_80_250", "Graves (80–250 Hz)", 80.0, 250.0),
    ("low_mid_250_800", "Medios-Graves (250–800 Hz)", 250.0, 800.0),
    ("mid_800_2k", "Medios (800 Hz–2 kHz)", 800.0, 2000.0),
    ("upper_mid_2k_5k", "Medios-Altos (2–5 kHz)", 2000.0, 5000.0),
    ("presence_5k_8k", "Presencia / Sibilancia (5–8 kHz)", 5000.0, 8000.0),
    ("brilliance_8k_12k", "Brillo / Agudos (8–12 kHz)", 8000.0, 12000.0),
    ("air_12k_16k", "Aire / Extremo agudo (12–16 kHz)", 12000.0, 16000.0),
]


def _rms_db(energy_mean: float) -> float:
    if energy_mean <= 1e-12:
        return -96.0
    return round(10.0 * math.log10(energy_mean), 2)


_SMART_DSP_LOCK = threading.Lock()


def _compute_smart_dsp_metrics(file_path: str, channels: int = 2) -> Dict[str, Any]:
    # Lock in the worker, not the coroutine: cancellation cannot release it early.
    with _SMART_DSP_LOCK:
        return _compute_smart_dsp_metrics_bounded(file_path, channels)


def _compute_smart_dsp_metrics_bounded(file_path: str, channels: int) -> Dict[str, Any]:
    """Real PCM measurements; bounded RAM and temporary disk (max 240 seconds).
    Raises on decode/FFT failure rather than inventing spectral values.
    """
    import numpy as np
    sample_rate = 32000
    ch = 2 if channels >= 2 else 1
    n_fft = 1024
    hf_hop = 1600
    np_hann = np.hanning(n_fft).astype(np.float32)
    freqs = np.fft.rfftfreq(n_fft, d=1.0 / sample_rate)
    hf_mask = (freqs >= 5000.0) & (freqs <= 16000.0)
    accum_m, accum_s, accum_l, accum_r = (
        np.zeros(len(freqs), dtype=np.float64) for _ in range(4)
    )
    hf_window_energies: List[float] = []
    total_samples = win_count = 0
    sum_l2 = sum_r2 = sum_lr = sum_m2 = sum_s2 = 0.0
    st_max = -96.0
    short_blocks = []
    cmd = [hifi.FFMPEG_BIN, "-nostdin", "-v", "error", "-xerror", "-threads", "1",
           "-i", file_path, "-map", "0:a:0", "-vn", "-ac", str(ch),
           "-ar", str(sample_rate), "-t", "240", "-f", "s16le", "pipe:1"]
    # TemporaryFile is closed even on timeout or decode failure. No full PCM in RAM.
    with tempfile.TemporaryFile() as pcm, tempfile.TemporaryFile() as errors:
        proc = subprocess.run(cmd, stdout=pcm, stderr=errors, timeout=45)
        if proc.returncode != 0:
            raise RuntimeError(f"Smart DSP: FFmpeg decode failed ({proc.returncode})")
        size = pcm.tell()
        if size == 0 or size % (2 * ch) or size > 240 * sample_rate * ch * 2:
            raise RuntimeError("Smart DSP: invalid PCM length")
        pcm.seek(0)
        while True:
            raw = pcm.read(sample_rate * ch * 2)
            if not raw:
                break
            arr = np.frombuffer(raw, dtype='<i2').reshape(-1, ch).astype(np.float32)
            arr *= 1.0 / 32768.0
            left = arr[:, 0]
            right = arr[:, 1] if ch == 2 else left
            mono = (left + right) * 0.5
            side = (left - right) * 0.5
            count = len(mono)
            total_samples += count
            sum_l2 += float(np.sum(left * left, dtype=np.float64))
            sum_r2 += float(np.sum(right * right, dtype=np.float64))
            sum_lr += float(np.sum(left * right, dtype=np.float64))
            m2 = float(np.sum(mono * mono, dtype=np.float64))
            sum_m2 += m2
            sum_s2 += float(np.sum(side * side, dtype=np.float64))
            short_blocks.append((m2, count))
            if len(short_blocks) > 3:
                short_blocks.pop(0)
            if len(short_blocks) == 3 and count == sample_rate:
                st_max = max(st_max, _rms_db(sum(b[0] for b in short_blocks) / (3 * sample_rate)))
            for pos in range(0, count, hf_hop):
                length = min(n_fft, count - pos)
                if length < 512 and (win_count or pos):
                    continue
                def spectrum(signal):
                    segment = signal[pos:pos + n_fft]
                    if len(segment) < n_fft:
                        segment = np.pad(segment, (0, n_fft - len(segment)))
                    return np.abs(np.fft.rfft(segment * np_hann)) ** 2
                spec_m = spectrum(mono)
                accum_m += spec_m
                if ch == 2:
                    accum_s += spectrum(side)
                    accum_l += spectrum(left)
                    accum_r += spectrum(right)
                hf_window_energies.append(float(np.mean(spec_m[hf_mask])))
                win_count += 1
    if not total_samples or not win_count:
        raise RuntimeError("Smart DSP: no measurable PCM")
    if total_samples < 3 * sample_rate:
        st_max = _rms_db(sum_m2 / total_samples)
    mid_rms_db = _rms_db(sum_m2 / total_samples)
    side_rms_db = _rms_db(sum_s2 / total_samples) if ch == 2 else -96.0
    denom = math.sqrt(max(1e-18, sum_l2 * sum_r2))
    corr = round(max(-1.0, min(1.0, sum_lr / denom)), 3) if (ch == 2 and sum_l2 > 1e-12 and sum_r2 > 1e-12) else 1.0
    # Channel energy, not Mid, distinguishes silence from phase cancellation.
    is_silent = _rms_db((sum_l2 + sum_r2) / (2 * total_samples)) < -62.0

    avg_m = accum_m / win_count
    avg_s = accum_s / win_count
    avg_l = accum_l / win_count
    avg_r = accum_r / win_count

    # Normalizar escala energética respecto a n_fft^2
    scale = float(n_fft * n_fft) * 0.25
    band_db: Dict[str, float] = {}
    for bid, _, f_lo, f_hi in BAND_DEFINITIONS:
        mask = (freqs >= f_lo) & (freqs < f_hi)
        if np.any(mask):
            e_val = float(np.sum(avg_m[mask])) / scale
            band_db[bid] = _rms_db(e_val)
        else:
            band_db[bid] = -96.0

    # Energía Mid vs Side y L vs R específicamente en zona de agudos (5–16 kHz)
    hf_m_e = float(np.sum(avg_m[hf_mask])) / scale if np.any(hf_mask) else 1e-12
    hf_s_e = float(np.sum(avg_s[hf_mask])) / scale if (ch == 2 and np.any(hf_mask)) else 1e-12
    hf_l_e = float(np.sum(avg_l[hf_mask])) / scale if (ch == 2 and np.any(hf_mask)) else hf_m_e
    hf_r_e = float(np.sum(avg_r[hf_mask])) / scale if (ch == 2 and np.any(hf_mask)) else hf_m_e
    high_side_to_mid_db = round(_rms_db(hf_s_e) - _rms_db(hf_m_e), 2) if ch == 2 else -40.0
    lr_high_imbalance_db = round(abs(_rms_db(hf_l_e) - _rms_db(hf_r_e)), 2) if ch == 2 else 0.0

    # Detección de picos resonantes en 2–14 kHz (bin > 9 dB sobre promedio local de 7 bins)
    resonant: List[int] = []
    spec_db = 10.0 * np.log10(np.maximum(avg_m / scale, 1e-12))
    for idx in range(4, len(freqs) - 4):
        f_hz = float(freqs[idx])
        if 2000.0 <= f_hz <= 14000.0:
            neigh = (np.sum(spec_db[idx - 4 : idx + 5]) - spec_db[idx]) / 8.0
            if spec_db[idx] - neigh >= 9.5 and spec_db[idx] > -42.0:
                resonant.append(int(round(f_hz)))
    resonant = resonant[:6]

    # Transitorios repetitivos en agudos (ratio ventanas con pico >= 6 dB sobre mediana)
    if hf_window_energies:
        med_hf = float(np.median(hf_window_energies)) + 1e-12
        mean_hf = float(np.mean(hf_window_energies)) + 1e-12
        max_hf = float(np.max(hf_window_energies)) + 1e-12
        burst_count = sum(1 for x in hf_window_energies if x > med_hf * 4.0 and x > 1e-4)
        hf_burst_ratio = round(burst_count / max(1, len(hf_window_energies)), 3)
        hf_peak_to_avg_db = round(10.0 * math.log10(max_hf / mean_hf), 2)
    else:
        hf_burst_ratio = 0.0
        hf_peak_to_avg_db = 0.0

    ref_mid = (band_db.get("low_mid_250_800", -30.0) + band_db.get("mid_800_2k", -30.0)) * 0.5
    rel_db = {k: round(v - ref_mid, 2) for k, v in band_db.items()}

    if ch == 1:
        mono_compat = "mono_source"
    elif corr >= 0.45:
        mono_compat = "excellent"
    elif corr >= 0.15:
        mono_compat = "acceptable"
    else:
        mono_compat = "risk_phase_cancellation"

    return {
        "is_silent": is_silent,
        "analysis_duration_sec": round(total_samples / sample_rate, 3),
        "analysis_limit_sec": 240,
        "spectral_measurement_valid": True,
        "band_energies_db": band_db,
        "band_relative_to_mid_db": rel_db,
        "mid_rms_db": mid_rms_db,
        "side_rms_db": side_rms_db,
        "side_to_mid_db": round(side_rms_db - mid_rms_db, 2) if ch == 2 else -40.0,
        "high_side_to_mid_db": high_side_to_mid_db,
        "lr_high_imbalance_db": lr_high_imbalance_db,
        "stereo_correlation": corr,
        "mono_compatibility": mono_compat,
        "short_term_max_db": st_max,
        "hf_transient_burst_ratio": hf_burst_ratio,
        "hf_peak_to_avg_db": hf_peak_to_avg_db,
        "resonant_peaks_hz": resonant,
    }


def diagnose_audio_findings(
    base_analysis: Dict[str, Any],
    smart_metrics: Dict[str, Any],
    *,
    profile_id: str = DEFAULT_PRODUCTION_PROFILE,
    genre_family: str = "general",
) -> Dict[str, Any]:
    """
    Motor de diagnóstico conservador (Secciones 14 y 15).
    Nunca declara que detectó un instrumento individual en una mezcla estéreo;
    evalúa únicamente indicadores técnicos medibles y determina si hay evidencia suficiente.
    """
    findings: List[Dict[str, Any]] = []
    if smart_metrics.get("is_silent"):
        return {
            "status": "silent_signal",
            "needs_optimization": False,
            "findings": [{
                "code": "silent_or_near_silent",
                "severity": "info",
                "label": "Señal silenciosa o de nivel mínimo",
                "detail": "No se recomienda aplicar procesamiento DSP sobre una señal sin energía musical.",
            }],
            "summary_message": "Audio original conservado (señal silenciosa o sin contenido activo).",
        }

    prof = get_production_profile(profile_id)
    lufs = base_analysis.get("integrated_lufs")
    tp = base_analysis.get("true_peak_dbtp")
    lra = base_analysis.get("lra")
    dr = base_analysis.get("dynamic_range_db")
    clips = int(base_analysis.get("clipping_events") or 0)
    st_bal = float(base_analysis.get("stereo_balance_db") or 0.0)
    channels = int(base_analysis.get("channels") or 2)

    rel = smart_metrics.get("band_relative_to_mid_db") or {}
    sub_rel = float(rel.get("sub_20_80", -12.0))
    bass_rel = float(rel.get("bass_80_250", -6.0))
    umid_rel = float(rel.get("upper_mid_2k_5k", -6.0))
    pres_rel = float(rel.get("presence_5k_8k", -8.0))
    bril_rel = float(rel.get("brilliance_8k_12k", -10.0))
    air_rel = float(rel.get("air_12k_16k", -14.0))

    corr = float(smart_metrics.get("stereo_correlation", 1.0))
    hf_side_mid = float(smart_metrics.get("high_side_to_mid_db", -12.0))
    lr_hf_imb = float(smart_metrics.get("lr_high_imbalance_db", 0.0))
    hf_burst = float(smart_metrics.get("hf_transient_burst_ratio", 0.0))
    hf_crest = float(smart_metrics.get("hf_peak_to_avg_db", 0.0))

    # Umbrales ligeramente adaptados por género (ej. electrónica admite algo más de graves y agudos)
    bass_thresh = 8.5 if genre_family == "electronic" else 6.0
    high_thresh = -1.0 if genre_family == "electronic" else -3.0
    umid_thresh = 3.5

    # 1. Clipping o nivel True Peak elevado
    if clips > 20 or (tp is not None and tp > -0.2):
        findings.append({
            "code": "clipping_detected",
            "severity": "moderate" if (clips > 100 or (tp is not None and tp > 0.2)) else "mild",
            "label": "Clipping detectado o margen True Peak insuficiente",
            "detail": f"True Peak medido: {tp} dBTP | Eventos de recorte estimados: {clips}.",
        })

    # 2. Nivel de salida elevado respecto al perfil
    target_lufs = prof.get("target_lufs")
    if lufs is not None and target_lufs is not None and lufs > target_lufs + 3.5:
        findings.append({
            "code": "high_output_level",
            "severity": "mild",
            "label": "Nivel de salida elevado",
            "detail": f"Loudness integrado {lufs} LUFS (referencia del perfil {prof['name']}: ~{target_lufs} LUFS).",
        })

    # 3. Posible exceso de graves
    if bass_rel > bass_thresh or sub_rel > bass_thresh + 2.0:
        findings.append({
            "code": "possible_excess_bass",
            "severity": "moderate" if bass_rel > bass_thresh + 3.5 else "mild",
            "label": "Posible exceso de graves",
            "detail": f"Energía relativa en 80–250 Hz: {bass_rel:+.1f} dB (Sub 20–80 Hz: {sub_rel:+.1f} dB respecto a medios).",
        })

    # 4. Posible agresividad en medios altos (2–5 kHz)
    if umid_rel > umid_thresh:
        findings.append({
            "code": "possible_harsh_upper_mids",
            "severity": "moderate" if umid_rel > umid_thresh + 3.0 else "mild",
            "label": "Posible agresividad en medios altos (2–5 kHz)",
            "detail": f"Concentración energética en 2–5 kHz ({umid_rel:+.1f} dB respecto a medios).",
        })

    # 5. Posible exceso de agudos / sibilancia / fatiga auditiva (5–8, 8–12, 12–16 kHz)
    if pres_rel > high_thresh or bril_rel > high_thresh or air_rel > high_thresh + 1.0:
        peak_band = "5–8 kHz"
        peak_val = pres_rel
        if bril_rel >= peak_val:
            peak_band, peak_val = "8–12 kHz", bril_rel
        if air_rel > peak_val + 1.0:
            peak_band, peak_val = "12–16 kHz", air_rel
        findings.append({
            "code": "possible_excess_highs",
            "severity": "moderate" if peak_val > high_thresh + 3.5 else "mild",
            "label": f"Posible exceso de energía en agudos ({peak_band})",
            "detail": (
                f"Energía relativa medida: 5–8 kHz ({pres_rel:+.1f} dB), 8–12 kHz ({bril_rel:+.1f} dB), "
                f"12–16 kHz ({air_rel:+.1f} dB). Indicador potencial de fatiga auditiva en mezcla estéreo."
            ),
            "dominant_band": peak_band,
        })

    # 6. Posibles transitorios agresivos repetitivos en agudos
    if hf_burst >= 0.08 and hf_crest >= 9.0 and max(pres_rel, bril_rel) > high_thresh - 4.0:
        findings.append({
            "code": "possible_aggressive_transients",
            "severity": "moderate" if hf_burst >= 0.16 else "mild",
            "label": "Posibles transitorios repetitivos agresivos en frecuencias altas",
            "detail": (
                f"Ráfagas de alta frecuencia detectadas en {round(hf_burst * 100, 1)}% de las ventanas "
                f"(cresta {hf_crest:.1f} dB; desequilibrio L/R en agudos: {lr_hf_imb:.1f} dB)."
            ),
        })

    # 7. Posible desequilibrio estéreo o exceso lateral en agudos
    if channels >= 2 and (abs(st_bal) >= 2.2 or lr_hf_imb >= 4.5 or hf_side_mid >= 2.0):
        findings.append({
            "code": "possible_stereo_imbalance",
            "severity": "moderate" if (abs(st_bal) >= 4.0 or lr_hf_imb >= 7.0) else "mild",
            "label": "Posible desequilibrio estéreo o lateralidad acentuada",
            "detail": (
                f"Balance L/R global: {st_bal:+.2f} dB | Diferencia L/R en agudos (5–16 kHz): {lr_hf_imb:.1f} dB | "
                f"Relación Side/Mid en agudos: {hf_side_mid:+.1f} dB."
            ),
        })

    # 8. Posible baja compatibilidad mono
    if channels >= 2 and corr < 0.15:
        findings.append({
            "code": "possible_low_mono_compatibility",
            "severity": "moderate" if corr < -0.1 else "mild",
            "label": "Posible baja compatibilidad mono",
            "detail": f"Correlación estéreo medida: {corr:.3f} (riesgo de cancelación parcial en reproducción mono).",
        })

    # 9. Dinámica reducida / posible compresión excesiva (solo informativo; nunca se comprime más!)
    if (lra is not None and lra < 3.0) or (dr is not None and dr < 5.0):
        findings.append({
            "code": "possible_overcompression",
            "severity": "info",
            "label": "Dinámica reducida / posible compresión previa",
            "detail": f"LRA: {lra} LU | Rango dinámico estimado: {dr} dB. Se evitará añadir compresión adicional.",
        })

    actionable_codes = {
        "clipping_detected",
        "high_output_level",
        "possible_excess_bass",
        "possible_harsh_upper_mids",
        "possible_excess_highs",
        "possible_aggressive_transients",
        "possible_stereo_imbalance",
        "possible_low_mono_compatibility",
    }
    actionable = [f for f in findings if f["code"] in actionable_codes]

    if not findings:
        findings.append({
            "code": "tonal_balance_ok",
            "severity": "ok",
            "label": "Balance tonal y técnico adecuado",
            "detail": "No se detectaron defectos técnicos relevantes que justifiquen intervención DSP.",
        })

    needs_opt = len(actionable) > 0 and prof["id"] != "standard"
    summary = (
        "No se detectó necesidad de corrección automática."
        if not needs_opt
        else f"Se detectaron {len(actionable)} indicador(es) técnico(s) candidatos a optimización conservadora."
    )

    return {
        "status": "optimization_suggested" if needs_opt else "balanced_ok",
        "needs_optimization": needs_opt,
        "actionable_count": len(actionable),
        "findings": findings,
        "summary_message": summary,
    }


async def smart_analyze_audio(
    file_path: str,
    *,
    profile_id: str = DEFAULT_PRODUCTION_PROFILE,
    genre_family: str = "general",
    spectrogram_out_path: Optional[str] = None,
) -> Dict[str, Any]:
    """Ejecuta el análisis técnico completo (base Hi-Fi + bandas 2–16 kHz + Mid/Side + fatiga)."""
    base = await hifi.analyze_audio_file(file_path, "adaptive_analysis", generate_spectrogram=bool(spectrogram_out_path))
    async with hifi.ANALYSIS_SEMAPHORE:
        smart = await asyncio.to_thread(_compute_smart_dsp_metrics, file_path, int(base.get("channels") or 2))
    diag = diagnose_audio_findings(base, smart, profile_id=profile_id, genre_family=genre_family)
    return {
        "algorithm_version": ADAPTIVE_ALGORITHM_VERSION,
        "base": base,
        "smart": smart,
        "diagnosis": diag,
    }


# ==============================================================================
# 3. RODRIX ADAPTIVE MASTERING (FASE 4 — CONSERVADOR, VALIDADO ANTES/DESPUÉS)
# ==============================================================================

def plan_adaptive_dsp_chain(
    analysis_bundle: Dict[str, Any],
    *,
    profile_id: str = DEFAULT_PRODUCTION_PROFILE,
) -> Dict[str, Any]:
    """
    Decide de manera transparente y conservadora qué filtros aplicar (o si conservar el original intacto).
    Límites estrictos:
      - Máxima atenuación EQ en cualquier banda: -3.5 dB (nunca oscurece la canción completa).
      - Máximo ajuste de imagen estéreo lateral: slev >= 0.86 (nunca colapsa a mono).
      - Nunca agrega compresión si la dinámica ya es reducida.
    """
    prof = get_production_profile(profile_id)
    if prof["id"] == "standard":
        return {
            "should_process": False,
            "filters": [],
            "use_loudnorm": False,
            "corrections": [],
            "reason": "Perfil Estándar seleccionado: se conserva el audio original sin procesamiento.",
        }

    diag = analysis_bundle.get("diagnosis") or {}
    if not diag.get("needs_optimization"):
        return {
            "should_process": False,
            "filters": [],
            "use_loudnorm": False,
            "corrections": [],
            "reason": "Audio original conservado. No se detectó necesidad de corrección automática.",
        }

    findings = {f["code"]: f for f in (diag.get("findings") or [])}
    base = analysis_bundle.get("base") or {}
    smart = analysis_bundle.get("smart") or {}
    channels = int(base.get("channels") or 2)
    rel = smart.get("band_relative_to_mid_db") or {}

    filters: List[str] = ["aformat=sample_fmts=fltp"]
    corrections: List[Dict[str, Any]] = []
    use_loudnorm = False

    # 1. Limpieza sub-grave suave si hay exceso de graves
    if "possible_excess_bass" in findings:
        sev = findings["possible_excess_bass"]["severity"]
        cut_db = -2.5 if sev == "moderate" else -1.5
        filters.append("highpass=f=28:poles=2")
        filters.append(f"lowshelf=f=110:t=q:w=0.8:g={cut_db:.1f}")
        corrections.append({
            "type": "bass_control",
            "label": "Control moderado de graves",
            "params": {"highpass_hz": 28, "lowshelf_110hz_db": cut_db},
        })

    # 2. Control conservador de medios altos (2–5 kHz) sin apagar la voz
    if "possible_harsh_upper_mids" in findings:
        sev = findings["possible_harsh_upper_mids"]["severity"]
        cut_db = -2.2 if sev == "moderate" else -1.4
        filters.append(f"equalizer=f=3400:t=q:w=1.4:g={cut_db:.1f}")
        corrections.append({
            "type": "upper_mid_smoothing",
            "label": "Suavizado moderado de medios altos (2–5 kHz)",
            "params": {"freq_hz": 3400, "q": 1.4, "gain_db": cut_db},
        })

    # 3. Control selectivo de agudos agresivos / sibilancia / transitorios agudos (5–16 kHz)
    has_highs = "possible_excess_highs" in findings
    has_trans = "possible_aggressive_transients" in findings
    if has_highs or has_trans:
        sev_h = (findings.get("possible_excess_highs") or {}).get("severity", "mild")
        # De-esser conservador orientado a la zona de sibilancias/platillos
        deess_i = 0.28 if (sev_h == "moderate" or has_trans) else 0.18
        filters.append(f"deesser=i={deess_i:.2f}:m=0.35:f=0.55:s=o")
        # Atenuación selectiva conservadora (tope absoluto -3.2 dB)
        bril_rel = float(rel.get("brilliance_8k_12k", -10.0))
        pres_rel = float(rel.get("presence_5k_8k", -10.0))
        eq_params: Dict[str, Any] = {"deesser_intensity": deess_i}
        if bril_rel >= pres_rel:
            cut_h = -2.8 if sev_h == "moderate" else -1.8
            filters.append(f"equalizer=f=9500:t=q:w=1.3:g={cut_h:.1f}")
            eq_params["eq_9500hz_db"] = cut_h
        else:
            cut_h = -2.4 if sev_h == "moderate" else -1.5
            filters.append(f"equalizer=f=6600:t=q:w=1.5:g={cut_h:.1f}")
            eq_params["eq_6600hz_db"] = cut_h
        if float(rel.get("air_12k_16k", -14.0)) > -2.0:
            filters.append("highshelf=f=12500:t=q:w=0.8:g=-1.6")
            eq_params["highshelf_12500hz_db"] = -1.6
        corrections.append({
            "type": "high_freq_fatigue_control",
            "label": "Control moderado de frecuencias altas",
            "params": eq_params,
        })

    # 4. Ajuste estéreo / Mid-Side moderado (nunca colapsa a mono ni introduce fase artificial)
    if channels >= 2 and ("possible_stereo_imbalance" in findings or "possible_low_mono_compatibility" in findings):
        st_bal = float(base.get("stereo_balance_db") or 0.0)
        hf_side_mid = float(smart.get("high_side_to_mid_db", -12.0))
        corr = float(smart.get("stereo_correlation", 1.0))
        st_parts: List[str] = []
        st_meta: Dict[str, Any] = {}
        if abs(st_bal) >= 2.2:
            # Compensar suavemente hacia el centro (máx 45% del desvío, acotado [-0.18, 0.18])
            bal_corr = max(-0.18, min(0.18, round(-st_bal * 0.035, 3)))
            st_parts.append(f"balance_out={bal_corr:.3f}")
            st_meta["balance_out"] = bal_corr
        if hf_side_mid >= 2.0 or corr < 0.15:
            # Reducción lateral muy moderada (0.86..0.92, nunca mono!)
            slev = 0.86 if corr < 0.0 else 0.90
            st_parts.append(f"slev={slev:.2f}")
            st_meta["side_level"] = slev
        if st_parts:
            filters.append("stereotools=" + ":".join(st_parts))
            corrections.append({
                "type": "stereo_coherence",
                "label": "Ajuste moderado de balance y coherencia estéreo",
                "params": st_meta,
            })

    # 5. Control de nivel / True Peak (preservando dinámica: sin compresor extra si ya está comprimida)
    lufs = base.get("integrated_lufs")
    tp = base.get("true_peak_dbtp")
    target_lufs = prof.get("target_lufs")
    needs_level = (
        "clipping_detected" in findings
        or "high_output_level" in findings
        or (tp is not None and tp > -0.8)
    )
    if needs_level and target_lufs is not None:
        # Si ya está por debajo del objetivo y solo tiene picos altos, limitar suavemente sin subir volumen artificialmente
        if lufs is not None and lufs < target_lufs - 1.0 and "clipping_detected" in findings:
            filters.append("alimiter=limit=-1.2dB:attack=5:release=60:level=false")
            corrections.append({
                "type": "true_peak_protection",
                "label": "Control de picos True Peak (-1.2 dBTP) preservando dinámica",
                "params": {"limiter_db": -1.2},
            })
        else:
            use_loudnorm = True
            corrections.append({
                "type": "loudness_leveling",
                "label": f"Nivel de salida ajustado hacia {target_lufs:.0f} LUFS / -1.0 dBTP",
                "params": {"target_lufs": target_lufs, "true_peak_dbtp": -1.0},
            })

    if not corrections:
        return {
            "should_process": False,
            "filters": [],
            "use_loudnorm": False,
            "corrections": [],
            "reason": "Audio original conservado. No se detectó necesidad de corrección automática.",
        }

    return {
        "should_process": True,
        "filters": filters,
        "use_loudnorm": use_loudnorm,
        "target_lufs": target_lufs or -14.0,
        "target_tp": -1.0,
        "corrections": corrections,
        "reason": "Optimización adaptativa conservadora planificada sobre mediciones reales.",
    }


def _finite(value):
    try:
        value = float(value)
        return value if math.isfinite(value) else None
    except (TypeError, ValueError, OverflowError):
        return None


def _validate_targeted_improvement(b_base, a_base, b_smart, a_smart, plan):
    """Reject unverified, ineffective or excessive corrections; not a perceptual score."""
    errors = []
    evidence = []
    corrections = {c.get("type") for c in plan.get("corrections", [])}
    if not corrections:
        return errors, evidence

    def pair(b, a, key):
        x, y = _finite(b.get(key)), _finite(a.get(key))
        if x is None or y is None:
            errors.append(f"Medición no verificable: {key}")
            return None
        return x, y

    def improvement(label, pairs, minimum):
        deltas = [x-y for x,y in pairs if x is not None and y is not None]
        ok = bool(deltas) and max(deltas) >= minimum - 1e-9
        evidence.append({"target": label, "improved": ok, "deltas": deltas})
        if not ok:
            errors.append(f"Sin mejora medible: {label}")

    sr = pair(b_base, a_base, "sample_rate")
    if sr and (sr[0] <= 0 or sr[0] != sr[1]):
        errors.append("Frecuencia de muestreo alterada o inválida.")
    tp = pair(b_base, a_base, "true_peak_dbtp")
    if tp and tp[1] > -0.8:
        errors.append("Margen True Peak insuficiente (objetivo -1 dBTP, tolerancia 0.2 dB).")
    dr = pair(b_base, a_base, "dynamic_range_db")
    if dr and dr[0]-dr[1] > 2.0:
        errors.append("Pérdida de dinámica superior a 2 dB (crest factor aproximado).")
    if b_smart.get("spectral_measurement_valid") is not True or a_smart.get("spectral_measurement_valid") is not True:
        errors.append("Análisis espectral no verificable.")
    if a_smart.get("is_silent") is not False:
        errors.append("Señal procesada silenciosa o no verificable.")
    b_rel = b_smart.get("band_relative_to_mid_db") or {}
    a_rel = a_smart.get("band_relative_to_mid_db") or {}
    highs = ("presence_5k_8k", "brilliance_8k_12k", "air_12k_16k")
    for key in highs:
        q = pair(b_rel, a_rel, key)
        if q and q[0]-q[1] > 5.0:
            errors.append(f"Atenuación excesiva: {key}")
    if "bass_control" in corrections:
        vals = [pair(b_rel,a_rel,k) for k in ("sub_20_80", "bass_80_250")]
        vals = [v for v in vals if v]
        # Only the dominant excessive band counts as evidence.
        improvement("graves", [max(vals, key=lambda v:v[0])] if vals else [], 0.3)
    if "upper_mid_smoothing" in corrections:
        v = pair(b_rel,a_rel,"upper_mid_2k_5k")
        improvement("medios altos", [v] if v else [], 0.3)
    if "high_freq_fatigue_control" in corrections:
        vals = [pair(b_rel,a_rel,k) for k in highs]
        vals = [v for v in vals if v]
        improvement("agudos dominantes", [max(vals,key=lambda v:v[0])] if vals else [], 0.3)
    if "stereo_coherence" in corrections:
        vals = []
        balance = pair(b_base,a_base,"stereo_balance_db")
        side = pair(b_smart,a_smart,"high_side_to_mid_db")
        corr = pair(b_smart,a_smart,"stereo_correlation")
        if balance and abs(balance[0]) >= 2.2:
            vals.append((abs(balance[0]),abs(balance[1])))
        if side and side[0] >= 2.0:
            vals.append(side)
        if corr and corr[0] < 0.15:
            vals.append((-corr[0]*10,-corr[1]*10))
        improvement("coherencia estéreo",vals,0.2)
    if "true_peak_protection" in corrections:
        improvement("picos",[tp] if tp else [],0.3)
    if "loudness_leveling" in corrections:
        loud = pair(b_base,a_base,"integrated_lufs")
        target = _finite(plan.get("target_lufs"))
        vals = []
        if loud and target is not None:
            if abs(loud[0]-target) >= 1.0:
                vals.append((abs(loud[0]-target),abs(loud[1]-target)))
            if tp and tp[0] > -0.8:
                vals.append(tp)
        improvement("nivel de salida", vals, 0.3)
    return errors, evidence


def validate_before_vs_after(
    before_bundle: Dict[str, Any],
    after_bundle: Dict[str, Any],
    plan: Dict[str, Any],
) -> Dict[str, Any]:
    """
    Validación automática posterior (Sección 22).
    Rechaza automáticamente cualquier resultado que degrade métricas críticas.
    """
    b_base = before_bundle.get("base") or {}
    a_base = after_bundle.get("base") or {}
    b_smart = before_bundle.get("smart") or {}
    a_smart = after_bundle.get("smart") or {}

    rejections: List[str] = []

    # 1. Duración preservada
    b_dur = float(b_base.get("duration_sec") or 0.0)
    a_dur = float(a_base.get("duration_sec") or 0.0)
    if b_dur > 0.5 and abs(a_dur - b_dur) > max(0.6, b_dur * 0.02):
        rejections.append(f"Alteración no solicitada de duración ({b_dur:.2f}s -> {a_dur:.2f}s).")

    # 2. Canales preservados
    if int(b_base.get("channels") or 2) != int(a_base.get("channels") or 2):
        rejections.append("Alteración inesperada del número de canales.")

    # 3. Sin clipping nuevo
    b_clips = int(b_base.get("clipping_events") or 0)
    a_clips = int(a_base.get("clipping_events") or 0)
    a_tp = a_base.get("true_peak_dbtp")
    if a_clips > b_clips + 15 or (a_tp is not None and a_tp > -0.1):
        rejections.append(f"El resultado introdujo clipping o True Peak excedido (TP={a_tp} dBTP, clips={a_clips}).")

    # 4. Sin pérdida injustificada de dinámica
    b_dr = b_base.get("dynamic_range_db")
    a_dr = a_base.get("dynamic_range_db")
    if b_dr is not None and a_dr is not None and (float(b_dr) - float(a_dr)) > 3.2:
        rejections.append(f"Pérdida excesiva de rango dinámico ({b_dr} dB -> {a_dr} dB).")

    # 5. Sin desequilibrio estéreo nuevo
    b_st = abs(float(b_base.get("stereo_balance_db") or 0.0))
    a_st = abs(float(a_base.get("stereo_balance_db") or 0.0))
    if a_st > max(2.5, b_st + 1.5):
        rejections.append(f"Desequilibrio estéreo nuevo detectado ({b_st:.2f} dB -> {a_st:.2f} dB).")

    # 6. Sin oscurecimiento excesivo de medios/voz
    b_mid = float((b_smart.get("band_energies_db") or {}).get("mid_800_2k", -24.0))
    a_mid = float((a_smart.get("band_energies_db") or {}).get("mid_800_2k", -24.0))
    b_bril = float((b_smart.get("band_relative_to_mid_db") or {}).get("brilliance_8k_12k", -10.0))
    a_bril = float((a_smart.get("band_relative_to_mid_db") or {}).get("brilliance_8k_12k", -10.0))
    if (b_bril - a_bril) > 6.5:
        rejections.append(f"Reducción tonal excesiva en agudos ({b_bril:.1f} -> {a_bril:.1f} dB rel.).")
    if a_smart.get("is_silent") and not b_smart.get("is_silent"):
        rejections.append("La señal procesada quedó silenciosa o corrupta.")

    target_errors, evidence = _validate_targeted_improvement(b_base, a_base, b_smart, a_smart, plan)
    rejections.extend(target_errors)
    passed = len(rejections) == 0
    return {
        "passed": passed,
        "rejections": rejections,
        "targeted_improvements": evidence,
        "comparison": {
            "lufs_before": b_base.get("integrated_lufs"),
            "lufs_after": a_base.get("integrated_lufs"),
            "true_peak_before": b_base.get("true_peak_dbtp"),
            "true_peak_after": a_base.get("true_peak_dbtp"),
            "dynamic_range_before": b_dr,
            "dynamic_range_after": a_dr,
            "lra_before": b_base.get("lra"),
            "lra_after": a_base.get("lra"),
            "clipping_before": b_clips,
            "clipping_after": a_clips,
            "stereo_balance_before": b_base.get("stereo_balance_db"),
            "stereo_balance_after": a_base.get("stereo_balance_db"),
            "correlation_before": b_smart.get("stereo_correlation"),
            "correlation_after": a_smart.get("stereo_correlation"),
            "brilliance_rel_before": b_bril,
            "brilliance_rel_after": a_bril,
            "duration_before": b_dur,
            "duration_after": a_dur,
        },
        "note": (
            "Validación técnica aprobada (no implica superioridad auditiva definitiva; escuchá en A/B)."
            if passed
            else "Resultado descartado automáticamente para proteger la naturalidad del original."
        ),
    }


async def _await_render(fn):
    task = asyncio.create_task(asyncio.to_thread(fn))
    try:
        return await asyncio.shield(task)
    except asyncio.CancelledError:
        # The thread cannot be cancelled; wait before removing its output.
        try:
            await asyncio.shield(task)
        except Exception:
            pass
        raise


async def run_adaptive_mastering(
    input_path: str,
    output_dir: str,
    *,
    profile_id: str = DEFAULT_PRODUCTION_PROFILE,
    genre_family: str = "general",
    output_format: str = "wav",
    bit_depth: int = 16,
    force_bypass: bool = False,
) -> Dict[str, Any]:
    """
    Pipeline completo: Smart Audio Analysis -> Planificación conservadora ->
    Procesamiento FFmpeg acotado (HEAVY_FFMPEG_SEMAPHORE) -> Re-análisis y validación.
    """
    if not input_path or not os.path.exists(input_path):
        raise FileNotFoundError("Archivo de origen no disponible para análisis/optimización.")

    before = await smart_analyze_audio(input_path, profile_id=profile_id, genre_family=genre_family)
    if force_bypass:
        return {
            "algorithm_version": ADAPTIVE_ALGORITHM_VERSION,
            "profile_id": profile_id,
            "decision": "keep_original",
            "recommended_version": "original",
            "status_message": "Audio original conservado (bypass solicitado).",
            "before_analysis": before,
            "after_analysis": None,
            "plan": {"should_process": False, "corrections": [], "reason": "Bypass explícito."},
            "validation": None,
            "output_path": None,
            "output_sha256": None,
        }

    plan = plan_adaptive_dsp_chain(before, profile_id=profile_id)
    if not plan["should_process"]:
        return {
            "algorithm_version": ADAPTIVE_ALGORITHM_VERSION,
            "profile_id": profile_id,
            "decision": "keep_original",
            "recommended_version": "original",
            "status_message": plan["reason"],
            "before_analysis": before,
            "after_analysis": None,
            "plan": plan,
            "validation": None,
            "output_path": None,
            "output_sha256": None,
        }

    os.makedirs(output_dir, exist_ok=True)
    src_sr = int((before.get("base") or {}).get("sample_rate") or 0)
    if src_sr <= 0:
        raise ValueError("Frecuencia de origen no verificable")
    # Preservar la frecuencia de muestreo original sin sobremuestreo artificial
    out_sr = src_sr
    ext = "flac" if output_format == "flac" else ("mp3" if output_format == "mp3" else "wav")
    out_path = os.path.join(output_dir, f"adaptive_{uuid.uuid4().hex[:12]}.{ext}")

    keep_output = False
    try:
        filter_parts = list(plan["filters"])
        if plan.get("use_loudnorm"):
            t_i = float(plan.get("target_lufs", -14.0))
            t_tp = float(plan.get("target_tp", -1.0))
            # Medición de 1ra pasada loudnorm sobre la cadena previa
            pass1_chain = ",".join(filter_parts + [f"loudnorm=I={t_i:.1f}:TP={t_tp:.1f}:LRA=11:print_format=json"])
            async with hifi.HEAVY_FFMPEG_SEMAPHORE:
                def _run_two_pass():
                    p1 = subprocess.run(
                        [hifi.FFMPEG_BIN, "-v", "info", "-i", input_path, "-af", pass1_chain, "-f", "null", "-"],
                        stdout=subprocess.PIPE,
                        stderr=subprocess.PIPE,
                        text=True,
                        timeout=90,
                    )
                    p1.check_returncode()
                    measured = hifi._parse_loudnorm_json(p1.stderr or "") if hasattr(hifi, "_parse_loudnorm_json") else None
                    if not measured:
                        # Parse inline JSON fallback
                        m = re.search(r"\{\s*\"input_i\"[\s\S]*?\}", p1.stderr or "")
                        if m:
                            import json as _json
                            try:
                                measured = _json.loads(m.group(0))
                            except Exception:
                                measured = None
                    if measured and all(_finite(measured.get(k)) is not None for k in ("input_i", "input_lra", "input_tp", "input_thresh", "target_offset")):
                        ln2 = (
                            f"loudnorm=I={t_i:.1f}:TP={t_tp:.1f}:LRA=11:linear=true:"
                            f"measured_I={measured['input_i']}:measured_LRA={measured['input_lra']}:"
                            f"measured_TP={measured['input_tp']}:measured_thresh={measured['input_thresh']}:"
                            f"offset={measured.get('target_offset', '0.0')}"
                        )
                    else:
                        raise ValueError("Medición loudnorm no disponible; no se aplica normalización sin evidencia")

                    final_filters = list(filter_parts) + [ln2]
                    if ext == "wav" and bit_depth == 16:
                        final_filters.append(f"aresample={out_sr}:dither_method=triangular")
                    cmd = [hifi.FFMPEG_BIN, "-y", "-v", "error", "-i", input_path, "-af", ",".join(final_filters), "-ar", str(out_sr)]
                    if ext == "wav":
                        cmd.extend(["-c:a", "pcm_s24le" if bit_depth == 24 else "pcm_s16le"])
                    elif ext == "flac":
                        cmd.extend(["-c:a", "flac", "-compression_level", "6"])
                    else:
                        cmd.extend(["-c:a", "libmp3lame", "-b:a", "320k"])
                    cmd.append(out_path)
                    subprocess.run(cmd, check=True, stdout=subprocess.PIPE, stderr=subprocess.PIPE, timeout=120)

                await _await_render(_run_two_pass)
        else:
            async with hifi.HEAVY_FFMPEG_SEMAPHORE:
                def _run_single_pass():
                    final_filters = list(filter_parts)
                    if ext == "wav" and bit_depth == 16:
                        final_filters.append(f"aresample={out_sr}:dither_method=triangular")
                    cmd = [hifi.FFMPEG_BIN, "-y", "-v", "error", "-i", input_path, "-af", ",".join(final_filters), "-ar", str(out_sr)]
                    if ext == "wav":
                        cmd.extend(["-c:a", "pcm_s24le" if bit_depth == 24 else "pcm_s16le"])
                    elif ext == "flac":
                        cmd.extend(["-c:a", "flac", "-compression_level", "6"])
                    else:
                        cmd.extend(["-c:a", "libmp3lame", "-b:a", "320k"])
                    cmd.append(out_path)
                    subprocess.run(cmd, check=True, stdout=subprocess.PIPE, stderr=subprocess.PIPE, timeout=120)

                await _await_render(_run_single_pass)

        # Re-análisis y validación automática obligatoria
        try:
            after = await smart_analyze_audio(out_path, profile_id=profile_id, genre_family=genre_family)
            validation = validate_before_vs_after(before, after, plan)
        except Exception:
            try:
                os.remove(out_path)
            except OSError:
                pass
            raise

        if not validation["passed"]:
            try:
                if os.path.exists(out_path):
                    os.remove(out_path)
            except Exception:
                pass
            return {
                "algorithm_version": ADAPTIVE_ALGORITHM_VERSION,
                "profile_id": profile_id,
                "decision": "rejected_keep_original",
                "recommended_version": "original",
                "status_message": "Se recomienda conservar el original (la optimización fue descartada por validación técnica).",
                "before_analysis": before,
                "after_analysis": after,
                "plan": plan,
                "validation": validation,
                "output_path": None,
                "output_sha256": None,
            }

        sha = await asyncio.to_thread(hifi.compute_file_sha256, out_path)
        corr_labels = [c["label"] for c in plan["corrections"]]
        msg = " · ".join(corr_labels[:3]) if corr_labels else "Optimización tonal aplicada."

        result = {
            "algorithm_version": ADAPTIVE_ALGORITHM_VERSION,
            "profile_id": profile_id,
            "decision": "optimized",
            "recommended_version": "optimized",
            "status_message": msg,
            "before_analysis": before,
            "after_analysis": after,
            "plan": plan,
            "validation": validation,
            "output_path": out_path,
            "output_sha256": sha,
        }
        keep_output = True
        return result
    finally:
        if not keep_output:
            try:
                os.remove(out_path)
            except FileNotFoundError:
                pass
