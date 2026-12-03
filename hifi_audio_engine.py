# -*- coding: utf-8 -*-
"""
RODRIX MUSIC STUDIO 3.0.0 — MOTOR RODRIX HI-FI
Análisis técnico real (FFprobe/FFmpeg/PCM FFT), clasificación estricta de procedencia,
preservación inmutable de originales, masterización profesional multipaso (13 perfiles),
conversión transparente con dithering y cliente oficial UdioAPI WAV (`/api/v2/wav/generate`).

Diseñado para ejecutarse de forma segura dentro del límite de 512 MB de RAM en Render:
  - Semáforos globales de concurrencia (`HEAVY_FFMPEG_SEMAPHORE = 1`, `ANALYSIS_SEMAPHORE = 2`).
  - SHA-256 y descargas por streaming en bloques de 64–256 KB (nunca carga WAV enteros en RAM).
  - Análisis espectral en ventanas PCM monofónicas acotadas (< 6 MB RAM pico).
  - Espectrograma renderizado directo a disco por FFmpeg `showspectrumpic`.
"""

from __future__ import annotations

import asyncio
import datetime
import hashlib
import ipaddress
import json
import math
import os
import re
import shutil
import socket
import subprocess
import uuid
from typing import Any, Callable, Dict, List, Optional, Tuple
from urllib.parse import urlparse

import httpx
import numpy as np

import studio_store

# Límites de concurrencia para proteger instancias Render de 512 MB RAM
HEAVY_FFMPEG_SEMAPHORE = asyncio.Semaphore(1)
ANALYSIS_SEMAPHORE = asyncio.Semaphore(2)

STUDIO_ASSETS_DIR = os.environ.get("RODRIX_STUDIO_ASSETS_DIR", "studio_assets")
STUDIO_CACHE_DIR = os.environ.get("RODRIX_STUDIO_CACHE_DIR", "studio_cache")
SPECTROGRAM_DIR = os.path.join(STUDIO_CACHE_DIR, "spectrograms")

os.makedirs(STUDIO_ASSETS_DIR, exist_ok=True)
os.makedirs(SPECTROGRAM_DIR, exist_ok=True)

UDIO_WAV_GENERATE_URL = "https://udioapi.pro/api/v2/wav/generate"
UDIO_WAV_STATUS_URL = "https://udioapi.pro/api/v2/wav/status"
UDIO_CREDITS_URL = "https://udioapi.pro/api/v2/credits"

LOSSY_CODECS = {"mp3", "aac", "opus", "vorbis", "wmav2", "mp2", "ac3", "eac3"}
LOSSLESS_CODECS = {"pcm_s16le", "pcm_s24le", "pcm_s32le", "pcm_f32le", "pcm_s16be", "pcm_s24be", "flac", "alac", "wavpack"}


def _which_bin(name: str) -> str:
    local_exe = os.path.join(os.path.dirname(os.path.abspath(__file__)), f"{name}.exe")
    if os.path.exists(local_exe):
        return local_exe
    found = shutil.which(name)
    if found:
        return found
    return name


FFMPEG_BIN = _which_bin("ffmpeg")
FFPROBE_BIN = _which_bin("ffprobe")


def compute_file_sha256(file_path: str, chunk_size: int = 262144) -> str:
    """Calcula SHA-256 por streaming en bloques de 256 KB sin cargar el archivo completo en RAM."""
    h = hashlib.sha256()
    with open(file_path, "rb") as f:
        while True:
            chunk = f.read(chunk_size)
            if not chunk:
                break
            h.update(chunk)
    return h.hexdigest()


def is_safe_remote_url(url: str) -> Tuple[bool, str]:
    """Protección anti-SSRF estricta para descargas remotas de audio/imágenes."""
    try:
        parsed = urlparse(str(url or "").strip())
        if parsed.scheme not in ("https", "http"):
            return False, "Esquema URL no permitido (solo http/https)."
        host = (parsed.hostname or "").strip().lower()
        if not host or host in ("localhost", "127.0.0.1", "0.0.0.0", "::1", "169.254.169.254", "metadata.google.internal"):
            return False, "Host interno o de metadatos bloqueado por seguridad."
        try:
            ip_obj = ipaddress.ip_address(host)
            if ip_obj.is_private or ip_obj.is_loopback or ip_obj.is_link_local or ip_obj.is_reserved or ip_obj.is_multicast:
                return False, "Dirección IP privada o reservada bloqueada."
        except ValueError:
            # Resolver DNS y verificar que no apunte a IP privada
            try:
                infos = socket.getaddrinfo(host, parsed.port or (443 if parsed.scheme == "https" else 80))
                for info in infos:
                    addr = info[4][0]
                    ip_obj = ipaddress.ip_address(addr)
                    if ip_obj.is_private or ip_obj.is_loopback or ip_obj.is_link_local or ip_obj.is_reserved:
                        return False, "El dominio resuelve a una IP privada bloqueada."
            except Exception:
                # Si DNS falla en entorno sin red, rechazar silenciosamente en runtime
                return False, "No se pudo resolver el host remoto de manera segura."
        return True, ""
    except Exception as e:
        return False, f"URL inválida: {e}"


