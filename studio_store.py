# -*- coding: utf-8 -*-
"""
RODRIX MUSIC STUDIO 3.0.0 — MODELO DE DATOS Y PERSISTENCIA ADITIVA (SQLite + Google Drive)

Ampliación completamente aditiva, idempotente y transaccional del almacenamiento SQLite
existente (`rodrix_persistence.db`), preservando intactos:
  - Tablas legadas (`tracks`, `users`, `deleted_tracks`, `pending_operations`, `generation_tasks`).
  - Esquema v2 de Rodrix Music Experience (`music_experience.py`).

Entidades persistidas con aislamiento estricto por propietario (`owner_email`):
  1. `studio_audio_assets`       — Registro de activos de audio (original inmutable, streaming, WAV proveedor, FLAC, masters, uploads).
  2. `studio_audio_analysis`     — Resultados en caché de análisis técnico FFprobe/FFmpeg (LUFS, LRA, True Peak, espectro, waveform).
  3. `studio_mastering_jobs`     — Trabajos persistentes de masterización individual y de álbum (recuperables ante reinicios).
  4. `studio_mastering_presets`  — Perfiles de masterización personalizados del usuario (+ 13 perfiles integrados).
  5. `studio_artist_profiles`    — Perfiles artísticos privados por usuario.
  6. `studio_album_projects`     — Proyectos de producción en Rodrix Album Studio (álbum, EP, single, compilación, vivo, especial).
  7. `studio_album_tracks`       — Referencias ordenadas de canciones dentro de cada proyecto (sin duplicar audios físicos).
  8. `studio_discography_editions` — Publicaciones internas y ediciones inmutables en Mi Discografía (trazabilidad completa).
  9. `studio_export_jobs`        — Trabajos controlados de exportación ZIP.
 10. `studio_tombstones`         — Lápidas de borrado para sincronización segura con Google Drive sin resurrección.
"""

from __future__ import annotations

import contextlib
import datetime
import json
import os
import sqlite3
import threading
import time
import uuid
from typing import Any, Callable, Dict, List, Optional, Tuple

STUDIO_SCHEMA_VERSION = 3

VALID_PROVENANCE_CATEGORIES = (
    "verified_lossless_original",  # Original sin pérdidas verificado
    "provider_wav",                # WAV entregado por el proveedor (origen previo no confirmable)
    "compressed_original",         # Original comprimido (MP3/AAC/OGG del proveedor)
    "converted_wav",               # WAV convertido desde fuente comprimida
    "converted_flac",              # FLAC convertido desde fuente comprimida
    "professional_master",         # Master profesional procesado
    "user_audio",                  # Audio original autorizado importado por el usuario
)

PROVENANCE_LABELS_ES = {
    "verified_lossless_original": "Original sin pérdidas verificado",
    "provider_wav": "WAV entregado por el proveedor",
    "compressed_original": "Original comprimido",
    "converted_wav": "WAV convertido",
    "converted_flac": "FLAC convertido",
    "professional_master": "Master profesional",
    "user_audio": "Audio de usuario",
}

VALID_ASSET_ROLES = (
    "original",
    "streaming",
    "provider_wav",
    "converted_wav",
    "converted_flac",
    "master",
    "user_upload",
    "alternative",
)

VALID_RELEASE_TYPES = (
    "album",
    "ep",
    "single",
    "compilation",
    "live",
    "special_edition",
    "custom",
)

VALID_ALBUM_STATUSES = (
    "draft",
    "in_production",
    "mastering",
    "ready_to_publish",
    "published",
    "archived",
)

VALID_EDITION_TYPES = (
    "original",
    "remastered",
    "acoustic",
    "anniversary",
    "instrumental",
    "special",
)

BUILTIN_MASTERING_PROFILES: List[Dict[str, Any]] = [
    {
        "id": "original",
        "name": "Original sin procesamiento",
        "description": "Conserva la señal intacta sin ecualización, compresión ni limitación.",
        "is_builtin": True,
        "params": {
            "bypass": True,
            "target_lufs": None,
            "true_peak_db": -1.0,
            "lra": 11.0,
            "eq_low_db": 0.0,
            "eq_mid_db": 0.0,
            "eq_high_db": 0.0,
            "tilt_db": 0.0,
            "comp_ratio": 1.0,
            "comp_threshold_db": -24.0,
            "stereo_width": 1.0,
            "limiter_ceiling_db": -1.0,
            "gain_db": 0.0,
            "fade_in_sec": 0.0,
            "fade_out_sec": 0.0,
        },
    },
    {
        "id": "master_natural",
        "name": "Master natural",
        "description": "Pulido transparente de estudio con dinámica musical preservada (-14 LUFS, -1.0 dBTP).",
        "is_builtin": True,
        "params": {
            "target_lufs": -14.0,
            "true_peak_db": -1.0,
            "lra": 10.0,
            "eq_low_db": 0.5,
            "eq_mid_db": 0.0,
            "eq_high_db": 0.8,
            "tilt_db": 0.0,
            "comp_ratio": 1.8,
            "comp_threshold_db": -20.0,
            "stereo_width": 1.05,
            "limiter_ceiling_db": -1.0,
            "gain_db": 0.0,
            "fade_in_sec": 0.0,
            "fade_out_sec": 0.0,
        },
    },
    {
        "id": "streaming_balanced",
        "name": "Streaming equilibrado",
        "description": "Referencia balanceada para plataformas de streaming (-14 LUFS, techo -1.0 dBTP).",
        "is_builtin": True,
        "params": {
            "target_lufs": -14.0,
            "true_peak_db": -1.0,
            "lra": 9.0,
            "eq_low_db": 1.0,
            "eq_mid_db": 0.3,
            "eq_high_db": 1.2,
            "tilt_db": 0.0,
            "comp_ratio": 2.2,
            "comp_threshold_db": -19.0,
            "stereo_width": 1.12,
            "limiter_ceiling_db": -1.0,
            "gain_db": 0.0,
            "fade_in_sec": 0.0,
            "fade_out_sec": 0.0,
        },
    },
    {
        "id": "high_dynamics",
        "name": "Alta dinámica",
        "description": "Respeta transientes y respiro musical amplio (-16 LUFS, compresión mínima).",
        "is_builtin": True,
        "params": {
            "target_lufs": -16.0,
            "true_peak_db": -1.2,
            "lra": 13.0,
            "eq_low_db": 0.3,
            "eq_mid_db": 0.0,
            "eq_high_db": 0.6,
            "tilt_db": 0.0,
            "comp_ratio": 1.4,
            "comp_threshold_db": -24.0,
            "stereo_width": 1.04,
            "limiter_ceiling_db": -1.2,
            "gain_db": 0.0,
            "fade_in_sec": 0.0,
            "fade_out_sec": 0.0,
        },
    },
    {
        "id": "acoustic",
        "name": "Acústico",
        "description": "Calidez orgánica en madera y voces, aire sutil arriba y graves controlados.",
        "is_builtin": True,
        "params": {
            "target_lufs": -15.0,
            "true_peak_db": -1.0,
            "lra": 11.0,
            "eq_low_db": 0.8,
            "eq_mid_db": 0.6,
            "eq_high_db": 1.4,
            "tilt_db": 0.3,
            "comp_ratio": 1.7,
            "comp_threshold_db": -22.0,
            "stereo_width": 1.08,
            "limiter_ceiling_db": -1.0,
            "gain_db": 0.0,
            "fade_in_sec": 0.0,
            "fade_out_sec": 0.0,
        },
    },
    {
        "id": "rock",
        "name": "Rock",
        "description": "Pegada firme en bombo/bajo, medios presentes en guitarras y energía controlada (-11 LUFS).",
        "is_builtin": True,
        "params": {
            "target_lufs": -11.0,
            "true_peak_db": -1.0,
            "lra": 8.0,
            "eq_low_db": 1.8,
            "eq_mid_db": 1.0,
            "eq_high_db": 1.5,
            "tilt_db": 0.0,
            "comp_ratio": 2.8,
            "comp_threshold_db": -17.0,
            "stereo_width": 1.15,
            "limiter_ceiling_db": -1.0,
            "gain_db": 0.0,
            "fade_in_sec": 0.0,
            "fade_out_sec": 0.0,
        },
    },
    {
        "id": "pop",
        "name": "Pop",
        "description": "Brillo moderno, definición vocal al frente y graves sólidos (-11.5 LUFS).",
        "is_builtin": True,
        "params": {
            "target_lufs": -11.5,
            "true_peak_db": -1.0,
            "lra": 8.0,
            "eq_low_db": 1.6,
            "eq_mid_db": 0.5,
            "eq_high_db": 2.0,
            "tilt_db": 0.4,
            "comp_ratio": 2.6,
            "comp_threshold_db": -18.0,
            "stereo_width": 1.18,
            "limiter_ceiling_db": -1.0,
            "gain_db": 0.0,
            "fade_in_sec": 0.0,
            "fade_out_sec": 0.0,
        },
    },
    {
        "id": "gospel",
        "name": "Gospel",
        "description": "Riqueza coral, cuerpo cálido en órgano/bajo y claridad en armonías vocales (-12.5 LUFS).",
        "is_builtin": True,
        "params": {
            "target_lufs": -12.5,
            "true_peak_db": -1.0,
            "lra": 9.5,
            "eq_low_db": 1.5,
            "eq_mid_db": 1.2,
            "eq_high_db": 1.4,
            "tilt_db": 0.0,
            "comp_ratio": 2.3,
            "comp_threshold_db": -19.0,
            "stereo_width": 1.16,
            "limiter_ceiling_db": -1.0,
            "gain_db": 0.0,
            "fade_in_sec": 0.0,
            "fade_out_sec": 0.0,
        },
    },
    {
        "id": "worship",
        "name": "Worship",
        "description": "Espaciosidad atmosférica, voces claras y dinámica creciente en estribillos (-13.5 LUFS).",
        "is_builtin": True,
        "params": {
            "target_lufs": -13.5,
            "true_peak_db": -1.0,
            "lra": 10.5,
            "eq_low_db": 1.1,
            "eq_mid_db": 0.7,
            "eq_high_db": 1.6,
            "tilt_db": 0.2,
            "comp_ratio": 2.0,
            "comp_threshold_db": -20.0,
            "stereo_width": 1.20,
            "limiter_ceiling_db": -1.0,
            "gain_db": 0.0,
            "fade_in_sec": 0.0,
            "fade_out_sec": 0.0,
        },
    },
    {
        "id": "jazz",
        "name": "Jazz",
        "description": "Calidez acústica natural, agudos sedosos y microdinámica intacta (-16 LUFS).",
        "is_builtin": True,
        "params": {
            "target_lufs": -16.0,
            "true_peak_db": -1.2,
            "lra": 13.0,
            "eq_low_db": 1.0,
            "eq_mid_db": 0.4,
            "eq_high_db": -0.4,
            "tilt_db": -0.5,
            "comp_ratio": 1.5,
            "comp_threshold_db": -23.0,
            "stereo_width": 1.06,
            "limiter_ceiling_db": -1.2,
            "gain_db": 0.0,
            "fade_in_sec": 0.0,
            "fade_out_sec": 0.0,
        },
    },
    {
        "id": "cinematic",
        "name": "Cinematográfico",
        "description": "Escenario estereofónico amplio, subgraves profundos y gran rango dinámico (-16 LUFS).",
        "is_builtin": True,
        "params": {
            "target_lufs": -16.0,
            "true_peak_db": -1.0,
            "lra": 14.0,
            "eq_low_db": 1.8,
            "eq_mid_db": -0.3,
            "eq_high_db": 1.2,
            "tilt_db": 0.0,
            "comp_ratio": 1.6,
            "comp_threshold_db": -23.0,
            "stereo_width": 1.25,
            "limiter_ceiling_db": -1.0,
            "gain_db": 0.0,
            "fade_in_sec": 0.0,
            "fade_out_sec": 0.0,
        },
    },
    {
        "id": "vintage_analog",
        "name": "Vintage analógico",
        "description": "Carácter cálido de cinta con suavizado de agudos extremos y cuerpo redondo (-13.5 LUFS).",
        "is_builtin": True,
        "params": {
            "target_lufs": -13.5,
            "true_peak_db": -1.0,
            "lra": 10.0,
            "eq_low_db": 2.0,
            "eq_mid_db": 0.5,
            "eq_high_db": -1.8,
            "tilt_db": -1.0,
            "comp_ratio": 2.2,
            "comp_threshold_db": -20.0,
            "stereo_width": 1.02,
            "limiter_ceiling_db": -1.0,
            "gain_db": 0.0,
            "fade_in_sec": 0.0,
            "fade_out_sec": 0.0,
        },
    },
    {
        "id": "custom",
        "name": "Personalizado",
        "description": "Control manual completo de EQ, compresión, LUFS objetivo, True Peak, estéreo y fades.",
        "is_builtin": True,
        "params": {
            "target_lufs": -14.0,
            "true_peak_db": -1.0,
            "lra": 10.0,
            "eq_low_db": 0.0,
            "eq_mid_db": 0.0,
            "eq_high_db": 0.0,
            "tilt_db": 0.0,
            "comp_ratio": 2.0,
            "comp_threshold_db": -20.0,
            "stereo_width": 1.0,
            "limiter_ceiling_db": -1.0,
            "gain_db": 0.0,
            "fade_in_sec": 0.0,
            "fade_out_sec": 0.0,
        },
    },
]

BUILTIN_MASTERING_BY_ID = {p["id"]: p for p in BUILTIN_MASTERING_PROFILES}


def _now_iso() -> str:
    return datetime.datetime.now(datetime.timezone.utc).replace(microsecond=0).isoformat()


