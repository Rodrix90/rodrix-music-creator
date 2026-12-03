# -*- coding: utf-8 -*-
"""
RODRIX MUSIC STUDIO 3.0.0 — MOTOR DE PORTADAS, EXPORTACIÓN ZIP EN STREAMING Y DRIVE CHUNKED

Diseñado para instancias Render de 512 MB de RAM:
  - Procesamiento y generación de portadas cuadradas hasta 3000×3000 px con transparencia real
    sobre resolución nativa vs. reescalada (`is_upscaled`).
  - Exportación de paquetes ZIP de álbum escrita incrementalmente en disco (nunca en RAM),
    con nombres ordenados seguros (`01 - Título.wav`), letras, metadatos, créditos, informe
    técnico de calidad y playlist `playlist.m3u8` con rutas relativas.
  - Subida resumible en bloques de 2 MB y descarga por streaming en bloques de 64 KB a Google Drive,
    organizando subcarpetas lógicas sin mover ni alterar archivos históricos.
"""

from __future__ import annotations

import asyncio
import datetime
import io
import json
import os
import re
import shutil
import unicodedata
import uuid
import zipfile
from typing import Any, Callable, Dict, List, Optional, Tuple

import httpx
from PIL import Image, ImageDraw, ImageFont, ImageOps

import hifi_audio_engine as hifi

COVERS_DIR = os.path.join(hifi.STUDIO_ASSETS_DIR, "covers")
EXPORTS_DIR = os.path.join(hifi.STUDIO_CACHE_DIR, "exports")
os.makedirs(COVERS_DIR, exist_ok=True)
os.makedirs(EXPORTS_DIR, exist_ok=True)

MAX_COVER_UPLOAD_BYTES = 15 * 1024 * 1024  # 15 MB
MAX_ZIP_EXPORT_BYTES = int(os.environ.get("RODRIX_MAX_ZIP_BYTES", str(180 * 1024 * 1024)))  # 180 MB seguro en Render

COVER_TEMPLATES: Dict[str, Dict[str, Any]] = {
    "studio_dark": {
        "name": "Estudio Nocturno",
        "bg1": "#0B1026",
        "bg2": "#1E1B4B",
        "accent": "#818CF8",
        "text": "#F8FAFC",
        "subtext": "#CBD5E1",
    },
    "gold_worship": {
        "name": "Adoración Dorada",
        "bg1": "#14100C",
        "bg2": "#3B260F",
        "accent": "#F59E0B",
        "text": "#FFFBEB",
        "subtext": "#FDE68A",
    },
    "minimal_vinyl": {
        "name": "Vinilo Minimalista",
        "bg1": "#111827",
        "bg2": "#1F2937",
        "accent": "#34D399",
        "text": "#F9FAFB",
        "subtext": "#9CA3AF",
    },
    "neon_pulse": {
        "name": "Pulso Neón",
        "bg1": "#0F0720",
        "bg2": "#31105E",
        "accent": "#F472B6",
        "text": "#FFFFFF",
        "subtext": "#FBCFE8",
    },
    "warm_acoustic": {
        "name": "Acústico Cálido",
        "bg1": "#231914",
        "bg2": "#4A3123",
        "accent": "#FB923C",
        "text": "#FFF7ED",
        "subtext": "#FED7AA",
    },
    "midnight_classic": {
        "name": "Clásico Azul Profundo",
        "bg1": "#09152B",
        "bg2": "#0F294A",
        "accent": "#38BDF8",
        "text": "#F0F9FF",
        "subtext": "#BAE6FD",
    },
}


def sanitize_filename(name: str, fallback: str = "item", max_len: int = 80) -> str:
    """Genera nombres de archivo seguros contra path traversal y caracteres inválidos."""
    raw = unicodedata.normalize("NFKD", str(name or "")).encode("ascii", "ignore").decode("ascii")
    raw = raw.replace("/", " ").replace("\\", " ").replace("..", " ")
    clean = re.sub(r"[^A-Za-z0-9 \-_\(\)]+", "", raw)
    clean = re.sub(r"\s+", " ", clean).strip(" .-_")
    return (clean[:max_len].strip() or fallback)