def classify_provenance(
    codec: str,
    file_format: str,
    origin: str = "library",
    source_provenance: Optional[str] = None,
    is_mastered: bool = False,
    provider_verified_lossless: bool = False,
) -> Tuple[str, str]:
    """
    Clasificación verificable y estricta de procedencia sonora (Sección 6).
    NUNCA clasifica como 'Original sin pérdidas verificado' basándose solo en
    extensión WAV/FLAC, 24 bits, 96 kHz, bitrate elevado o tamaño del archivo.

    Retorna: (provenance_category, provenance_verification_level)
    """
    c = str(codec or "").strip().lower()
    fmt = str(file_format or "").strip().lower().lstrip(".")
    orig = str(origin or "library").strip().lower()
    src_p = str(source_provenance or "").strip().lower()

    if is_mastered:
        return "professional_master", "processed_by_rodrix_mastering"

    if orig in ("user_upload", "user_import", "user"):
        return "user_audio", "user_authorized_source"

    if orig in ("udio_wav_api", "provider_wav"):
        if provider_verified_lossless:
            return "verified_lossless_original", "provider_lossless_verified"
        return "provider_wav", "provider_wav_unverified_pre_pcm_origin"

    # Si deriva explícitamente de una fuente comprimida o de una biblioteca MP3 existente
    if src_p in ("compressed_original", "converted_wav", "converted_flac"):
        if fmt == "flac" or c == "flac":
            return "converted_flac", "transcoded_from_compressed_source"
        if fmt == "wav" or c.startswith("pcm_"):
            return "converted_wav", "transcoded_from_compressed_source"
        return "compressed_original", "detected_lossy_codec"

    # Códecs con pérdida -> SIEMPRE original comprimido
    if c in LOSSY_CODECS or fmt in ("mp3", "m4a", "aac", "ogg", "opus"):
        return "compressed_original", "detected_lossy_codec"

    # Códecs PCM/FLAC sin origen sin pérdidas comprobado del proveedor
    if c in LOSSLESS_CODECS or fmt in ("wav", "flac"):
        if provider_verified_lossless:
            return "verified_lossless_original", "provider_lossless_verified"
        if orig in ("conversion", "local_transcode"):
            return ("converted_flac" if (fmt == "flac" or c == "flac") else "converted_wav"), "local_transcode_not_native_lossless"
        return "provider_wav", "pcm_or_flac_without_lossless_chain_proof"

    return "compressed_original", "detected_from_file"


def probe_audio_metadata(file_path: str) -> Dict[str, Any]:
    """Ejecuta FFprobe real sobre un archivo de audio y devuelve metadatos técnicos exactos."""
    if not file_path or not os.path.exists(file_path):
        raise FileNotFoundError("Archivo de audio no encontrado.")
    size_bytes = os.path.getsize(file_path)
    if size_bytes < 64:
        raise ValueError("Archivo de audio vacío o corrupto (< 64 bytes).")

    cmd = [
        FFPROBE_BIN,
        "-v", "error",
        "-show_format",
        "-show_streams",
        "-select_streams", "a:0",
        "-print_format", "json",
        file_path,
    ]
    proc = subprocess.run(cmd, capture_output=True, text=True, timeout=25)
    if proc.returncode != 0:
        raise ValueError(f"FFprobe rechazó el archivo (posiblemente corrupto): {proc.stderr.strip()[:220]}")

    data = json.loads(proc.stdout or "{}")
    streams = data.get("streams") or []
    fmt_info = data.get("format") or {}
    if not streams:
        raise ValueError("El archivo no contiene pistas de audio válidas.")

    st = streams[0]
    codec = str(st.get("codec_name") or "").lower()
    raw_fmt = str(fmt_info.get("format_name") or "").split(",")[0].lower()
    ext = os.path.splitext(file_path)[1].lower().lstrip(".")
    # Container/codec comes from FFprobe, not the cache filename or .part suffix.
    fmt = {"mov": "m4a", "matroska": "mka", "asf": "wma"}.get(raw_fmt, raw_fmt) or codec or ext

    sample_rate = int(st.get("sample_rate") or 0)
    channels = int(st.get("channels") or 0)
    duration_sec = float(st.get("duration") or fmt_info.get("duration") or 0.0)
    bitrate = int(st.get("bit_rate") or fmt_info.get("bit_rate") or 0)
    if bitrate == 0 and duration_sec > 0:
        bitrate = int((size_bytes * 8) / duration_sec)

    # Profundidad de bits: SOLO cuando aplica realmente (PCM/FLAC/ALAC), nunca inventada en MP3/AAC
    bit_depth: Optional[int] = None
    if codec not in LOSSY_CODECS:
        raw_bits = int(st.get("bits_per_raw_sample") or 0)
        samp_bits = int(st.get("bits_per_sample") or 0)
        if raw_bits > 0:
            bit_depth = raw_bits
        elif samp_bits > 0:
            bit_depth = samp_bits
        elif codec == "pcm_s16le":
            bit_depth = 16
        elif codec == "pcm_s24le":
            bit_depth = 24
        elif codec in ("pcm_s32le", "pcm_f32le"):
            bit_depth = 32

    return {
        "format": fmt,
        "codec": codec,
        "codec_long_name": str(st.get("codec_long_name") or ""),
        "sample_rate": sample_rate,
        "bit_depth": bit_depth,
        "bitrate": bitrate,
        "channels": channels,
        "channel_layout": str(st.get("channel_layout") or ("stereo" if channels == 2 else "mono")),
        "duration_sec": round(duration_sec, 3),
        "size_bytes": size_bytes,
    }