def _norm_email(email: Any) -> str:
    return str(email or "").strip().lower()


def _safe_json_loads(raw: Any, default: Any) -> Any:
    if raw is None or raw == "":
        return default
    if isinstance(raw, (dict, list)):
        return raw
    try:
        return json.loads(raw)
    except Exception:
        return default


def _safe_json_dumps(val: Any) -> str:
    return json.dumps(val, ensure_ascii=False, separators=(",", ":"))


class StudioStore:
    """
    Almacén SQLite transaccional, aditivo e idempotente para RODRIX MUSIC STUDIO 3.0.0.
    Soporta exportación/fusión segura con Google Drive y recuperación ante reinicios.
    """

    def __init__(self, db_path_getter: Callable[[], str], json_backup_path: Optional[str] = None):
        self._db_path_getter = db_path_getter
        self._json_backup_path = json_backup_path or "rodrix_studio_v3.json"
        self._lock = threading.RLock()
        self._initialized_paths: set = set()

    def get_db_path(self) -> str:
        return self._db_path_getter()

    def _connect(self) -> sqlite3.Connection:
        db_path = self.get_db_path()
        parent = os.path.dirname(os.path.abspath(db_path))
        if parent:
            os.makedirs(parent, exist_ok=True)
        conn = sqlite3.connect(db_path, timeout=30.0, isolation_level=None)
        conn.row_factory = sqlite3.Row
        conn.execute("PRAGMA journal_mode=WAL")
        conn.execute("PRAGMA synchronous=NORMAL")
        conn.execute("PRAGMA foreign_keys=ON")
        return conn

    @contextlib.contextmanager
    def _tx(self):
        with self._lock:
            self.ensure_schema()
            conn = self._connect()
            try:
                conn.execute("BEGIN IMMEDIATE")
                yield conn
                conn.execute("COMMIT")
            except Exception:
                try:
                    conn.execute("ROLLBACK")
                except Exception:
                    pass
                raise
            finally:
                conn.close()

    @contextlib.contextmanager
    def _read_conn(self):
        with self._lock:
            self.ensure_schema()
            conn = self._connect()
            try:
                yield conn
            finally:
                conn.close()

    def ensure_schema(self) -> None:
        db_path = self.get_db_path()
        with self._lock:
            if db_path in self._initialized_paths and os.path.exists(db_path):
                return
            conn = self._connect()
            try:
                conn.executescript(
                    """
                    CREATE TABLE IF NOT EXISTS studio_schema_meta (
                        meta_key TEXT PRIMARY KEY,
                        meta_value TEXT NOT NULL,
                        updated_at TEXT NOT NULL
                    );

                    CREATE TABLE IF NOT EXISTS studio_audio_assets (
                        asset_id TEXT PRIMARY KEY,
                        track_id TEXT NOT NULL,
                        owner_email TEXT NOT NULL,
                        role TEXT NOT NULL DEFAULT 'original',
                        origin TEXT NOT NULL DEFAULT 'library',
                        provenance_category TEXT NOT NULL DEFAULT 'compressed_original',
                        provenance_verification_level TEXT NOT NULL DEFAULT 'detected_from_file',
                        format TEXT NOT NULL DEFAULT 'mp3',
                        codec TEXT NOT NULL DEFAULT '',
                        sample_rate INTEGER DEFAULT 0,
                        bit_depth INTEGER DEFAULT NULL,
                        bitrate INTEGER DEFAULT 0,
                        channels INTEGER DEFAULT 2,
                        duration_sec REAL DEFAULT 0.0,
                        size_bytes INTEGER DEFAULT 0,
                        sha256 TEXT NOT NULL DEFAULT '',
                        obtained_at TEXT NOT NULL,
                        drive_file_id TEXT NOT NULL DEFAULT '',
                        drive_folder_path TEXT NOT NULL DEFAULT '',
                        local_path TEXT NOT NULL DEFAULT '',
                        processing_status TEXT NOT NULL DEFAULT 'ready',
                        source_asset_id TEXT NOT NULL DEFAULT '',
                        processing_applied_json TEXT NOT NULL DEFAULT '{}',
                        is_immutable INTEGER NOT NULL DEFAULT 0,
                        label TEXT NOT NULL DEFAULT '',
                        created_at TEXT NOT NULL,
                        updated_at TEXT NOT NULL
                    );
                    CREATE INDEX IF NOT EXISTS idx_studio_assets_owner_track
                        ON studio_audio_assets(owner_email, track_id);
                    CREATE INDEX IF NOT EXISTS idx_studio_assets_owner_sha
                        ON studio_audio_assets(owner_email, sha256);

                    CREATE TABLE IF NOT EXISTS studio_audio_analysis (
                        analysis_id TEXT PRIMARY KEY,
                        asset_id TEXT NOT NULL UNIQUE,
                        track_id TEXT NOT NULL,
                        owner_email TEXT NOT NULL,
                        format TEXT NOT NULL DEFAULT '',
                        codec TEXT NOT NULL DEFAULT '',
                        sample_rate INTEGER DEFAULT 0,
                        bit_depth INTEGER DEFAULT NULL,
                        bitrate INTEGER DEFAULT 0,
                        channels INTEGER DEFAULT 2,
                        duration_sec REAL DEFAULT 0.0,
                        size_bytes INTEGER DEFAULT 0,
                        integrated_lufs REAL DEFAULT NULL,
                        lra REAL DEFAULT NULL,
                        true_peak_dbtp REAL DEFAULT NULL,
                        rms_db REAL DEFAULT NULL,
                        max_peak_db REAL DEFAULT NULL,
                        clipping_events INTEGER DEFAULT 0,
                        dynamic_range_db REAL DEFAULT NULL,
                        dynamic_range_method TEXT NOT NULL DEFAULT 'PLR (True Peak - Integrated LUFS) + EBU R128 LRA',
                        stereo_balance_db REAL DEFAULT NULL,
                        stereo_correlation REAL DEFAULT NULL,
                        provenance_category TEXT NOT NULL DEFAULT 'compressed_original',
                        waveform_peaks_json TEXT NOT NULL DEFAULT '[]',
                        spectrum_bins_json TEXT NOT NULL DEFAULT '[]',
                        spectrogram_path TEXT NOT NULL DEFAULT '',
                        data_sources_json TEXT NOT NULL DEFAULT '{}',
                        analyzed_at TEXT NOT NULL,
                        updated_at TEXT NOT NULL
                    );
                    CREATE INDEX IF NOT EXISTS idx_studio_analysis_owner_track
                        ON studio_audio_analysis(owner_email, track_id);

                    CREATE TABLE IF NOT EXISTS studio_mastering_jobs (
                        job_id TEXT PRIMARY KEY,
                        owner_email TEXT NOT NULL,
                        scope TEXT NOT NULL DEFAULT 'track',
                        target_id TEXT NOT NULL,
                        profile_id TEXT NOT NULL DEFAULT 'master_natural',
                        params_json TEXT NOT NULL DEFAULT '{}',
                        status TEXT NOT NULL DEFAULT 'queued',
                        progress_pct INTEGER NOT NULL DEFAULT 0,
                        current_track_id TEXT NOT NULL DEFAULT '',
                        current_track_title TEXT NOT NULL DEFAULT '',
                        total_items INTEGER NOT NULL DEFAULT 1,
                        completed_items INTEGER NOT NULL DEFAULT 0,
                        items_json TEXT NOT NULL DEFAULT '[]',
                        result_json TEXT NOT NULL DEFAULT '{}',
                        error_msg TEXT NOT NULL DEFAULT '',
                        cancel_requested INTEGER NOT NULL DEFAULT 0,
                        created_at TEXT NOT NULL,
                        updated_at TEXT NOT NULL
                    );
                    CREATE INDEX IF NOT EXISTS idx_studio_mjobs_owner
                        ON studio_mastering_jobs(owner_email, created_at DESC);

                    CREATE TABLE IF NOT EXISTS studio_mastering_presets (
                        preset_id TEXT PRIMARY KEY,
                        owner_email TEXT NOT NULL,
                        name TEXT NOT NULL,
                        description TEXT NOT NULL DEFAULT '',
                        params_json TEXT NOT NULL DEFAULT '{}',
                        created_at TEXT NOT NULL,
                        updated_at TEXT NOT NULL
                    );

                    CREATE TABLE IF NOT EXISTS studio_artist_profiles (
                        artist_id TEXT PRIMARY KEY,
                        owner_email TEXT NOT NULL,
                        artist_name TEXT NOT NULL,
                        photo_url TEXT NOT NULL DEFAULT '',
                        photo_drive_id TEXT NOT NULL DEFAULT '',
                        logo_url TEXT NOT NULL DEFAULT '',
                        logo_drive_id TEXT NOT NULL DEFAULT '',
                        bio TEXT NOT NULL DEFAULT '',
                        genres TEXT NOT NULL DEFAULT '',
                        country TEXT NOT NULL DEFAULT '',
                        project_description TEXT NOT NULL DEFAULT '',
                        social_links_json TEXT NOT NULL DEFAULT '{}',
                        website TEXT NOT NULL DEFAULT '',
                        is_private INTEGER NOT NULL DEFAULT 1,
                        created_at TEXT NOT NULL,
                        updated_at TEXT NOT NULL
                    );
                    CREATE INDEX IF NOT EXISTS idx_studio_artists_owner
                        ON studio_artist_profiles(owner_email, artist_name);

                    CREATE TABLE IF NOT EXISTS studio_album_projects (
                        album_id TEXT PRIMARY KEY,
                        owner_email TEXT NOT NULL,
                        artist_profile_id TEXT NOT NULL DEFAULT '',
                        release_type TEXT NOT NULL DEFAULT 'album',
                        title TEXT NOT NULL,
                        primary_artist TEXT NOT NULL DEFAULT '',
                        featured_artists TEXT NOT NULL DEFAULT '',
                        genre TEXT NOT NULL DEFAULT '',
                        subgenre TEXT NOT NULL DEFAULT '',
                        year INTEGER DEFAULT NULL,
                        release_date TEXT NOT NULL DEFAULT '',
                        language TEXT NOT NULL DEFAULT 'es',
                        description TEXT NOT NULL DEFAULT '',
                        artistic_concept TEXT NOT NULL DEFAULT '',
                        producer TEXT NOT NULL DEFAULT '',
                        composer TEXT NOT NULL DEFAULT '',
                        lyricist TEXT NOT NULL DEFAULT '',
                        record_label TEXT NOT NULL DEFAULT '',
                        rights_credits TEXT NOT NULL DEFAULT '',
                        cover_url TEXT NOT NULL DEFAULT '',
                        cover_drive_id TEXT NOT NULL DEFAULT '',
                        cover_meta_json TEXT NOT NULL DEFAULT '{}',
                        back_cover_url TEXT NOT NULL DEFAULT '',
                        back_cover_drive_id TEXT NOT NULL DEFAULT '',
                        isrc TEXT NOT NULL DEFAULT '',
                        upc TEXT NOT NULL DEFAULT '',
                        status TEXT NOT NULL DEFAULT 'draft',
                        playback_prefs_json TEXT NOT NULL DEFAULT '{}',
                        created_at TEXT NOT NULL,
                        updated_at TEXT NOT NULL
                    );
                    CREATE INDEX IF NOT EXISTS idx_studio_albums_owner
                        ON studio_album_projects(owner_email, updated_at DESC);

                    CREATE TABLE IF NOT EXISTS studio_album_tracks (
                        album_track_id TEXT PRIMARY KEY,
                        album_id TEXT NOT NULL,
                        owner_email TEXT NOT NULL,
                        track_id TEXT NOT NULL,
                        track_number INTEGER NOT NULL DEFAULT 1,
                        selected_asset_id TEXT NOT NULL DEFAULT '',
                        master_asset_id TEXT NOT NULL DEFAULT '',
                        gain_offset_db REAL NOT NULL DEFAULT 0.0,
                        mastering_profile_override TEXT NOT NULL DEFAULT '',
                        mastering_params_override_json TEXT NOT NULL DEFAULT '{}',
                        status TEXT NOT NULL DEFAULT 'ready',
                        notes TEXT NOT NULL DEFAULT '',
                        created_at TEXT NOT NULL,
                        updated_at TEXT NOT NULL,
                        FOREIGN KEY (album_id) REFERENCES studio_album_projects(album_id) ON DELETE CASCADE
                    );
                    CREATE INDEX IF NOT EXISTS idx_studio_album_tracks_album
                        ON studio_album_tracks(album_id, track_number);

                    CREATE TABLE IF NOT EXISTS studio_discography_editions (
                        edition_id TEXT PRIMARY KEY,
                        release_id TEXT NOT NULL,
                        album_id TEXT NOT NULL,
                        owner_email TEXT NOT NULL,
                        artist_profile_id TEXT NOT NULL DEFAULT '',
                        edition_type TEXT NOT NULL DEFAULT 'original',
                        edition_label TEXT NOT NULL DEFAULT 'Edición original',
                        parent_edition_id TEXT NOT NULL DEFAULT '',
                        version_number INTEGER NOT NULL DEFAULT 1,
                        status TEXT NOT NULL DEFAULT 'published',
                        title TEXT NOT NULL,
                        primary_artist TEXT NOT NULL DEFAULT '',
                        release_type TEXT NOT NULL DEFAULT 'album',
                        genre TEXT NOT NULL DEFAULT '',
                        year INTEGER DEFAULT NULL,
                        release_date TEXT NOT NULL DEFAULT '',
                        track_count INTEGER NOT NULL DEFAULT 0,
                        total_duration_sec REAL NOT NULL DEFAULT 0.0,
                        quality_summary TEXT NOT NULL DEFAULT '',
                        cover_url TEXT NOT NULL DEFAULT '',
                        snapshot_json TEXT NOT NULL DEFAULT '{}',
                        published_at TEXT NOT NULL,
                        archived_at TEXT NOT NULL DEFAULT '',
                        created_at TEXT NOT NULL,
                        updated_at TEXT NOT NULL
                    );
                    CREATE INDEX IF NOT EXISTS idx_studio_disco_owner
                        ON studio_discography_editions(owner_email, published_at DESC);

                    CREATE TABLE IF NOT EXISTS studio_export_jobs (
                        export_id TEXT PRIMARY KEY,
                        owner_email TEXT NOT NULL,
                        album_id TEXT NOT NULL DEFAULT '',
                        edition_id TEXT NOT NULL DEFAULT '',
                        format_mode TEXT NOT NULL DEFAULT 'best_available',
                        options_json TEXT NOT NULL DEFAULT '{}',
                        status TEXT NOT NULL DEFAULT 'queued',
                        progress_pct INTEGER NOT NULL DEFAULT 0,
                        output_path TEXT NOT NULL DEFAULT '',
                        output_filename TEXT NOT NULL DEFAULT '',
                        output_size_bytes INTEGER NOT NULL DEFAULT 0,
                        warnings_json TEXT NOT NULL DEFAULT '[]',
                        error_msg TEXT NOT NULL DEFAULT '',
                        created_at TEXT NOT NULL,
                        updated_at TEXT NOT NULL
                    );
                    CREATE INDEX IF NOT EXISTS idx_studio_exports_owner
                        ON studio_export_jobs(owner_email, created_at DESC);

                    CREATE TABLE IF NOT EXISTS studio_tombstones (
                        entity_key TEXT PRIMARY KEY,
                        entity_type TEXT NOT NULL,
                        entity_id TEXT NOT NULL,
                        owner_email TEXT NOT NULL,
                        deleted_at TEXT NOT NULL
                    );

                    CREATE TABLE IF NOT EXISTS studio_engine_comparisons (
                        comparison_id TEXT PRIMARY KEY,
                        owner_email TEXT NOT NULL,
                        title TEXT NOT NULL,
                        prompt_style TEXT NOT NULL DEFAULT '',
                        prompt_lyrics TEXT NOT NULL DEFAULT '',
                        is_instrumental INTEGER NOT NULL DEFAULT 0,
                        engine_ids_json TEXT NOT NULL DEFAULT '[]',
                        entries_json TEXT NOT NULL DEFAULT '[]',
                        estimated_cost_json TEXT NOT NULL DEFAULT '{}',
                        status TEXT NOT NULL DEFAULT 'draft',
                        created_at TEXT NOT NULL,
                        updated_at TEXT NOT NULL
                    );
                    CREATE INDEX IF NOT EXISTS idx_studio_eng_comp_owner
                        ON studio_engine_comparisons(owner_email, updated_at DESC);

                    CREATE TABLE IF NOT EXISTS studio_engine_ratings (
                        rating_id TEXT PRIMARY KEY,
                        comparison_id TEXT NOT NULL,
                        owner_email TEXT NOT NULL,
                        engine_id TEXT NOT NULL,
                        track_id TEXT NOT NULL DEFAULT '',
                        scores_json TEXT NOT NULL DEFAULT '{}',
                        notes TEXT NOT NULL DEFAULT '',
                        created_at TEXT NOT NULL,
                        updated_at TEXT NOT NULL
                    );
                    CREATE INDEX IF NOT EXISTS idx_studio_eng_ratings_comp
                        ON studio_engine_ratings(comparison_id, owner_email);

                    CREATE TABLE IF NOT EXISTS studio_production_preferences (
                        owner_email TEXT PRIMARY KEY,
                        default_profile TEXT NOT NULL DEFAULT 'hifi_natural',
                        auto_optimize INTEGER NOT NULL DEFAULT 1,
                        playback_mode TEXT NOT NULL DEFAULT 'auto',
                        direct_audio_mode INTEGER NOT NULL DEFAULT 0,
                        external_eq_compat INTEGER NOT NULL DEFAULT 1,
                        updated_at TEXT NOT NULL
                    );

                    CREATE TABLE IF NOT EXISTS studio_adaptive_runs (
                        run_id TEXT PRIMARY KEY,
                        owner_email TEXT NOT NULL,
                        track_id TEXT NOT NULL,
                        original_asset_id TEXT NOT NULL DEFAULT '',
                        optimized_asset_id TEXT NOT NULL DEFAULT '',
                        production_profile TEXT NOT NULL DEFAULT 'hifi_natural',
                        directives_sent TEXT NOT NULL DEFAULT '',
                        engine_requested TEXT NOT NULL DEFAULT '',
                        engine_reported TEXT NOT NULL DEFAULT '',
                        algorithm_version TEXT NOT NULL DEFAULT 'rodrix_adaptive_v1.0',
                        decision TEXT NOT NULL DEFAULT 'keep_original',
                        recommended_version TEXT NOT NULL DEFAULT 'original',
                        user_preferred_version TEXT NOT NULL DEFAULT 'recommended',
                        status_message TEXT NOT NULL DEFAULT '',
                        before_json TEXT NOT NULL DEFAULT '{}',
                        after_json TEXT NOT NULL DEFAULT '{}',
                        corrections_json TEXT NOT NULL DEFAULT '[]',
                        validation_json TEXT NOT NULL DEFAULT '{}',
                        output_sha256 TEXT NOT NULL DEFAULT '',
                        created_at TEXT NOT NULL,
                        updated_at TEXT NOT NULL
                    );
                    CREATE INDEX IF NOT EXISTS idx_studio_adaptive_track
                        ON studio_adaptive_runs(owner_email, track_id, updated_at DESC);
                    """
                )
                now = _now_iso()
                conn.execute("BEGIN IMMEDIATE")
                conn.execute(
                    "INSERT OR IGNORE INTO studio_schema_meta (meta_key, meta_value, updated_at) VALUES ('schema_version', ?, ?)",
                    (str(STUDIO_SCHEMA_VERSION), now),
                )
                conn.execute(
                    "INSERT OR IGNORE INTO studio_schema_meta (meta_key, meta_value, updated_at) VALUES ('revision', '1', ?)",
                    (now,),
                )
                conn.execute("COMMIT")
                self._initialized_paths.add(db_path)
            except Exception:
                try:
                    conn.execute("ROLLBACK")
                except Exception:
                    pass
                raise
            finally:
                conn.close()

    def _bump_revision(self, conn: sqlite3.Connection) -> int:
        row = conn.execute("SELECT meta_value FROM studio_schema_meta WHERE meta_key='revision'").fetchone()
        cur = int(row["meta_value"]) if row else 1
        nxt = cur + 1
        now = _now_iso()
        conn.execute(
            "INSERT OR REPLACE INTO studio_schema_meta (meta_key, meta_value, updated_at) VALUES ('revision', ?, ?)",
            (str(nxt), now),
        )
        return nxt

    def get_meta(self) -> Dict[str, Any]:
        with self._read_conn() as conn:
            rows = conn.execute("SELECT meta_key, meta_value, updated_at FROM studio_schema_meta").fetchall()
            meta = {r["meta_key"]: r["meta_value"] for r in rows}
            counts = {}
            for tbl in (
                "studio_audio_assets",
                "studio_audio_analysis",
                "studio_mastering_jobs",
                "studio_artist_profiles",
                "studio_album_projects",
                "studio_album_tracks",
                "studio_discography_editions",
                "studio_export_jobs",
            ):
                counts[tbl] = conn.execute(f"SELECT COUNT(*) FROM {tbl}").fetchone()[0]
        return {
            "schema_version": int(meta.get("schema_version", STUDIO_SCHEMA_VERSION)),
            "revision": int(meta.get("revision", 1)),
            "ready": True,
            "counts": counts,
        }

    # ------------------------------------------------------------------
    # 1. AUDIO ASSETS (RODRIX HI-FI)
    # ------------------------------------------------------------------
    def _row_to_asset(self, row: sqlite3.Row) -> Dict[str, Any]:
        d = dict(row)
        d["processing_applied"] = _safe_json_loads(d.pop("processing_applied_json", "{}"), {})
        d["is_immutable"] = bool(d.get("is_immutable"))
        d["provenance_label"] = PROVENANCE_LABELS_ES.get(
            d.get("provenance_category", "compressed_original"),
            d.get("provenance_category", "Original comprimido"),
        )
        return d

    def upsert_audio_asset(self, owner_email: str, data: Dict[str, Any]) -> Dict[str, Any]:
        owner = _norm_email(owner_email)
        if not owner:
            raise ValueError("owner_email requerido")
        track_id = str(data.get("track_id") or "").strip()
        if not track_id:
            raise ValueError("track_id requerido")
        now = _now_iso()
        role = str(data.get("role") or "original").strip()
        if role not in VALID_ASSET_ROLES:
            role = "alternative"
        prov = str(data.get("provenance_category") or "compressed_original").strip()
        if prov not in VALID_PROVENANCE_CATEGORIES:
            prov = "compressed_original"
        sha256 = str(data.get("sha256") or "").strip().lower()

        with self._tx() as conn:
            # Proteger activos originales inmutables contra sobrescritura accidental
            asset_id = str(data.get("asset_id") or "").strip()
            existing = None
            if asset_id:
                existing = conn.execute(
                    "SELECT * FROM studio_audio_assets WHERE asset_id=? AND owner_email=?",
                    (asset_id, owner),
                ).fetchone()
            elif sha256 and role in ("original", "provider_wav", "user_upload"):
                existing = conn.execute(
                    "SELECT * FROM studio_audio_assets WHERE owner_email=? AND track_id=? AND sha256=? AND role=?",
                    (owner, track_id, sha256, role),
                ).fetchone()

            if existing:
                if existing["is_immutable"] and data.get("local_path") and existing["local_path"] and data.get("local_path") != existing["local_path"]:
                    # Solo actualizar drive_file_id o metadatos no destructivos, nunca sustituir el archivo inmutable
                    pass
                aid = existing["asset_id"]
                conn.execute(
                    """
                    UPDATE studio_audio_assets SET
                        codec = CASE WHEN ? != '' THEN ? ELSE codec END,
                        sample_rate = CASE WHEN ? > 0 THEN ? ELSE sample_rate END,
                        bit_depth = COALESCE(?, bit_depth),
                        bitrate = CASE WHEN ? > 0 THEN ? ELSE bitrate END,
                        channels = CASE WHEN ? > 0 THEN ? ELSE channels END,
                        duration_sec = CASE WHEN ? > 0 THEN ? ELSE duration_sec END,
                        size_bytes = CASE WHEN ? > 0 THEN ? ELSE size_bytes END,
                        sha256 = CASE WHEN ? != '' THEN ? ELSE sha256 END,
                        drive_file_id = CASE WHEN ? != '' THEN ? ELSE drive_file_id END,
                        drive_folder_path = CASE WHEN ? != '' THEN ? ELSE drive_folder_path END,
                        local_path = CASE WHEN is_immutable=0 AND ? != '' THEN ? WHEN local_path='' AND ? != '' THEN ? ELSE local_path END,
                        processing_status = COALESCE(NULLIF(?, ''), processing_status),
                        label = CASE WHEN ? != '' THEN ? ELSE label END,
                        updated_at = ?
                    WHERE asset_id=? AND owner_email=?
                    """,
                    (
                        str(data.get("codec") or ""), str(data.get("codec") or ""),
                        int(data.get("sample_rate") or 0), int(data.get("sample_rate") or 0),
                        data.get("bit_depth"),
                        int(data.get("bitrate") or 0), int(data.get("bitrate") or 0),
                        int(data.get("channels") or 0), int(data.get("channels") or 0),
                        float(data.get("duration_sec") or 0.0), float(data.get("duration_sec") or 0.0),
                        int(data.get("size_bytes") or 0), int(data.get("size_bytes") or 0),
                        sha256, sha256,
                        str(data.get("drive_file_id") or ""), str(data.get("drive_file_id") or ""),
                        str(data.get("drive_folder_path") or ""), str(data.get("drive_folder_path") or ""),
                        str(data.get("local_path") or ""), str(data.get("local_path") or ""),
                        str(data.get("local_path") or ""), str(data.get("local_path") or ""),
                        str(data.get("processing_status") or ""),
                        str(data.get("label") or ""), str(data.get("label") or ""),
                        now, aid, owner,
                    ),
                )
                self._bump_revision(conn)
                row = conn.execute("SELECT * FROM studio_audio_assets WHERE asset_id=?", (aid,)).fetchone()
                return self._row_to_asset(row)

            aid = asset_id or f"ast_{uuid.uuid4().hex[:16]}"
            is_immutable = 1 if (role in ("original", "provider_wav", "user_upload") or data.get("is_immutable")) else 0
            conn.execute(
                """
                INSERT INTO studio_audio_assets (
                    asset_id, track_id, owner_email, role, origin, provenance_category,
                    provenance_verification_level, format, codec, sample_rate, bit_depth,
                    bitrate, channels, duration_sec, size_bytes, sha256, obtained_at,
                    drive_file_id, drive_folder_path, local_path, processing_status,
                    source_asset_id, processing_applied_json, is_immutable, label,
                    created_at, updated_at
                ) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)
                """,
                (
                    aid,
                    track_id,
                    owner,
                    role,
                    str(data.get("origin") or "library"),
                    prov,
                    str(data.get("provenance_verification_level") or "detected_from_file"),
                    str(data.get("format") or "mp3").lower().lstrip("."),
                    str(data.get("codec") or ""),
                    int(data.get("sample_rate") or 0),
                    data.get("bit_depth"),
                    int(data.get("bitrate") or 0),
                    int(data.get("channels") or 2),
                    float(data.get("duration_sec") or 0.0),
                    int(data.get("size_bytes") or 0),
                    sha256,
                    str(data.get("obtained_at") or now),
                    str(data.get("drive_file_id") or ""),
                    str(data.get("drive_folder_path") or ""),
                    str(data.get("local_path") or ""),
                    str(data.get("processing_status") or "ready"),
                    str(data.get("source_asset_id") or ""),
                    _safe_json_dumps(data.get("processing_applied") or {}),
                    is_immutable,
                    str(data.get("label") or ""),
                    now,
                    now,
                ),
            )
            self._bump_revision(conn)
            row = conn.execute("SELECT * FROM studio_audio_assets WHERE asset_id=?", (aid,)).fetchone()
            return self._row_to_asset(row)

    def get_audio_asset(self, owner_email: str, asset_id: str) -> Optional[Dict[str, Any]]:
        owner = _norm_email(owner_email)
        with self._read_conn() as conn:
            row = conn.execute(
                "SELECT * FROM studio_audio_assets WHERE asset_id=? AND owner_email=?",
                (asset_id, owner),
            ).fetchone()
            return self._row_to_asset(row) if row else None

    def list_audio_assets(self, owner_email: str, track_id: Optional[str] = None) -> List[Dict[str, Any]]:
        owner = _norm_email(owner_email)
        with self._read_conn() as conn:
            if track_id:
                rows = conn.execute(
                    "SELECT * FROM studio_audio_assets WHERE owner_email=? AND track_id=? ORDER BY is_immutable DESC, created_at ASC",
                    (owner, str(track_id)),
                ).fetchall()
            else:
                rows = conn.execute(
                    "SELECT * FROM studio_audio_assets WHERE owner_email=? ORDER BY updated_at DESC",
                    (owner,),
                ).fetchall()
            return [self._row_to_asset(r) for r in rows]

    def find_asset_by_sha256(self, owner_email: str, sha256: str) -> Optional[Dict[str, Any]]:
        owner = _norm_email(owner_email)
        if not sha256:
            return None
        with self._read_conn() as conn:
            row = conn.execute(
                "SELECT * FROM studio_audio_assets WHERE owner_email=? AND sha256=? LIMIT 1",
                (owner, sha256.strip().lower()),
            ).fetchone()
            return self._row_to_asset(row) if row else None

    # ------------------------------------------------------------------
    # 2. AUDIO ANALYSIS (CACHEABLE TECHNICAL METRICS)
    # ------------------------------------------------------------------
    def _row_to_analysis(self, row: sqlite3.Row) -> Dict[str, Any]:
        d = dict(row)
        d["waveform_peaks"] = _safe_json_loads(d.pop("waveform_peaks_json", "[]"), [])
        d["spectrum_bins"] = _safe_json_loads(d.pop("spectrum_bins_json", "[]"), [])
        d["data_sources"] = _safe_json_loads(d.pop("data_sources_json", "{}"), {})
        d["provenance_label"] = PROVENANCE_LABELS_ES.get(
            d.get("provenance_category", "compressed_original"),
            d.get("provenance_category", ""),
        )
        return d

    def save_audio_analysis(self, owner_email: str, asset_id: str, track_id: str, metrics: Dict[str, Any]) -> Dict[str, Any]:
        owner = _norm_email(owner_email)
        now = _now_iso()
        with self._tx() as conn:
            existing = conn.execute(
                "SELECT analysis_id FROM studio_audio_analysis WHERE asset_id=? AND owner_email=?",
                (asset_id, owner),
            ).fetchone()
            an_id = existing["analysis_id"] if existing else f"an_{uuid.uuid4().hex[:16]}"
            conn.execute(
                """
                INSERT OR REPLACE INTO studio_audio_analysis (
                    analysis_id, asset_id, track_id, owner_email, format, codec,
                    sample_rate, bit_depth, bitrate, channels, duration_sec, size_bytes,
                    integrated_lufs, lra, true_peak_dbtp, rms_db, max_peak_db,
                    clipping_events, dynamic_range_db, dynamic_range_method,
                    stereo_balance_db, stereo_correlation, provenance_category,
                    waveform_peaks_json, spectrum_bins_json, spectrogram_path,
                    data_sources_json, analyzed_at, updated_at
                ) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)
                """,
                (
                    an_id,
                    asset_id,
                    str(track_id),
                    owner,
                    str(metrics.get("format") or ""),
                    str(metrics.get("codec") or ""),
                    int(metrics.get("sample_rate") or 0),
                    metrics.get("bit_depth"),
                    int(metrics.get("bitrate") or 0),
                    int(metrics.get("channels") or 2),
                    float(metrics.get("duration_sec") or 0.0),
                    int(metrics.get("size_bytes") or 0),
                    metrics.get("integrated_lufs"),
                    metrics.get("lra"),
                    metrics.get("true_peak_dbtp"),
                    metrics.get("rms_db"),
                    metrics.get("max_peak_db"),
                    int(metrics.get("clipping_events") or 0),
                    metrics.get("dynamic_range_db"),
                    str(metrics.get("dynamic_range_method") or "PLR (True Peak - Integrated LUFS) + EBU R128 LRA"),
                    metrics.get("stereo_balance_db"),
                    metrics.get("stereo_correlation"),
                    str(metrics.get("provenance_category") or "compressed_original"),
                    _safe_json_dumps(metrics.get("waveform_peaks") or []),
                    _safe_json_dumps(metrics.get("spectrum_bins") or []),
                    str(metrics.get("spectrogram_path") or ""),
                    _safe_json_dumps(metrics.get("data_sources") or {}),
                    str(metrics.get("analyzed_at") or now),
                    now,
                ),
            )
            self._bump_revision(conn)
            row = conn.execute("SELECT * FROM studio_audio_analysis WHERE analysis_id=?", (an_id,)).fetchone()
            return self._row_to_analysis(row)

    def get_audio_analysis(self, owner_email: str, asset_id: str) -> Optional[Dict[str, Any]]:
        owner = _norm_email(owner_email)
        with self._read_conn() as conn:
            row = conn.execute(
                "SELECT * FROM studio_audio_analysis WHERE asset_id=? AND owner_email=?",
                (asset_id, owner),
            ).fetchone()
            return self._row_to_analysis(row) if row else None

    def get_latest_track_analysis(self, owner_email: str, track_id: str) -> Optional[Dict[str, Any]]:
        owner = _norm_email(owner_email)
        with self._read_conn() as conn:
            row = conn.execute(
                "SELECT * FROM studio_audio_analysis WHERE owner_email=? AND track_id=? ORDER BY analyzed_at DESC LIMIT 1",
                (owner, str(track_id)),
            ).fetchone()
            return self._row_to_analysis(row) if row else None

    # ------------------------------------------------------------------
    # 3. MASTERING JOBS & PRESETS
    # ------------------------------------------------------------------
    def _row_to_mjob(self, row: sqlite3.Row) -> Dict[str, Any]:
        d = dict(row)
        d["params"] = _safe_json_loads(d.pop("params_json", "{}"), {})
        d["items"] = _safe_json_loads(d.pop("items_json", "[]"), [])
        d["result"] = _safe_json_loads(d.pop("result_json", "{}"), {})
        d["cancel_requested"] = bool(d.get("cancel_requested"))
        return d

    def create_mastering_job(
        self,
        owner_email: str,
        scope: str,
        target_id: str,
        profile_id: str,
        params: Dict[str, Any],
        items: List[Dict[str, Any]],
    ) -> Dict[str, Any]:
        owner = _norm_email(owner_email)
        now = _now_iso()
        jid = f"mjob_{uuid.uuid4().hex[:14]}"
        with self._tx() as conn:
            conn.execute(
                """
                INSERT INTO studio_mastering_jobs (
                    job_id, owner_email, scope, target_id, profile_id, params_json,
                    status, progress_pct, total_items, completed_items, items_json,
                    result_json, error_msg, cancel_requested, created_at, updated_at
                ) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)
                """,
                (
                    jid, owner, scope, str(target_id), profile_id,
                    _safe_json_dumps(params), "queued", 0, max(1, len(items)), 0,
                    _safe_json_dumps(items), "{}", "", 0, now, now,
                ),
            )
            self._bump_revision(conn)
            row = conn.execute("SELECT * FROM studio_mastering_jobs WHERE job_id=?", (jid,)).fetchone()
            return self._row_to_mjob(row)

    def update_mastering_job(self, job_id: str, owner_email: str, **updates: Any) -> Optional[Dict[str, Any]]:
        owner = _norm_email(owner_email)
        now = _now_iso()
        allowed = {
            "status", "progress_pct", "current_track_id", "current_track_title",
            "completed_items", "items", "result", "error_msg", "cancel_requested",
        }
        sets = ["updated_at=?"]
        vals: List[Any] = [now]
        for k, v in updates.items():
            if k not in allowed:
                continue
            if k == "items":
                sets.append("items_json=?")
                vals.append(_safe_json_dumps(v))
            elif k == "result":
                sets.append("result_json=?")
                vals.append(_safe_json_dumps(v))
            elif k == "cancel_requested":
                sets.append("cancel_requested=?")
                vals.append(1 if v else 0)
            else:
                sets.append(f"{k}=?")
                vals.append(v)
        vals.extend([job_id, owner])
        with self._tx() as conn:
            conn.execute(
                f"UPDATE studio_mastering_jobs SET {', '.join(sets)} WHERE job_id=? AND owner_email=?",
                vals,
            )
            row = conn.execute(
                "SELECT * FROM studio_mastering_jobs WHERE job_id=? AND owner_email=?",
                (job_id, owner),
            ).fetchone()
            return self._row_to_mjob(row) if row else None

    def get_mastering_job(self, owner_email: str, job_id: str) -> Optional[Dict[str, Any]]:
        owner = _norm_email(owner_email)
        with self._read_conn() as conn:
            row = conn.execute(
                "SELECT * FROM studio_mastering_jobs WHERE job_id=? AND owner_email=?",
                (job_id, owner),
            ).fetchone()
            return self._row_to_mjob(row) if row else None

    def list_mastering_jobs(self, owner_email: str, limit: int = 25) -> List[Dict[str, Any]]:
        owner = _norm_email(owner_email)
        with self._read_conn() as conn:
            rows = conn.execute(
                "SELECT * FROM studio_mastering_jobs WHERE owner_email=? ORDER BY created_at DESC LIMIT ?",
                (owner, max(1, min(limit, 100))),
            ).fetchall()
            return [self._row_to_mjob(r) for r in rows]

    def mark_interrupted_jobs_recoverable(self) -> int:
        """Al arrancar el servidor, marca trabajos que quedaron 'running' como 'interrupted' para reintento seguro."""
        now = _now_iso()
        with self._tx() as conn:
            cur1 = conn.execute(
                "UPDATE studio_mastering_jobs SET status='interrupted', error_msg='Servidor reiniciado durante el procesamiento; disponible para reintentar.', updated_at=? WHERE status IN ('running', 'queued')",
                (now,),
            )
            cur2 = conn.execute(
                "UPDATE studio_export_jobs SET status='interrupted', error_msg='Servidor reiniciado durante la exportación; disponible para reintentar.', updated_at=? WHERE status IN ('running', 'queued')",
                (now,),
            )
            return (cur1.rowcount or 0) + (cur2.rowcount or 0)

    def list_mastering_presets(self, owner_email: str) -> List[Dict[str, Any]]:
        owner = _norm_email(owner_email)
        with self._read_conn() as conn:
            rows = conn.execute(
                "SELECT * FROM studio_mastering_presets WHERE owner_email=? ORDER BY created_at DESC",
                (owner,),
            ).fetchall()
        custom = []
        for r in rows:
            custom.append({
                "id": r["preset_id"],
                "name": r["name"],
                "description": r["description"],
                "is_builtin": False,
                "params": _safe_json_loads(r["params_json"], {}),
                "created_at": r["created_at"],
            })
        return list(BUILTIN_MASTERING_PROFILES) + custom

    def save_mastering_preset(self, owner_email: str, name: str, description: str, params: Dict[str, Any]) -> Dict[str, Any]:
        owner = _norm_email(owner_email)
        clean_name = str(name or "").strip()[:80]
        if not clean_name:
            raise ValueError("Nombre de preset requerido")
        now = _now_iso()
        pid = f"mpres_{uuid.uuid4().hex[:12]}"
        with self._tx() as conn:
            conn.execute(
                "INSERT INTO studio_mastering_presets (preset_id, owner_email, name, description, params_json, created_at, updated_at) VALUES (?,?,?,?,?,?,?)",
                (pid, owner, clean_name, str(description or "")[:240], _safe_json_dumps(params), now, now),
            )
            self._bump_revision(conn)
        return {"id": pid, "name": clean_name, "description": str(description or "")[:240], "is_builtin": False, "params": params, "created_at": now}

    # ------------------------------------------------------------------
    # 4. ARTIST PROFILES (MI DISCOGRAFÍA)
    # ------------------------------------------------------------------
    def _row_to_artist(self, row: sqlite3.Row) -> Dict[str, Any]:
        d = dict(row)
        d["social_links"] = _safe_json_loads(d.pop("social_links_json", "{}"), {})
        d["is_private"] = bool(d.get("is_private", 1))
        return d

    def create_or_update_artist(self, owner_email: str, data: Dict[str, Any], artist_id: Optional[str] = None) -> Dict[str, Any]:
        owner = _norm_email(owner_email)
        name = str(data.get("artist_name") or "").strip()[:120]
        if not name:
            raise ValueError("El nombre artístico es obligatorio.")
        now = _now_iso()
        socials = data.get("social_links") if isinstance(data.get("social_links"), dict) else {}
        with self._tx() as conn:
            if artist_id:
                ex = conn.execute(
                    "SELECT artist_id FROM studio_artist_profiles WHERE artist_id=? AND owner_email=?",
                    (artist_id, owner),
                ).fetchone()
                if not ex:
                    raise KeyError("Perfil artístico no encontrado")
                conn.execute(
                    """
                    UPDATE studio_artist_profiles SET
                        artist_name=?, photo_url=?, photo_drive_id=?, logo_url=?, logo_drive_id=?,
                        bio=?, genres=?, country=?, project_description=?, social_links_json=?,
                        website=?, is_private=1, updated_at=?
                    WHERE artist_id=? AND owner_email=?
                    """,
                    (
                        name,
                        str(data.get("photo_url") or ""),
                        str(data.get("photo_drive_id") or ""),
                        str(data.get("logo_url") or ""),
                        str(data.get("logo_drive_id") or ""),
                        str(data.get("bio") or "")[:2000],
                        str(data.get("genres") or "")[:240],
                        str(data.get("country") or "")[:100],
                        str(data.get("project_description") or "")[:2000],
                        _safe_json_dumps(socials),
                        str(data.get("website") or "")[:300],
                        now, artist_id, owner,
                    ),
                )
                self._bump_revision(conn)
                row = conn.execute("SELECT * FROM studio_artist_profiles WHERE artist_id=?", (artist_id,)).fetchone()
                return self._row_to_artist(row)

            aid = f"art_{uuid.uuid4().hex[:14]}"
            conn.execute(
                """
                INSERT INTO studio_artist_profiles (
                    artist_id, owner_email, artist_name, photo_url, photo_drive_id,
                    logo_url, logo_drive_id, bio, genres, country, project_description,
                    social_links_json, website, is_private, created_at, updated_at
                ) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,1,?,?)
                """,
                (
                    aid, owner, name,
                    str(data.get("photo_url") or ""),
                    str(data.get("photo_drive_id") or ""),
                    str(data.get("logo_url") or ""),
                    str(data.get("logo_drive_id") or ""),
                    str(data.get("bio") or "")[:2000],
                    str(data.get("genres") or "")[:240],
                    str(data.get("country") or "")[:100],
                    str(data.get("project_description") or "")[:2000],
                    _safe_json_dumps(socials),
                    str(data.get("website") or "")[:300],
                    now, now,
                ),
            )
            self._bump_revision(conn)
            row = conn.execute("SELECT * FROM studio_artist_profiles WHERE artist_id=?", (aid,)).fetchone()
            return self._row_to_artist(row)

    def list_artists(self, owner_email: str) -> List[Dict[str, Any]]:
        owner = _norm_email(owner_email)
        with self._read_conn() as conn:
            rows = conn.execute(
                "SELECT * FROM studio_artist_profiles WHERE owner_email=? ORDER BY artist_name COLLATE NOCASE ASC",
                (owner,),
            ).fetchall()
            return [self._row_to_artist(r) for r in rows]

    def get_artist(self, owner_email: str, artist_id: str) -> Optional[Dict[str, Any]]:
        owner = _norm_email(owner_email)
        with self._read_conn() as conn:
            row = conn.execute(
                "SELECT * FROM studio_artist_profiles WHERE artist_id=? AND owner_email=?",
                (artist_id, owner),
            ).fetchone()
            return self._row_to_artist(row) if row else None

    def delete_artist(self, owner_email: str, artist_id: str) -> bool:
        owner = _norm_email(owner_email)
        now = _now_iso()
        with self._tx() as conn:
            cur = conn.execute(
                "DELETE FROM studio_artist_profiles WHERE artist_id=? AND owner_email=?",
                (artist_id, owner),
            )
            if cur.rowcount:
                conn.execute(
                    "UPDATE studio_album_projects SET artist_profile_id='', updated_at=? WHERE artist_profile_id=? AND owner_email=?",
                    (now, artist_id, owner),
                )
                conn.execute(
                    "INSERT OR REPLACE INTO studio_tombstones (entity_key, entity_type, entity_id, owner_email, deleted_at) VALUES (?,?,?,?,?)",
                    (f"artist:{artist_id}", "artist", artist_id, owner, now),
                )
                self._bump_revision(conn)
                return True
            return False

    # ------------------------------------------------------------------
    # 5. ALBUM PROJECTS & TRACK REFERENCES (RODRIX ALBUM STUDIO)
    # ------------------------------------------------------------------
    def _row_to_album(self, row: sqlite3.Row, tracks: Optional[List[Dict[str, Any]]] = None) -> Dict[str, Any]:
        d = dict(row)
        d["cover_meta"] = _safe_json_loads(d.pop("cover_meta_json", "{}"), {})
        d["playback_prefs"] = _safe_json_loads(d.pop("playback_prefs_json", "{}"), {})
        if tracks is not None:
            d["tracks"] = tracks
        return d

    def _row_to_album_track(self, row: sqlite3.Row) -> Dict[str, Any]:
        d = dict(row)
        d["mastering_params_override"] = _safe_json_loads(d.pop("mastering_params_override_json", "{}"), {})
        return d

    def create_album(self, owner_email: str, data: Dict[str, Any]) -> Dict[str, Any]:
        owner = _norm_email(owner_email)
        title = str(data.get("title") or "").strip()[:160]
        if not title:
            raise ValueError("El nombre del álbum es obligatorio.")
        rtype = str(data.get("release_type") or "album").strip().lower()
        if rtype not in VALID_RELEASE_TYPES:
            rtype = "album"
        status = str(data.get("status") or "draft").strip().lower()
        if status not in VALID_ALBUM_STATUSES:
            status = "draft"
        year = data.get("year")
        try:
            year = int(year) if year not in (None, "") else datetime.datetime.now().year
        except Exception:
            year = datetime.datetime.now().year
        now = _now_iso()
        aid = f"alb_{uuid.uuid4().hex[:14]}"
        prefs = data.get("playback_prefs") if isinstance(data.get("playback_prefs"), dict) else {
            "gap_seconds": 1.0,
            "fade_in_sec": 0.0,
            "fade_out_sec": 0.0,
            "crossfade_sec": 0.0,
            "repeat_album": False,
        }
        with self._tx() as conn:
            conn.execute(
                """
                INSERT INTO studio_album_projects (
                    album_id, owner_email, artist_profile_id, release_type, title,
                    primary_artist, featured_artists, genre, subgenre, year, release_date,
                    language, description, artistic_concept, producer, composer, lyricist,
                    record_label, rights_credits, cover_url, cover_drive_id, cover_meta_json,
                    back_cover_url, back_cover_drive_id, isrc, upc, status, playback_prefs_json,
                    created_at, updated_at
                ) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)
                """,
                (
                    aid, owner,
                    str(data.get("artist_profile_id") or ""),
                    rtype, title,
                    str(data.get("primary_artist") or "")[:140],
                    str(data.get("featured_artists") or "")[:240],
                    str(data.get("genre") or "")[:120],
                    str(data.get("subgenre") or "")[:120],
                    year,
                    str(data.get("release_date") or "")[:32],
                    str(data.get("language") or "es")[:24],
                    str(data.get("description") or "")[:3000],
                    str(data.get("artistic_concept") or "")[:3000],
                    str(data.get("producer") or "")[:180],
                    str(data.get("composer") or "")[:180],
                    str(data.get("lyricist") or "")[:180],
                    str(data.get("record_label") or "")[:180],
                    str(data.get("rights_credits") or "")[:1000],
                    str(data.get("cover_url") or ""),
                    str(data.get("cover_drive_id") or ""),
                    _safe_json_dumps(data.get("cover_meta") or {}),
                    str(data.get("back_cover_url") or ""),
                    str(data.get("back_cover_drive_id") or ""),
                    str(data.get("isrc") or "").strip()[:32],
                    str(data.get("upc") or "").strip()[:32],
                    status,
                    _safe_json_dumps(prefs),
                    now, now,
                ),
            )
            self._bump_revision(conn)
            row = conn.execute("SELECT * FROM studio_album_projects WHERE album_id=?", (aid,)).fetchone()
            return self._row_to_album(row, [])

    def update_album(self, owner_email: str, album_id: str, data: Dict[str, Any]) -> Dict[str, Any]:
        owner = _norm_email(owner_email)
        now = _now_iso()
        field_map = {
            "artist_profile_id": ("artist_profile_id", lambda v: str(v or "")),
            "release_type": ("release_type", lambda v: v if v in VALID_RELEASE_TYPES else "album"),
            "title": ("title", lambda v: str(v or "").strip()[:160]),
            "primary_artist": ("primary_artist", lambda v: str(v or "")[:140]),
            "featured_artists": ("featured_artists", lambda v: str(v or "")[:240]),
            "genre": ("genre", lambda v: str(v or "")[:120]),
            "subgenre": ("subgenre", lambda v: str(v or "")[:120]),
            "year": ("year", lambda v: int(v) if v not in (None, "") else None),
            "release_date": ("release_date", lambda v: str(v or "")[:32]),
            "language": ("language", lambda v: str(v or "es")[:24]),
            "description": ("description", lambda v: str(v or "")[:3000]),
            "artistic_concept": ("artistic_concept", lambda v: str(v or "")[:3000]),
            "producer": ("producer", lambda v: str(v or "")[:180]),
            "composer": ("composer", lambda v: str(v or "")[:180]),
            "lyricist": ("lyricist", lambda v: str(v or "")[:180]),
            "record_label": ("record_label", lambda v: str(v or "")[:180]),
            "rights_credits": ("rights_credits", lambda v: str(v or "")[:1000]),
            "cover_url": ("cover_url", lambda v: str(v or "")),
            "cover_drive_id": ("cover_drive_id", lambda v: str(v or "")),
            "cover_meta": ("cover_meta_json", lambda v: _safe_json_dumps(v if isinstance(v, dict) else {})),
            "back_cover_url": ("back_cover_url", lambda v: str(v or "")),
            "back_cover_drive_id": ("back_cover_drive_id", lambda v: str(v or "")),
            "isrc": ("isrc", lambda v: str(v or "").strip()[:32]),
            "upc": ("upc", lambda v: str(v or "").strip()[:32]),
            "status": ("status", lambda v: v if v in VALID_ALBUM_STATUSES else "draft"),
            "playback_prefs": ("playback_prefs_json", lambda v: _safe_json_dumps(v if isinstance(v, dict) else {})),
        }
        sets = ["updated_at=?"]
        vals: List[Any] = [now]
        for key, (col, conv) in field_map.items():
            if key in data:
                val = conv(data[key])
                if key == "title" and not val:
                    raise ValueError("El nombre del álbum no puede estar vacío.")
                sets.append(f"{col}=?")
                vals.append(val)
        vals.extend([album_id, owner])
        with self._tx() as conn:
            cur = conn.execute(
                f"UPDATE studio_album_projects SET {', '.join(sets)} WHERE album_id=? AND owner_email=?",
                vals,
            )
            if not cur.rowcount:
                raise KeyError("Proyecto de álbum no encontrado")
            self._bump_revision(conn)
            row = conn.execute("SELECT * FROM studio_album_projects WHERE album_id=?", (album_id,)).fetchone()
            trows = conn.execute(
                "SELECT * FROM studio_album_tracks WHERE album_id=? AND owner_email=? ORDER BY track_number ASC",
                (album_id, owner),
            ).fetchall()
            return self._row_to_album(row, [self._row_to_album_track(r) for r in trows])

    def get_album(self, owner_email: str, album_id: str) -> Optional[Dict[str, Any]]:
        owner = _norm_email(owner_email)
        with self._read_conn() as conn:
            row = conn.execute(
                "SELECT * FROM studio_album_projects WHERE album_id=? AND owner_email=?",
                (album_id, owner),
            ).fetchone()
            if not row:
                return None
            trows = conn.execute(
                "SELECT * FROM studio_album_tracks WHERE album_id=? AND owner_email=? ORDER BY track_number ASC",
                (album_id, owner),
            ).fetchall()
            return self._row_to_album(row, [self._row_to_album_track(r) for r in trows])

    def list_albums(self, owner_email: str) -> List[Dict[str, Any]]:
        owner = _norm_email(owner_email)
        with self._read_conn() as conn:
            rows = conn.execute(
                "SELECT * FROM studio_album_projects WHERE owner_email=? ORDER BY updated_at DESC",
                (owner,),
            ).fetchall()
            out = []
            for r in rows:
                trows = conn.execute(
                    "SELECT * FROM studio_album_tracks WHERE album_id=? AND owner_email=? ORDER BY track_number ASC",
                    (r["album_id"], owner),
                ).fetchall()
                out.append(self._row_to_album(r, [self._row_to_album_track(t) for t in trows]))
            return out

    def delete_album(self, owner_email: str, album_id: str) -> bool:
        """Elimina el proyecto de álbum SIN eliminar ninguna canción de la biblioteca ni ediciones publicadas."""
        owner = _norm_email(owner_email)
        now = _now_iso()
        with self._tx() as conn:
            cur = conn.execute(
                "DELETE FROM studio_album_projects WHERE album_id=? AND owner_email=?",
                (album_id, owner),
            )
            if cur.rowcount:
                conn.execute(
                    "INSERT OR REPLACE INTO studio_tombstones (entity_key, entity_type, entity_id, owner_email, deleted_at) VALUES (?,?,?,?,?)",
                    (f"album:{album_id}", "album", album_id, owner, now),
                )
                self._bump_revision(conn)
                return True
            return False

    def duplicate_album(self, owner_email: str, album_id: str, new_title: Optional[str] = None) -> Dict[str, Any]:
        orig = self.get_album(owner_email, album_id)
        if not orig:
            raise KeyError("Álbum origen no encontrado")
        clone_data = dict(orig)
        clone_data.pop("album_id", None)
        clone_data.pop("tracks", None)
        clone_data["title"] = (str(new_title or "").strip() or f"{orig['title']} (Copia)")[:160]
        clone_data["status"] = "draft"
        created = self.create_album(owner_email, clone_data)
        if orig.get("tracks"):
            self.add_tracks_to_album(
                owner_email,
                created["album_id"],
                [
                    {
                        "track_id": t["track_id"],
                        "selected_asset_id": t.get("selected_asset_id", ""),
                        "master_asset_id": t.get("master_asset_id", ""),
                        "gain_offset_db": t.get("gain_offset_db", 0.0),
                        "mastering_profile_override": t.get("mastering_profile_override", ""),
                        "mastering_params_override": t.get("mastering_params_override", {}),
                        "notes": t.get("notes", ""),
                    }
                    for t in orig["tracks"]
                ],
            )
        return self.get_album(owner_email, created["album_id"])

    def add_tracks_to_album(self, owner_email: str, album_id: str, items: List[Dict[str, Any]]) -> Dict[str, Any]:
        owner = _norm_email(owner_email)
        now = _now_iso()
        with self._tx() as conn:
            alb = conn.execute(
                "SELECT album_id, status FROM studio_album_projects WHERE album_id=? AND owner_email=?",
                (album_id, owner),
            ).fetchone()
            if not alb:
                raise KeyError("Proyecto de álbum no encontrado")
            row_max = conn.execute(
                "SELECT COALESCE(MAX(track_number), 0) AS mx FROM studio_album_tracks WHERE album_id=? AND owner_email=?",
                (album_id, owner),
            ).fetchone()
            next_num = int(row_max["mx"] or 0) + 1
            for item in items:
                tid = str(item.get("track_id") or "").strip()
                if not tid:
                    continue
                at_id = f"atrk_{uuid.uuid4().hex[:14]}"
                conn.execute(
                    """
                    INSERT INTO studio_album_tracks (
                        album_track_id, album_id, owner_email, track_id, track_number,
                        selected_asset_id, master_asset_id, gain_offset_db,
                        mastering_profile_override, mastering_params_override_json,
                        status, notes, created_at, updated_at
                    ) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?)
                    """,
                    (
                        at_id, album_id, owner, tid, next_num,
                        str(item.get("selected_asset_id") or ""),
                        str(item.get("master_asset_id") or ""),
                        float(item.get("gain_offset_db") or 0.0),
                        str(item.get("mastering_profile_override") or ""),
                        _safe_json_dumps(item.get("mastering_params_override") or {}),
                        str(item.get("status") or "ready"),
                        str(item.get("notes") or "")[:500],
                        now, now,
                    ),
                )
                next_num += 1
            new_status = "in_production" if alb["status"] == "draft" else alb["status"]
            conn.execute(
                "UPDATE studio_album_projects SET status=?, updated_at=? WHERE album_id=? AND owner_email=?",
                (new_status, now, album_id, owner),
            )
            self._bump_revision(conn)
        return self.get_album(owner, album_id)

    def update_album_track(self, owner_email: str, album_id: str, album_track_id: str, data: Dict[str, Any]) -> Dict[str, Any]:
        owner = _norm_email(owner_email)
        now = _now_iso()
        sets = ["updated_at=?"]
        vals: List[Any] = [now]
        for key, col in (
            ("selected_asset_id", "selected_asset_id"),
            ("master_asset_id", "master_asset_id"),
            ("mastering_profile_override", "mastering_profile_override"),
            ("status", "status"),
            ("notes", "notes"),
        ):
            if key in data:
                sets.append(f"{col}=?")
                vals.append(str(data[key] or ""))
        if "gain_offset_db" in data:
            g = max(-12.0, min(12.0, float(data["gain_offset_db"] or 0.0)))
            sets.append("gain_offset_db=?")
            vals.append(g)
        if "mastering_params_override" in data:
            sets.append("mastering_params_override_json=?")
            vals.append(_safe_json_dumps(data["mastering_params_override"] or {}))
        vals.extend([album_track_id, album_id, owner])
        with self._tx() as conn:
            cur = conn.execute(
                f"UPDATE studio_album_tracks SET {', '.join(sets)} WHERE album_track_id=? AND album_id=? AND owner_email=?",
                vals,
            )
            if not cur.rowcount:
                raise KeyError("Pista no encontrada en el álbum")
            conn.execute("UPDATE studio_album_projects SET updated_at=? WHERE album_id=? AND owner_email=?", (now, album_id, owner))
            self._bump_revision(conn)
        return self.get_album(owner, album_id)

    def remove_track_from_album(self, owner_email: str, album_id: str, album_track_id: str) -> Dict[str, Any]:
        """Quita únicamente la referencia del álbum sin eliminar la canción original ni sus archivos."""
        owner = _norm_email(owner_email)
        now = _now_iso()
        with self._tx() as conn:
            cur = conn.execute(
                "DELETE FROM studio_album_tracks WHERE album_track_id=? AND album_id=? AND owner_email=?",
                (album_track_id, album_id, owner),
            )
            if not cur.rowcount:
                raise KeyError("Referencia de pista no encontrada en el álbum")
            remaining = conn.execute(
                "SELECT album_track_id FROM studio_album_tracks WHERE album_id=? AND owner_email=? ORDER BY track_number ASC",
                (album_id, owner),
            ).fetchall()
            for idx, r in enumerate(remaining, start=1):
                conn.execute(
                    "UPDATE studio_album_tracks SET track_number=?, updated_at=? WHERE album_track_id=?",
                    (idx, now, r["album_track_id"]),
                )
            conn.execute("UPDATE studio_album_projects SET updated_at=? WHERE album_id=? AND owner_email=?", (now, album_id, owner))
            self._bump_revision(conn)
        return self.get_album(owner, album_id)

    def reorder_album_tracks(self, owner_email: str, album_id: str, ordered_album_track_ids: List[str]) -> Dict[str, Any]:
        owner = _norm_email(owner_email)
        now = _now_iso()
        with self._tx() as conn:
            rows = conn.execute(
                "SELECT album_track_id FROM studio_album_tracks WHERE album_id=? AND owner_email=? ORDER BY track_number ASC",
                (album_id, owner),
            ).fetchall()
            existing_ids = [r["album_track_id"] for r in rows]
            if not existing_ids:
                raise KeyError("Álbum sin pistas")
            seen = set()
            final_order: List[str] = []
            for atid in ordered_album_track_ids:
                if atid in existing_ids and atid not in seen:
                    final_order.append(atid)
                    seen.add(atid)
            for atid in existing_ids:
                if atid not in seen:
                    final_order.append(atid)
            for idx, atid in enumerate(final_order, start=1):
                conn.execute(
                    "UPDATE studio_album_tracks SET track_number=?, updated_at=? WHERE album_track_id=? AND album_id=? AND owner_email=?",
                    (idx, now, atid, album_id, owner),
                )
            conn.execute("UPDATE studio_album_projects SET updated_at=? WHERE album_id=? AND owner_email=?", (now, album_id, owner))
            self._bump_revision(conn)
        return self.get_album(owner, album_id)

    # ------------------------------------------------------------------
    # 6. MI DISCOGRAFÍA — PUBLICACIONES Y EDICIONES INMUTABLES
    # ------------------------------------------------------------------
    def _row_to_edition(self, row: sqlite3.Row) -> Dict[str, Any]:
        d = dict(row)
        d["snapshot"] = _safe_json_loads(d.pop("snapshot_json", "{}"), {})
        return d

    def publish_album_edition(
        self,
        owner_email: str,
        album_id: str,
        snapshot: Dict[str, Any],
        edition_type: str = "original",
        edition_label: str = "",
        parent_edition_id: str = "",
    ) -> Dict[str, Any]:
        """Crea una edición publicada INMUTABLE en Mi Discografía (preserva orden, versiones y metadatos exactos)."""
        owner = _norm_email(owner_email)
        etype = str(edition_type or "original").strip().lower()
        if etype not in VALID_EDITION_TYPES:
            etype = "special"
        label_defaults = {
            "original": "Edición original",
            "remastered": "Edición remasterizada",
            "acoustic": "Edición acústica",
            "anniversary": "Edición aniversario",
            "instrumental": "Edición instrumental",
            "special": "Edición especial",
        }
        elabel = str(edition_label or "").strip()[:100] or label_defaults.get(etype, "Edición especial")
        now = _now_iso()
        with self._tx() as conn:
            alb = conn.execute(
                "SELECT * FROM studio_album_projects WHERE album_id=? AND owner_email=?",
                (album_id, owner),
            ).fetchone()
            if not alb:
                raise KeyError("Álbum no encontrado para publicar")

            # Determinar release_id y número de versión para trazabilidad de ediciones
            release_id = ""
            if parent_edition_id:
                parent = conn.execute(
                    "SELECT release_id FROM studio_discography_editions WHERE edition_id=? AND owner_email=?",
                    (parent_edition_id, owner),
                ).fetchone()
                if parent:
                    release_id = parent["release_id"]
            if not release_id:
                prev = conn.execute(
                    "SELECT release_id FROM studio_discography_editions WHERE album_id=? AND owner_email=? ORDER BY version_number DESC LIMIT 1",
                    (album_id, owner),
                ).fetchone()
                release_id = prev["release_id"] if prev else f"rel_{uuid.uuid4().hex[:14]}"

            vrow = conn.execute(
                "SELECT COALESCE(MAX(version_number), 0) AS mv FROM studio_discography_editions WHERE release_id=? AND owner_email=?",
                (release_id, owner),
            ).fetchone()
            version_num = int(vrow["mv"] or 0) + 1
            eid = f"ed_{uuid.uuid4().hex[:14]}"

            tracks_snap = snapshot.get("tracks") or []
            total_dur = float(snapshot.get("total_duration_sec") or 0.0)
            qual_sum = str(snapshot.get("quality_summary") or "Original")

            conn.execute(
                """
                INSERT INTO studio_discography_editions (
                    edition_id, release_id, album_id, owner_email, artist_profile_id,
                    edition_type, edition_label, parent_edition_id, version_number,
                    status, title, primary_artist, release_type, genre, year, release_date,
                    track_count, total_duration_sec, quality_summary, cover_url,
                    snapshot_json, published_at, archived_at, created_at, updated_at
                ) VALUES (?,?,?,?,?,?,?,?,?,'published',?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)
                """,
                (
                    eid, release_id, album_id, owner,
                    str(alb["artist_profile_id"] or ""),
                    etype, elabel, str(parent_edition_id or ""), version_num,
                    str(snapshot.get("title") or alb["title"]),
                    str(snapshot.get("primary_artist") or alb["primary_artist"] or ""),
                    str(snapshot.get("release_type") or alb["release_type"] or "album"),
                    str(snapshot.get("genre") or alb["genre"] or ""),
                    snapshot.get("year") if snapshot.get("year") is not None else alb["year"],
                    str(snapshot.get("release_date") or alb["release_date"] or ""),
                    len(tracks_snap),
                    total_dur,
                    qual_sum,
                    str(snapshot.get("cover_url") or alb["cover_url"] or ""),
                    _safe_json_dumps(snapshot),
                    now, "", now, now,
                ),
            )
            conn.execute(
                "UPDATE studio_album_projects SET status='published', updated_at=? WHERE album_id=? AND owner_email=?",
                (now, album_id, owner),
            )
            self._bump_revision(conn)
            row = conn.execute("SELECT * FROM studio_discography_editions WHERE edition_id=?", (eid,)).fetchone()
            return self._row_to_edition(row)

    def list_discography_editions(self, owner_email: str, include_archived: bool = True) -> List[Dict[str, Any]]:
        owner = _norm_email(owner_email)
        with self._read_conn() as conn:
            if include_archived:
                rows = conn.execute(
                    "SELECT * FROM studio_discography_editions WHERE owner_email=? ORDER BY published_at DESC",
                    (owner,),
                ).fetchall()
            else:
                rows = conn.execute(
                    "SELECT * FROM studio_discography_editions WHERE owner_email=? AND status='published' ORDER BY published_at DESC",
                    (owner,),
                ).fetchall()
            return [self._row_to_edition(r) for r in rows]

    def get_discography_edition(self, owner_email: str, edition_id: str) -> Optional[Dict[str, Any]]:
        owner = _norm_email(owner_email)
        with self._read_conn() as conn:
            row = conn.execute(
                "SELECT * FROM studio_discography_editions WHERE edition_id=? AND owner_email=?",
                (edition_id, owner),
            ).fetchone()
            return self._row_to_edition(row) if row else None

    def set_edition_status(self, owner_email: str, edition_id: str, status: str) -> Optional[Dict[str, Any]]:
        owner = _norm_email(owner_email)
        st = "archived" if status == "archived" else "published"
        now = _now_iso()
        with self._tx() as conn:
            cur = conn.execute(
                "UPDATE studio_discography_editions SET status=?, archived_at=?, updated_at=? WHERE edition_id=? AND owner_email=?",
                (st, now if st == "archived" else "", now, edition_id, owner),
            )
            if not cur.rowcount:
                return None
            self._bump_revision(conn)
            row = conn.execute("SELECT * FROM studio_discography_editions WHERE edition_id=?", (edition_id,)).fetchone()
            return self._row_to_edition(row)

    def delete_discography_edition(self, owner_email: str, edition_id: str) -> bool:
        """Elimina ÚNICAMENTE la publicación interna sin borrar canciones originales ni activos de audio."""
        owner = _norm_email(owner_email)
        now = _now_iso()
        with self._tx() as conn:
            cur = conn.execute(
                "DELETE FROM studio_discography_editions WHERE edition_id=? AND owner_email=?",
                (edition_id, owner),
            )
            if cur.rowcount:
                conn.execute(
                    "INSERT OR REPLACE INTO studio_tombstones (entity_key, entity_type, entity_id, owner_email, deleted_at) VALUES (?,?,?,?,?)",
                    (f"edition:{edition_id}", "edition", edition_id, owner, now),
                )
                self._bump_revision(conn)
                return True
            return False

    # ------------------------------------------------------------------
    # 7. EXPORT JOBS (ALBUM ZIP)
    # ------------------------------------------------------------------
    def _row_to_export(self, row: sqlite3.Row) -> Dict[str, Any]:
        d = dict(row)
        d["options"] = _safe_json_loads(d.pop("options_json", "{}"), {})
        d["warnings"] = _safe_json_loads(d.pop("warnings_json", "[]"), [])
        return d

    def create_export_job(
        self,
        owner_email: str,
        album_id: str,
        edition_id: str,
        format_mode: str,
        options: Dict[str, Any],
    ) -> Dict[str, Any]:
        owner = _norm_email(owner_email)
        now = _now_iso()
        ex_id = f"exp_{uuid.uuid4().hex[:14]}"
        with self._tx() as conn:
            conn.execute(
                """
                INSERT INTO studio_export_jobs (
                    export_id, owner_email, album_id, edition_id, format_mode,
                    options_json, status, progress_pct, output_path, output_filename,
                    output_size_bytes, warnings_json, error_msg, created_at, updated_at
                ) VALUES (?,?,?,?,?,?,'queued',0,'','',0,'[]','',?,?)
                """,
                (ex_id, owner, str(album_id or ""), str(edition_id or ""), str(format_mode or "best_available"), _safe_json_dumps(options), now, now),
            )
            row = conn.execute("SELECT * FROM studio_export_jobs WHERE export_id=?", (ex_id,)).fetchone()
            return self._row_to_export(row)

    def update_export_job(self, export_id: str, owner_email: str, **updates: Any) -> Optional[Dict[str, Any]]:
        owner = _norm_email(owner_email)
        now = _now_iso()
        allowed = {"status", "progress_pct", "output_path", "output_filename", "output_size_bytes", "warnings", "error_msg"}
        sets = ["updated_at=?"]
        vals: List[Any] = [now]
        for k, v in updates.items():
            if k not in allowed:
                continue
            if k == "warnings":
                sets.append("warnings_json=?")
                vals.append(_safe_json_dumps(v))
            else:
                sets.append(f"{k}=?")
                vals.append(v)
        vals.extend([export_id, owner])
        with self._tx() as conn:
            conn.execute(
                f"UPDATE studio_export_jobs SET {', '.join(sets)} WHERE export_id=? AND owner_email=?",
                vals,
            )
            row = conn.execute(
                "SELECT * FROM studio_export_jobs WHERE export_id=? AND owner_email=?",
                (export_id, owner),
            ).fetchone()
            return self._row_to_export(row) if row else None

    def get_export_job(self, owner_email: str, export_id: str) -> Optional[Dict[str, Any]]:
        owner = _norm_email(owner_email)
        with self._read_conn() as conn:
            row = conn.execute(
                "SELECT * FROM studio_export_jobs WHERE export_id=? AND owner_email=?",
                (export_id, owner),
            ).fetchone()
            return self._row_to_export(row) if row else None

    def list_export_jobs(self, owner_email: str, limit: int = 20) -> List[Dict[str, Any]]:
        owner = _norm_email(owner_email)
        with self._read_conn() as conn:
            rows = conn.execute(
                "SELECT * FROM studio_export_jobs WHERE owner_email=? ORDER BY created_at DESC LIMIT ?",
                (owner, max(1, min(limit, 50))),
            ).fetchall()
            return [self._row_to_export(r) for r in rows]

    # ------------------------------------------------------------------
    # 7B. COMPARADOR DE MOTORES Y EVALUACIONES SUBJETIVAS (1–5 ESTRELLAS)
    # ------------------------------------------------------------------
    def _row_to_comparison(self, r: sqlite3.Row, ratings: Optional[List[Dict[str, Any]]] = None) -> Dict[str, Any]:
        return {
            "comparison_id": r["comparison_id"],
            "owner_email": r["owner_email"],
            "title": r["title"],
            "prompt_style": r["prompt_style"],
            "prompt_lyrics": r["prompt_lyrics"],
            "is_instrumental": bool(r["is_instrumental"]),
            "engine_ids": _safe_json_loads(r["engine_ids_json"], []),
            "entries": _safe_json_loads(r["entries_json"], []),
            "estimated_cost": _safe_json_loads(r["estimated_cost_json"], {}),
            "status": r["status"],
            "ratings": ratings if ratings is not None else [],
            "created_at": r["created_at"],
            "updated_at": r["updated_at"],
        }

    def _row_to_rating(self, r: sqlite3.Row) -> Dict[str, Any]:
        return {
            "rating_id": r["rating_id"],
            "comparison_id": r["comparison_id"],
            "owner_email": r["owner_email"],
            "engine_id": r["engine_id"],
            "track_id": r["track_id"],
            "scores": _safe_json_loads(r["scores_json"], {}),
            "notes": r["notes"],
            "created_at": r["created_at"],
            "updated_at": r["updated_at"],
        }

    def create_engine_comparison(
        self,
        owner_email: str,
        *,
        title: str,
        prompt_style: str = "",
        prompt_lyrics: str = "",
        is_instrumental: bool = False,
        engine_ids: Optional[List[str]] = None,
        entries: Optional[List[Dict[str, Any]]] = None,
        estimated_cost: Optional[Dict[str, Any]] = None,
        status: str = "running",
    ) -> Dict[str, Any]:
        owner = _norm_email(owner_email)
        cid = f"cmp_{uuid.uuid4().hex[:14]}"
        now = _now_iso()
        with self._tx() as conn:
            conn.execute(
                """
                INSERT INTO studio_engine_comparisons (
                    comparison_id, owner_email, title, prompt_style, prompt_lyrics,
                    is_instrumental, engine_ids_json, entries_json, estimated_cost_json,
                    status, created_at, updated_at
                ) VALUES (?,?,?,?,?,?,?,?,?,?,?,?)
                """,
                (
                    cid,
                    owner,
                    (title or "Comparación de motores").strip()[:120],
                    (prompt_style or "")[:2000],
                    (prompt_lyrics or "")[:5000],
                    1 if is_instrumental else 0,
                    _safe_json_dumps(engine_ids or []),
                    _safe_json_dumps(entries or []),
                    _safe_json_dumps(estimated_cost or {}),
                    status,
                    now,
                    now,
                ),
            )
            self._bump_revision(conn)
            row = conn.execute("SELECT * FROM studio_engine_comparisons WHERE comparison_id=?", (cid,)).fetchone()
        return self._row_to_comparison(row, [])

    def get_engine_comparison(self, owner_email: str, comparison_id: str) -> Optional[Dict[str, Any]]:
        owner = _norm_email(owner_email)
        with self._read_conn() as conn:
            row = conn.execute(
                "SELECT * FROM studio_engine_comparisons WHERE comparison_id=? AND owner_email=?",
                (comparison_id, owner),
            ).fetchone()
            if not row:
                return None
            rrows = conn.execute(
                "SELECT * FROM studio_engine_ratings WHERE comparison_id=? AND owner_email=? ORDER BY updated_at DESC",
                (comparison_id, owner),
            ).fetchall()
            return self._row_to_comparison(row, [self._row_to_rating(rr) for rr in rrows])

    def list_engine_comparisons(self, owner_email: str, limit: int = 20) -> List[Dict[str, Any]]:
        owner = _norm_email(owner_email)
        with self._read_conn() as conn:
            rows = conn.execute(
                "SELECT * FROM studio_engine_comparisons WHERE owner_email=? ORDER BY updated_at DESC LIMIT ?",
                (owner, max(1, min(100, int(limit)))),
            ).fetchall()
            out: List[Dict[str, Any]] = []
            for r in rows:
                rrows = conn.execute(
                    "SELECT * FROM studio_engine_ratings WHERE comparison_id=? AND owner_email=?",
                    (r["comparison_id"], owner),
                ).fetchall()
                out.append(self._row_to_comparison(r, [self._row_to_rating(rr) for rr in rrows]))
            return out

    def update_engine_comparison(
        self,
        owner_email: str,
        comparison_id: str,
        *,
        entries: Optional[List[Dict[str, Any]]] = None,
        status: Optional[str] = None,
    ) -> Optional[Dict[str, Any]]:
        owner = _norm_email(owner_email)
        now = _now_iso()
        with self._tx() as conn:
            row = conn.execute(
                "SELECT * FROM studio_engine_comparisons WHERE comparison_id=? AND owner_email=?",
                (comparison_id, owner),
            ).fetchone()
            if not row:
                return None
            new_entries = _safe_json_dumps(entries) if entries is not None else row["entries_json"]
            new_status = status if status is not None else row["status"]
            conn.execute(
                "UPDATE studio_engine_comparisons SET entries_json=?, status=?, updated_at=? WHERE comparison_id=? AND owner_email=?",
                (new_entries, new_status, now, comparison_id, owner),
            )
            self._bump_revision(conn)
        return self.get_engine_comparison(owner, comparison_id)

    def save_engine_rating(
        self,
        owner_email: str,
        *,
        comparison_id: str,
        engine_id: str,
        track_id: str = "",
        scores: Optional[Dict[str, int]] = None,
        notes: str = "",
    ) -> Dict[str, Any]:
        owner = _norm_email(owner_email)
        # Validar estrictamente estrellas 1..5 únicamente sobre los 8 criterios subjetivos personales
        allowed_keys = {
            "realismo_vocal",
            "pronunciacion",
            "armonias",
            "realismo_instrumental",
            "fidelidad_estilo",
            "calidad_mezcla",
            "creatividad",
            "resultado_general",
        }
        clean_scores: Dict[str, int] = {}
        for k, v in (scores or {}).items():
            if k in allowed_keys:
                try:
                    iv = int(v)
                    if 1 <= iv <= 5:
                        clean_scores[k] = iv
                except Exception:
                    pass
        now = _now_iso()
        with self._tx() as conn:
            comp = conn.execute(
                "SELECT 1 FROM studio_engine_comparisons WHERE comparison_id=? AND owner_email=?",
                (comparison_id, owner),
            ).fetchone()
            if not comp:
                raise ValueError("Comparación no encontrada o no pertenece al usuario.")
            existing = conn.execute(
                "SELECT rating_id FROM studio_engine_ratings WHERE comparison_id=? AND owner_email=? AND engine_id=? AND track_id=?",
                (comparison_id, owner, engine_id, track_id or ""),
            ).fetchone()
            if existing:
                rid = existing["rating_id"]
                conn.execute(
                    "UPDATE studio_engine_ratings SET scores_json=?, notes=?, updated_at=? WHERE rating_id=?",
                    (_safe_json_dumps(clean_scores), (notes or "")[:1000], now, rid),
                )
            else:
                rid = f"rat_{uuid.uuid4().hex[:14]}"
                conn.execute(
                    """
                    INSERT INTO studio_engine_ratings (
                        rating_id, comparison_id, owner_email, engine_id, track_id,
                        scores_json, notes, created_at, updated_at
                    ) VALUES (?,?,?,?,?,?,?,?,?)
                    """,
                    (rid, comparison_id, owner, engine_id, track_id or "", _safe_json_dumps(clean_scores), (notes or "")[:1000], now, now),
                )
            conn.execute(
                "UPDATE studio_engine_comparisons SET updated_at=? WHERE comparison_id=?",
                (now, comparison_id),
            )
            self._bump_revision(conn)
            row = conn.execute("SELECT * FROM studio_engine_ratings WHERE rating_id=?", (rid,)).fetchone()
        return self._row_to_rating(row)

    def delete_engine_comparison(self, owner_email: str, comparison_id: str) -> bool:
        owner = _norm_email(owner_email)
        now = _now_iso()
        with self._tx() as conn:
            ex = conn.execute(
                "SELECT 1 FROM studio_engine_comparisons WHERE comparison_id=? AND owner_email=?",
                (comparison_id, owner),
            ).fetchone()
            if not ex:
                return False
            conn.execute("DELETE FROM studio_engine_ratings WHERE comparison_id=? AND owner_email=?", (comparison_id, owner))
            conn.execute("DELETE FROM studio_engine_comparisons WHERE comparison_id=? AND owner_email=?", (comparison_id, owner))
            conn.execute(
                "INSERT OR REPLACE INTO studio_tombstones (entity_key, entity_type, entity_id, owner_email, deleted_at) VALUES (?,?,?,?,?)",
                (f"comparison:{comparison_id}", "comparison", comparison_id, owner, now),
            )
            self._bump_revision(conn)
        return True

    # ------------------------------------------------------------------
    # 7C. PREFERENCIAS DE PRODUCCIÓN INTELIGENTE Y ADAPTIVE MASTERING
    # ------------------------------------------------------------------
    def get_production_preferences(self, owner_email: str) -> Dict[str, Any]:
        owner = _norm_email(owner_email)
        with self._read_conn() as conn:
            row = conn.execute(
                "SELECT * FROM studio_production_preferences WHERE owner_email=?",
                (owner,),
            ).fetchone()
        if not row:
            return {
                "owner_email": owner,
                "default_profile": "hifi_natural",
                "auto_optimize": True,
                "playback_mode": "auto",
                "direct_audio_mode": False,
                "external_eq_compat": True,
                "updated_at": "",
            }
        return {
            "owner_email": row["owner_email"],
            "default_profile": row["default_profile"] or "hifi_natural",
            "auto_optimize": bool(row["auto_optimize"]),
            "playback_mode": row["playback_mode"] or "auto",
            "direct_audio_mode": bool(row["direct_audio_mode"]),
            "external_eq_compat": bool(row["external_eq_compat"]),
            "updated_at": row["updated_at"],
        }

    def save_production_preferences(self, owner_email: str, updates: Dict[str, Any]) -> Dict[str, Any]:
        owner = _norm_email(owner_email)
        cur = self.get_production_preferences(owner)
        allowed_profiles = {"standard", "hifi_natural", "studio_reference", "audiophile_premium", "vintage_analog"}
        allowed_modes = {"auto", "original", "best_hifi", "streaming"}

        def_prof = str(updates.get("default_profile", cur["default_profile"])).strip().lower()
        if def_prof not in allowed_profiles:
            def_prof = cur["default_profile"]
        auto_opt = bool(updates["auto_optimize"]) if "auto_optimize" in updates else cur["auto_optimize"]
        pb_mode = str(updates.get("playback_mode", cur["playback_mode"])).strip().lower()
        if pb_mode not in allowed_modes:
            pb_mode = cur["playback_mode"]
        direct_audio = bool(updates["direct_audio_mode"]) if "direct_audio_mode" in updates else cur["direct_audio_mode"]
        ext_eq = bool(updates["external_eq_compat"]) if "external_eq_compat" in updates else cur["external_eq_compat"]
        now = _now_iso()

        with self._tx() as conn:
            conn.execute(
                """
                INSERT OR REPLACE INTO studio_production_preferences (
                    owner_email, default_profile, auto_optimize, playback_mode,
                    direct_audio_mode, external_eq_compat, updated_at
                ) VALUES (?,?,?,?,?,?,?)
                """,
                (owner, def_prof, 1 if auto_opt else 0, pb_mode, 1 if direct_audio else 0, 1 if ext_eq else 0, now),
            )
            self._bump_revision(conn)
        return self.get_production_preferences(owner)

    def _row_to_adaptive_run(self, r: sqlite3.Row) -> Dict[str, Any]:
        return {
            "run_id": r["run_id"],
            "owner_email": r["owner_email"],
            "track_id": r["track_id"],
            "original_asset_id": r["original_asset_id"],
            "optimized_asset_id": r["optimized_asset_id"],
            "production_profile": r["production_profile"],
            "directives_sent": r["directives_sent"],
            "engine_requested": r["engine_requested"],
            "engine_reported": r["engine_reported"],
            "algorithm_version": r["algorithm_version"],
            "decision": r["decision"],
            "recommended_version": r["recommended_version"],
            "user_preferred_version": r["user_preferred_version"],
            "status_message": r["status_message"],
            "before_analysis": _safe_json_loads(r["before_json"], {}),
            "after_analysis": _safe_json_loads(r["after_json"], {}),
            "corrections": _safe_json_loads(r["corrections_json"], []),
            "validation": _safe_json_loads(r["validation_json"], {}),
            "output_sha256": r["output_sha256"],
            "created_at": r["created_at"],
            "updated_at": r["updated_at"],
        }

    def save_adaptive_run(self, owner_email: str, data: Dict[str, Any]) -> Dict[str, Any]:
        owner = _norm_email(owner_email)
        rid = str(data.get("run_id") or f"adp_{uuid.uuid4().hex[:14]}")
        now = _now_iso()
        with self._tx() as conn:
            conn.execute(
                """
                INSERT OR REPLACE INTO studio_adaptive_runs (
                    run_id, owner_email, track_id, original_asset_id, optimized_asset_id,
                    production_profile, directives_sent, engine_requested, engine_reported,
                    algorithm_version, decision, recommended_version, user_preferred_version,
                    status_message, before_json, after_json, corrections_json, validation_json,
                    output_sha256, created_at, updated_at
                ) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)
                """,
                (
                    rid,
                    owner,
                    str(data.get("track_id") or ""),
                    str(data.get("original_asset_id") or ""),
                    str(data.get("optimized_asset_id") or ""),
                    str(data.get("production_profile") or "hifi_natural"),
                    str(data.get("directives_sent") or "")[:1500],
                    str(data.get("engine_requested") or ""),
                    str(data.get("engine_reported") or ""),
                    str(data.get("algorithm_version") or "rodrix_adaptive_v1.0"),
                    str(data.get("decision") or "keep_original"),
                    str(data.get("recommended_version") or "original"),
                    str(data.get("user_preferred_version") or "recommended"),
                    str(data.get("status_message") or "")[:400],
                    _safe_json_dumps(data.get("before_analysis") or {}),
                    _safe_json_dumps(data.get("after_analysis") or {}),
                    _safe_json_dumps(data.get("corrections") or []),
                    _safe_json_dumps(data.get("validation") or {}),
                    str(data.get("output_sha256") or ""),
                    str(data.get("created_at") or now),
                    now,
                ),
            )
            self._bump_revision(conn)
            row = conn.execute("SELECT * FROM studio_adaptive_runs WHERE run_id=?", (rid,)).fetchone()
        return self._row_to_adaptive_run(row)

    def get_latest_adaptive_run(self, owner_email: str, track_id: str) -> Optional[Dict[str, Any]]:
        owner = _norm_email(owner_email)
        with self._read_conn() as conn:
            row = conn.execute(
                "SELECT * FROM studio_adaptive_runs WHERE owner_email=? AND track_id=? ORDER BY updated_at DESC LIMIT 1",
                (owner, str(track_id)),
            ).fetchone()
        return self._row_to_adaptive_run(row) if row else None

    def set_track_preferred_version(self, owner_email: str, track_id: str, preference: str) -> Optional[Dict[str, Any]]:
        owner = _norm_email(owner_email)
        pref = str(preference or "recommended").strip().lower()
        if pref not in ("recommended", "original", "optimized"):
            raise ValueError("Preferencia inválida (use recommended, original u optimized).")
        latest = self.get_latest_adaptive_run(owner, track_id)
        now = _now_iso()
        if not latest:
            return self.save_adaptive_run(
                owner,
                {
                    "track_id": str(track_id),
                    "decision": "keep_original",
                    "recommended_version": "original",
                    "user_preferred_version": pref,
                    "status_message": "Preferencia de reproducción guardada.",
                },
            )
        with self._tx() as conn:
            conn.execute(
                "UPDATE studio_adaptive_runs SET user_preferred_version=?, updated_at=? WHERE run_id=? AND owner_email=?",
                (pref, now, latest["run_id"], owner),
            )
            self._bump_revision(conn)
        return self.get_latest_adaptive_run(owner, track_id)

    # ------------------------------------------------------------------
    # 8. CLOUD SNAPSHOT & ANTI-STALE MERGE PARA GOOGLE DRIVE
    # ------------------------------------------------------------------
    def export_cloud_snapshot(self) -> Dict[str, Any]:
        with self._read_conn() as conn:
            meta_rows = conn.execute("SELECT meta_key, meta_value FROM studio_schema_meta").fetchall()
            meta = {r["meta_key"]: r["meta_value"] for r in meta_rows}
            tables = {}
            for tbl in (
                "studio_audio_assets",
                "studio_audio_analysis",
                "studio_mastering_presets",
                "studio_artist_profiles",
                "studio_album_projects",
                "studio_album_tracks",
                "studio_discography_editions",
                "studio_engine_comparisons",
                "studio_engine_ratings",
                "studio_production_preferences",
                "studio_adaptive_runs",
                "studio_tombstones",
            ):
                tables[tbl] = [dict(r) for r in conn.execute(f"SELECT * FROM {tbl}").fetchall()]
        return {
            "schema_version": STUDIO_SCHEMA_VERSION,
            "revision": int(meta.get("revision", 1)),
            "exported_at": _now_iso(),
            "tables": tables,
        }

    def merge_cloud_snapshot(self, remote_doc: Dict[str, Any]) -> Dict[str, Any]:
        """Fusión no destructiva LWW (Last-Write-Wins por `updated_at`) respetando lápidas de borrado."""
        if not isinstance(remote_doc, dict) or not isinstance(remote_doc.get("tables"), dict):
            return {"merged": 0, "skipped": 0}
        tables = remote_doc["tables"]
        merged = 0
        skipped = 0
        pk_map = {
            "studio_audio_assets": "asset_id",
            "studio_audio_analysis": "analysis_id",
            "studio_mastering_presets": "preset_id",
            "studio_artist_profiles": "artist_id",
            "studio_album_projects": "album_id",
            "studio_album_tracks": "album_track_id",
            "studio_discography_editions": "edition_id",
            "studio_engine_comparisons": "comparison_id",
            "studio_engine_ratings": "rating_id",
            "studio_production_preferences": "owner_email",
            "studio_adaptive_runs": "run_id",
            "studio_tombstones": "entity_key",
        }
        tomb_prefix_map = {
            "studio_artist_profiles": "artist:",
            "studio_album_projects": "album:",
            "studio_discography_editions": "edition:",
            "studio_engine_comparisons": "comparison:",
        }
        with self._tx() as conn:
            # 1. Incorporar lápidas primero
            for row in tables.get("studio_tombstones", []):
                ek = row.get("entity_key")
                if not ek:
                    continue
                ex = conn.execute("SELECT deleted_at FROM studio_tombstones WHERE entity_key=?", (ek,)).fetchone()
                if not ex or str(row.get("deleted_at") or "") > str(ex["deleted_at"] or ""):
                    conn.execute(
                        "INSERT OR REPLACE INTO studio_tombstones (entity_key, entity_type, entity_id, owner_email, deleted_at) VALUES (?,?,?,?,?)",
                        (ek, str(row.get("entity_type") or ""), str(row.get("entity_id") or ""), _norm_email(row.get("owner_email")), str(row.get("deleted_at") or _now_iso())),
                    )
            local_tombs = {
                r["entity_key"]: str(r["deleted_at"] or "")
                for r in conn.execute("SELECT entity_key, deleted_at FROM studio_tombstones").fetchall()
            }

            # 2. Fusionar tablas en orden respetando FK (projects antes de tracks)
            for tbl in (
                "studio_audio_assets",
                "studio_audio_analysis",
                "studio_mastering_presets",
                "studio_artist_profiles",
                "studio_album_projects",
                "studio_album_tracks",
                "studio_discography_editions",
                "studio_engine_comparisons",
                "studio_engine_ratings",
                "studio_production_preferences",
                "studio_adaptive_runs",
            ):
                pk = pk_map[tbl]
                valid_cols = [r["name"] for r in conn.execute(f"PRAGMA table_info({tbl})").fetchall()]
                for row in tables.get(tbl, []):
                    if not isinstance(row, dict) or not row.get(pk):
                        continue
                    rid = str(row[pk])
                    rem_upd = str(row.get("updated_at") or "")
                    # No resucitar entidades borradas con lápida más reciente
                    tpref = tomb_prefix_map.get(tbl)
                    if tpref and (tpref + rid) in local_tombs and local_tombs[tpref + rid] >= rem_upd:
                        skipped += 1
                        continue
                    # Evitar violación FK en studio_album_tracks si el álbum padre fue borrado
                    if tbl == "studio_album_tracks":
                        alb_exists = conn.execute(
                            "SELECT 1 FROM studio_album_projects WHERE album_id=?",
                            (str(row.get("album_id") or ""),),
                        ).fetchone()
                        if not alb_exists:
                            skipped += 1
                            continue
                    ex = conn.execute(f"SELECT updated_at FROM {tbl} WHERE {pk}=?", (rid,)).fetchone()
                    if ex and str(ex["updated_at"] or "") >= rem_upd:
                        skipped += 1
                        continue
                    cols = [c for c in valid_cols if c in row]
                    if not cols:
                        continue
                    placeholders = ",".join(["?"] * len(cols))
                    conn.execute(
                        f"INSERT OR REPLACE INTO {tbl} ({','.join(cols)}) VALUES ({placeholders})",
                        [row[c] for c in cols],
                    )
                    merged += 1

            # Actualizar revision máxima
            rem_rev = int(remote_doc.get("revision") or 1)
            cur_row = conn.execute("SELECT meta_value FROM studio_schema_meta WHERE meta_key='revision'").fetchone()
            cur_rev = int(cur_row["meta_value"]) if cur_row else 1
            if rem_rev > cur_rev:
                conn.execute(
                    "INSERT OR REPLACE INTO studio_schema_meta (meta_key, meta_value, updated_at) VALUES ('revision', ?, ?)",
                    (str(rem_rev), _now_iso()),
                )

        return {"merged": merged, "skipped": skipped}

    def save_local_json_backup(self) -> Optional[str]:
        try:
            snap = self.export_cloud_snapshot()
            tmp = f"{self._json_backup_path}.tmp_{uuid.uuid4().hex[:8]}"
            with open(tmp, "w", encoding="utf-8") as f:
                json.dump(snap, f, ensure_ascii=False, indent=2)
            os.replace(tmp, self._json_backup_path)
            return self._json_backup_path
        except Exception:
            return None