def _parse_hex_color(color: str, fallback: Tuple[int, int, int]) -> Tuple[int, int, int]:
    s = str(color or "").strip().lstrip("#")
    if len(s) == 3:
        s = "".join(c * 2 for c in s)
    if len(s) == 6:
        try:
            return int(s[0:2], 16), int(s[2:4], 16), int(s[4:6], 16)
        except Exception:
            pass
    return fallback


def _load_font(size: int, style: str = "sans") -> ImageFont.FreeTypeFont | ImageFont.ImageFont:
    candidates_map = {
        "serif": [
            "/usr/share/fonts/truetype/dejavu/DejaVuSerif-Bold.ttf",
            "C:/Windows/Fonts/georgia.ttf",
            "C:/Windows/Fonts/timesbd.ttf",
        ],
        "mono": [
            "/usr/share/fonts/truetype/dejavu/DejaVuSansMono-Bold.ttf",
            "C:/Windows/Fonts/consolab.ttf",
        ],
        "sans": [
            "/usr/share/fonts/truetype/dejavu/DejaVuSans-Bold.ttf",
            "C:/Windows/Fonts/segoeuib.ttf",
            "C:/Windows/Fonts/arialbd.ttf",
        ],
    }
    candidates = candidates_map.get(style, candidates_map["sans"]) + candidates_map["sans"]
    for fp in candidates:
        if os.path.exists(fp):
            try:
                return ImageFont.truetype(fp, size=max(12, int(size)))
            except Exception:
                continue
    try:
        return ImageFont.load_default(size=max(12, int(size)))
    except TypeError:
        return ImageFont.load_default()


def _wrap_text(draw: ImageDraw.ImageDraw, text: str, font, max_width: int) -> List[str]:
    words = str(text or "").split()
    if not words:
        return []
    lines: List[str] = []
    cur = words[0]
    for w in words[1:]:
        test = f"{cur} {w}"
        bbox = draw.textbbox((0, 0), test, font=font)
        if (bbox[2] - bbox[0]) <= max_width:
            cur = test
        else:
            lines.append(cur)
            cur = w
    lines.append(cur)
    return lines[:4]