def _measure_ebur128_and_astats(file_path: str) -> Dict[str, Any]:
    """
    Mide LUFS integrado, LRA, True Peak dBTP (vía loudnorm JSON), RMS, Max Peak,
    eventos de clipping y balance estéreo L/R (vía astats) en una única pasada ligera de FFmpeg.
    """
    # 1. Loudness EBU R128 + True Peak exacto vía loudnorm print_format=json
    cmd_ln = [
        FFMPEG_BIN, "-hide_banner", "-nostats", "-threads", "1",
        "-i", file_path,
        "-af", "loudnorm=I=-14:TP=-1.0:LRA=11:print_format=json",
        "-f", "null", "-",
    ]
    p_ln = subprocess.run(cmd_ln, capture_output=True, text=True, timeout=55)
    ln_json: Dict[str, Any] = {}
    if p_ln.stderr:
        m = re.search(r"\{\s*\"input_i\"[\s\S]*?\}", p_ln.stderr)
        if m:
            try:
                ln_json = json.loads(m.group(0))
            except Exception:
                ln_json = {}

    def _fval(key: str) -> Optional[float]:
        v = ln_json.get(key)
        if v is None:
            return None
        try:
            fv = float(v)
            if math.isnan(fv) or math.isinf(fv) or fv < -99.0:
                return None
            return round(fv, 2)
        except Exception:
            return None

    integrated_lufs = _fval("input_i")
    true_peak_dbtp = _fval("input_tp")
    lra = _fval("input_lra")
    input_thresh = _fval("input_thresh")

    # 2. astats: RMS, Peak, Clipping (Number of Infs/NaNs o Peak >= -0.05 dBFS + Flat factor), balance L/R
    cmd_as = [
        FFMPEG_BIN, "-hide_banner", "-nostats", "-threads", "1",
        "-i", file_path,
        "-af", "astats=metadata=0:reset=0",
        "-f", "null", "-",
    ]
    p_as = subprocess.run(cmd_as, capture_output=True, text=True, timeout=55)
    err_as = p_as.stderr or ""

    ch_rms: List[float] = []
    overall_rms: Optional[float] = None
    overall_peak: Optional[float] = None
    flat_factor: float = 0.0
    in_overall = False
    for line in err_as.splitlines():
        s = line.strip()
        if "Overall" in s:
            in_overall = True
        m_rms = re.search(r"RMS level dB:\s*(-?\d+(?:\.\d+)?)", s)
        if m_rms:
            val = float(m_rms.group(1))
            if not math.isinf(val) and not math.isnan(val):
                if in_overall:
                    overall_rms = round(val, 2)
                else:
                    ch_rms.append(val)
        m_pk = re.search(r"Peak level dB:\s*(-?\d+(?:\.\d+)?)", s)
        if m_pk and in_overall:
            val = float(m_pk.group(1))
            if not math.isinf(val) and not math.isnan(val):
                overall_peak = round(val, 2)
        m_ff = re.search(r"Flat factor:\s*([\d\.]+)", s)
        if m_ff and in_overall:
            try:
                flat_factor = float(m_ff.group(1))
            except Exception:
                pass

    stereo_balance_db: Optional[float] = None
    if len(ch_rms) >= 2:
        # Positivo = canal derecho más fuerte; negativo = canal izquierdo más fuerte
        stereo_balance_db = round(ch_rms[1] - ch_rms[0], 2)

    # Detección de posibles eventos de clipping
    clipping_events = 0
    if true_peak_dbtp is not None and true_peak_dbtp >= -0.05:
        clipping_events += max(1, int(round((true_peak_dbtp + 0.1) * 10)))
    if overall_peak is not None and overall_peak >= -0.02 and flat_factor > 1.5:
        clipping_events += int(round(flat_factor))

    # Metodología explícita de rango dinámico: PLR (Peak-to-Loudness Ratio = True Peak - LUFS Integrado)
    dynamic_range_db: Optional[float] = None
    if true_peak_dbtp is not None and integrated_lufs is not None:
        dynamic_range_db = round(true_peak_dbtp - integrated_lufs, 2)

    return {
        "integrated_lufs": integrated_lufs,
        "true_peak_dbtp": true_peak_dbtp,
        "lra": lra,
        "input_thresh": input_thresh,
        "rms_db": overall_rms,
        "max_peak_db": overall_peak,
        "clipping_events": clipping_events,
        "dynamic_range_db": dynamic_range_db,
        "dynamic_range_method": "PLR (True Peak dBTP - Integrated LUFS) + EBU R128 LRA",
        "stereo_balance_db": stereo_balance_db,
        "stereo_correlation": None,  # Se calcula abajo en muestreo PCM si es estéreo
    }


def _compute_waveform_spectrum_and_correlation(file_path: str, channels: int = 2) -> Tuple[List[float], List[Dict[str, Any]], Optional[float]]:
    """
    Calcula picos reales de waveform (120 barras), espectro real de 32 bandas logarítmicas
    (20 Hz – 20 kHz) y correlación estéreo real mediante lectura PCM en bloques acotados (< 6 MB RAM).
    """
    sample_rate = 44100
    out_ch = 2 if channels >= 2 else 1
    cmd = [
        FFMPEG_BIN, "-v", "error", "-threads", "1",
        "-i", file_path,
        "-ac", str(out_ch),
        "-ar", str(sample_rate),
        "-f", "f32le",
        "pipe:1",
    ]
    proc = subprocess.Popen(cmd, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL)
    frame_samples = 4096
    bytes_per_block = frame_samples * out_ch * 4

    fft_size = 4096
    window = np.hanning(fft_size).astype(np.float32)
    freqs = np.fft.rfftfreq(fft_size, d=1.0 / sample_rate)
    band_edges = np.geomspace(20.0, 20000.0, 33)
    band_accum = np.zeros(32, dtype=np.float64)
    fft_frames = 0

    block_peaks: List[float] = []
    corr_num = 0.0
    corr_den_l = 0.0
    corr_den_r = 0.0

    try:
        while True:
            raw = proc.stdout.read(bytes_per_block) if proc.stdout else b""
            if not raw:
                break
            rem = len(raw) % (out_ch * 4)
            if rem:
                raw = raw[:-rem]
            if not raw:
                break
            arr = np.frombuffer(raw, dtype=np.float32)
            if out_ch == 2:
                lr = arr.reshape(-1, 2)
                left = lr[:, 0]
                right = lr[:, 1]
                mono = 0.5 * (left + right)
                corr_num += float(np.dot(left, right))
                corr_den_l += float(np.dot(left, left))
                corr_den_r += float(np.dot(right, right))
            else:
                mono = arr

            pk = float(np.max(np.abs(mono))) if mono.size else 0.0
            block_peaks.append(min(1.0, pk))

            if mono.size == fft_size and (fft_frames % 2 == 0):
                mag = np.abs(np.fft.rfft(mono * window)) / (fft_size / 2.0)
                for b in range(32):
                    mask = (freqs >= band_edges[b]) & (freqs < band_edges[b + 1])
                    if np.any(mask):
                        band_accum[b] += float(np.mean(mag[mask]))
                fft_frames += 1
    finally:
        if proc.stdout:
            proc.stdout.close()
        try:
            proc.wait(timeout=15)
        except Exception:
            proc.kill()

    # Reducir block_peaks a exactamente 120 barras
    if not block_peaks:
        waveform_peaks = [0.0] * 120
    else:
        arr_pk = np.array(block_peaks, dtype=np.float32)
        bins = np.array_split(arr_pk, 120)
        waveform_peaks = [round(float(np.max(b)) if b.size else 0.0, 4) for b in bins]

    # Convertir espectro a dBFS aproximado (-90 a 0 dB) con etiquetas reales de frecuencia
    spectrum_bins: List[Dict[str, Any]] = []
    if fft_frames > 0:
        avg_mags = band_accum / fft_frames
        for b in range(32):
            center_hz = int(round(math.sqrt(band_edges[b] * band_edges[b + 1])))
            mag = max(1e-6, float(avg_mags[b]))
            db = max(-90.0, min(0.0, 20.0 * math.log10(mag)))
            spectrum_bins.append({"hz": center_hz, "db": round(db, 1)})

    stereo_corr: Optional[float] = None
    if out_ch == 2 and corr_den_l > 1e-12 and corr_den_r > 1e-12:
        stereo_corr = round(max(-1.0, min(1.0, corr_num / math.sqrt(corr_den_l * corr_den_r))), 3)

    return waveform_peaks, spectrum_bins, stereo_corr


def _render_spectrogram_png(file_path: str, out_png_path: str) -> str:
    """Genera espectrograma real directamente a disco vía FFmpeg sin ocupar RAM en Python."""
    os.makedirs(os.path.dirname(os.path.abspath(out_png_path)), exist_ok=True)
    cmd = [
        FFMPEG_BIN, "-y", "-v", "error", "-threads", "1",
        "-i", file_path,
        "-lavfi", "showspectrumpic=s=960x300:legend=1:color=magma:scale=log:fscale=log",
        out_png_path,
    ]
    proc = subprocess.run(cmd, capture_output=True, text=True, timeout=45)
    if proc.returncode == 0 and os.path.exists(out_png_path) and os.path.getsize(out_png_path) > 500:
        return out_png_path
    return ""


async def analyze_audio_file(
    file_path: str,
    asset_id: str,
    provenance_category: str = "compressed_original",
    generate_spectrogram: bool = True,
) -> Dict[str, Any]:
    """Ejecuta el análisis completo Hi-Fi protegido por semáforo de concurrencia."""
    async with ANALYSIS_SEMAPHORE:
        meta = await asyncio.to_thread(probe_audio_metadata, file_path)
        sha256 = await asyncio.to_thread(compute_file_sha256, file_path)
        loud = await asyncio.to_thread(_measure_ebur128_and_astats, file_path)
        waveform_peaks, spectrum_bins, stereo_corr = await asyncio.to_thread(
            _compute_waveform_spectrum_and_correlation, file_path, meta["channels"]
        )
        loud["stereo_correlation"] = stereo_corr

        spec_path = ""
        if generate_spectrogram:
            safe_aid = re.sub(r"[^a-zA-Z0-9_-]", "", str(asset_id)) or uuid.uuid4().hex[:12]
            spec_target = os.path.join(SPECTROGRAM_DIR, f"{safe_aid}.png")
            spec_path = await asyncio.to_thread(_render_spectrogram_png, file_path, spec_target)

        data_sources = {
            "format_codec_sr_bitrate": "measured_by_ffprobe",
            "bit_depth": "measured_by_ffprobe" if meta["bit_depth"] is not None else "not_applicable_lossy_codec",
            "lufs_lra_true_peak": "measured_by_ffmpeg_ebur128",
            "rms_peak_clipping_balance": "measured_by_ffmpeg_astats",
            "waveform_spectrum_correlation": "computed_from_pcm_fft",
            "spectrogram": "rendered_by_ffmpeg_showspectrumpic" if spec_path else "unavailable",
            "provenance": "classified_from_origin_and_codec_chain",
        }

        return {
            **meta,
            **loud,
            "sha256": sha256,
            "provenance_category": provenance_category,
            "provenance_label": studio_store.PROVENANCE_LABELS_ES.get(provenance_category, provenance_category),
            "waveform_peaks": waveform_peaks,
            "spectrum_bins": spectrum_bins,
            "spectrogram_path": spec_path,
            "data_sources": data_sources,
            "analyzed_at": datetime.datetime.now(datetime.timezone.utc).replace(microsecond=0).isoformat(),
        }