def _draw_cover_text_overlay(
    img: Image.Image,
    title: str,
    artist: str,
    subtitle: str = "",
    text_color: str = "#F8FAFC",
    accent_color: str = "#818CF8",
    font_style: str = "sans",
    text_position: str = "bottom",
    text_scale: float = 1.0,
) -> Image.Image:
    size = img.width
    scale = max(0.6, min(1.6, float(text_scale or 1.0)))
    overlay = Image.new("RGBA", img.size, (0, 0, 0, 0))
    odraw = ImageDraw.Draw(overlay)

    # Gradiente sutil de legibilidad según posición
    pos = str(text_position or "bottom").lower()
    if pos == "top":
        for y in range(0, int(size * 0.45)):
            alpha = int(165 * (1.0 - y / (size * 0.45)))
            odraw.line([(0, y), (size, y)], fill=(0, 0, 0, alpha))
    elif pos == "center":
        odraw.rectangle([0, int(size * 0.28), size, int(size * 0.72)], fill=(0, 0, 0, 120))
    else:
        start_y = int(size * 0.52)
        for y in range(start_y, size):
            alpha = int(190 * ((y - start_y) / max(1, size - start_y)))
            odraw.line([(0, y), (size, y)], fill=(0, 0, 0, alpha))

    base_rgba = img.convert("RGBA")
    composed = Image.alpha_composite(base_rgba, overlay)
    draw = ImageDraw.Draw(composed)

    title_font = _load_font(int(size * 0.068 * scale), font_style)
    artist_font = _load_font(int(size * 0.036 * scale), font_style)
    sub_font = _load_font(int(size * 0.024 * scale), font_style)

    t_rgb = _parse_hex_color(text_color, (248, 250, 252))
    a_rgb = _parse_hex_color(accent_color, (129, 140, 248))

    pad = int(size * 0.075)
    max_w = size - (pad * 2)
    title_lines = _wrap_text(draw, title, title_font, max_w)
    artist_lines = _wrap_text(draw, artist.upper(), artist_font, max_w) if artist else []

    line_h = int(size * 0.082 * scale)
    art_h = int(size * 0.048 * scale)
    total_block_h = len(title_lines) * line_h + len(artist_lines) * art_h + int(size * 0.05)

    if pos == "top":
        cur_y = pad
    elif pos == "center":
        cur_y = max(pad, (size - total_block_h) // 2)
    else:
        cur_y = max(pad, size - pad - total_block_h)

    # Línea de acento
    bar_w = int(size * 0.14)
    bar_h = max(4, int(size * 0.008))
    if pos == "center":
        draw.rectangle([(size - bar_w) // 2, cur_y, (size + bar_w) // 2, cur_y + bar_h], fill=a_rgb + (255,))
    else:
        draw.rectangle([pad, cur_y, pad + bar_w, cur_y + bar_h], fill=a_rgb + (255,))
    cur_y += bar_h + int(size * 0.025)

    for ln in artist_lines:
        bbox = draw.textbbox((0, 0), ln, font=artist_font)
        x = (size - (bbox[2] - bbox[0])) // 2 if pos == "center" else pad
        draw.text((x, cur_y), ln, font=artist_font, fill=a_rgb + (255,))
        cur_y += art_h

    for ln in title_lines:
        bbox = draw.textbbox((0, 0), ln, font=title_font)
        x = (size - (bbox[2] - bbox[0])) // 2 if pos == "center" else pad
        draw.text((x + 2, cur_y + 2), ln, font=title_font, fill=(0, 0, 0, 140))
        draw.text((x, cur_y), ln, font=title_font, fill=t_rgb + (255,))
        cur_y += line_h

    if subtitle:
        bbox = draw.textbbox((0, 0), subtitle, font=sub_font)
        x = (size - (bbox[2] - bbox[0])) // 2 if pos == "center" else pad
        draw.text((x, cur_y + int(size * 0.01)), subtitle, font=sub_font, fill=t_rgb + (205,))

    return composed.convert("RGB")


def render_template_cover(
    owner_slug: str,
    album_id: str,
    title: str,
    artist: str,
    template_id: str = "studio_dark",
    target_size: int = 1600,
    bg1: Optional[str] = None,
    bg2: Optional[str] = None,
    accent_color: Optional[str] = None,
    text_color: Optional[str] = None,
    font_style: str = "sans",
    text_position: str = "bottom",
    text_scale: float = 1.0,
    subtitle: str = "",
    kind: str = "front",
) -> Dict[str, Any]:
    """
    Genera una portada profesional cuadrada en PNG/JPEG (hasta 3000×3000 px) usando
    plantillas gráficas locales sin depender de APIs externas ni servicios pagos.
    """
    tpl = COVER_TEMPLATES.get(template_id, COVER_TEMPLATES["studio_dark"])
    size = max(600, min(3000, int(target_size or 1600)))

    c1 = _parse_hex_color(bg1 or tpl["bg1"], (11, 16, 38))
    c2 = _parse_hex_color(bg2 or tpl["bg2"], (30, 27, 75))
    acc = _parse_hex_color(accent_color or tpl["accent"], (129, 140, 248))

    # Construir gradiente vertical eficiente (en 1xN y escalado) para bajo uso de RAM incluso a 3000×3000
    grad_strip = Image.new("RGB", (1, 256))
    for i in range(256):
        t = i / 255.0
        r = int(c1[0] * (1 - t) + c2[0] * t)
        g = int(c1[1] * (1 - t) + c2[1] * t)
        b = int(c1[2] * (1 - t) + c2[2] * t)
        grad_strip.putpixel((0, i), (r, g, b))
    img = grad_strip.resize((size, size), Image.Resampling.BILINEAR)

    # Elementos gráficos geométricos sutiles (vinilo/ondas de estudio)
    deco = Image.new("RGBA", (size, size), (0, 0, 0, 0))
    ddraw = ImageDraw.Draw(deco)
    cx, cy = int(size * 0.72), int(size * 0.30)
    for mult, alpha in ((0.42, 22), (0.31, 34), (0.20, 48), (0.10, 65)):
        rad = int(size * mult)
        ddraw.ellipse([cx - rad, cy - rad, cx + rad, cy + rad], outline=acc + (alpha,), width=max(2, size // 350))
    # Marco interior fino
    m = int(size * 0.035)
    ddraw.rectangle([m, m, size - m, size - m], outline=(255, 255, 255, 28), width=max(2, size // 500))
    img = Image.alpha_composite(img.convert("RGBA"), deco).convert("RGB")

    img = _draw_cover_text_overlay(
        img,
        title=title or "Nuevo Álbum",
        artist=artist or "",
        subtitle=subtitle or "",
        text_color=text_color or tpl["text"],
        accent_color=accent_color or tpl["accent"],
        font_style=font_style,
        text_position=text_position,
        text_scale=text_scale,
    )

    safe_alb = sanitize_filename(album_id, "album", 40)
    fname = f"{safe_alb}_{kind}_{uuid.uuid4().hex[:8]}.jpg"
    thumb_fname = f"{safe_alb}_{kind}_thumb_{uuid.uuid4().hex[:8]}.jpg"
    out_path = os.path.join(COVERS_DIR, fname)
    thumb_path = os.path.join(COVERS_DIR, thumb_fname)

    img.save(out_path, format="JPEG", quality=93, optimize=True)
    thumb = img.resize((512, 512), Image.Resampling.LANCZOS)
    thumb.save(thumb_path, format="JPEG", quality=86, optimize=True)
    img.close()
    thumb.close()

    return {
        "file_path": out_path,
        "thumb_path": thumb_path,
        "filename": fname,
        "thumb_filename": thumb_fname,
        "native_width": size,
        "native_height": size,
        "output_width": size,
        "output_height": size,
        "is_upscaled": False,
        "source_type": f"local_template:{template_id}",
        "size_bytes": os.path.getsize(out_path),
    }


def process_uploaded_cover(
    image_bytes: bytes,
    album_id: str,
    target_size: int = 1600,
    overlay_title: str = "",
    overlay_artist: str = "",
    text_color: str = "#F8FAFC",
    accent_color: str = "#818CF8",
    font_style: str = "sans",
    text_position: str = "bottom",
    text_scale: float = 1.0,
    crop_x: float = 0.5,
    crop_y: float = 0.5,
    kind: str = "front",
) -> Dict[str, Any]:
    """
    Valida y encuadra una imagen propia autorizada en formato cuadrado (hasta 3000×3000).
    Informa con transparencia si la imagen fue ampliada (`is_upscaled=True`) y conserva
    las dimensiones nativas originales en los metadatos.
    """
    if not image_bytes or len(image_bytes) < 64:
        raise ValueError("Archivo de imagen vacío o inválido.")
    if len(image_bytes) > MAX_COVER_UPLOAD_BYTES:
        raise ValueError("La imagen supera el límite máximo permitido de 15 MB.")

    try:
        with Image.open(io.BytesIO(image_bytes)) as raw_img:
            raw_img.verify()
        img = Image.open(io.BytesIO(image_bytes))
        img = ImageOps.exif_transpose(img).convert("RGB")
    except Exception as e:
        raise ValueError(f"Archivo de imagen corrupto o formato no soportado: {e}")

    native_w, native_h = img.size
    if native_w < 64 or native_h < 64:
        img.close()
        raise ValueError("La imagen es demasiado pequeña (mínimo 64×64 píxeles).")

    # Recorte cuadrado respetando centro/encuadre solicitado (crop_x, crop_y en 0..1)
    side = min(native_w, native_h)
    cx = max(0.0, min(1.0, float(crop_x)))
    cy = max(0.0, min(1.0, float(crop_y)))
    left = int((native_w - side) * cx)
    top = int((native_h - side) * cy)
    cropped = img.crop((left, top, left + side, top + side))
    img.close()

    req_size = max(512, min(3000, int(target_size or min(side, 1600))))
    is_upscaled = req_size > side
    if cropped.width != req_size:
        cropped = cropped.resize((req_size, req_size), Image.Resampling.LANCZOS)

    if overlay_title or overlay_artist:
        cropped = _draw_cover_text_overlay(
            cropped,
            title=overlay_title,
            artist=overlay_artist,
            text_color=text_color,
            accent_color=accent_color,
            font_style=font_style,
            text_position=text_position,
            text_scale=text_scale,
        )

    safe_alb = sanitize_filename(album_id, "album", 40)
    fname = f"{safe_alb}_{kind}_{uuid.uuid4().hex[:8]}.jpg"
    thumb_fname = f"{safe_alb}_{kind}_thumb_{uuid.uuid4().hex[:8]}.jpg"
    out_path = os.path.join(COVERS_DIR, fname)
    thumb_path = os.path.join(COVERS_DIR, thumb_fname)

    cropped.save(out_path, format="JPEG", quality=93, optimize=True)
    thumb = cropped.resize((512, 512), Image.Resampling.LANCZOS)
    thumb.save(thumb_path, format="JPEG", quality=86, optimize=True)
    cropped.close()
    thumb.close()

    return {
        "file_path": out_path,
        "thumb_path": thumb_path,
        "filename": fname,
        "thumb_filename": thumb_fname,
        "native_width": native_w,
        "native_height": native_h,
        "native_square_side": side,
        "output_width": req_size,
        "output_height": req_size,
        "is_upscaled": is_upscaled,
        "resolution_disclosure": (
            f"Imagen ampliada desde {side}×{side} px nativos a {req_size}×{req_size} px (no constituye resolución nativa)."
            if is_upscaled
            else f"Resolución nativa preservada ({req_size}×{req_size} px desde origen {native_w}×{native_h} px)."
        ),
        "source_type": "user_upload",
        "size_bytes": os.path.getsize(out_path),
    }


# ==============================================================================
# EXPORTADOR ZIP EN DISCO (STREAMING-SAFE, NUNCA EN RAM)
# ==============================================================================
async def build_album_zip_package(
    album_meta: Dict[str, Any],
    resolved_tracks: List[Dict[str, Any]],
    options: Dict[str, Any],
    progress_cb: Optional[Callable[[int], None]] = None,
) -> Dict[str, Any]:
    """
    Construye un paquete ZIP de álbum directamente en disco sin mantenerlo en memoria RAM.
    `resolved_tracks` contiene por pista:
      {track_number, title, duration_sec, lyrics, local_audio_path, audio_format, provenance_category, analysis}
    """
    include_audio = bool(options.get("include_audio", True))
    include_cover = bool(options.get("include_cover", True))
    include_back_cover = bool(options.get("include_back_cover", True))
    include_lyrics = bool(options.get("include_lyrics", True))
    include_metadata = bool(options.get("include_metadata", True))
    include_credits = bool(options.get("include_credits", True))
    include_report = bool(options.get("include_quality_report", True))
    include_m3u8 = bool(options.get("include_m3u8", True))
    target_format = str(options.get("format_mode") or "original").lower()

    album_title = sanitize_filename(album_meta.get("title") or "Rodrix_Album", "Rodrix_Album", 60)
    zip_filename = f"{album_title}_{target_format}.zip"
    zip_path = os.path.join(EXPORTS_DIR, f"export_{uuid.uuid4().hex[:12]}.zip")
    tmp_work_dir = os.path.join(EXPORTS_DIR, f"tmp_{uuid.uuid4().hex[:10]}")
    os.makedirs(tmp_work_dir, exist_ok=True)

    warnings: List[str] = []
    m3u8_lines = ["#EXTM3U", f"#PLAYLIST:{album_meta.get('title') or 'Rodrix Album'}"]
    tracklist_lines = [
        f"ÁLBUM: {album_meta.get('title') or ''}",
        f"ARTISTA: {album_meta.get('primary_artist') or ''}",
        f"TIPO: {album_meta.get('release_type') or 'album'}",
        f"AÑO: {album_meta.get('year') or ''}",
        f"GÉNERO: {album_meta.get('genre') or ''}",
        "",
        "LISTA DE PISTAS:",
    ]
    quality_report_tracks: List[Dict[str, Any]] = []
    cumulative_bytes = 0

    try:
        with zipfile.ZipFile(zip_path, "w", allowZip64=True) as zf:
            total = max(1, len(resolved_tracks))
            for idx, tr in enumerate(resolved_tracks, start=1):
                tnum = int(tr.get("track_number") or idx)
                safe_t = sanitize_filename(tr.get("title") or f"Track_{tnum}", f"Track_{tnum}", 70)
                prefix = f"{tnum:02d} - {safe_t}"
                src_path = str(tr.get("local_audio_path") or "")
                dur_int = int(round(float(tr.get("duration_sec") or 0)))

                exported_entry_name = ""
                if include_audio:
                    if not src_path or not os.path.exists(src_path):
                        warnings.append(f"Pista {tnum:02d} ({tr.get('title')}): archivo de audio no disponible localmente.")
                    else:
                        desired_fmt = target_format
                        if desired_fmt in ("best_available", "masters_or_original"):
                            desired_fmt = "original"
                        elif desired_fmt == "master_wav":
                            desired_fmt = "wav"
                        elif desired_fmt == "master_flac":
                            desired_fmt = "flac"

                        src_ext = os.path.splitext(src_path)[1].lower().lstrip(".") or "mp3"
                        out_ext = src_ext if desired_fmt == "original" else desired_fmt
                        temp_audio = os.path.join(tmp_work_dir, f"{prefix}.{out_ext}")
                        exp_res = await hifi.export_audio_format(
                            src_path,
                            temp_audio,
                            target_format=desired_fmt,
                            source_provenance=str(tr.get("provenance_category") or "compressed_original"),
                        )
                        fsize = os.path.getsize(temp_audio)
                        if cumulative_bytes + fsize > MAX_ZIP_EXPORT_BYTES:
                            raise MemoryError(
                                f"El paquete ZIP supera el límite seguro de exportación en Render ({MAX_ZIP_EXPORT_BYTES // (1024*1024)} MB). "
                                "Descargá las pistas de manera individual o elegí formato MP3/FLAC."
                            )
                        exported_entry_name = f"{prefix}.{exp_res['format']}"
                        # Archivos de audio se almacenan con ZIP_STORED para evitar carga de CPU y RAM
                        zf.write(temp_audio, arcname=exported_entry_name, compress_type=zipfile.ZIP_STORED)
                        cumulative_bytes += fsize
                        try:
                            os.remove(temp_audio)
                        except Exception:
                            pass
                        quality_report_tracks.append({
                            "track_number": tnum,
                            "title": tr.get("title"),
                            "exported_filename": exported_entry_name,
                            "format": exp_res["format"],
                            "sample_rate": exp_res["meta"].get("sample_rate"),
                            "bit_depth": exp_res["meta"].get("bit_depth"),
                            "bitrate": exp_res["meta"].get("bitrate"),
                            "sha256": exp_res["sha256"],
                            "provenance_category": exp_res["provenance_category"],
                            "is_conversion": exp_res["is_conversion"],
                            "disclosure": exp_res["disclosure"],
                            "analysis": tr.get("analysis") or {},
                        })

                if exported_entry_name:
                    m3u8_lines.append(f"#EXTINF:{dur_int},{album_meta.get('primary_artist') or 'Rodrix'} - {tr.get('title') or safe_t}")
                    m3u8_lines.append(exported_entry_name)
                tracklist_lines.append(f"{tnum:02d}. {tr.get('title') or safe_t} ({dur_int // 60}:{dur_int % 60:02d})")

                if include_lyrics and str(tr.get("lyrics") or "").strip():
                    zf.writestr(f"lyrics/{prefix}.txt", str(tr["lyrics"]).strip(), compress_type=zipfile.ZIP_DEFLATED)

                if progress_cb:
                    progress_cb(min(85, int((idx / total) * 80) + 5))

            # Portada y contraportada
            if include_cover and album_meta.get("cover_local_path") and os.path.exists(album_meta["cover_local_path"]):
                ext = os.path.splitext(album_meta["cover_local_path"])[1].lower() or ".jpg"
                zf.write(album_meta["cover_local_path"], arcname=f"cover{ext}", compress_type=zipfile.ZIP_STORED)
            if include_back_cover and album_meta.get("back_cover_local_path") and os.path.exists(album_meta["back_cover_local_path"]):
                ext = os.path.splitext(album_meta["back_cover_local_path"])[1].lower() or ".jpg"
                zf.write(album_meta["back_cover_local_path"], arcname=f"back_cover{ext}", compress_type=zipfile.ZIP_STORED)

            if include_metadata:
                meta_clean = {
                    k: v for k, v in album_meta.items()
                    if not k.endswith("_local_path") and k != "owner_email"
                }
                meta_clean["exported_at"] = datetime.datetime.now(datetime.timezone.utc).replace(microsecond=0).isoformat()
                meta_clean["generator"] = "RODRIX MUSIC STUDIO 3.0.0"
                zf.writestr("metadata.json", json.dumps(meta_clean, ensure_ascii=False, indent=2), compress_type=zipfile.ZIP_DEFLATED)
                zf.writestr("tracklist.txt", "\n".join(tracklist_lines), compress_type=zipfile.ZIP_DEFLATED)

            if include_credits:
                credits_txt = [
                    f"PRODUCCIÓN: {album_meta.get('title') or ''}",
                    f"ARTISTA PRINCIPAL: {album_meta.get('primary_artist') or ''}",
                    f"ARTISTAS INVITADOS: {album_meta.get('featured_artists') or 'Ninguno'}",
                    f"PRODUCTOR: {album_meta.get('producer') or 'No especificado'}",
                    f"COMPOSITOR: {album_meta.get('composer') or 'No especificado'}",
                    f"AUTOR DE LETRAS: {album_meta.get('lyricist') or 'No especificado'}",
                    f"SELLO DISCOGRÁFICO: {album_meta.get('record_label') or 'Independiente'}",
                    f"ISRC: {album_meta.get('isrc') or 'No asignado'}",
                    f"UPC: {album_meta.get('upc') or 'No asignado'}",
                    "",
                    "DERECHOS Y CRÉDITOS:",
                    str(album_meta.get("rights_credits") or "Todos los derechos reservados por su titular."),
                ]
                zf.writestr("credits.txt", "\n".join(credits_txt), compress_type=zipfile.ZIP_DEFLATED)

            if include_report:
                report = {
                    "generator": "RODRIX MUSIC STUDIO 3.0.0 — Rodrix Hi-Fi Technical Quality Report",
                    "album_title": album_meta.get("title"),
                    "format_mode": target_format,
                    "generated_at": datetime.datetime.now(datetime.timezone.utc).replace(microsecond=0).isoformat(),
                    "warnings": warnings,
                    "tracks": quality_report_tracks,
                }
                zf.writestr("technical_quality_report.json", json.dumps(report, ensure_ascii=False, indent=2), compress_type=zipfile.ZIP_DEFLATED)

            if include_m3u8 and len(m3u8_lines) > 2:
                zf.writestr("playlist.m3u8", "\n".join(m3u8_lines) + "\n", compress_type=zipfile.ZIP_DEFLATED)

        if progress_cb:
            progress_cb(100)

        return {
            "zip_path": zip_path,
            "zip_filename": zip_filename,
            "size_bytes": os.path.getsize(zip_path),
            "warnings": warnings,
            "tracks_included": len(quality_report_tracks),
        }
    except Exception:
        if os.path.exists(zip_path):
            try:
                os.remove(zip_path)
            except Exception:
                pass
        raise
    finally:
        shutil.rmtree(tmp_work_dir, ignore_errors=True)


# ==============================================================================
# GOOGLE DRIVE — SUBIDA RESUMIBLE EN BLOQUES Y DESCARGA STREAMING (512 MB SAFE)
# ==============================================================================
_FOLDER_CACHE: Dict[Tuple[str, str], str] = {}


async def gdrive_ensure_folder_path(
    root_folder_id: str,
    path_parts: List[str],
    token: str,
) -> str:
    """Crea o reutiliza una jerarquía lógica de carpetas en Google Drive sin tocar archivos existentes."""
    if not token or not root_folder_id:
        return root_folder_id
    parent_id = root_folder_id
    headers = {"Authorization": f"Bearer {token}"}
    async with httpx.AsyncClient(timeout=25.0) as client:
        for raw_part in path_parts:
            part = sanitize_filename(raw_part, "folder", 60)
            cache_key = (parent_id, part)
            if cache_key in _FOLDER_CACHE:
                parent_id = _FOLDER_CACHE[cache_key]
                continue
            q = f"name='{part}' and '{parent_id}' in parents and mimeType='application/vnd.google-apps.folder' and trashed=false"
            r = await client.get(
                "https://www.googleapis.com/drive/v3/files",
                headers=headers,
                params={"q": q, "fields": "files(id,name)", "pageSize": 1},
            )
            found_id = ""
            if r.status_code == 200:
                files = (r.json() or {}).get("files") or []
                if files:
                    found_id = files[0]["id"]
            if not found_id:
                cr = await client.post(
                    "https://www.googleapis.com/drive/v3/files",
                    headers={**headers, "Content-Type": "application/json"},
                    json={
                        "name": part,
                        "mimeType": "application/vnd.google-apps.folder",
                        "parents": [parent_id],
                    },
                )
                if cr.status_code in (200, 201):
                    found_id = (cr.json() or {}).get("id", "")
            if found_id:
                _FOLDER_CACHE[cache_key] = found_id
                parent_id = found_id
            else:
                break
    return parent_id


async def gdrive_resumable_upload_file(
    file_path: str,
    filename: str,
    mime_type: str,
    folder_id: str,
    token: str,
    chunk_size: int = 2 * 1024 * 1024,
) -> Optional[Dict[str, Any]]:
    """
    Subida resumible oficial de Google Drive en bloques de 2 MB desde disco.
    Permite respaldar archivos WAV/FLAC grandes en instancias de 512 MB sin agotamiento de RAM.
    """
    if not token or not os.path.exists(file_path):
        return None
    total_size = os.path.getsize(file_path)
    if total_size <= 0:
        return None

    # Alinear chunk_size a múltiplos de 256 KiB exigidos por Google Drive Resumable API
    chunk_size = max(262144, (chunk_size // 262144) * 262144)
    init_headers = {
        "Authorization": f"Bearer {token}",
        "Content-Type": "application/json; charset=UTF-8",
        "X-Upload-Content-Type": mime_type,
        "X-Upload-Content-Length": str(total_size),
    }
    metadata = {"name": filename, "parents": [folder_id]}

    async with httpx.AsyncClient(timeout=120.0) as client:
        init_resp = await client.post(
            "https://www.googleapis.com/upload/drive/v3/files?uploadType=resumable&fields=id,webViewLink,size",
            headers=init_headers,
            json=metadata,
        )
        if init_resp.status_code not in (200, 201):
            return None
        upload_url = init_resp.headers.get("Location")
        if not upload_url:
            return None

        offset = 0
        with open(file_path, "rb") as f:
            while offset < total_size:
                data = f.read(chunk_size)
                if not data:
                    break
                end = offset + len(data) - 1
                put_headers = {
                    "Content-Length": str(len(data)),
                    "Content-Range": f"bytes {offset}-{end}/{total_size}",
                    "Content-Type": mime_type,
                }
                ok_chunk = False
                for attempt in range(3):
                    resp = await client.put(upload_url, headers=put_headers, content=data)
                    if resp.status_code in (200, 201):
                        js = resp.json()
                        return {"file_id": js.get("id"), "link": js.get("webViewLink") or f"https://drive.google.com/file/d/{js.get('id')}/view"}
                    if resp.status_code == 308:
                        ok_chunk = True
                        break
                    await asyncio.sleep(1.5 * (attempt + 1))
                if not ok_chunk:
                    return None
                offset = end + 1
    return None


async def gdrive_stream_download_to_file(
    file_id: str,
    dest_path: str,
    token: str,
    chunk_size: int = 65536,
) -> bool:
    """Descarga un archivo de Google Drive directamente a disco en bloques de 64 KB (sin cargar en RAM)."""
    if not token or not file_id:
        return False
    os.makedirs(os.path.dirname(os.path.abspath(dest_path)), exist_ok=True)
    tmp_path = f"{dest_path}.drvtmp_{uuid.uuid4().hex[:8]}"
    headers = {"Authorization": f"Bearer {token}"}
    try:
        async with httpx.AsyncClient(timeout=180.0) as client:
            for attempt in range(3):
                try:
                    async with client.stream(
                        "GET",
                        f"https://www.googleapis.com/drive/v3/files/{file_id}?alt=media",
                        headers=headers,
                    ) as resp:
                        if resp.status_code == 200:
                            with open(tmp_path, "wb") as out_f:
                                async for chunk in resp.aiter_bytes(chunk_size):
                                    out_f.write(chunk)
                            if os.path.exists(tmp_path) and os.path.getsize(tmp_path) > 0:
                                os.replace(tmp_path, dest_path)
                                return True
                        elif resp.status_code in (400, 401, 403, 404):
                            return False
                except (httpx.TimeoutException, httpx.NetworkError):
                    if attempt < 2:
                        await asyncio.sleep(2 ** attempt)
        return False
    finally:
        if os.path.exists(tmp_path):
            try:
                os.remove(tmp_path)
            except Exception:
                pass