# ==============================================================================
# MASTERIZACIÓN PROFESIONAL HI-FI (13 PERFILES + CONTROLES REALES + DITHERING)
# ==============================================================================
def merge_mastering_params(profile_id: str, overrides: Optional[Dict[str, Any]] = None) -> Dict[str, Any]:
    base = dict(studio_store.BUILTIN_MASTERING_BY_ID.get(profile_id, studio_store.BUILTIN_MASTERING_BY_ID["master_natural"])["params"])
    if isinstance(overrides, dict):
        for k, v in overrides.items():
            if v is not None:
                base[k] = v
    # Sanitizar rangos seguros para evitar distorsión/crash de FFmpeg
    def _clamp(val, lo, hi, default):
        try:
            return max(lo, min(hi, float(val)))
        except Exception:
            return default

    if base.get("bypass"):
        return {"bypass": True}

    out = {
        "bypass": False,
        "target_lufs": _clamp(base.get("target_lufs"), -24.0, -7.0, -14.0) if base.get("target_lufs") is not None else None,
        "true_peak_db": _clamp(base.get("true_peak_db"), -3.0, -0.3, -1.0),
        "lra": _clamp(base.get("lra"), 4.0, 18.0, 10.0),
        "eq_low_db": _clamp(base.get("eq_low_db"), -10.0, 10.0, 0.0),
        "eq_mid_db": _clamp(base.get("eq_mid_db"), -10.0, 10.0, 0.0),
        "eq_high_db": _clamp(base.get("eq_high_db"), -10.0, 10.0, 0.0),
        "tilt_db": _clamp(base.get("tilt_db"), -4.0, 4.0, 0.0),
        "comp_ratio": _clamp(base.get("comp_ratio"), 1.0, 6.0, 2.0),
        "comp_threshold_db": _clamp(base.get("comp_threshold_db"), -36.0, -6.0, -20.0),
        "stereo_width": _clamp(base.get("stereo_width"), 0.5, 2.0, 1.0),
        "limiter_ceiling_db": _clamp(base.get("limiter_ceiling_db"), -3.0, -0.2, -1.0),
        "gain_db": _clamp(base.get("gain_db"), -12.0, 12.0, 0.0),
        "fade_in_sec": _clamp(base.get("fade_in_sec"), 0.0, 15.0, 0.0),
        "fade_out_sec": _clamp(base.get("fade_out_sec"), 0.0, 20.0, 0.0),
    }
    return out


def build_hifi_master_filter_chain(
    params: Dict[str, Any],
    duration_sec: float,
    loudnorm_measured: Optional[Dict[str, Any]] = None,
    apply_dither: bool = False,
) -> str:
    """Construye la cadena FFmpeg profesional de masterización sin clipping ni distorsión."""
    if params.get("bypass"):
        return ""
    filters: List[str] = ["highpass=f=24"]

    # Ganancia de entrada
    g = float(params.get("gain_db") or 0.0)
    if abs(g) >= 0.05:
        filters.append(f"volume={g:.2f}dB")

    # EQ 3 bandas + balance tonal (tilt)
    tilt = float(params.get("tilt_db") or 0.0)
    low_g = float(params.get("eq_low_db") or 0.0) - (tilt * 0.5)
    mid_g = float(params.get("eq_mid_db") or 0.0)
    high_g = float(params.get("eq_high_db") or 0.0) + (tilt * 0.5)

    if abs(low_g) >= 0.1:
        filters.append(f"lowshelf=f=105:g={low_g:.2f}")
    if abs(mid_g) >= 0.1:
        filters.append(f"equalizer=f=1200:t=q:w=1.0:g={mid_g:.2f}")
    if abs(high_g) >= 0.1:
        filters.append(f"highshelf=f=8500:g={high_g:.2f}")

    # Compresión musical
    ratio = float(params.get("comp_ratio") or 1.0)
    thresh = float(params.get("comp_threshold_db") or -20.0)
    if ratio > 1.05:
        filters.append(f"acompressor=threshold={thresh:.1f}dB:ratio={ratio:.2f}:attack=20:release=220:makeup=1")

    # Imagen estéreo
    width = float(params.get("stereo_width") or 1.0)
    if abs(width - 1.0) >= 0.02:
        filters.append(f"extrastereo=m={width:.2f}")

    # Loudness objetivo (dos pasadas si tenemos medición real, una pasada si no)
    target_lufs = params.get("target_lufs")
    tp = float(params.get("true_peak_db") or -1.0)
    lra = float(params.get("lra") or 10.0)
    if target_lufs is not None:
        if loudnorm_measured and loudnorm_measured.get("input_i") is not None:
            filters.append(
                f"loudnorm=I={float(target_lufs):.1f}:TP={tp:.1f}:LRA={lra:.1f}"
                f":measured_I={loudnorm_measured['input_i']}"
                f":measured_LRA={loudnorm_measured['input_lra']}"
                f":measured_TP={loudnorm_measured['input_tp']}"
                f":measured_thresh={loudnorm_measured['input_thresh']}"
                f":linear=true"
            )
        else:
            filters.append(f"loudnorm=I={float(target_lufs):.1f}:TP={tp:.1f}:LRA={lra:.1f}")

    # Limitador de techo real (anti-clipping)
    ceil_db = float(params.get("limiter_ceiling_db") or tp)
    ceil_lin = max(0.5, min(0.98, 10 ** (ceil_db / 20.0)))
    filters.append(f"alimiter=limit={ceil_lin:.4f}:attack=5:release=50:level=disabled")

    # Fade in / Fade out
    fin = float(params.get("fade_in_sec") or 0.0)
    fout = float(params.get("fade_out_sec") or 0.0)
    if fin >= 0.1:
        filters.append(f"afade=t=in:st=0:d={fin:.2f}")
    if fout >= 0.1 and duration_sec > fout + 0.5:
        st_out = max(0.0, duration_sec - fout)
        filters.append(f"afade=t=out:st={st_out:.2f}:d={fout:.2f}")

    if apply_dither:
        filters.append("aresample=dither_method=triangular")

    return ",".join(filters)


def compute_ab_gain_compensation(original_lufs: Optional[float], master_lufs: Optional[float]) -> Dict[str, Any]:
    """Calcula compensación exacta de volumen para comparación A/B honesta sin sesgo de sonoridad."""
    if original_lufs is None or master_lufs is None:
        return {"available": False, "master_attenuation_db": 0.0, "master_linear_gain": 1.0, "delta_lufs": 0.0}
    delta = round(master_lufs - original_lufs, 2)
    # Atenuar/compensar la versión master para igualar la sonoridad percibida del original
    comp_db = max(-18.0, min(18.0, -delta))
    linear = round(10 ** (comp_db / 20.0), 4)
    return {
        "available": True,
        "original_lufs": original_lufs,
        "master_lufs": master_lufs,
        "delta_lufs": delta,
        "master_attenuation_db": comp_db,
        "master_linear_gain": linear,
    }


async def render_mastered_audio(
    source_path: str,
    output_path: str,
    profile_id: str = "master_natural",
    overrides: Optional[Dict[str, Any]] = None,
    output_format: str = "wav",
    target_sample_rate: Optional[int] = None,
    target_bit_depth: Optional[int] = None,
) -> Dict[str, Any]:
    """
    Masteriza un archivo de audio creando una versión independiente (NUNCA modifica source_path).
    Usa dos pasadas reales de loudnorm cuando hay loudness objetivo, aplica dithering triangular
    en reducciones de profundidad de bits y respeta el semáforo de 1 proceso FFmpeg pesado.
    """
    params = merge_mastering_params(profile_id, overrides)
    src_meta = await asyncio.to_thread(probe_audio_metadata, source_path)
    src_sr = src_meta["sample_rate"] or 44100
    src_bits = src_meta["bit_depth"]
    out_fmt = str(output_format or "wav").lower().lstrip(".")
    if out_fmt not in ("wav", "flac", "mp3"):
        out_fmt = "wav"

    out_sr = int(target_sample_rate) if target_sample_rate and int(target_sample_rate) in (44100, 48000, 88200, 96000) else src_sr
    out_bits = int(target_bit_depth) if target_bit_depth and int(target_bit_depth) in (16, 24) else (src_bits if src_bits in (16, 24) else 16)
    apply_dither = bool(out_fmt in ("wav", "flac") and src_bits is not None and out_bits < src_bits)

    os.makedirs(os.path.dirname(os.path.abspath(output_path)), exist_ok=True)

    async with HEAVY_FFMPEG_SEMAPHORE:
        # Pasada 1: si hay target_lufs y no es bypass, medir cadena pre-loudnorm para loudnorm lineal preciso
        measured_ln: Optional[Dict[str, Any]] = None
        if not params.get("bypass") and params.get("target_lufs") is not None:
            pre_chain = build_hifi_master_filter_chain({**params, "target_lufs": None}, src_meta["duration_sec"])
            ln_probe = f"{pre_chain},loudnorm=I={params['target_lufs']:.1f}:TP={params['true_peak_db']:.1f}:LRA={params['lra']:.1f}:print_format=json" if pre_chain else f"loudnorm=I={params['target_lufs']:.1f}:TP={params['true_peak_db']:.1f}:LRA={params['lra']:.1f}:print_format=json"
            p1_cmd = [FFMPEG_BIN, "-hide_banner", "-nostats", "-threads", "1", "-i", source_path, "-af", ln_probe, "-f", "null", "-"]
            p1 = await asyncio.to_thread(subprocess.run, p1_cmd, capture_output=True, text=True, timeout=75)
            m = re.search(r"\{\s*\"input_i\"[\s\S]*?\}", p1.stderr or "")
            if m:
                try:
                    raw_ln = json.loads(m.group(0))
                    if all(raw_ln.get(k) not in (None, "-inf", "inf", "nan") for k in ("input_i", "input_lra", "input_tp", "input_thresh")):
                        measured_ln = raw_ln
                except Exception:
                    measured_ln = None

        full_chain = build_hifi_master_filter_chain(
            params,
            src_meta["duration_sec"],
            loudnorm_measured=measured_ln,
            apply_dither=apply_dither,
        )

        cmd = [FFMPEG_BIN, "-y", "-v", "error", "-threads", "1", "-i", source_path]
        if full_chain:
            cmd.extend(["-af", full_chain])
        cmd.extend(["-ar", str(out_sr), "-ac", str(max(1, min(2, src_meta["channels"] or 2)))])

        if out_fmt == "wav":
            cmd.extend(["-c:a", "pcm_s24le" if out_bits == 24 else "pcm_s16le"])
        elif out_fmt == "flac":
            cmd.extend(["-c:a", "flac", "-compression_level", "6", "-sample_fmt", "s32" if out_bits == 24 else "s16"])
            if out_bits == 24:
                cmd.extend(["-bits_per_raw_sample", "24"])
        elif out_fmt == "mp3":
            cmd.extend(["-c:a", "libmp3lame", "-b:a", "320k"])

        cmd.append(output_path)
        proc = await asyncio.to_thread(subprocess.run, cmd, capture_output=True, text=True, timeout=120)
        if proc.returncode != 0 or not os.path.exists(output_path) or os.path.getsize(output_path) < 512:
            raise RuntimeError(f"Error en renderizado de masterización FFmpeg: {(proc.stderr or '')[:300]}")

    out_meta = await asyncio.to_thread(probe_audio_metadata, output_path)
    out_sha = await asyncio.to_thread(compute_file_sha256, output_path)
    return {
        "output_path": output_path,
        "format": out_fmt,
        "meta": out_meta,
        "sha256": out_sha,
        "profile_id": profile_id,
        "params_applied": params,
        "two_pass_loudnorm": bool(measured_ln),
        "dithering_applied": apply_dither,
        "sample_rate_converted": out_sr != src_sr,
        "bit_depth_converted": bool(src_bits is not None and out_bits != src_bits),
    }


async def export_audio_format(
    source_path: str,
    output_path: str,
    target_format: str,
    source_provenance: str = "compressed_original",
    target_sample_rate: Optional[int] = None,
    target_bit_depth: Optional[int] = None,
) -> Dict[str, Any]:
    """
    Exporta o convierte una pista informando con total honestidad si se trata de una
    conversión de formato/frecuencia/bits y aplicando dithering cuando baja profundidad de bits.
    """
    fmt = str(target_format or "original").lower().lstrip(".")
    src_meta = await asyncio.to_thread(probe_audio_metadata, source_path)
    src_sr = src_meta["sample_rate"] or 44100
    src_bits = src_meta["bit_depth"]

    os.makedirs(os.path.dirname(os.path.abspath(output_path)), exist_ok=True)

    # Passthrough bit-a-bit si se solicita el original exacto
    if fmt == "original" or (
        fmt == src_meta["format"]
        and (not target_sample_rate or int(target_sample_rate) == src_sr)
        and (not target_bit_depth or src_bits is None or int(target_bit_depth) == src_bits)
    ):
        await asyncio.to_thread(shutil.copy2, source_path, output_path)
        sha = await asyncio.to_thread(compute_file_sha256, output_path)
        return {
            "output_path": output_path,
            "format": src_meta["format"],
            "meta": src_meta,
            "sha256": sha,
            "provenance_category": source_provenance,
            "is_conversion": False,
            "sample_rate_converted": False,
            "bit_depth_converted": False,
            "dithering_applied": False,
            "disclosure": "Entrega directa del archivo fuente sin recompresión ni alteraciones.",
        }

    out_sr = int(target_sample_rate) if target_sample_rate and int(target_sample_rate) in (44100, 48000, 88200, 96000) else src_sr
    out_bits = int(target_bit_depth) if target_bit_depth and int(target_bit_depth) in (16, 24) else (src_bits if src_bits in (16, 24) else 16)
    apply_dither = bool(fmt in ("wav", "flac") and src_bits is not None and out_bits < src_bits)

    async with HEAVY_FFMPEG_SEMAPHORE:
        cmd = [FFMPEG_BIN, "-y", "-v", "error", "-threads", "1", "-i", source_path]
        if apply_dither:
            cmd.extend(["-af", "aresample=dither_method=triangular"])
        cmd.extend(["-ar", str(out_sr), "-ac", str(max(1, min(2, src_meta["channels"] or 2)))])
        if fmt == "wav":
            cmd.extend(["-c:a", "pcm_s24le" if out_bits == 24 else "pcm_s16le"])
        elif fmt == "flac":
            cmd.extend(["-c:a", "flac", "-compression_level", "6", "-sample_fmt", "s32" if out_bits == 24 else "s16"])
            if out_bits == 24:
                cmd.extend(["-bits_per_raw_sample", "24"])
        elif fmt == "mp3":
            cmd.extend(["-c:a", "libmp3lame", "-b:a", "320k"])
        else:
            raise ValueError(f"Formato de exportación no soportado: {fmt}")
        cmd.append(output_path)
        proc = await asyncio.to_thread(subprocess.run, cmd, capture_output=True, text=True, timeout=120)
        if proc.returncode != 0 or not os.path.exists(output_path):
            raise RuntimeError(f"Error exportando formato {fmt}: {(proc.stderr or '')[:260]}")

    out_meta = await asyncio.to_thread(probe_audio_metadata, output_path)
    out_sha = await asyncio.to_thread(compute_file_sha256, output_path)
    prov_cat, _ = classify_provenance(
        out_meta["codec"],
        fmt,
        origin="local_transcode",
        source_provenance=source_provenance,
    )
    notes = []
    if source_provenance == "compressed_original" and fmt in ("wav", "flac"):
        notes.append(f"Conversión desde fuente comprimida ({src_meta['format'].upper()}): no recupera información acústica perdida.")
    if out_sr != src_sr:
        notes.append(f"Conversión de frecuencia de muestreo ({src_sr} Hz → {out_sr} Hz).")
    if src_bits is not None and out_bits != src_bits:
        notes.append(f"Conversión de profundidad de bits ({src_bits}-bit → {out_bits}-bit{' con dithering triangular' if apply_dither else ''}).")

    return {
        "output_path": output_path,
        "format": fmt,
        "meta": out_meta,
        "sha256": out_sha,
        "provenance_category": prov_cat,
        "is_conversion": True,
        "sample_rate_converted": out_sr != src_sr,
        "bit_depth_converted": bool(src_bits is not None and out_bits != src_bits),
        "dithering_applied": apply_dither,
        "disclosure": " ".join(notes) if notes else f"Convertido a {fmt.upper()} manteniendo frecuencia original ({out_sr} Hz).",
    }


# ==============================================================================
# CLIENTE OFICIAL UDIOAPI WAV CONVERSION (`/api/v2/wav/generate` & `/status`)
# ==============================================================================
def check_track_wav_eligibility(track: Dict[str, Any], api_key_configured: bool) -> Dict[str, Any]:
    """
    Evalúa de forma transparente si una pista puede solicitar conversión WAV oficial en UdioAPI
    SIN consumir créditos ni hacer llamadas externas.
    """
    task_id = str(track.get("provider_work_id") or track.get("work_id") or "").strip()
    audio_id = str(track.get("provider_audio_id") or track.get("audio_id") or "").strip()
    has_ids = bool(task_id and audio_id)

    reasons: List[str] = []
    if not api_key_configured:
        reasons.append("UDIO_API_KEY no está configurada en el servidor.")
    if not task_id:
        reasons.append("La canción histórica no conserva el identificador `task_id` (`workId`) de UdioAPI necesario para `/api/v2/wav/generate`.")
    if not audio_id:
        reasons.append("La canción histórica no conserva el identificador `audio_id` del ítem entregado por UdioAPI.")

    return {
        "eligible": bool(api_key_configured and has_ids),
        "endpoint_generate": UDIO_WAV_GENERATE_URL,
        "endpoint_status": UDIO_WAV_STATUS_URL,
        "method_generate": "POST",
        "method_status": "GET",
        "requires_credits": True,
        "credit_policy_note": (
            "Según la documentación oficial de udioapi.pro (/docs/v2-wav-conversion), "
            "la conversión a WAV consume créditos de la cuenta UdioAPI y entrega un enlace "
            "temporal (`audio_wav_url`) que debe descargarse y guardarse inmediatamente en Google Drive. "
            "El archivo obtenido se clasificará honestamente como 'WAV entregado por el proveedor'."
        ),
        "has_provider_task_id": bool(task_id),
        "has_provider_audio_id": bool(audio_id),
        "blocking_reasons": reasons,
    }


async def request_udio_provider_wav(
    provider_task_id: str,
    provider_audio_id: str,
    api_key: str,
    dest_wav_path: str,
    confirm_credit_spend: bool = False,
    poll_interval_sec: float = 5.0,
    max_wait_sec: float = 150.0,
) -> Dict[str, Any]:
    """
    Integración real con `POST /api/v2/wav/generate` y `GET /api/v2/wav/status` de udioapi.pro.
    Exige autorización explícita (`confirm_credit_spend=True`) para no consumir créditos sin permiso.
    """
    if not confirm_credit_spend:
        raise PermissionError("Se requiere confirmación explícita del usuario antes de consumir créditos UdioAPI para solicitar WAV.")
    if not api_key:
        raise ValueError("UDIO_API_KEY no configurada.")
    if not provider_task_id or not provider_audio_id:
        raise ValueError("Se requieren provider_task_id y provider_audio_id para solicitar WAV en UdioAPI.")

    headers = {
        "Authorization": f"Bearer {api_key}",
        "Content-Type": "application/json",
    }
    async with httpx.AsyncClient(timeout=30.0) as client:
        resp = await client.post(
            UDIO_WAV_GENERATE_URL,
            headers=headers,
            json={"task_id": provider_task_id, "audio_id": provider_audio_id},
        )
        data = resp.json() if resp.content else {}
        if resp.status_code != 200 or int(data.get("code") or 0) != 200:
            raise RuntimeError(f"UdioAPI WAV rechazó la solicitud (HTTP {resp.status_code}): {data.get('message') or resp.text[:200]}")

        wav_task_id = str((data.get("data") or {}).get("task_id") or data.get("workId") or "").strip()
        if not wav_task_id:
            raise RuntimeError("UdioAPI no devolvió un task_id de conversión WAV válido.")

        # Sondeo acotado (cada 5s)
        deadline = asyncio.get_running_loop().time() + max_wait_sec
        audio_wav_url = ""
        while asyncio.get_running_loop().time() < deadline:
            await asyncio.sleep(poll_interval_sec)
            st_resp = await client.get(
                UDIO_WAV_STATUS_URL,
                headers={"Authorization": f"Bearer {api_key}"},
                params={"task_id": wav_task_id},
            )
            st_data = st_resp.json() if st_resp.content else {}
            payload = st_data.get("data") or {}
            st_type = str(payload.get("type") or payload.get("status") or "").upper()
            if st_type == "SUCCESS":
                audio_wav_url = str(payload.get("audio_wav_url") or payload.get("audioWavUrl") or "").strip()
                break
            if st_type in ("FAILED", "ERROR", "GENERATE_WAV_FAILED"):
                raise RuntimeError(f"Conversión WAV fallida en UdioAPI: {payload.get('error_message') or st_type}")

        if not audio_wav_url:
            raise TimeoutError(f"Tiempo agotado esperando WAV de UdioAPI (wav_task_id={wav_task_id}).")

        # Validación anti-SSRF antes de descargar el WAV
        safe_ok, safe_err = is_safe_remote_url(audio_wav_url)
        if not safe_ok:
            raise PermissionError(f"URL de descarga WAV bloqueada por seguridad: {safe_err}")

        # Descarga por streaming en bloques de 64 KB (sin límite artificial de 14,5 MB y sin cargar en RAM)
        os.makedirs(os.path.dirname(os.path.abspath(dest_wav_path)), exist_ok=True)
        tmp_path = f"{dest_wav_path}.part_{uuid.uuid4().hex[:8]}"
        try:
            async with client.stream("GET", audio_wav_url, timeout=180.0, follow_redirects=True) as dl:
                if dl.status_code != 200:
                    raise RuntimeError(f"Error descargando WAV del proveedor (HTTP {dl.status_code}).")
                with open(tmp_path, "wb") as out_f:
                    async for chunk in dl.aiter_bytes(65536):
                        out_f.write(chunk)
            os.replace(tmp_path, dest_wav_path)
        finally:
            if os.path.exists(tmp_path):
                try:
                    os.remove(tmp_path)
                except Exception:
                    pass

    meta = await asyncio.to_thread(probe_audio_metadata, dest_wav_path)
    sha256 = await asyncio.to_thread(compute_file_sha256, dest_wav_path)
    prov_cat, prov_lvl = classify_provenance(meta["codec"], "wav", origin="udio_wav_api")
    return {
        "wav_task_id": wav_task_id,
        "local_path": dest_wav_path,
        "meta": meta,
        "sha256": sha256,
        "provenance_category": prov_cat,
        "provenance_verification_level": prov_lvl,
    }
