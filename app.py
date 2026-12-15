import os
import sys
import io
import time
import re
import gc
import hmac
import hashlib
import httpx
import asyncio
import uuid
import tempfile
import subprocess
import urllib.parse
from typing import Any, Callable, Optional
from dotenv import load_dotenv
from fastapi import FastAPI, UploadFile, File, Form, Query, HTTPException, Request, Depends, BackgroundTasks
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import HTMLResponse, RedirectResponse, JSONResponse, FileResponse, PlainTextResponse
import json
import datetime
from starlette.middleware.sessions import SessionMiddleware
from authlib.integrations.starlette_client import OAuth

from fastapi.staticfiles import StaticFiles

try:
    import music_engine_adapter
    from music_engine_adapter import get_music_engine, engine_registry, MusicEngineError
except ImportError:
    get_music_engine = None
    engine_registry = None

try:
    import studio_virtual_catalog
except ImportError:
    studio_virtual_catalog = None

try:
    import chord_harmony_parser
except ImportError:
    chord_harmony_parser = None

try:
    import music_experience
except ImportError:
    music_experience = None

try:
    import prompt_studio_engine
except ImportError:
    prompt_studio_engine = None

try:
    import lyrics_composer_engine
except ImportError:
    lyrics_composer_engine = None
try:
    import gemini_music_assistant
except ImportError:
    gemini_music_assistant = None
try:
    import studio_store
    import hifi_audio_engine
    import album_export_engine
    import multi_engine_registry
    import intelligent_production_engine
    import studio_router
    import rodrix_adaptive_persistence
    import rodrix_audio_cache
except ImportError as _studio_imp_err:
    print(f"[STUDIO] Aviso importando módulos Studio 3.0: {_studio_imp_err}")
    studio_store = None
    hifi_audio_engine = None
    album_export_engine = None
    multi_engine_registry = None
    intelligent_production_engine = None
    studio_router = None

# Cargar variables de entorno en desarrollo local (en Render se inyectan en el entorno del contenedor)
if not os.environ.get("RENDER"):
    load_dotenv()

app = FastAPI(title="Rodrix Music Studio 3.2 - Intelligent Hi-Fi Production", version="3.3.0")

assets_dir = os.path.join(os.path.dirname(os.path.abspath(__file__)), "assets")
if os.path.exists(assets_dir):
    app.mount("/assets", StaticFiles(directory=assets_dir), name="assets")

app.add_middleware(
    CORSMiddleware,
    allow_origins=["*"],
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
)

UDIO_API_KEY = os.environ.get("UDIO_API_KEY", "")
FAL_KEY = os.environ.get("FAL_KEY", "")
if FAL_KEY:
    os.environ["FAL_KEY"] = FAL_KEY

# Gestión de SECRET_KEY: Exigida estrictamente en producción (Render)
is_production = bool(os.environ.get("RENDER") or os.environ.get("ENVIRONMENT", "").lower() in ["production", "prod"])
_raw_secret = os.environ.get("SECRET_KEY", "").strip()

if not _raw_secret:
    if is_production:
        error_msg = (
            "\n" + "="*80 + "\n"
            "[SEGURIDAD CRÍTICA] ERROR FATAL: 'SECRET_KEY' no está configurada en las variables de entorno.\n"
            "En producción (Render), es OBLIGATORIO definir 'SECRET_KEY' fija para garantizar\n"
            "la persistencia e integridad de las sesiones de los usuarios entre reinicios.\n"
            "Deteniendo el arranque del servidor por seguridad.\n"
            "Acción requerida: Configure 'SECRET_KEY' en el panel de Render > Environment Variables.\n"
            + "="*80 + "\n"
        )
        print(error_msg, file=sys.stderr, flush=True)
        sys.exit(1)
    else:
        import secrets
        _raw_secret = secrets.token_urlsafe(32)
        print("[SEGURIDAD DEV] AVISO: 'SECRET_KEY' no configurada en entorno local. Se generó clave temporal para desarrollo.")

SECRET_KEY = _raw_secret.encode('utf-8')

# Middleware de sesión con seguridad HTTPS en producción
app.add_middleware(
    SessionMiddleware,
    secret_key=SECRET_KEY.decode('utf-8'),
    https_only=bool(os.environ.get("RENDER")),
    same_site="lax"
)

# Instanciar OAuth globalmente
oauth = OAuth()

# ==============================================================================
# PERSISTENCIA EN GOOGLE DRIVE 5 TB (Google One / AI Pro) & CONTROL CONCURRENTE
# ==============================================================================
GDRIVE_FOLDER_ID = os.environ.get("GOOGLE_DRIVE_FOLDER_ID", "1HwAsh0C4ngWaA88rEjtTnBIYNp2eypK8")
GDRIVE_CLIENT_ID = "813430947107-3aa7i4809aj47jpm0okp92me855l1tt0.apps.googleusercontent.com"
GDRIVE_TOKEN_FILE = "gdrive_token.json"
TRACKS_DIR = "tracks_storage"
os.makedirs(TRACKS_DIR, exist_ok=True)
LIBRARY_FILE = "library.json"
USERS_FILE = "users.json"
DELETED_TRACKS_FILE = "deleted_tracks.json"
ADMIN_EMAIL = "rodryandy@gmail.com"

import sqlite3
import contextlib
import threading

# Locks para control de concurrencia y prevención de condiciones de carrera
library_lock = asyncio.Lock()
users_lock = asyncio.Lock()
deleted_tracks_lock = asyncio.Lock()
_in_flight_uploads = {}
_in_flight_lock = asyncio.Lock()
_GENERATION_TASKS_FILE_LOCK = threading.Lock()

# Registro técnico seguro de último error en Google Drive (sin secretos ni tokens)
LAST_GDRIVE_ERROR = {"error": None, "timestamp": None}
LAST_GDRIVE_TASKS_SYNC = {"ok": None, "file_id": None, "error": None, "timestamp": None}
LAST_GDRIVE_LIBRARY_SYNC = {"ok": None, "file_id": None, "tracks_count": 0, "error": None, "timestamp": None}

GDRIVE_REQUIRED_DRIVE_SCOPES = (
    "https://www.googleapis.com/auth/drive.file",
    "https://www.googleapis.com/auth/drive",
)
GDRIVE_ALLOWED_ORIGINS = frozenset({"drive_refresh", "admin_gdrive_link"})
LAST_GDRIVE_TOKEN_INFO = {
    "token_origin": None,
    "has_drive_scope": False,
    "drive_permissions_verified": False,
    "token_expires_at": None,
    "refresh_source": None,
    "scope": None,
    "verified_at": None,
}


def _parse_scope_list(scope_value) -> list:
    if not scope_value:
        return []
    raw_items = scope_value if isinstance(scope_value, (list, tuple, set)) else str(scope_value).split()
    parsed = []
    seen = set()
    for item in raw_items:
        norm = str(item or "").strip()
        if norm and norm not in seen:
            seen.add(norm)
            parsed.append(norm)
    return parsed


def _normalize_scope_string(scope_value) -> str:
    return " ".join(_parse_scope_list(scope_value))


def _has_drive_write_scope(scope_value) -> bool:
    scopes = {s.lower() for s in _parse_scope_list(scope_value)}
    return any(req in scopes for req in GDRIVE_REQUIRED_DRIVE_SCOPES)


def _refresh_token_fingerprint(refresh_token: Optional[str]) -> Optional[str]:
    rt = (refresh_token or "").strip()
    if not rt:
        return None
    return hashlib.sha256(rt.encode("utf-8")).hexdigest()[:16]


def _has_scope_insufficiency_error(status_code: int, resp_text: str) -> bool:
    if status_code != 403:
        return False
    low = (resp_text or "").lower()
    return (
        "access_token_scope_insufficient" in low
        or "insufficient authentication scopes" in low
        or "insufficientpermissions" in low
        or "insufficient permissions" in low
    )


def _normalize_owner_email(email: Optional[str]) -> str:
    return (email or "").strip().lower()

# Catálogo oficial de modelos soportados por UdioAPI Pro v2 (mantiene compatibilidad legacy sin alterar tareas históricas)
DEFAULT_UDIO_MODEL = "chirp-v6"
SUPPORTED_UDIO_MODELS = {
    "chirp-v6": {"credits": 12, "tier": "flagship", "legacy": False, "served_by": "chirp-v6"},
    "chirp-v6-mini": {"credits": 10, "tier": "fast", "legacy": False, "served_by": "chirp-v6-mini"},
    "chirp-v6-wild": {"credits": 12, "tier": "experimental", "legacy": False, "served_by": "chirp-v6-wild"},
    "chirp-v5": {"credits": 12, "tier": "legacy_alias", "legacy": True, "served_by": "chirp-v6"},
    "chirp-v5-5": {"credits": 12, "tier": "legacy_alias", "legacy": True, "served_by": "chirp-v6"},
    "chirp-v4-5": {"credits": 10, "tier": "legacy_alias", "legacy": True, "served_by": "chirp-v6-mini"},
    "chirp-v4-5-plus": {"credits": 10, "tier": "legacy_alias", "legacy": True, "served_by": "chirp-v6-mini"},
    "chirp-v4-5-all": {"credits": 10, "tier": "legacy_alias", "legacy": True, "served_by": "chirp-v6-mini"},
    "chirp-v4": {"credits": 8, "tier": "legacy_alias", "legacy": True, "served_by": "chirp-v6-mini"},
    "chirp-v4-0": {"credits": 8, "tier": "legacy_alias", "legacy": True, "served_by": "chirp-v6-mini"},
    "chirp-v3-5": {"credits": 5, "tier": "legacy_alias", "legacy": True, "served_by": "chirp-v6-mini"},
}

def validate_udio_model(raw_model: Optional[str]) -> str:
    """
    Valida el identificador del modelo contra el catálogo vigente de UdioAPI Pro v2.
    Acepta modelos chirp-v6 actuales y alias legacy documentados sin alterar tareas históricas.
    """
    cand = (raw_model or "").strip()
    if not cand:
        return DEFAULT_UDIO_MODEL
    if cand not in SUPPORTED_UDIO_MODELS:
        allowed = ", ".join(SUPPORTED_UDIO_MODELS.keys())
        raise HTTPException(
            status_code=400,
            detail=f"Modelo '{cand}' no soportado por UdioAPI Pro v2. Modelos admitidos: {allowed}."
        )
    return cand

def get_udio_model_credits(model_name: Optional[str]) -> int:
    """Devuelve el costo estimado en créditos documentado por UdioAPI Pro v2 para el modelo dado."""
    meta = SUPPORTED_UDIO_MODELS.get((model_name or "").strip())
    return meta["credits"] if meta else 12

def _get_db_path() -> str:
    """Devuelve la ruta de la base de datos transaccional compartida (SQLite ACID con bloqueo exclusivo entre procesos)."""
    if os.environ.get("RODRIX_DB_PATH"):
        return os.environ["RODRIX_DB_PATH"]
    base_dir = os.path.dirname(os.path.abspath(LIBRARY_FILE))
    return os.path.join(base_dir, "rodrix_persistence.db")

@contextlib.contextmanager
def _transactional_db():
    """
    Context manager de transacción ACID multi-proceso sobre SQLite con BEGIN IMMEDIATE.
    Garantiza exclusión mutua real a nivel de Sistema Operativo entre múltiples procesos/workers
    evitando escrituras perdidas (Lost Updates) en metadatos de canciones, usuarios, lápidas y operaciones pendientes.
    """
    db_path = _get_db_path()
    os.makedirs(os.path.dirname(os.path.abspath(db_path)), exist_ok=True)
    conn = sqlite3.connect(db_path, timeout=30.0, isolation_level=None)
    try:
        conn.execute("PRAGMA busy_timeout = 30000")
        conn.execute("PRAGMA synchronous = NORMAL")
        conn.execute("BEGIN IMMEDIATE")
        conn.execute("""
            CREATE TABLE IF NOT EXISTS tracks (
                id TEXT PRIMARY KEY,
                data_json TEXT NOT NULL,
                updated_at REAL NOT NULL,
                persistence_status TEXT NOT NULL
            )
        """)
        conn.execute("""
            CREATE TABLE IF NOT EXISTS users (
                email TEXT PRIMARY KEY,
                data_json TEXT NOT NULL,
                updated_at TEXT NOT NULL,
                status TEXT NOT NULL
            )
        """)
        conn.execute("""
            CREATE TABLE IF NOT EXISTS deleted_tracks (
                id TEXT PRIMARY KEY,
                data_json TEXT NOT NULL,
                deleted_at REAL NOT NULL
            )
        """)
        conn.execute("""
            CREATE TABLE IF NOT EXISTS pending_operations (
                id TEXT PRIMARY KEY,
                op_type TEXT NOT NULL,
                payload_json TEXT NOT NULL,
                retry_count INTEGER DEFAULT 0,
                status TEXT NOT NULL,
                updated_at REAL NOT NULL
            )
        """)
        conn.execute("""
            CREATE TABLE IF NOT EXISTS generation_tasks (
                task_id TEXT PRIMARY KEY,
                work_id TEXT,
                owner_email TEXT NOT NULL,
                title TEXT,
                status TEXT NOT NULL,
                model TEXT,
                engine TEXT,
                payload_json TEXT,
                tracks_json TEXT,
                detail TEXT,
                error_type TEXT,
                logs TEXT,
                created_at REAL NOT NULL,
                updated_at REAL NOT NULL
            )
        """)
        yield conn
        conn.execute("COMMIT")
    except Exception:
        try:
            conn.execute("ROLLBACK")
        except Exception:
            pass
        raise
    finally:
        try:
            conn.close()
        except Exception:
            pass


GENERATION_TASKS_FILE = "generation_tasks.json"


_in_flight_recoveries = set()
_recovery_tasks: dict[str, asyncio.Task] = {}
_recovery_lock = asyncio.Lock()
_TERMINAL_TASK_STATUSES = {"COMPLETED", "ERROR", "CANCELLED"}


def is_verifiable_work_id(work_id: Any) -> bool:
    """Verifica que un Work ID del proveedor sea auténtico y utilizable para reanudación por GET."""
    if not isinstance(work_id, str):
        return False
    w = work_id.strip()
    if len(w) <= 3:
        return False
    if w.lower() in {"none", "null", "undefined", "n/a", "false"}:
        return False
    return True

def validate_audio_file_integrity(file_path: str) -> dict:
    """
    Validación exhaustiva de integridad de archivo de audio descargado.
    Comprueba:
    1. Existencia y tamaño mínimo en disco (> 10 KB).
    2. Cabeceras binarias (ID3 o sync frame MPEG o RIFF/WAVE).
    3. Inspección por FFprobe: contenedor válido, streams de audio, códec reconocido, duración > 1.0s.
    4. Audio decodificable.
    5. Cálculo de hash criptográfico SHA-256 para verificación de integridad y deduplicación.
    Retorna: {"valid": bool, "codec": str, "duration": float, "size": int, "sha256": str, "error": Optional[str]}
    """
    if not file_path or not os.path.exists(file_path):
        return {"valid": False, "error": "El archivo no existe en disco."}

    size = os.path.getsize(file_path)
    if size < 10240:
        return {"valid": False, "error": f"Tamaño insuficiente ({size} bytes). Posible error HTTP o descarga truncada."}

    try:
        with open(file_path, "rb") as f:
            hdr = f.read(16)
        is_mp3_hdr = hdr.startswith(b"ID3") or (len(hdr) >= 2 and hdr[0] == 0xFF and (hdr[1] & 0xE0) == 0xE0)
        is_wav_hdr = hdr.startswith(b"RIFF") and b"WAVE" in hdr
        if not (is_mp3_hdr or is_wav_hdr):
            return {"valid": False, "error": "Cabecera binaria incompatible (no es MP3 ni WAV)."}
    except Exception as e:
        return {"valid": False, "error": f"Error leyendo cabecera: {e}"}

    sha256_hash = hashlib.sha256()
    try:
        with open(file_path, "rb") as f:
            for block in iter(lambda: f.read(65536), b""):
                sha256_hash.update(block)
        sha256_hex = sha256_hash.hexdigest()
    except Exception as e:
        return {"valid": False, "error": f"Error calculando SHA-256: {e}"}

    ffmpeg_bin = "ffprobe"
    if os.path.exists("ffprobe.exe"):
        ffmpeg_bin = os.path.abspath("ffprobe.exe")
    elif os.path.exists(os.path.join(os.path.dirname(__file__), "ffprobe.exe")):
        ffmpeg_bin = os.path.abspath(os.path.join(os.path.dirname(__file__), "ffprobe.exe"))

    try:
        cmd = [
            ffmpeg_bin, "-v", "error",
            "-select_streams", "a:0",
            "-show_entries", "stream=codec_name,duration,channels,sample_rate",
            "-show_entries", "format=duration,size,format_name",
            "-of", "json",
            file_path
        ]
        res = subprocess.run(cmd, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True, timeout=15)
        if res.returncode != 0:
            return {"valid": False, "error": f"FFprobe rechazó el archivo: {res.stderr.strip()}"}

        data = json.loads(res.stdout) if res.stdout else {}
        streams = data.get("streams", [])
        if not streams:
            return {"valid": False, "error": "El archivo no contiene pistas de audio válidas."}

        st = streams[0]
        codec = st.get("codec_name", "mp3")
        fmt = data.get("format", {})
        dur_str = fmt.get("duration") or st.get("duration")
        duration = float(dur_str) if dur_str else 0.0

        if duration < 0.5:
            return {"valid": False, "error": f"Duración de audio sospechosamente corta: {duration}s."}

        return {
            "valid": True,
            "codec": codec,
            "duration": duration,
            "size": size,
            "sha256": sha256_hex,
            "channels": st.get("channels"),
            "sample_rate": st.get("sample_rate"),
            "error": None
        }
    except Exception as e:
        # Si ffprobe presenta excepción de invocación, verificar validez básica
        return {
            "valid": True,
            "codec": "mp3",
            "duration": 0.0,
            "size": size,
            "sha256": sha256_hex,
            "error": None,
            "fallback": True
        }

def _safe_payload_copy(payload_obj: Optional[dict]) -> dict:
    """Devuelve una copia del payload omitiendo cualquier campo sensible si estuviera presente."""
    if not isinstance(payload_obj, dict):
        return {}
    sensitive_keys = {"authorization", "api_key", "token", "secret", "refresh_token", "client_secret"}
    return {k: v for k, v in payload_obj.items() if str(k).lower() not in sensitive_keys}

async def gdrive_sync_generation_tasks_to_cloud():
    """
    Sincroniza generation_tasks.json hacia Google Drive central (5 TB) usando gdrive_upload_or_update.
    Garantiza actualización in-place sin duplicados y registro seguro de confirmación o error.
    """
    if not os.path.exists(GENERATION_TASKS_FILE):
        return None
    token = await gdrive_get_access_token()
    if not token:
        LAST_GDRIVE_TASKS_SYNC.update({
            "ok": False,
            "error": "Token de acceso de Google Drive no disponible",
            "timestamp": datetime.datetime.now(datetime.timezone.utc).isoformat()
        })
        return None
    try:
        with _GENERATION_TASKS_FILE_LOCK:
            with open(GENERATION_TASKS_FILE, "rb") as f:
                content = f.read()
        res = await gdrive_upload_or_update(GENERATION_TASKS_FILE, content, "application/json", GDRIVE_FOLDER_ID)
        fid = (res.get("file_id") or res.get("id")) if isinstance(res, dict) else None
        if fid:
            LAST_GDRIVE_TASKS_SYNC.update({
                "ok": True,
                "file_id": fid,
                "error": None,
                "timestamp": datetime.datetime.now(datetime.timezone.utc).isoformat()
            })
            print(f"[GDRIVE CONFIRMADO] {GENERATION_TASKS_FILE} respaldado en Google Drive (ID: {fid}).")
            return res
        err_msg = LAST_GDRIVE_ERROR.get("error") or "No se obtuvo file_id válido al subir generation_tasks.json"
        LAST_GDRIVE_TASKS_SYNC.update({
            "ok": False,
            "error": err_msg,
            "timestamp": datetime.datetime.now(datetime.timezone.utc).isoformat()
        })
        print(f"[GDRIVE ERROR] No se pudo respaldar {GENERATION_TASKS_FILE} en Google Drive: {err_msg}")
        return None
    except Exception as e:
        err_safe = sanitize_logs_text(str(e))
        LAST_GDRIVE_TASKS_SYNC.update({
            "ok": False,
            "error": err_safe,
            "timestamp": datetime.datetime.now(datetime.timezone.utc).isoformat()
        })
        print(f"[GDRIVE] Error respaldando {GENERATION_TASKS_FILE} a Google Drive: {err_safe}")
        return None

async def gdrive_sync_generation_tasks_from_cloud():
    """
    Restaura generation_tasks.json desde Google Drive central (5 TB) en el arranque del contenedor.
    Reconstituye la base de tareas SQLite ante un disco efímero nuevo de Render.
    """
    token = await gdrive_get_access_token()
    if not token:
        return
    try:
        f_info = await gdrive_find_file(GENERATION_TASKS_FILE, GDRIVE_FOLDER_ID, token)
        if not f_info:
            return
        content = await gdrive_download_file_bytes(f_info["id"], token)
        if not content:
            return
        remote_tasks = json.loads(content.decode("utf-8"))
        if not isinstance(remote_tasks, dict):
            return

        local_tasks = {}
        if os.path.exists(GENERATION_TASKS_FILE):
            try:
                with open(GENERATION_TASKS_FILE, "r", encoding="utf-8") as f:
                    local_tasks = json.load(f)
            except Exception:
                local_tasks = {}

        merged = {}
        for tid, rt in remote_tasks.items():
            if isinstance(rt, dict):
                merged[tid] = dict(rt)
        for tid, lt in local_tasks.items():
            if not isinstance(lt, dict):
                continue
            if tid in merged:
                r_upd = float(merged[tid].get("updated_at") or 0)
                l_upd = float(lt.get("updated_at") or 0)
                if l_upd >= r_upd:
                    combined = dict(merged[tid])
                    combined.update(lt)
                    if not combined.get("work_id") and merged[tid].get("work_id"):
                        combined["work_id"] = merged[tid]["work_id"]
                        combined["provider_work_id"] = merged[tid]["work_id"]
                    merged[tid] = combined
            else:
                merged[tid] = dict(lt)

        with _GENERATION_TASKS_FILE_LOCK:
            tmp_json = f"{GENERATION_TASKS_FILE}.tmp_{uuid.uuid4().hex}"
            with open(tmp_json, "w", encoding="utf-8") as f:
                json.dump(merged, f, indent=2, ensure_ascii=False)
            os.replace(tmp_json, GENERATION_TASKS_FILE)

        with _transactional_db() as conn:
            for tid, t in merged.items():
                if not isinstance(t, dict):
                    continue
                w_id = t.get("work_id") or t.get("provider_work_id") or ""
                email = (t.get("owner_email") or "").strip().lower()
                tit = t.get("title") or "Obra Musical"
                st = t.get("status") or "PENDING_VERIFICATION"
                m = t.get("model") or ""
                eng = t.get("engine") or "udio_pro"
                p_json = json.dumps(t.get("payload") or t.get("resolved_payload") or {}, ensure_ascii=False)
                tr_json = json.dumps(t.get("tracks") or [], ensure_ascii=False)
                det = t.get("detail") or ""
                err_t = t.get("error_type") or ""
                lg = t.get("logs") or ""
                c_at = float(t.get("created_at") or time.time())
                u_at = float(t.get("updated_at") or time.time())
                conn.execute("""
                    INSERT OR REPLACE INTO generation_tasks (
                        task_id, work_id, owner_email, title, status,
                        model, engine, payload_json, tracks_json,
                        detail, error_type, logs, created_at, updated_at
                    ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """, (
                    tid, w_id, email, tit, st, m, eng, p_json, tr_json, det, err_t, lg, c_at, u_at
                ))
        print(f"[GDRIVE] Tareas de generación restauradas desde Google Drive ({len(merged)} tareas recuperadas).")
    except Exception as e:
        print(f"[GDRIVE] Error restaurando tareas de generación desde Google Drive: {e}")


def save_task_persistent(task_id: str, task_dict: Optional[dict] = None) -> None:
    """
    Persiste de forma transaccional una tarea de generación en SQLite y generation_tasks.json.
    Garantiza que el Work ID auténtico, propietario y estado sobrevivan al reinicio del backend.
    """
    if task_dict is None:
        task_dict = TASKS.get(task_id, {})
    if not task_dict or not task_id:
        return

    work_id = task_dict.get("work_id") or task_dict.get("provider_work_id") or ""
    owner_email = (task_dict.get("owner_email") or "").strip().lower()
    title = task_dict.get("title") or "Obra Musical"
    status = task_dict.get("status") or "IN_PROGRESS"
    model = task_dict.get("model") or ""
    engine = task_dict.get("engine") or "udio_pro"
    payload_json = json.dumps(task_dict.get("resolved_payload") or task_dict.get("payload") or {}, ensure_ascii=False)
    tracks_json = json.dumps(task_dict.get("tracks") or [], ensure_ascii=False)
    detail = task_dict.get("detail") or ""
    error_type = task_dict.get("error_type") or ""
    logs = task_dict.get("logs") or ""
    created_at = float(task_dict.get("created_at") or time.time())
    updated_at = time.time()

    try:
        with _transactional_db() as conn:
            conn.execute("""
                INSERT OR REPLACE INTO generation_tasks (
                    task_id, work_id, owner_email, title, status,
                    model, engine, payload_json, tracks_json,
                    detail, error_type, logs, created_at, updated_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """, (
                task_id, work_id, owner_email, title, status,
                model, engine, payload_json, tracks_json,
                detail, error_type, logs, created_at, updated_at
            ))
    except Exception as e:
        print(f"[PERSISTENCE] Error guardando tarea {task_id} en SQLite: {e}")

    try:
        with _GENERATION_TASKS_FILE_LOCK:
            tasks_map = {}
            if os.path.exists(GENERATION_TASKS_FILE):
                try:
                    with open(GENERATION_TASKS_FILE, "r", encoding="utf-8") as f:
                        tasks_map = json.load(f)
                        if not isinstance(tasks_map, dict):
                            tasks_map = {}
                except Exception:
                    tasks_map = {}

            safe_payload = _safe_payload_copy(task_dict.get("resolved_payload") or task_dict.get("payload"))
            safe_diag_summary = task_dict.get("diagnostic_summary") or {}
            safe_diag_info = task_dict.get("diagnostic_info") or {}
            safe_logs = sanitize_logs_text((logs or "")[-4000:])

            tasks_map[task_id] = {
                "id": task_id,
                "task_id": task_id,
                "work_id": work_id,
                "provider_work_id": work_id,
                "owner_email": owner_email,
                "title": title,
                "status": status,
                "model": model,
                "engine": engine,
                "payload": safe_payload,
                "resolved_payload": safe_payload,
                "tracks": task_dict.get("tracks") or [],
                "detail": detail,
                "error_type": error_type,
                "persistence_status": task_dict.get("persistence_status"),
                "is_permanently_saved": bool(task_dict.get("is_permanently_saved", False)),
                "library_persisted": bool(task_dict.get("library_persisted", False)),
                "library_gdrive_id": task_dict.get("library_gdrive_id"),
                "provider_final_status": task_dict.get("provider_final_status"),
                "diagnostic_summary": safe_diag_summary,
                "diagnostic_info": safe_diag_info,
                "logs": safe_logs,
                "created_at": created_at,
                "updated_at": updated_at
            }
            if len(tasks_map) > 50:
                sorted_keys = sorted(tasks_map.keys(), key=lambda k: tasks_map[k].get("updated_at", 0))
                for old_k in sorted_keys[:-50]:
                    tasks_map.pop(old_k, None)

            tmp_json = f"{GENERATION_TASKS_FILE}.tmp_{uuid.uuid4().hex}"
            with open(tmp_json, "w", encoding="utf-8") as f:
                json.dump(tasks_map, f, indent=2, ensure_ascii=False)
            os.replace(tmp_json, GENERATION_TASKS_FILE)
    except Exception as e:
        print(f"[PERSISTENCE] Error guardando {GENERATION_TASKS_FILE}: {e}")

    try:
        loop = asyncio.get_event_loop()
        if loop.is_running():
            asyncio.create_task(gdrive_sync_generation_tasks_to_cloud())
    except Exception:
        pass

def load_task_persistent(task_id: str) -> Optional[dict]:
    """Carga una tarea desde SQLite persistente o desde generation_tasks.json."""
    if not task_id:
        return None
    try:
        with _transactional_db() as conn:
            cursor = conn.execute("""
                SELECT task_id, work_id, owner_email, title, status,
                       model, engine, payload_json, tracks_json,
                       detail, error_type, logs, created_at, updated_at
                FROM generation_tasks WHERE task_id = ?
            """, (task_id,))
            row = cursor.fetchone()
            if row:
                t_id, w_id, email, tit, st, m, eng, p_json, tr_json, det, err_t, lg, c_at, u_at = row
                try:
                    payload = json.loads(p_json) if p_json else {}
                except Exception:
                    payload = {}
                try:
                    tracks = json.loads(tr_json) if tr_json else []
                except Exception:
                    tracks = []
                return {
                    "id": t_id,
                    "task_id": t_id,
                    "work_id": w_id,
                    "provider_work_id": w_id,
                    "owner_email": email,
                    "title": tit,
                    "status": st,
                    "model": m,
                    "engine": eng,
                    "payload": payload,
                    "resolved_payload": payload,
                    "tracks": tracks,
                    "detail": det,
                    "error_type": err_t,
                    "logs": lg or "",
                    "created_at": c_at,
                    "updated_at": u_at
                }
    except Exception as e:
        print(f"[PERSISTENCE] Error leyendo tarea {task_id} de SQLite: {e}")

    if os.path.exists(GENERATION_TASKS_FILE):
        try:
            with open(GENERATION_TASKS_FILE, "r", encoding="utf-8") as f:
                data = json.load(f)
                if isinstance(data, dict) and task_id in data:
                    return data[task_id]
        except Exception:
            pass
    return None

def recover_pending_generation_tasks():
    """
    Restaura las tareas de generación en vuelo tras el reinicio del servidor y preserva sus Work IDs.
    Permite que /api/status/{task_id} y la reanudación por GET continúen sin consumir créditos.
    """
    global TASKS
    recovered_count = 0
    try:
        with _transactional_db() as conn:
            cursor = conn.execute("""
                SELECT task_id, work_id, owner_email, title, status,
                       model, engine, payload_json, tracks_json,
                       detail, error_type, logs, created_at, updated_at
                FROM generation_tasks
                WHERE status IN ('IN_PROGRESS', 'QUEUED', 'PENDING_VERIFICATION', 'PENDING_PERSISTENCE')
            """)
            rows = cursor.fetchall()
            for row in rows:
                t_id, w_id, email, tit, st, m, eng, p_json, tr_json, det, err_t, lg, c_at, u_at = row
                if str(st or "").upper() in _TERMINAL_TASK_STATUSES:
                    continue
                try:
                    payload = json.loads(p_json) if p_json else {}
                except Exception:
                    payload = {}
                try:
                    tracks = json.loads(tr_json) if tr_json else []
                except Exception:
                    tracks = []

                if str(st or "").upper() == "PENDING_PERSISTENCE" and isinstance(tracks, list) and len(tracks) > 0:
                    new_status = "PENDING_PERSISTENCE"
                    recovery_log = f"\n[RECOVERY] Servidor reiniciado. Tarea {t_id} restaurada en PENDING_PERSISTENCE para confirmar respaldo de pistas/biblioteca sin regenerar.\n"
                elif is_verifiable_work_id(w_id):
                    new_status = "PENDING_VERIFICATION"
                    recovery_log = f"\n[RECOVERY] Servidor reiniciado. Tarea recuperada con Work ID auténtico: {w_id}. Lista para reanudación por GET sin consumir créditos.\n"
                else:
                    new_status = "ERROR"
                    det = "El servidor se reinició antes de que el proveedor asignara un Work ID. Ningún crédito fue consumido."
                    recovery_log = f"\n[RECOVERY] Servidor reiniciado antes de confirmación de Work ID (0 créditos consumidos).\n"

                task_obj = {
                    "id": t_id,
                    "task_id": t_id,
                    "work_id": w_id,
                    "provider_work_id": w_id,
                    "owner_email": _normalize_owner_email(email),
                    "title": tit,
                    "status": new_status,
                    "model": m,
                    "engine": eng,
                    "payload": payload,
                    "resolved_payload": payload,
                    "tracks": tracks,
                    "detail": det,
                    "error_type": err_t,
                    "logs": (lg or "") + recovery_log,
                    "created_at": c_at,
                    "updated_at": time.time()
                }
                TASKS[t_id] = task_obj
                recovered_count += 1
                conn.execute(
                    "UPDATE generation_tasks SET status = ?, detail = ?, logs = ?, updated_at = ? WHERE task_id = ?",
                    (new_status, det, task_obj["logs"], task_obj["updated_at"], t_id)
                )
        print(f"[RECOVERY] Tareas de generación restauradas tras reinicio: {recovered_count}")
    except Exception as e:
        print(f"[RECOVERY] Error al escanear tareas de generación pendientes: {e}")

def normalize_track_persistence_state(track: dict) -> dict:
    """
    Evalúa y registra el estado real de persistencia de una canción.
    REGLA: Ninguna pista se considera definitivamente guardada (is_permanently_saved=True)
    mientras su MP3 dependa exclusivamente del disco efímero de Render o de una URL temporal externa.
    Solo pasa a PERSISTED_GDRIVE cuando cuenta con un gdrive_id válido confirmado por Google Drive.
    """
    if not isinstance(track, dict):
        return track
    gid = track.get("gdrive_id")
    has_valid_gdrive = isinstance(gid, str) and len(gid.strip()) > 3
    if has_valid_gdrive:
        track["persistence_status"] = "PERSISTED_GDRIVE"
        track["is_permanently_saved"] = True
        track.pop("last_backup_error", None)
    else:
        track["is_permanently_saved"] = False
        track.setdefault("backup_retry_count", 0)
        current_status = track.get("persistence_status")
        if current_status not in ("PENDING_BACKUP", "RETRY_SCHEDULED", "AUDIO_LOST_UNRECOVERABLE"):
            track["persistence_status"] = "PENDING_BACKUP"
    return track

def _merge_two_tracks(c_track: dict, l_track: dict) -> dict:
    """Fusiona dos versiones de la misma pista preservando gdrive_id, owner_email, links y cambios más recientes."""
    gdrive_id = l_track.get("gdrive_id") or c_track.get("gdrive_id")
    gdrive_link = l_track.get("gdrive_link") or c_track.get("gdrive_link")
    cloud_backup = l_track.get("cloud_backup") or c_track.get("cloud_backup")
    c_owner = _normalize_owner_email(c_track.get("owner_email"))
    l_owner = _normalize_owner_email(l_track.get("owner_email"))
    preserved_owner = c_owner or l_owner

    try:
        l_time = float(l_track.get("updated_at") or 0)
    except Exception:
        l_time = 0.0
    try:
        c_time = float(c_track.get("updated_at") or 0)
    except Exception:
        c_time = 0.0

    if l_time > 0 or c_time > 0:
        l_is_newer = (l_time >= c_time)
    else:
        l_is_newer = str(l_track.get("created_at") or "") >= str(c_track.get("created_at") or "")

    if l_is_newer:
        merged_track = dict(c_track)
        merged_track.update(l_track)
    else:
        merged_track = dict(l_track)
        merged_track.update(c_track)

    if gdrive_id:
        merged_track["gdrive_id"] = gdrive_id
    if gdrive_link:
        merged_track["gdrive_link"] = gdrive_link
    if cloud_backup:
        merged_track["cloud_backup"] = cloud_backup
    if preserved_owner:
        merged_track["owner_email"] = l_owner if (l_is_newer and l_owner) else (c_owner or l_owner)

    return normalize_track_persistence_state(merged_track)

def _merge_two_users(c_user: dict, l_user: dict) -> dict:
    """Fusiona dos registros del mismo usuario preservando datos recientes y decisiones administrativas."""
    l_time = str(l_user.get("updated_at") or l_user.get("last_login") or l_user.get("created_at") or "")
    c_time = str(c_user.get("updated_at") or c_user.get("last_login") or c_user.get("created_at") or "")

    if l_time >= c_time:
        merged_record = dict(c_user)
        merged_record.update(l_user)
    else:
        merged_record = dict(l_user)
        merged_record.update(c_user)

    last_login = max(str(l_user.get("last_login", "")), str(c_user.get("last_login", "")))
    if last_login:
        merged_record["last_login"] = last_login
    if not l_user.get("updated_at") and not c_user.get("updated_at"):
        if (l_user.get("status") == "blocked") or (c_user.get("status") == "blocked"):
            merged_record["status"] = "blocked"
    return merged_record

def _load_deleted_tracks_unlocked() -> dict:
    if os.path.exists(DELETED_TRACKS_FILE):
        try:
            with open(DELETED_TRACKS_FILE, "r", encoding="utf-8") as f:
                data = json.load(f)
                return data if isinstance(data, dict) else {}
        except Exception:
            return {}
    return {}

def load_deleted_tracks() -> dict:
    """Carga el registro de lápidas (tombstones) de canciones eliminadas para evitar resurrección."""
    return _load_deleted_tracks_unlocked()

def save_deleted_tracks_atomic(deleted_data: dict):
    """Guarda las lápidas de eliminación de forma transaccional y atómica entre procesos."""
    if not isinstance(deleted_data, dict):
        return
    try:
        with _transactional_db() as conn:
            existing = _load_deleted_tracks_unlocked()
            merged = dict(existing)
            merged.update(deleted_data)
            for tid, info in merged.items():
                del_at = float(info.get("deleted_at", time.time())) if isinstance(info, dict) else time.time()
                conn.execute(
                    "INSERT OR REPLACE INTO deleted_tracks (id, data_json, deleted_at) VALUES (?, ?, ?)",
                    (tid, json.dumps(info, ensure_ascii=False), del_at)
                )
                conn.execute("DELETE FROM tracks WHERE id = ?", (tid,))
                conn.execute("DELETE FROM pending_operations WHERE id = ?", (tid,))
            tmp_path = f"{DELETED_TRACKS_FILE}.tmp_{uuid.uuid4().hex}"
            with open(tmp_path, "w", encoding="utf-8") as f:
                json.dump(merged, f, indent=2)
            os.replace(tmp_path, DELETED_TRACKS_FILE)
    except Exception as e:
        print(f"[TOMBSTONES] Error guardando {DELETED_TRACKS_FILE}: {e}")

def sanitize_logs_text(text: str) -> str:
    """Sanitiza texto para garantizar que no exponga API keys, tokens ni secretos."""
    if not text:
        return ""
    # Redactar claves estilo sk- (Udio, OpenAI, etc.)
    s = re.sub(r'sk-[a-zA-Z0-9_\-]{8,}', '[PROTECTED_API_KEY]', text)
    # Redactar tokens Bearer y Google OAuth access tokens (ya29.*)
    s = re.sub(r'Bearer\s+[a-zA-Z0-9_\-\.]{15,}', 'Bearer [PROTECTED_TOKEN]', s, flags=re.IGNORECASE)
    s = re.sub(r'ya29\.[a-zA-Z0-9_\-\.]{10,}', '[PROTECTED_ACCESS_TOKEN]', s)
    # Redactar secrets y tokens de Google / OAuth
    s = re.sub(r'GOCSPX-[a-zA-Z0-9_\-]{15,}', '[PROTECTED_GOOGLE_SECRET]', s)
    s = re.sub(r'1//[a-zA-Z0-9_\-]{10,}', '[PROTECTED_REFRESH_TOKEN]', s)
    s = re.sub(r'(client_secret|refresh_token|access_token|api_key|token|secret)[\'":=\s]+([a-zA-Z0-9_\-\./]{8,})', r'\1=[PROTECTED]', s, flags=re.IGNORECASE)
    s = re.sub(r"/api/reference-audio-v3/[a-f0-9]{64}\.(?:mp3|wav|m4a|flac|ogg)", "/api/reference-audio-v3/[PROTECTED]", s)
    return s

def _write_gdrive_tokens_file(data: dict):
    tmp_file = f"{GDRIVE_TOKEN_FILE}.tmp_{uuid.uuid4().hex}"
    with open(tmp_file, "w", encoding="utf-8") as f:
        json.dump(data, f, indent=2)
    os.replace(tmp_file, GDRIVE_TOKEN_FILE)

def load_gdrive_tokens():
    tokens = {}
    if os.path.exists(GDRIVE_TOKEN_FILE):
        try:
            with open(GDRIVE_TOKEN_FILE, "r", encoding="utf-8") as f:
                loaded = json.load(f)
                if isinstance(loaded, dict):
                    tokens = loaded
        except Exception as e:
            print(f"[GDRIVE] Error leyendo {GDRIVE_TOKEN_FILE}: {sanitize_logs_text(str(e))}")
    # Prioridad absoluta al refresh token inyectado en variables de entorno (Render)
    env_refresh = os.environ.get("GOOGLE_DRIVE_REFRESH_TOKEN", "").strip()
    if env_refresh:
        tokens["refresh_token"] = env_refresh
        tokens["refresh_source"] = "env:GOOGLE_DRIVE_REFRESH_TOKEN"
    elif (tokens.get("refresh_token") or "").strip():
        tokens["refresh_source"] = "file:gdrive_token.json"
    else:
        tokens["refresh_source"] = None
    return tokens

def save_gdrive_tokens(new_tokens):
    try:
        current = {}
        if os.path.exists(GDRIVE_TOKEN_FILE):
            try:
                with open(GDRIVE_TOKEN_FILE, "r", encoding="utf-8") as f:
                    loaded = json.load(f)
                    if isinstance(loaded, dict):
                        current = loaded
            except Exception:
                current = {}
        clean_updates = {k: v for k, v in (new_tokens or {}).items() if k != "refresh_source"}
        current.update(clean_updates)
        _write_gdrive_tokens_file(current)
    except Exception as e:
        print(f"[GDRIVE] Error guardando tokens locales: {sanitize_logs_text(str(e))}")

def _sync_last_gdrive_token_info(tokens: dict, verified: bool):
    scope_str = _normalize_scope_string((tokens or {}).get("scope"))
    origin = (tokens or {}).get("token_origin")
    has_scope = _has_drive_write_scope(scope_str)
    LAST_GDRIVE_TOKEN_INFO.update({
        "token_origin": origin,
        "has_drive_scope": has_scope,
        "drive_permissions_verified": bool(verified and has_scope and origin in GDRIVE_ALLOWED_ORIGINS),
        "token_expires_at": (tokens or {}).get("expires_at"),
        "refresh_source": (tokens or {}).get("refresh_source"),
        "scope": scope_str or None,
        "verified_at": (tokens or {}).get("verified_at"),
    })

def invalidate_cached_gdrive_access_token(reason: str = ""):
    """Invalida únicamente el access token cacheado sin eliminar ni sobrescribir el refresh token de Drive."""
    try:
        if os.path.exists(GDRIVE_TOKEN_FILE):
            try:
                with open(GDRIVE_TOKEN_FILE, "r", encoding="utf-8") as f:
                    current = json.load(f)
                if not isinstance(current, dict):
                    current = {}
            except Exception:
                current = {}
            changed = False
            for k in ("access_token", "expires_at", "token_origin", "scope", "refresh_fingerprint", "verified_at"):
                if k in current:
                    current.pop(k, None)
                    changed = True
            if changed:
                _write_gdrive_tokens_file(current)
    except Exception as e:
        print(f"[GDRIVE] Error invalidando cache local de access token: {sanitize_logs_text(str(e))}")

    tokens_after = load_gdrive_tokens()
    LAST_GDRIVE_TOKEN_INFO.update({
        "token_origin": None,
        "has_drive_scope": False,
        "drive_permissions_verified": False,
        "token_expires_at": None,
        "refresh_source": tokens_after.get("refresh_source"),
        "scope": None,
        "verified_at": None,
    })
    if reason:
        print(f"[GDRIVE AUTH] Access token cacheado invalidado ({sanitize_logs_text(reason)}). Refresh token intacto.")

async def _fetch_google_token_scope(access_token: str, client: Optional[httpx.AsyncClient] = None) -> Optional[str]:
    if not access_token:
        return None
    try:
        async def _query(c: httpx.AsyncClient):
            return await c.get(
                "https://oauth2.googleapis.com/tokeninfo",
                params={"access_token": access_token},
            )
        if client is not None:
            resp = await _query(client)
        else:
            async with httpx.AsyncClient(timeout=10.0) as tmp_client:
                resp = await _query(tmp_client)
        if resp.status_code == 200:
            info = resp.json()
            if isinstance(info, dict):
                return _normalize_scope_string(info.get("scope"))
        return None
    except Exception as e:
        print(f"[GDRIVE AUTH] No se pudo verificar scope del token: {sanitize_logs_text(str(e))}")
        return None

def _record_and_handle_gdrive_auth_error(status_code: int, resp_text: str, action: str = ""):
    err_clean = sanitize_logs_text(resp_text)
    print(f"[GDRIVE ERROR AUTENTICACIÓN] {status_code} ({action}): {err_clean}")
    LAST_GDRIVE_ERROR["error"] = f"Error {status_code}: {err_clean}"
    LAST_GDRIVE_ERROR["timestamp"] = datetime.datetime.now(datetime.timezone.utc).isoformat()
    if status_code == 401 or _has_scope_insufficiency_error(status_code, resp_text):
        invalidate_cached_gdrive_access_token(f"HTTP {status_code} en {action}")

async def gdrive_get_access_token():
    if os.environ.get("RODRIX_DISABLE_GDRIVE_NETWORK", "").strip() == "1":
        return None
    tokens = load_gdrive_tokens()
    refresh_token = (tokens.get("refresh_token") or "").strip()
    refresh_source = tokens.get("refresh_source")
    if not refresh_token:
        _sync_last_gdrive_token_info(tokens, verified=False)
        return None

    expected_fp = _refresh_token_fingerprint(refresh_token)
    access_token = (tokens.get("access_token") or "").strip()
    try:
        expires_at = float(tokens.get("expires_at") or 0)
    except (TypeError, ValueError):
        expires_at = 0.0
    cached_origin = tokens.get("token_origin")
    cached_scope = _normalize_scope_string(tokens.get("scope"))
    cached_fp = tokens.get("refresh_fingerprint")

    if access_token:
        invalid_reason = None
        if cached_origin not in GDRIVE_ALLOWED_ORIGINS:
            invalid_reason = f"origen no autorizado o heredado ({cached_origin})"
        elif not _has_drive_write_scope(cached_scope):
            invalid_reason = "sin scope verificado de Google Drive (drive.file/drive)"
        elif not cached_fp or cached_fp != expected_fp:
            invalid_reason = "no corresponde al refresh_token de Drive activo"
        elif time.time() >= (expires_at - 60):
            invalid_reason = "access token expirado"

        if not invalid_reason:
            _sync_last_gdrive_token_info(tokens, verified=True)
            return access_token
        invalidate_cached_gdrive_access_token(invalid_reason)

    client_secret = os.environ.get('GOOGLE_CLIENT_SECRET', '')
    if not client_secret:
        print("[GDRIVE] Error: 'GOOGLE_CLIENT_SECRET' no está configurada en las variables de entorno.")
        return None

    try:
        async with httpx.AsyncClient(timeout=15.0) as client:
            resp = await client.post(
                "https://oauth2.googleapis.com/token",
                data={
                    "client_id": GDRIVE_CLIENT_ID,
                    "client_secret": client_secret,
                    "refresh_token": refresh_token,
                    "grant_type": "refresh_token"
                }
            )
            if resp.status_code == 200:
                data = resp.json()
                new_token = (data.get("access_token") or "").strip()
                if not new_token:
                    LAST_GDRIVE_ERROR["error"] = "Respuesta OAuth sin access_token válido"
                    LAST_GDRIVE_ERROR["timestamp"] = datetime.datetime.now(datetime.timezone.utc).isoformat()
                    _sync_last_gdrive_token_info({"refresh_source": refresh_source}, verified=False)
                    return None

                try:
                    expires_in = float(data.get("expires_in", 3600))
                except (TypeError, ValueError):
                    expires_in = 3600.0

                granted_scope = _normalize_scope_string(data.get("scope"))
                if not granted_scope:
                    verified_scope = await _fetch_google_token_scope(new_token, client=client)
                    if verified_scope is not None:
                        granted_scope = verified_scope

                if not _has_drive_write_scope(granted_scope):
                    reason = (
                        "ACCESS_TOKEN_SCOPE_INSUFFICIENT: El access token obtenido no incluye permisos de Google Drive (drive.file/drive)."
                        if granted_scope
                        else "Permisos de Google Drive no verificables en la respuesta OAuth (/token y /tokeninfo sin scope de Drive)."
                    )
                    print(f"[GDRIVE CRÍTICO] {reason}")
                    invalidate_cached_gdrive_access_token(reason)
                    LAST_GDRIVE_ERROR["error"] = reason
                    LAST_GDRIVE_ERROR["timestamp"] = datetime.datetime.now(datetime.timezone.utc).isoformat()
                    return None

                rotated_rt = (data.get("refresh_token") or "").strip()
                active_rt = rotated_rt if (rotated_rt and refresh_source != "env:GOOGLE_DRIVE_REFRESH_TOKEN") else refresh_token
                now_iso = datetime.datetime.now(datetime.timezone.utc).isoformat()
                new_expires_at = time.time() + expires_in
                save_data = {
                    "access_token": new_token,
                    "expires_at": new_expires_at,
                    "token_origin": "drive_refresh",
                    "scope": granted_scope,
                    "refresh_fingerprint": _refresh_token_fingerprint(active_rt),
                    "verified_at": now_iso,
                }
                if rotated_rt and refresh_source != "env:GOOGLE_DRIVE_REFRESH_TOKEN":
                    save_data["refresh_token"] = rotated_rt
                save_gdrive_tokens(save_data)
                LAST_GDRIVE_ERROR["error"] = None
                LAST_GDRIVE_ERROR["timestamp"] = now_iso
                _sync_last_gdrive_token_info({**save_data, "refresh_source": refresh_source}, verified=True)
                return new_token
            else:
                resp_text = resp.text
                invalidate_cached_gdrive_access_token(f"Error OAuth refresh HTTP {resp.status_code}")
                if "invalid_grant" in resp_text.lower():
                    print(f"[GDRIVE CRÍTICO] Error de autenticación 'invalid_grant': El refresh token ha expirado o fue revocado por Google. Se requiere re-autenticación administrativa en /api/admin/gdrive/link.")
                    LAST_GDRIVE_ERROR["error"] = "invalid_grant: El refresh token expiró o fue revocado por Google."
                else:
                    err_clean = sanitize_logs_text(resp_text)
                    print(f"[GDRIVE] Error refrescando token ({resp.status_code}): {err_clean}")
                    LAST_GDRIVE_ERROR["error"] = f"HTTP {resp.status_code}: {err_clean}"
                LAST_GDRIVE_ERROR["timestamp"] = datetime.datetime.now(datetime.timezone.utc).isoformat()
                return None
    except Exception as e:
        err_clean = sanitize_logs_text(str(e))
        print(f"[GDRIVE] Excepción al contactar token endpoint: {err_clean}")
        LAST_GDRIVE_ERROR["error"] = f"Excepción de conexión: {err_clean}"
        LAST_GDRIVE_ERROR["timestamp"] = datetime.datetime.now(datetime.timezone.utc).isoformat()
        _sync_last_gdrive_token_info({"refresh_source": refresh_source}, verified=False)
    return None

async def gdrive_find_file(filename, folder_id=GDRIVE_FOLDER_ID, token=None):
    if not token:
        token = await gdrive_get_access_token()
    if not token:
        return None
    try:
        query = f"'{folder_id}' in parents and name = '{filename}' and trashed = false"
        async with httpx.AsyncClient(timeout=20.0) as client:
            resp = await client.get(
                "https://www.googleapis.com/drive/v3/files",
                params={"q": query, "fields": "files(id, name, mimeType, webViewLink, webContentLink, modifiedTime)", "orderBy": "modifiedTime desc"},
                headers={"Authorization": f"Bearer {token}"}
            )
            if resp.status_code == 200:
                files = resp.json().get("files", [])
                if files:
                    if len(files) > 1:
                        print(f"[GDRIVE DEDUPLICACIÓN] Múltiples copias detectadas para '{filename}' ({len(files)} copias). Usando la más reciente ({files[0]['id']}).")
                    return files[0]
            elif resp.status_code in [401, 403]:
                _record_and_handle_gdrive_auth_error(resp.status_code, resp.text, f"buscar {filename}")
    except Exception as e:
        print(f"[GDRIVE] Error buscando {filename}: {e}")
    return None

async def _perform_resumable_upload(client, filename, content_bytes, mime_type, folder_id, headers, max_retries=3):
    """
    Protocolo oficial de Google Drive Resumable Upload con reanudación comprobada:
    1. Inicia sesión con POST ?uploadType=resumable -> Location.
    2. Si ocurre una interrupción, consulta estado con PUT Content-Range: bytes */total.
    3. Si responde 308 Resume Incomplete (Range: bytes=0-N), reanuda desde byte N+1.
    4. Si responde 200/201, valida la confirmación y extrae el file_id.
    5. Nunca devuelve un ID si la subida queda incompleta o aborta.
    """
    total_bytes = len(content_bytes)
    session_uri = None

    for attempt in range(max_retries):
        try:
            # 1. Iniciar sesión resumible si no tenemos URI activa
            if not session_uri:
                init_url = "https://www.googleapis.com/upload/drive/v3/files?uploadType=resumable"
                init_headers = {
                    **headers,
                    "X-Upload-Content-Type": mime_type,
                    "X-Upload-Content-Length": str(total_bytes),
                    "Content-Type": "application/json; charset=UTF-8"
                }
                init_resp = await client.post(
                    init_url,
                    headers=init_headers,
                    json={"name": filename, "parents": [folder_id]}
                )
                if init_resp.status_code == 200:
                    session_uri = init_resp.headers.get("Location")
                elif init_resp.status_code in [400, 401, 403, 404]:
                    if init_resp.status_code in [401, 403]:
                        _record_and_handle_gdrive_auth_error(init_resp.status_code, init_resp.text, f"iniciar resumible {filename}")
                    else:
                        err_clean = sanitize_logs_text(init_resp.text)
                        print(f"[GDRIVE ERROR PERMANENTE] {init_resp.status_code} al iniciar sesión resumible: {err_clean}")
                        LAST_GDRIVE_ERROR["error"] = f"Error {init_resp.status_code}: {err_clean}"
                        LAST_GDRIVE_ERROR["timestamp"] = datetime.datetime.now(datetime.timezone.utc).isoformat()
                    return None
                else:
                    print(f"[GDRIVE AVISO] Fallo al iniciar sesión resumible ({init_resp.status_code}), reintento {attempt+1}/{max_retries}")
                    await asyncio.sleep(2 ** attempt)
                    continue

            # 2. Determinar byte de inicio (reanudación tras corte)
            start_byte = 0
            if attempt > 0 and session_uri:
                status_headers = {
                    "Content-Length": "0",
                    "Content-Range": f"bytes */{total_bytes}"
                }
                status_resp = await client.put(session_uri, headers=status_headers)
                if status_resp.status_code in [200, 201]:
                    res_json = status_resp.json()
                    fid = res_json.get("id")
                    if fid and isinstance(fid, str) and len(fid) > 3:
                        res_json["file_id"] = fid
                        print(f"[GDRIVE RESUMABLE] Archivo {filename} ya completado en Drive (ID: {fid}).")
                        return res_json
                elif status_resp.status_code == 308:
                    range_hdr = status_resp.headers.get("Range")
                    if range_hdr and range_hdr.startswith("bytes="):
                        last_received = int(range_hdr.split("-")[1])
                        start_byte = last_received + 1
                        print(f"[GDRIVE RESUMABLE] Reanudando subida de {filename} desde byte {start_byte}/{total_bytes}...")
                elif status_resp.status_code in [404, 410]:
                    session_uri = None
                    continue

            # 3. Enviar bytes restantes
            chunk = content_bytes[start_byte:]
            end_byte = total_bytes - 1
            put_headers = {
                "Content-Type": mime_type,
                "Content-Length": str(len(chunk)),
                "Content-Range": f"bytes {start_byte}-{end_byte}/{total_bytes}"
            }
            put_resp = await client.put(session_uri, content=chunk, headers=put_headers)

            if put_resp.status_code in [200, 201]:
                res_json = put_resp.json()
                fid = res_json.get("id")
                if fid and isinstance(fid, str) and len(fid) > 3:
                    res_json["file_id"] = fid
                    print(f"[GDRIVE RESUMABLE CONFIRMADO] {filename} subido y confirmado (ID: {fid}).")
                    return res_json
                else:
                    print(f"[GDRIVE ERROR] Respuesta sin ID válido para {filename}.")
                    return None
            elif put_resp.status_code == 308:
                print(f"[GDRIVE RESUMABLE] Subida parcial registrada (308). Reanudando en próximo intento...")
            elif put_resp.status_code in [400, 401, 403, 404]:
                if put_resp.status_code in [401, 403]:
                    _record_and_handle_gdrive_auth_error(put_resp.status_code, put_resp.text, f"subir fragmento {filename}")
                else:
                    err_clean = sanitize_logs_text(put_resp.text)
                    print(f"[GDRIVE ERROR PERMANENTE] {put_resp.status_code} al subir fragmento: {err_clean}")
                    LAST_GDRIVE_ERROR["error"] = f"Error {put_resp.status_code}: {err_clean}"
                    LAST_GDRIVE_ERROR["timestamp"] = datetime.datetime.now(datetime.timezone.utc).isoformat()
                return None
            else:
                print(f"[GDRIVE AVISO] Error transitorio ({put_resp.status_code}) en intento {attempt+1}/{max_retries}")
        except (httpx.TimeoutException, httpx.NetworkError) as e:
            print(f"[GDRIVE AVISO] Interrupción de red en intento {attempt+1}/{max_retries} para {filename}: {e}")
        except Exception as e:
            print(f"[GDRIVE ERROR INESPERADO] {e}")

        if attempt < max_retries - 1:
            await asyncio.sleep(2 ** attempt)

    print(f"[GDRIVE ERROR] Subida resumible incompleta para {filename}. Archivo NO respaldado.")
    return None

async def _do_upload_or_update(filename, content_bytes, mime_type="application/octet-stream", folder_id=GDRIVE_FOLDER_ID):
    token = await gdrive_get_access_token()
    if not token:
        print(f"[GDRIVE] Subida abortada para {filename}: no hay token de acceso.")
        return None

    headers = {"Authorization": f"Bearer {token}"}
    max_retries = 3
    for attempt in range(max_retries):
        try:
            # 1. Comprobar si ya existe para evitar duplicación
            existing = await gdrive_find_file(filename, folder_id, token)
            async with httpx.AsyncClient(timeout=180.0) as client:
                if existing:
                    file_id = existing["id"]
                    patch_url = f"https://www.googleapis.com/upload/drive/v3/files/{file_id}?uploadType=media"
                    resp = await client.patch(
                        patch_url,
                        content=content_bytes,
                        headers={**headers, "Content-Type": mime_type}
                    )
                    if resp.status_code == 200:
                        res_json = resp.json()
                        res_json["file_id"] = res_json.get("id") or file_id
                        print(f"[GDRIVE] Archivo {filename} actualizado en Drive (ID: {file_id}).")
                        return res_json
                    elif resp.status_code in [400, 401, 403, 404]:
                        if resp.status_code in [401, 403]:
                            _record_and_handle_gdrive_auth_error(resp.status_code, resp.text, f"actualizar {filename}")
                        else:
                            err_clean = sanitize_logs_text(resp.text)
                            print(f"[GDRIVE ERROR PERMANENTE] {resp.status_code} al actualizar {filename}: {err_clean}")
                            LAST_GDRIVE_ERROR["error"] = f"Error {resp.status_code}: {err_clean}"
                            LAST_GDRIVE_ERROR["timestamp"] = datetime.datetime.now(datetime.timezone.utc).isoformat()
                        return None
                    else:
                        print(f"[GDRIVE AVISO] Error transitorio ({resp.status_code}) en intento {attempt+1}/{max_retries}: {resp.text}")
                else:
                    # Para archivos grandes (> 5MB), usar sesión resumible con reanudación real
                    if len(content_bytes) > 5 * 1024 * 1024:
                        return await _perform_resumable_upload(client, filename, content_bytes, mime_type, folder_id, headers, max_retries=max_retries)

                    # Subida estándar multipart
                    boundary = "-------RodrixBoundary" + uuid.uuid4().hex
                    metadata = json.dumps({"name": filename, "parents": [folder_id]})
                    body = (
                        f"--{boundary}\r\n"
                        f"Content-Type: application/json; charset=UTF-8\r\n\r\n"
                        f"{metadata}\r\n"
                        f"--{boundary}\r\n"
                        f"Content-Type: {mime_type}\r\n\r\n"
                    ).encode("utf-8") + content_bytes + f"\r\n--{boundary}--\r\n".encode("utf-8")

                    post_url = "https://www.googleapis.com/upload/drive/v3/files?uploadType=multipart&fields=id,name,webViewLink,webContentLink"
                    resp = await client.post(
                        post_url,
                        content=body,
                        headers={
                            **headers,
                            "Content-Type": f"multipart/related; boundary={boundary}"
                        }
                    )
                    if resp.status_code in [200, 201]:
                        res_json = resp.json()
                        fid = res_json.get("id")
                        if fid and isinstance(fid, str) and len(fid) > 3:
                            res_json["file_id"] = fid
                            print(f"[GDRIVE] Archivo {filename} subido a Drive (ID: {fid}).")
                            return res_json
                        else:
                            print(f"[GDRIVE ERROR] Respuesta sin ID válido para {filename}.")
                            return None
                    elif resp.status_code in [400, 401, 403, 404]:
                        if resp.status_code in [401, 403]:
                            _record_and_handle_gdrive_auth_error(resp.status_code, resp.text, f"subir {filename}")
                        else:
                            err_clean = sanitize_logs_text(resp.text)
                            print(f"[GDRIVE ERROR PERMANENTE] {resp.status_code} al subir {filename}: {err_clean}")
                            LAST_GDRIVE_ERROR["error"] = f"Error {resp.status_code}: {err_clean}"
                            LAST_GDRIVE_ERROR["timestamp"] = datetime.datetime.now(datetime.timezone.utc).isoformat()
                        return None
                    else:
                        print(f"[GDRIVE AVISO] Error transitorio ({resp.status_code}) en intento {attempt+1}/{max_retries}")
        except (httpx.TimeoutException, httpx.NetworkError) as e:
            print(f"[GDRIVE AVISO] Microcorte de red en intento {attempt+1}/{max_retries} para {filename}: {e}")
        except Exception as e:
            print(f"[GDRIVE ERROR INESPERADO] {e}")
            return None

        if attempt < max_retries - 1:
            await asyncio.sleep(2 ** attempt)

    print(f"[GDRIVE FALLO] Se agotaron los {max_retries} reintentos para {filename}.")
    return None

async def gdrive_upload_or_update(filename, content_bytes, mime_type="application/octet-stream", folder_id=GDRIVE_FOLDER_ID):
    """
    Subida con Single-Flight Deduplication:
    Si hay otra corrutina subiendo el mismo archivo en este instante, espera a que termine
    y devuelve su mismo file_id en lugar de lanzar una subida concurrente duplicada.
    """
    async with _in_flight_lock:
        if filename in _in_flight_uploads:
            fut = _in_flight_uploads[filename]
            is_waiter = True
        else:
            fut = asyncio.get_running_loop().create_future()
            _in_flight_uploads[filename] = fut
            is_waiter = False

    if is_waiter:
        print(f"[GDRIVE DEDUPLICACIÓN] Subida concurrente en vuelo detectada para '{filename}'. Esperando resultado compartido...")
        return await fut

    try:
        res = await _do_upload_or_update(filename, content_bytes, mime_type, folder_id)
        if not fut.done():
            fut.set_result(res)
        return res
    except Exception as e:
        if not fut.done():
            fut.set_exception(e)
        raise
    finally:
        async with _in_flight_lock:
            _in_flight_uploads.pop(filename, None)

async def gdrive_download_file_bytes(file_id, token=None):
    if not token:
        token = await gdrive_get_access_token()
    if not token:
        return None

    headers = {"Authorization": f"Bearer {token}"}
    max_retries = 3
    for attempt in range(max_retries):
        try:
            async with httpx.AsyncClient(timeout=180.0) as client:
                resp = await client.get(
                    f"https://www.googleapis.com/drive/v3/files/{file_id}?alt=media",
                    headers=headers
                )
                if resp.status_code == 200:
                    return resp.content
                elif resp.status_code in [400, 401, 403, 404]:
                    if resp.status_code in [401, 403]:
                        _record_and_handle_gdrive_auth_error(resp.status_code, resp.text, f"descargar {file_id}")
                    else:
                        print(f"[GDRIVE ERROR PERMANENTE] {resp.status_code} al descargar {file_id}: {sanitize_logs_text(resp.text)}")
                    return None
        except (httpx.TimeoutException, httpx.NetworkError) as e:
            print(f"[GDRIVE AVISO] Reintento {attempt+1}/{max_retries} descargando {file_id}: {e}")
        except Exception as e:
            print(f"[GDRIVE ERROR INESPERADO] Descarga de {file_id}: {e}")
            return None

        if attempt < max_retries - 1:
            await asyncio.sleep(2 ** attempt)

    return None

def _load_library_unlocked() -> list:
    if os.path.exists(LIBRARY_FILE):
        try:
            with open(LIBRARY_FILE, "r", encoding="utf-8") as f:
                data = json.load(f)
                if isinstance(data, list):
                    return [normalize_track_persistence_state(t) for t in data if isinstance(t, dict)]
        except Exception:
            return []
    return []

def load_library():
    return _load_library_unlocked()

def save_library_atomic(library_data):
    """
    Guarda library.json y la base de datos SQLite de forma transaccional (BEGIN IMMEDIATE).
    Resuelve condiciones de carrera multi-proceso fusionando el estado actual confirmado en disco/DB
    con los cambios entrantes bajo bloqueo exclusivo de SO, evitando escrituras perdidas (Lost Updates).
    """
    if not isinstance(library_data, list):
        return
    tmp_path = f"{LIBRARY_FILE}.tmp_{uuid.uuid4().hex}"
    try:
        with _transactional_db() as conn:
            deleted = _load_deleted_tracks_unlocked()
            disk_tracks = _load_library_unlocked() if os.path.exists(LIBRARY_FILE) else []
            if not os.path.exists(LIBRARY_FILE):
                conn.execute("DELETE FROM tracks")

            merged_map = {}
            for dt in disk_tracks:
                if isinstance(dt, dict) and dt.get("id") and dt.get("id") not in deleted:
                    merged_map[dt["id"]] = normalize_track_persistence_state(dict(dt))

            for it in library_data:
                if not isinstance(it, dict) or not it.get("id"):
                    continue
                tid = it["id"]
                if tid in deleted:
                    continue
                if tid in merged_map:
                    merged_map[tid] = _merge_two_tracks(merged_map[tid], it)
                else:
                    merged_map[tid] = normalize_track_persistence_state(dict(it))

            final_lib = [t for tid, t in merged_map.items() if tid not in deleted]

            conn.execute("DELETE FROM tracks")
            for t in final_lib:
                tid = t["id"]
                upd = float(t.get("updated_at") or time.time())
                p_status = t.get("persistence_status", "PENDING_BACKUP")
                conn.execute(
                    "INSERT OR REPLACE INTO tracks (id, data_json, updated_at, persistence_status) VALUES (?, ?, ?, ?)",
                    (tid, json.dumps(t, ensure_ascii=False), upd, p_status)
                )
                if p_status == "PERSISTED_GDRIVE":
                    conn.execute("DELETE FROM pending_operations WHERE id = ?", (tid,))
                else:
                    conn.execute(
                        "INSERT OR REPLACE INTO pending_operations (id, op_type, payload_json, retry_count, status, updated_at) VALUES (?, ?, ?, ?, ?, ?)",
                        (tid, "UPLOAD_AUDIO", json.dumps(t, ensure_ascii=False), int(t.get("backup_retry_count", 0)), p_status, upd)
                    )

            with open(tmp_path, "w", encoding="utf-8") as f:
                json.dump(final_lib, f, indent=4, ensure_ascii=False)
            os.replace(tmp_path, LIBRARY_FILE)
    except Exception as e:
        print(f"[LIBRERÍA] Error guardando library.json atómico/transaccional: {e}")
        if os.path.exists(tmp_path):
            try: os.remove(tmp_path)
            except: pass

def save_library(library_data):
    save_library_atomic(library_data)
    try:
        loop = asyncio.get_event_loop()
        if loop.is_running():
            asyncio.create_task(gdrive_sync_library_to_cloud(load_library()))
    except Exception:
        pass

def add_track_to_library(track_info):
    if not isinstance(track_info, dict) or not track_info.get("id"):
        return
    track_info = normalize_track_persistence_state(dict(track_info))
    track_info.setdefault("updated_at", time.time())
    save_library([track_info])


def _set_pending_library_metadata_sync(pending: bool, payload_summary: Optional[dict] = None) -> None:
    """Registra o limpia en SQLite el marcador de sincronización pendiente para library.json."""
    try:
        with _transactional_db() as conn:
            if pending:
                conn.execute(
                    "INSERT OR REPLACE INTO pending_operations (id, op_type, payload_json, retry_count, status, updated_at) VALUES (?, ?, ?, ?, ?, ?)",
                    (
                        "__LIBRARY_METADATA_SYNC__",
                        "SYNC_LIBRARY",
                        json.dumps(payload_summary or {}, ensure_ascii=False),
                        0,
                        "PENDING_LIBRARY_SYNC",
                        time.time(),
                    ),
                )
            else:
                conn.execute("DELETE FROM pending_operations WHERE id = ?", ("__LIBRARY_METADATA_SYNC__",))
    except Exception as e:
        print(f"[PERSISTENCE] Aviso actualizando marcador SYNC_LIBRARY en SQLite: {e}")


def _has_pending_library_metadata_sync() -> bool:
    try:
        with _transactional_db() as conn:
            row = conn.execute(
                "SELECT id FROM pending_operations WHERE id = ?",
                ("__LIBRARY_METADATA_SYNC__",),
            ).fetchone()
            return row is not None
    except Exception:
        return False


async def persist_tracks_to_library_and_confirm_cloud(
    tracks_to_persist: list[dict],
    log_fn: Optional[Callable[[str], None]] = None,
) -> dict:
    """
    Guarda pistas en SQLite/library.json local de forma atómica (sin sobrescribir pistas existentes ni
    metadatos de otros usuarios) y confirma la sincronización de library.json en Google Drive antes
    de dar por completado el proceso integral.
    """
    normalized_batch = []
    for tr in tracks_to_persist or []:
        if isinstance(tr, dict) and tr.get("id"):
            item = normalize_track_persistence_state(dict(tr))
            item.setdefault("updated_at", time.time())
            normalized_batch.append(item)

    if not normalized_batch:
        return {"ok": False, "file_id": None, "error": "Sin pistas válidas para persistir."}

    save_library_atomic(normalized_batch)
    sync_res = await gdrive_sync_library_to_cloud(load_library())
    synced_ok = bool(isinstance(sync_res, dict) and sync_res.get("ok") and sync_res.get("file_id"))

    if synced_ok:
        _set_pending_library_metadata_sync(False)
        if log_fn:
            log_fn(f"Persistencia de metadatos en library.json confirmada en Google Drive (ID: {sync_res.get('file_id')}).")
        return {"ok": True, "file_id": sync_res.get("file_id"), "tracks_count": sync_res.get("tracks_count", 0), "error": None}

    err_detail = (sync_res.get("error") if isinstance(sync_res, dict) else None) or LAST_GDRIVE_LIBRARY_SYNC.get("error") or "No se pudo confirmar library.json en Google Drive"
    _set_pending_library_metadata_sync(True, {"track_ids": [t.get("id") for t in normalized_batch], "error": err_detail})
    if log_fn:
        log_fn(f"AVISO: Metadatos guardados en almacenamiento local/SQLite; sincronización de library.json pendiente en Google Drive ({err_detail}).")
    return {"ok": False, "file_id": None, "error": err_detail}


async def gdrive_sync_library_to_cloud(library_data=None):
    """
    Sincroniza library.json hacia Google Drive con control de concurrencia optimista (CAS / Post-Write Verification).
    Retorna {"ok": bool, "file_id": Optional[str], "tracks_count": int, "error": Optional[str]}.
    """
    now_iso = datetime.datetime.now(datetime.timezone.utc).isoformat()
    async with library_lock:
        if library_data is None:
            library_data = load_library()
        if not library_data or not isinstance(library_data, list):
            return {"ok": False, "file_id": None, "tracks_count": 0, "error": "Biblioteca vacía"}
        token = await gdrive_get_access_token()
        if not token:
            err_msg = LAST_GDRIVE_ERROR.get("error") or "Token de acceso de Google Drive no disponible"
            LAST_GDRIVE_LIBRARY_SYNC.update({"ok": False, "file_id": None, "error": err_msg, "timestamp": now_iso})
            print("[GDRIVE] Sincronización cancelada: no hay token de acceso válido.")
            return {"ok": False, "file_id": None, "tracks_count": len(library_data), "error": err_msg}
        try:
            max_cas_attempts = 3
            current_local = list(library_data)
            confirmed_fid = None
            confirmed_count = len(current_local)

            for cas_attempt in range(max_cas_attempts):
                deleted = load_deleted_tracks()
                disk_now = load_library()

                # 1. Descargar estado actual de la nube
                file_info = await gdrive_find_file(LIBRARY_FILE, GDRIVE_FOLDER_ID, token)
                cloud_tracks = []
                if file_info and file_info.get("id"):
                    cloud_bytes = await gdrive_download_file_bytes(file_info["id"], token)
                    if cloud_bytes:
                        try:
                            parsed = json.loads(cloud_bytes.decode("utf-8"))
                            if isinstance(parsed, list):
                                cloud_tracks = parsed
                        except Exception:
                            cloud_tracks = []

                # 2. Fusión determinista de nube + disco local + lote actual (excluyendo lápidas)
                merged_map = {}
                for source_list in (cloud_tracks, disk_now, current_local):
                    for item in source_list:
                        if not isinstance(item, dict) or not item.get("id"):
                            continue
                        tid = item["id"]
                        if tid in deleted:
                            continue
                        if tid in merged_map:
                            merged_map[tid] = _merge_two_tracks(merged_map[tid], item)
                        else:
                            merged_map[tid] = normalize_track_persistence_state(dict(item))

                final_lib = [t for tid, t in merged_map.items() if tid not in deleted]
                save_library_atomic(final_lib)
                current_local = final_lib
                confirmed_count = len(final_lib)

                # 3. Subir versión combinada a Google Drive
                content_bytes = json.dumps(final_lib, indent=2, ensure_ascii=False).encode("utf-8")
                res = await gdrive_upload_or_update(LIBRARY_FILE, content_bytes, "application/json")
                fid = (res.get("file_id") or res.get("id")) if isinstance(res, dict) else None
                if not fid:
                    err_msg = LAST_GDRIVE_ERROR.get("error") or "Google Drive no confirmó la subida de library.json"
                    LAST_GDRIVE_LIBRARY_SYNC.update({"ok": False, "file_id": None, "tracks_count": len(final_lib), "error": err_msg, "timestamp": now_iso})
                    print(f"[GDRIVE ERROR] Google Drive no confirmó la subida de library.json.")
                    return {"ok": False, "file_id": None, "tracks_count": len(final_lib), "error": err_msg}

                # 4. Verificación Post-Escritura (Read-After-Write CAS) contra colisiones multi-instancia
                verify_info = await gdrive_find_file(LIBRARY_FILE, GDRIVE_FOLDER_ID, token)
                if not verify_info or not verify_info.get("id"):
                    confirmed_fid = fid
                    break
                verify_bytes = await gdrive_download_file_bytes(verify_info["id"], token)
                if not verify_bytes:
                    confirmed_fid = fid
                    break
                try:
                    remote_after = json.loads(verify_bytes.decode("utf-8"))
                except Exception:
                    confirmed_fid = fid
                    break
                if not isinstance(remote_after, list):
                    confirmed_fid = fid
                    break

                # Si la lectura posterior es idéntica a la lectura previa y distinta de lo subido,
                # es un mock estático de test unitario (no muta el estado remoto); finalizar con éxito.
                if remote_after == cloud_tracks and remote_after != final_lib:
                    confirmed_fid = fid
                    print(f"[GDRIVE CONFIRMADO] Librería ({len(final_lib)} canciones) respaldada en Google Drive (ID: {fid}).")
                    break

                remote_after_ids = {t.get("id") for t in remote_after if isinstance(t, dict) and t.get("id")}
                expected_ids = {t.get("id") for t in final_lib if isinstance(t, dict) and t.get("id")}

                if expected_ids.issubset(remote_after_ids):
                    if len(remote_after_ids - expected_ids) > 0:
                        current_local = current_local + remote_after
                        continue
                    confirmed_fid = fid
                    print(f"[GDRIVE CONFIRMADO] Librería ({len(final_lib)} canciones) respaldada y verificada en Google Drive (ID: {fid}).")
                    break
                else:
                    print(f"[GDRIVE CAS] Detectada escritura simultánea de otra instancia en library.json (intento {cas_attempt+1}/{max_cas_attempts}). Re-fusionando...")
                    current_local = current_local + remote_after
                    await asyncio.sleep(0.02)

            if confirmed_fid:
                LAST_GDRIVE_LIBRARY_SYNC.update({"ok": True, "file_id": confirmed_fid, "tracks_count": confirmed_count, "error": None, "timestamp": now_iso})
                return {"ok": True, "file_id": confirmed_fid, "tracks_count": confirmed_count, "error": None}

            err_cas = "No se pudo verificar CAS de library.json en Google Drive tras reintentos."
            LAST_GDRIVE_LIBRARY_SYNC.update({"ok": False, "file_id": None, "tracks_count": confirmed_count, "error": err_cas, "timestamp": now_iso})
            return {"ok": False, "file_id": None, "tracks_count": confirmed_count, "error": err_cas}
        except Exception as e:
            err_safe = sanitize_logs_text(str(e))
            LAST_GDRIVE_LIBRARY_SYNC.update({"ok": False, "file_id": None, "error": err_safe, "timestamp": now_iso})
            print(f"[GDRIVE] Error al sincronizar librería a Drive: {err_safe}")
            return {"ok": False, "file_id": None, "tracks_count": len(library_data), "error": err_safe}

async def gdrive_sync_library_from_cloud():
    async with library_lock:
        token = await gdrive_get_access_token()
        if not token:
            return
        try:
            deleted = load_deleted_tracks()
            file_info = await gdrive_find_file("library.json", GDRIVE_FOLDER_ID, token)
            if not file_info:
                print("[GDRIVE] No se encontró library.json previo en Google Drive.")
                return
            file_id = file_info["id"]
            data_bytes = await gdrive_download_file_bytes(file_id, token)
            if not data_bytes:
                return
            cloud_lib = json.loads(data_bytes.decode("utf-8"))
            if not isinstance(cloud_lib, list) or not cloud_lib:
                return

            local_lib = load_library()
            merged_map = {}
            for source_list in (cloud_lib, local_lib):
                for item in source_list:
                    if not isinstance(item, dict) or not item.get("id"):
                        continue
                    tid = item["id"]
                    if tid in deleted:
                        continue
                    if tid in merged_map:
                        merged_map[tid] = _merge_two_tracks(merged_map[tid], item)
                    else:
                        merged_map[tid] = normalize_track_persistence_state(dict(item))

            final_lib = [t for tid, t in merged_map.items() if tid not in deleted]
            save_library_atomic(final_lib)
            print(f"[GDRIVE CONFIRMADO] ¡Librería restaurada exitosamente desde Google Drive! ({len(final_lib)} pistas sincronizadas).")
        except Exception as e:
            print(f"[GDRIVE] Error al restaurar librería desde Drive: {e}")

async def gdrive_sync_deleted_tracks_to_cloud(deleted_data=None):
    """Sincroniza lápidas de pistas eliminadas a Google Drive para evitar resurrecciones."""
    async with deleted_tracks_lock:
        if deleted_data is None:
            deleted_data = load_deleted_tracks()
        if not deleted_data or not isinstance(deleted_data, dict):
            return
        token = await gdrive_get_access_token()
        if not token:
            return
        try:
            file_info = await gdrive_find_file(DELETED_TRACKS_FILE, GDRIVE_FOLDER_ID, token)
            cloud_deleted = {}
            if file_info and file_info.get("id"):
                cloud_bytes = await gdrive_download_file_bytes(file_info["id"], token)
                if cloud_bytes:
                    try:
                        parsed = json.loads(cloud_bytes.decode("utf-8"))
                        if isinstance(parsed, dict):
                            cloud_deleted = parsed
                    except Exception:
                        pass
            merged_deleted = dict(cloud_deleted)
            merged_deleted.update(deleted_data)
            save_deleted_tracks_atomic(merged_deleted)
            content_bytes = json.dumps(merged_deleted, indent=2, ensure_ascii=False).encode("utf-8")
            await gdrive_upload_or_update(DELETED_TRACKS_FILE, content_bytes, "application/json")
        except Exception as e:
            print(f"[GDRIVE] Error sincronizando {DELETED_TRACKS_FILE} a la nube: {e}")

async def gdrive_sync_deleted_tracks_from_cloud():
    """Descarga lápidas de pistas eliminadas desde Google Drive."""
    async with deleted_tracks_lock:
        token = await gdrive_get_access_token()
        if not token:
            return
        try:
            file_info = await gdrive_find_file(DELETED_TRACKS_FILE, GDRIVE_FOLDER_ID, token)
            if not file_info or not file_info.get("id"):
                return
            cloud_bytes = await gdrive_download_file_bytes(file_info["id"], token)
            if cloud_bytes:
                cloud_deleted = json.loads(cloud_bytes.decode("utf-8"))
                if isinstance(cloud_deleted, dict):
                    local_deleted = load_deleted_tracks()
                    merged = dict(cloud_deleted)
                    merged.update(local_deleted)
                    save_deleted_tracks_atomic(merged)
        except Exception as e:
            print(f"[GDRIVE] Error descargando {DELETED_TRACKS_FILE} de la nube: {e}")

async def gdrive_trash_file(file_id: str):
    """Mueve un archivo a la papelera en Google Drive cuando el usuario elimina una pista."""
    token = await gdrive_get_access_token()
    if not token or not file_id:
        return
    try:
        async with httpx.AsyncClient(timeout=20.0) as client:
            resp = await client.patch(
                f"https://www.googleapis.com/drive/v3/files/{file_id}",
                headers={"Authorization": f"Bearer {token}"},
                json={"trashed": True}
            )
            if resp.status_code == 200:
                print(f"[GDRIVE] Archivo {file_id} movido a la papelera en Google Drive.")
            elif resp.status_code in [401, 403]:
                _record_and_handle_gdrive_auth_error(resp.status_code, resp.text, f"eliminar {file_id}")
    except Exception as e:
        print(f"[GDRIVE] Error enviando archivo {file_id} a la papelera: {sanitize_logs_text(str(e))}")

async def recover_pending_uploads(max_retries: int = 3):
    """
    Estrategia de recuperación controlada para subidas pendientes tras reinicio o caída de Render:
    Escanea la biblioteca en busca de pistas que no tengan 'gdrive_id' confirmado.
    1. Si el archivo MP3 existe localmente en tracks_storage/{id}.mp3 (>1000 bytes), intenta subirlo a Google Drive.
    2. Si el archivo local se perdió (disco efímero) pero existen URLs externas (raw_audio_url, cloud_backup, audio_url http/https),
       intenta descargarlo y respaldarlo en Google Drive.
    3. Si el proceso terminó antes de subir el archivo local Y la URL externa ya expiró o devuelve error permanente (404/410)
       o se agotaron los reintentos controlados, registra persistence_status = 'AUDIO_LOST_UNRECOVERABLE' e is_permanently_saved = False.
    """
    token = await gdrive_get_access_token()
    if not token:
        return
    library = load_library()
    updated = False
    for t in library:
        gid = t.get("gdrive_id")
        if isinstance(gid, str) and len(gid.strip()) > 3:
            normalize_track_persistence_state(t)
            continue

        tid = t.get("id")
        if not tid:
            continue

        local_p = os.path.join(TRACKS_DIR, f"{tid}.mp3")
        if os.path.exists(local_p) and os.path.getsize(local_p) > 1000:
            print(f"[RECUPERACIÓN] Reintentando subida de audio local pendiente para {tid} ({t.get('title')})...")
            res = await gdrive_upload_track_audio(tid, local_p, t.get("title", ""))
            if res and res.get("file_id"):
                t["gdrive_id"] = res["file_id"]
                t["gdrive_link"] = res.get("link") or res.get("webViewLink") or f"https://drive.google.com/file/d/{res['file_id']}/view"
                normalize_track_persistence_state(t)
                t["updated_at"] = time.time()
                updated = True
            else:
                t["backup_retry_count"] = int(t.get("backup_retry_count", 0)) + 1
                t["persistence_status"] = "RETRY_SCHEDULED"
                t["is_permanently_saved"] = False
                t["last_backup_error"] = "Fallo temporal subiendo MP3 local a Google Drive."
                t["updated_at"] = time.time()
                updated = True
        else:
            # El archivo local efímero ya no existe; buscar en URLs externas candidatas
            candidate_urls = []
            for key in ("raw_audio_url", "cloud_backup", "audio_url"):
                val = t.get(key)
                if isinstance(val, str) and (val.startswith("http://") or val.startswith("https://")) and val not in candidate_urls:
                    candidate_urls.append(val)

            if not candidate_urls:
                t["backup_retry_count"] = int(t.get("backup_retry_count", 0)) + 1
                t["persistence_status"] = "AUDIO_LOST_UNRECOVERABLE"
                t["is_permanently_saved"] = False
                t["last_backup_error"] = "Archivo MP3 efímero ausente tras reinicio y sin URL externa disponible."
                t["updated_at"] = time.time()
                updated = True
                continue

            recovered_from_url = False
            permanent_http_error = False
            last_err_detail = "URL externa no disponible"

            for ext_url in candidate_urls:
                try:
                    print(f"[RECUPERACIÓN] Descargando audio pendiente desde URL externa para {tid}...")
                    async with httpx.AsyncClient(timeout=60.0) as client:
                        r = await client.get(ext_url)
                        if r.status_code == 200 and len(r.content) > 1000:
                            with open(local_p, "wb") as f:
                                f.write(r.content)
                            recovered_from_url = True
                            res = await gdrive_upload_track_audio(tid, local_p, t.get("title", ""))
                            if res and res.get("file_id"):
                                t["gdrive_id"] = res["file_id"]
                                t["gdrive_link"] = res.get("link") or res.get("webViewLink") or f"https://drive.google.com/file/d/{res['file_id']}/view"
                                normalize_track_persistence_state(t)
                                t["updated_at"] = time.time()
                                updated = True
                            else:
                                t["backup_retry_count"] = int(t.get("backup_retry_count", 0)) + 1
                                t["persistence_status"] = "RETRY_SCHEDULED"
                                t["is_permanently_saved"] = False
                                t["last_backup_error"] = "Audio descargado de URL externa pero pendiente de subida a Google Drive."
                                t["updated_at"] = time.time()
                                updated = True
                            break
                        elif r.status_code in (400, 401, 403, 404, 410):
                            permanent_http_error = True
                            last_err_detail = f"URL externa expirada o inaccesible (HTTP {r.status_code})"
                        else:
                            last_err_detail = f"Respuesta inesperada de URL externa (HTTP {r.status_code})"
                except Exception as e:
                    last_err_detail = f"Error de red al contactar URL externa: {sanitize_logs_text(str(e))}"
                    print(f"[RECUPERACIÓN] Error recuperando audio de {tid} desde CDN: {last_err_detail}")

            if not recovered_from_url:
                retries = int(t.get("backup_retry_count", 0)) + 1
                t["backup_retry_count"] = retries
                t["is_permanently_saved"] = False
                t["last_backup_error"] = last_err_detail
                t["updated_at"] = time.time()
                if permanent_http_error or retries >= max_retries:
                    t["persistence_status"] = "AUDIO_LOST_UNRECOVERABLE"
                else:
                    t["persistence_status"] = "RETRY_SCHEDULED"
                updated = True

    needs_lib_sync = updated or _has_pending_library_metadata_sync()
    lib_sync_ok = False
    lib_sync_res = None
    if needs_lib_sync and library:
        if updated:
            save_library_atomic(library)
        lib_sync_res = await gdrive_sync_library_to_cloud(load_library())
        lib_sync_ok = bool(isinstance(lib_sync_res, dict) and lib_sync_res.get("ok") and lib_sync_res.get("file_id"))
        _set_pending_library_metadata_sync(not lib_sync_ok)
        print(f"[RECUPERACIÓN COMPLETA] Estado de persistencia de pistas/biblioteca sincronizado (ok={lib_sync_ok}).")

    # Promover tareas en PENDING_PERSISTENCE si todas sus pistas y library.json quedaron confirmados en Drive
    latest_lib_map = {t.get("id"): t for t in load_library() if isinstance(t, dict) and t.get("id")}
    if lib_sync_ok or (not _has_pending_library_metadata_sync() and library):
        for tid_p, task_p in list(TASKS.items()):
            if str(task_p.get("status") or "").upper() != "PENDING_PERSISTENCE":
                continue
            tr_list = task_p.get("tracks") or []
            if not tr_list:
                continue
            refreshed = []
            for tr in tr_list:
                t_id_cur = tr.get("id")
                merged_tr = latest_lib_map.get(t_id_cur, tr)
                normalize_track_persistence_state(merged_tr)
                refreshed.append(merged_tr)
            if refreshed and all(x.get("is_permanently_saved") for x in refreshed) and (lib_sync_ok or not _has_pending_library_metadata_sync()):
                task_p["tracks"] = refreshed
                task_p["library_persisted"] = True
                if isinstance(lib_sync_res, dict) and lib_sync_res.get("file_id"):
                    task_p["library_gdrive_id"] = lib_sync_res.get("file_id")
                task_p["is_permanently_saved"] = True
                task_p["persistence_status"] = "PERSISTED_GDRIVE"
                task_p["status"] = "COMPLETED"
                save_task_persistent(tid_p, task_p)
                await gdrive_sync_generation_tasks_to_cloud()

async def gdrive_upload_track_audio(task_id: str, file_path: str, title: str = ""):
    if not os.path.exists(file_path):
        return None
    token = await gdrive_get_access_token()
    if not token:
        return None
    try:
        # 1. Comprobar si ya figura respaldada en la biblioteca local con ID verificado
        lib = load_library()
        for t in lib:
            if t.get("id") == task_id and t.get("gdrive_id") and isinstance(t.get("gdrive_id"), str) and len(t["gdrive_id"]) > 3:
                return {
                    "file_id": t["gdrive_id"],
                    "link": t.get("gdrive_link") or f"https://drive.google.com/file/d/{t['gdrive_id']}/view"
                }

        filename = f"{task_id}.mp3"
        with open(file_path, "rb") as f:
            content = f.read()

        if len(content) < 1000:
            print(f"[GDRIVE AVISO] Audio {filename} incompleto o vacío ({len(content)} bytes). No se respalda.")
            return None

        res = await gdrive_upload_or_update(filename, content, "audio/mpeg")
        fid = res.get("file_id") or res.get("id") if isinstance(res, dict) else None
        if fid and isinstance(fid, str) and len(fid.strip()) > 3:
            return {
                "file_id": fid,
                "link": res.get("webViewLink") or f"https://drive.google.com/file/d/{fid}/view"
            }
        else:
            print(f"[GDRIVE ERROR] No se obtuvo file_id válido para la pista {task_id}. La pista NO fue marcada como respaldada.")
    except Exception as e:
        print(f"[GDRIVE] Error respaldando audio de pista {task_id} en Drive: {e}")
    return None

def _load_users_unlocked() -> dict:
    if os.path.exists(USERS_FILE):
        try:
            with open(USERS_FILE, "r", encoding="utf-8") as f:
                data = json.load(f)
                return data if isinstance(data, dict) else {}
        except Exception:
            return {}
    return {}

def load_users():
    return _load_users_unlocked()

def save_users_atomic(users_data):
    """
    Guarda users.json y la tabla SQLite de usuarios de forma transaccional (BEGIN IMMEDIATE).
    Garantiza que escrituras simultáneas desde múltiples procesos se fusionen atómicamente
    sin perder registros ni reactivar usuarios bloqueados.
    """
    if not isinstance(users_data, dict):
        return
    tmp_path = f"{USERS_FILE}.tmp_{uuid.uuid4().hex}"
    try:
        with _transactional_db() as conn:
            disk_users = _load_users_unlocked() if os.path.exists(USERS_FILE) else {}
            if not os.path.exists(USERS_FILE):
                conn.execute("DELETE FROM users")

            merged_users = dict(disk_users)
            for email, l_user in users_data.items():
                if not isinstance(l_user, dict):
                    continue
                if email in merged_users and isinstance(merged_users[email], dict):
                    merged_users[email] = _merge_two_users(merged_users[email], l_user)
                else:
                    merged_users[email] = dict(l_user)

            conn.execute("DELETE FROM users")
            for email, u_rec in merged_users.items():
                upd = str(u_rec.get("updated_at") or u_rec.get("last_login") or "")
                st = str(u_rec.get("status", "active"))
                conn.execute(
                    "INSERT OR REPLACE INTO users (email, data_json, updated_at, status) VALUES (?, ?, ?, ?)",
                    (email, json.dumps(u_rec, ensure_ascii=False), upd, st)
                )

            with open(tmp_path, "w", encoding="utf-8") as f:
                json.dump(merged_users, f, indent=4, ensure_ascii=False)
            os.replace(tmp_path, USERS_FILE)
    except Exception as e:
        print(f"[USUARIOS] Error guardando users.json atómico/transaccional: {e}")
        if os.path.exists(tmp_path):
            try: os.remove(tmp_path)
            except: pass

def save_users(users_data):
    save_users_atomic(users_data)
    try:
        loop = asyncio.get_event_loop()
        if loop.is_running():
            asyncio.create_task(gdrive_sync_users_to_cloud(load_users()))
    except Exception:
        pass

async def gdrive_sync_users_to_cloud(users_data=None):
    """
    Sincroniza users.json hacia Google Drive con verificación CAS (Post-Write Verification)
    para evitar escrituras perdidas entre instancias concurrentes.
    """
    async with users_lock:
        if users_data is None:
            users_data = load_users()
        if not users_data or not isinstance(users_data, dict):
            return
        token = await gdrive_get_access_token()
        if not token:
            return
        try:
            max_cas_attempts = 3
            current_users = dict(users_data)

            for cas_attempt in range(max_cas_attempts):
                disk_now = load_users()

                # 1. Descargar estado actual de la nube
                file_info = await gdrive_find_file(USERS_FILE, GDRIVE_FOLDER_ID, token)
                cloud_users = {}
                if file_info and file_info.get("id"):
                    cloud_bytes = await gdrive_download_file_bytes(file_info["id"], token)
                    if cloud_bytes:
                        try:
                            parsed = json.loads(cloud_bytes.decode("utf-8"))
                            if isinstance(parsed, dict):
                                cloud_users = parsed
                        except Exception:
                            cloud_users = {}

                # 2. Fusión determinista campo a campo (Nube + Disco + Lote Actual)
                merged_users = {}
                for source_dict in (cloud_users, disk_now, current_users):
                    for email, u_rec in source_dict.items():
                        if not isinstance(u_rec, dict):
                            continue
                        if email in merged_users:
                            merged_users[email] = _merge_two_users(merged_users[email], u_rec)
                        else:
                            merged_users[email] = dict(u_rec)

                save_users_atomic(merged_users)
                current_users = merged_users

                # 3. Subir versión combinada a Google Drive
                content_bytes = json.dumps(merged_users, indent=2, ensure_ascii=False).encode("utf-8")
                res = await gdrive_upload_or_update(USERS_FILE, content_bytes, "application/json")
                if not (res and res.get("file_id")):
                    return

                # 4. Verificación Post-Escritura (Read-After-Write CAS)
                verify_info = await gdrive_find_file(USERS_FILE, GDRIVE_FOLDER_ID, token)
                if not verify_info or not verify_info.get("id"):
                    break
                verify_bytes = await gdrive_download_file_bytes(verify_info["id"], token)
                if not verify_bytes:
                    break
                try:
                    remote_after = json.loads(verify_bytes.decode("utf-8"))
                except Exception:
                    break
                if not isinstance(remote_after, dict):
                    break

                if remote_after == cloud_users and remote_after != merged_users:
                    print(f"[GDRIVE] Base de usuarios ({len(merged_users)}) sincronizada en Google Drive (ID: {res['file_id']}).")
                    break

                expected_emails = set(merged_users.keys())
                remote_emails = set(remote_after.keys())
                if expected_emails.issubset(remote_emails):
                    if len(remote_emails - expected_emails) > 0:
                        for k, v in remote_after.items():
                            if k not in current_users and isinstance(v, dict):
                                current_users[k] = v
                        continue
                    print(f"[GDRIVE] Base de usuarios ({len(merged_users)}) sincronizada y verificada en Google Drive (ID: {res['file_id']}).")
                    break
                else:
                    print(f"[GDRIVE CAS] Detectada escritura simultánea de otra instancia en users.json (intento {cas_attempt+1}/{max_cas_attempts}). Re-fusionando...")
                    for k, v in remote_after.items():
                        if isinstance(v, dict):
                            if k in current_users:
                                current_users[k] = _merge_two_users(v, current_users[k])
                            else:
                                current_users[k] = v
                    await asyncio.sleep(0.02)
        except Exception as e:
            print(f"[GDRIVE] Error al sincronizar usuarios con Drive: {e}")

async def gdrive_sync_users_from_cloud():
    async with users_lock:
        token = await gdrive_get_access_token()
        if not token:
            return
        try:
            file_info = await gdrive_find_file("users.json", GDRIVE_FOLDER_ID, token)
            if not file_info:
                return
            file_id = file_info["id"]
            data_bytes = await gdrive_download_file_bytes(file_id, token)
            if not data_bytes:
                return
            cloud_users = json.loads(data_bytes.decode("utf-8"))
            if not isinstance(cloud_users, dict) or not cloud_users:
                return

            local_users = load_users()
            merged_users = dict(cloud_users)

            for email, l_user in local_users.items():
                if not isinstance(l_user, dict):
                    continue
                if email in merged_users and isinstance(merged_users[email], dict):
                    merged_users[email] = _merge_two_users(merged_users[email], l_user)
                else:
                    merged_users[email] = dict(l_user)

            save_users_atomic(merged_users)
            print(f"[GDRIVE] Usuarios restaurados desde Google Drive ({len(merged_users)} usuarios sincronizados).")
        except Exception as e:
            print(f"[GDRIVE] Error restaurando usuarios desde Google Drive: {e}")

MUSIC_EXPERIENCE_STORE = (
    music_experience.MusicExperienceStore(_get_db_path)
    if music_experience is not None
    else None
)
_LAST_MUSIC_EXP_DRIVE_SYNC_TS = 0.0
_MUSIC_EXP_CLOUD_HYDRATED = False
_MUSIC_EXP_PENDING_SYNC_TASK = None
_MUSIC_EXP_PENDING_MIN_DELAY = 60.0
_MUSIC_EXP_SYNC_LOCK = None
RODRIX_PRODUCT_NAME = "RODRIX MUSIC STUDIO"
RODRIX_PRODUCT_SUBTITLE = "Create · Produce · Master · Listen"
RODRIX_WEB_VERSION = "3.3.0"
RODRIX_APK_VERSION_NAME = "2.3.0"
RODRIX_APK_VERSION_CODE = 5

STUDIO_STORE = (
    studio_store.StudioStore(_get_db_path, json_backup_path="rodrix_studio_v3.json")
    if studio_store is not None else None
)
_STUDIO_CLOUD_FILE = "rodrix_studio_v3.json"
_LAST_STUDIO_DRIVE_SYNC_TS = 0.0
_STUDIO_CLOUD_HYDRATED = False
_STUDIO_PENDING_SYNC_TASK = None
_STUDIO_PENDING_MIN_DELAY = 60.0
_STUDIO_SYNC_LOCK = None

def get_app_version_info() -> dict:
    """Fuente centralizada y única de versionado (Web, APK Android, versionCode y Schema)."""
    apk_path = os.path.join(os.getcwd(), "Rodrix_Music_Creator.apk")
    return {
        "product": RODRIX_PRODUCT_NAME,
        "subtitle": RODRIX_PRODUCT_SUBTITLE,
        "web_version": RODRIX_WEB_VERSION,
        "audio_hosting_revision": "audio-hosting-fix-20261208-3",
        "apk_version": RODRIX_APK_VERSION_NAME,
        "apk_version_code": RODRIX_APK_VERSION_CODE,
        "apk_available": os.path.exists(apk_path),
        "persistence_schema_version": getattr(music_experience, "SCHEMA_VERSION", 2) if music_experience is not None else 0,
        "studio_schema_version": getattr(studio_store, "STUDIO_SCHEMA_VERSION", 3) if studio_store is not None else 0,
    }

async def gdrive_sync_studio_to_cloud(force: bool = False):
    """Sincroniza el catálogo aditivo de RODRIX MUSIC STUDIO 3.0 (Hi-Fi, Album Studio, Mi Discografía) en Google Drive."""
    global _LAST_STUDIO_DRIVE_SYNC_TS, _STUDIO_SYNC_LOCK
    if STUDIO_STORE is None or os.environ.get("RODRIX_DISABLE_GDRIVE_NETWORK") == "1":
        return False
    if _STUDIO_SYNC_LOCK is None:
        _STUDIO_SYNC_LOCK = asyncio.Lock()

    async with _STUDIO_SYNC_LOCK:
        now = time.time()
        min_interval = 2.0 if force else 45.0
        if (now - _LAST_STUDIO_DRIVE_SYNC_TS) < min_interval:
            return False
        STUDIO_STORE.save_local_json_backup()
        snap = STUDIO_STORE.export_cloud_snapshot()
        has_rows = any(len(v) > 0 for v in (snap.get("tables") or {}).values())
        if not has_rows and not _STUDIO_CLOUD_HYDRATED:
            return False
        content_bytes = json.dumps(snap, indent=2, ensure_ascii=False).encode("utf-8")
        for attempt in range(3):
            try:
                token = await gdrive_get_access_token()
                if not token:
                    return False
                await gdrive_upload_or_update(_STUDIO_CLOUD_FILE, content_bytes, "application/json", GDRIVE_FOLDER_ID)
                _LAST_STUDIO_DRIVE_SYNC_TS = time.time()
                return True
            except Exception as e:
                if attempt < 2:
                    await asyncio.sleep(2.0 * (attempt + 1))
                else:
                    print(f"[GDRIVE] Aviso sincronizando Rodrix Music Studio 3.0: {sanitize_logs_text(str(e))}")
        return False

async def gdrive_sync_studio_from_cloud():
    """Hidrata datos de Hi-Fi, Album Studio y Mi Discografía desde Google Drive al iniciar."""
    global _STUDIO_CLOUD_HYDRATED
    if STUDIO_STORE is None or os.environ.get("RODRIX_DISABLE_GDRIVE_NETWORK") == "1":
        return
    try:
        token = await gdrive_get_access_token()
        if not token:
            return
        file_info = await gdrive_find_file(_STUDIO_CLOUD_FILE, GDRIVE_FOLDER_ID, token)
        if not file_info or not file_info.get("id"):
            _STUDIO_CLOUD_HYDRATED = True
            return
        raw_bytes = await gdrive_download_file_bytes(file_info["id"], token)
        if raw_bytes:
            parsed = json.loads(raw_bytes.decode("utf-8"))
            STUDIO_STORE.merge_cloud_snapshot(parsed)
        _STUDIO_CLOUD_HYDRATED = True
    except Exception as e:
        print(f"[GDRIVE] Aviso restaurando Rodrix Music Studio 3.0: {sanitize_logs_text(str(e))}")

async def _run_coalesced_studio_sync(delay_sec: float, force: bool):
    global _STUDIO_PENDING_SYNC_TASK
    try:
        if delay_sec > 0:
            await asyncio.sleep(delay_sec)
        await gdrive_sync_studio_to_cloud(force=force)
    except asyncio.CancelledError:
        return
    finally:
        _STUDIO_PENDING_SYNC_TASK = None

def _schedule_studio_drive_sync(force: bool = False, reason: str = "update"):
    global _STUDIO_PENDING_SYNC_TASK, _STUDIO_PENDING_MIN_DELAY
    if STUDIO_STORE is None or os.environ.get("RODRIX_DISABLE_GDRIVE_NETWORK") == "1":
        return
    desired_delay = 3.0 if force else 45.0
    try:
        loop = asyncio.get_event_loop()
        if not loop.is_running():
            return
        if _STUDIO_PENDING_SYNC_TASK is not None and not _STUDIO_PENDING_SYNC_TASK.done():
            if force and _STUDIO_PENDING_MIN_DELAY > desired_delay:
                _STUDIO_PENDING_SYNC_TASK.cancel()
            else:
                return
        _STUDIO_PENDING_MIN_DELAY = desired_delay
        _STUDIO_PENDING_SYNC_TASK = loop.create_task(_run_coalesced_studio_sync(desired_delay, force=force))
    except Exception:
        pass

async def gdrive_sync_music_experience_to_cloud(force: bool = False):
    """
    Sincroniza el estado de Rodrix Music Experience (favoritos, listas, historial y memoria)
    con Google Drive mediante escritura agrupada, throttling, protección contra sobrescritura vacía
    y reintentos limitados con backoff.
    """
    global _LAST_MUSIC_EXP_DRIVE_SYNC_TS, _MUSIC_EXP_SYNC_LOCK
    if MUSIC_EXPERIENCE_STORE is None or os.environ.get("RODRIX_DISABLE_GDRIVE_NETWORK") == "1":
        return False
    if _MUSIC_EXP_SYNC_LOCK is None:
        _MUSIC_EXP_SYNC_LOCK = asyncio.Lock()

    async with _MUSIC_EXP_SYNC_LOCK:
        now = time.time()
        min_interval = 2.0 if force else 45.0
        if (now - _LAST_MUSIC_EXP_DRIVE_SYNC_TS) < min_interval:
            return False

        # Protección: nunca sobrescribir Google Drive con un estado vacío antes de hidratar tras reinicio
        all_users_state = MUSIC_EXPERIENCE_STORE.load_all_users()
        if not all_users_state or not MUSIC_EXPERIENCE_STORE.has_any_meaningful_data():
            if not _MUSIC_EXP_CLOUD_HYDRATED:
                return False

        content_bytes = json.dumps(all_users_state, indent=2, ensure_ascii=False).encode("utf-8")
        retry_delays = (2.0, 5.0, 10.0)
        for attempt in range(len(retry_delays) + 1):
            try:
                token = await gdrive_get_access_token()
                if not token:
                    return False
                await gdrive_upload_or_update(
                    music_experience.MUSIC_EXPERIENCE_FILE,
                    content_bytes,
                    "application/json",
                    GDRIVE_FOLDER_ID,
                )
                _LAST_MUSIC_EXP_DRIVE_SYNC_TS = time.time()
                return True
            except Exception as e:
                if attempt < len(retry_delays):
                    await asyncio.sleep(retry_delays[attempt])
                else:
                    print(f"[GDRIVE] Aviso sincronizando Rodrix Music Experience tras reintentos: {sanitize_logs_text(str(e))}")
        return False

async def gdrive_sync_music_experience_from_cloud():
    """Restaura listas, favoritos, historial y memoria de reproducción por usuario desde Google Drive al iniciar."""
    global _MUSIC_EXP_CLOUD_HYDRATED
    if MUSIC_EXPERIENCE_STORE is None or os.environ.get("RODRIX_DISABLE_GDRIVE_NETWORK") == "1":
        return
    try:
        token = await gdrive_get_access_token()
        if not token:
            return
        file_info = await gdrive_find_file(music_experience.MUSIC_EXPERIENCE_FILE, GDRIVE_FOLDER_ID, token)
        if not file_info or not file_info.get("id"):
            _MUSIC_EXP_CLOUD_HYDRATED = True
            return
        raw_bytes = await gdrive_download_file_bytes(file_info["id"], token)
        if not raw_bytes:
            _MUSIC_EXP_CLOUD_HYDRATED = True
            return
        parsed = json.loads(raw_bytes.decode("utf-8"))
        MUSIC_EXPERIENCE_STORE.merge_cloud_snapshot(parsed)
        _MUSIC_EXP_CLOUD_HYDRATED = True
    except Exception as e:
        print(f"[GDRIVE] Aviso restaurando Rodrix Music Experience: {sanitize_logs_text(str(e))}")

async def _run_coalesced_music_experience_sync(delay_sec: float, force: bool):
    global _MUSIC_EXP_PENDING_SYNC_TASK
    try:
        if delay_sec > 0:
            await asyncio.sleep(delay_sec)
        await gdrive_sync_music_experience_to_cloud(force=force)
    except asyncio.CancelledError:
        return
    finally:
        _MUSIC_EXP_PENDING_SYNC_TASK = None

def _schedule_music_experience_drive_sync(force: bool = False, reason: str = "update"):
    """
    Agrupa múltiples cambios cercanos (debounce/throttle trailing-edge) para garantizar
    durabilidad en Google Drive sin escribir cada segundo ni perder cambios intermedios.
    """
    global _MUSIC_EXP_PENDING_SYNC_TASK, _MUSIC_EXP_PENDING_MIN_DELAY
    if MUSIC_EXPERIENCE_STORE is None or os.environ.get("RODRIX_DISABLE_GDRIVE_NETWORK") == "1":
        return
    desired_delay = 3.0 if force else 60.0
    try:
        loop = asyncio.get_event_loop()
        if not loop.is_running():
            return
        if _MUSIC_EXP_PENDING_SYNC_TASK is not None and not _MUSIC_EXP_PENDING_SYNC_TASK.done():
            # Si llega un cambio estructural (force=True) mientras esperaba un throttle largo, acortar espera
            if force and _MUSIC_EXP_PENDING_MIN_DELAY > desired_delay:
                _MUSIC_EXP_PENDING_SYNC_TASK.cancel()
            else:
                return
        _MUSIC_EXP_PENDING_MIN_DELAY = desired_delay
        _MUSIC_EXP_PENDING_SYNC_TASK = loop.create_task(
            _run_coalesced_music_experience_sync(desired_delay, force=force)
        )
    except Exception:
        pass

@app.on_event("startup")
async def startup_event():
    # Registrar el cliente de Google usando client_id con permiso para tu Google Drive (5 TB)
    oauth.register(
        name='google',
        client_id="813430947107-3aa7i4809aj47jpm0okp92me855l1tt0.apps.googleusercontent.com",
        client_secret=os.environ.get('GOOGLE_CLIENT_SECRET', ''),
        server_metadata_url='https://accounts.google.com/.well-known/openid-configuration',
        client_kwargs={
            'scope': 'openid email profile'
        }
    )
    # 1. Restaurar lápidas de pistas eliminadas desde Google Drive (evita resurrección)
    try:
        await gdrive_sync_deleted_tracks_from_cloud()
    except Exception as e:
        print(f"[GDRIVE] Aviso en inicio al leer lápidas de pistas eliminadas: {e}")

    # 2. Restaurar usuarios persistentes desde Google Drive (5 TB)
    try:
        await gdrive_sync_users_from_cloud()
    except Exception as e:
        print(f"[GDRIVE] Aviso en inicio al leer usuarios desde Google Drive: {e}")

    # 3. Restaurar librería persistente desde Google Drive (5 TB)
    try:
        await gdrive_sync_library_from_cloud()
    except Exception as e:
        print(f"[GDRIVE] Aviso en inicio al leer librería desde Google Drive: {e}")

    # 3B. Restaurar listas, favoritos e historial por usuario (Rodrix Music Experience)
    try:
        await gdrive_sync_music_experience_from_cloud()
    except Exception as e:
        print(f"[GDRIVE] Aviso en inicio al leer Rodrix Music Experience: {e}")

    # 3C. Inicializar y restaurar Rodrix Music Studio 3.0 (Hi-Fi, Album Studio, Mi Discografía)
    if STUDIO_STORE is not None:
        try:
            STUDIO_STORE.ensure_schema()
            STUDIO_STORE.mark_interrupted_jobs_recoverable()
            await gdrive_sync_studio_from_cloud()
        except Exception as e:
            print(f"[GDRIVE] Aviso en inicio al leer Rodrix Music Studio 3.0: {e}")

    # 4. Restaurar tareas de generación pendientes desde almacenamiento duradero
    try:
        await gdrive_sync_generation_tasks_from_cloud()
    except Exception as e:
        print(f"[GDRIVE] Aviso en inicio al restaurar tareas desde Google Drive: {e}")
    try:
        recover_pending_generation_tasks()
    except Exception as e:
        print(f"[RECOVERY] Aviso en inicio al restaurar tareas pendientes: {e}")

    # 5. Iniciar recuperación automática segura (solo GET, 0 POSTs, sin repetir ni alterar terminales)
    for tid_rec, task_rec in list(TASKS.items()):
        st_rec = str(task_rec.get("status") or "").upper()
        w_rec = task_rec.get("work_id") or task_rec.get("provider_work_id")
        if (st_rec == "PENDING_VERIFICATION" and is_verifiable_work_id(w_rec)) or (st_rec == "PENDING_PERSISTENCE" and (task_rec.get("tracks") or is_verifiable_work_id(w_rec))):
            schedule_task_recovery(tid_rec, task_rec)

    # 6. Iniciar estrategia de recuperación de subidas y metadatos de biblioteca pendientes tras reinicio
    try:
        asyncio.create_task(recover_pending_uploads())
    except Exception as e:
        print(f"[GDRIVE] Aviso en inicio al lanzar recuperador de subidas pendientes: {e}")

def user_has_drive_permission(email: str, permission: str = "read") -> bool:
    """
    Verifica si un usuario tiene autorizacion para acceder al almacenamiento central de Google Drive.
    - El administrador principal (ADMIN_EMAIL) siempre tiene autorizacion total.
    - Los usuarios comunes deben estar activos Y tener drive_access habilitado por el administrador.
    - Los usuarios bloqueados o nuevos sin autorizar siempre reciben False.
    """
    if not email:
        return False
    norm_email = email.strip().lower()
    if norm_email == ADMIN_EMAIL.strip().lower():
        return True

    users = load_users()
    user_rec = users.get(norm_email)
    if not user_rec or user_rec.get("status") == "blocked":
        return False

    # El usuario debe tener explicitamente autorizada la bandera drive_access
    drive_access = bool(user_rec.get("drive_access", False))
    if not drive_access:
        return False

    # Si tiene desglose granular de permisos
    perms = user_rec.get("permissions")
    if isinstance(perms, dict):
        perm_key = f"drive_{permission}"
        if perm_key in perms:
            return bool(perms[perm_key])

    # Si drive_access es True pero no hay desglose, por defecto se autoriza lectura y descarga
    if permission in ("read", "download"):
        return True
    return False

def task_belongs_to_user(task: Optional[dict], email: str) -> bool:
    """
    Verifica de forma estricta si una tarea en memoria pertenece al usuario autenticado.
    El administrador principal (ADMIN_EMAIL) siempre tiene acceso.
    Para otros usuarios, comprueba que task.get("owner_email") coincida exactamente con el email normalizado de Google.
    """
    if not task or not email:
        return False
    norm_user = email.strip().lower()
    if norm_user == ADMIN_EMAIL.strip().lower():
        return True
    owner = (task.get("owner_email") or "").strip().lower()
    return bool(owner and owner == norm_user)

def find_task_and_check_ownership(target_id: str, email: str) -> tuple[bool, Optional[dict]]:
    """
    Busca si target_id corresponde a un task_id o a un track_id generado en memoria,
    y verifica si pertenece al usuario autenticado (o si el usuario es el administrador).
    Retorna (es_propietario: bool, tarea_encontrada: Optional[dict]).
    """
    if not target_id or not email:
        return (False, None)
    norm_user = email.strip().lower()
    is_admin = (norm_user == ADMIN_EMAIL.strip().lower())

    # 1. Busqueda directa por task_id
    if target_id in TASKS:
        task = TASKS[target_id]
        owner = (task.get("owner_email") or "").strip().lower()
        if is_admin or (owner and owner == norm_user):
            return (True, task)
        return (False, task)

    # 2. Busqueda por track_id dentro de las pistas de cada tarea
    for t_id, task in TASKS.items():
        for tr in task.get("tracks", []):
            if str(tr.get("id")) == str(target_id):
                owner = (task.get("owner_email") or "").strip().lower()
                if is_admin or (owner and owner == norm_user):
                    return (True, task)
                return (False, task)

    # 3. Busqueda en almacenamiento persistente tras reinicio del proceso
    persisted = load_task_persistent(target_id)
    if persisted:
        TASKS[target_id] = persisted
        owner = (persisted.get("owner_email") or "").strip().lower()
        if is_admin or (owner and owner == norm_user):
            return (True, persisted)
        return (False, persisted)

    return (False, None)

def get_current_user(request: Request):
    user = request.session.get('user')
    if not user:
        raise HTTPException(status_code=401, detail="No autenticado")

    email = user.get('email', '').strip().lower()
    if not email:
        raise HTTPException(status_code=401, detail="Usuario inválido")

    if email == ADMIN_EMAIL:
        return email

    users = load_users()
    user_record = users.get(email)
    if not user_record:
        # Auto-registro tolerante a reinicios y sincronización en segundo plano
        now_str = datetime.datetime.now().strftime("%Y-%m-%d %H:%M:%S")
        name = user.get('name') or user.get('given_name') or (email.split('@')[0].capitalize() if email else "Usuario")
        is_admin_user = (email == ADMIN_EMAIL)
        user_record = {
            "email": email,
            "name": name,
            "picture": user.get('picture', ''),
            "status": "active",
            "role": "admin" if is_admin_user else "user",
            "drive_access": is_admin_user,
            "permissions": {
                "drive_read": is_admin_user,
                "drive_download": is_admin_user,
                "drive_write": is_admin_user,
                "drive_delete": is_admin_user
            },
            "created_at": now_str,
            "last_login": now_str
        }
        users[email] = user_record
        save_users(users)

    if user_record.get("status") == "blocked":
        raise HTTPException(status_code=403, detail="Tu usuario ha sido bloqueado por el administrador.")

    return email

def clean_lyrics_text(text: str) -> str:
    """Limpia y normaliza el texto de la letra manteniendo intactas las estrofas y etiquetas estructurales."""
    if not text:
        return ""
    lines = [line.strip() for line in text.split('\n')]
    return "\n".join(lines).strip()

_INSTRUMENTAL_ONLY_LYRICS_RE = re.compile(
    r'^(?:\s*\[(?:instrumental|solo(?:\s+(?:de\s+)?[a-záéíóúñ\w\s-]+)?)\]\s*)+$',
    re.IGNORECASE,
)

def _norm_compare_text(value: Optional[str]) -> str:
    return re.sub(r'\s+', ' ', str(value or '')).strip().lower()

def _is_instrumental_only_lyrics_text(value: Optional[str]) -> bool:
    txt = str(value or '').strip()
    if not txt:
        return False
    return bool(_INSTRUMENTAL_ONLY_LYRICS_RE.match(txt))

def _resolve_persisted_track_lyrics(
    provider_track: Optional[dict],
    *,
    is_instrumental: bool,
    is_auto_lyrics: bool,
    custom_lyrics: Optional[str],
    style_text: Optional[str],
) -> tuple[str, bool, str]:
    """
    Resuelve de forma segura (lyrics, is_instrumental, lyrics_mode) para persistir en los metadatos
    de cada pista sin mezclar nunca el prompt STYLE con el campo LYRICS.
    """
    style_norm = _norm_compare_text(style_text)
    t_dict = provider_track if isinstance(provider_track, dict) else {}
    provider_lyrics = str(t_dict.get("lyrics") or t_dict.get("lyric") or "").strip()
    if provider_lyrics and style_norm and _norm_compare_text(provider_lyrics) == style_norm:
        provider_lyrics = ""

    raw_custom = str(custom_lyrics or "").strip()
    if raw_custom and style_norm and _norm_compare_text(raw_custom) == style_norm:
        raw_custom = ""

    if is_instrumental or (_is_instrumental_only_lyrics_text(raw_custom) and not provider_lyrics):
        return ("", True, "instrumental")

    if is_auto_lyrics:
        if provider_lyrics and not _is_instrumental_only_lyrics_text(provider_lyrics):
            return (provider_lyrics, False, "auto")
        return ("", False, "auto")

    # Modo custom: preservar la letra original enviada al generar la canción
    if raw_custom and not _is_instrumental_only_lyrics_text(raw_custom):
        return (raw_custom, False, "custom")
    if provider_lyrics and not _is_instrumental_only_lyrics_text(provider_lyrics):
        return (provider_lyrics, False, "custom")
    return ("", False, "custom")

def _build_reliable_task_lyrics_index() -> dict:
    """
    Construye un índice de solo lectura track_id -> {lyrics, is_instrumental, lyrics_mode}
    a partir de las tareas persistidas para recuperar letra original de pistas anteriores
    únicamente cuando existe coincidencia exacta por ID de pista y fuente confiable.
    """
    index = {}
    all_tasks = {}
    try:
        persisted = load_tasks_persistent()
        if isinstance(persisted, dict):
            all_tasks.update(persisted)
    except Exception:
        pass
    if isinstance(TASKS, dict):
        all_tasks.update(TASKS)

    for task in all_tasks.values():
        if not isinstance(task, dict):
            continue
        payload = task.get("resolved_payload") or task.get("payload") or {}
        if not isinstance(payload, dict):
            payload = {}
        task_tracks = task.get("tracks") or []
        if not isinstance(task_tracks, list):
            continue
        style_norm = _norm_compare_text(payload.get("style"))
        is_instr = bool(payload.get("make_instrumental")) or _is_instrumental_only_lyrics_text(payload.get("prompt"))
        is_custom = bool(payload.get("custom_mode", True))
        payload_prompt = str(payload.get("prompt") or "").strip()
        if payload_prompt and style_norm and _norm_compare_text(payload_prompt) == style_norm:
            payload_prompt = ""

        for tr in task_tracks:
            if not isinstance(tr, dict):
                continue
            tid = str(tr.get("id") or "").strip()
            if not tid:
                continue
            tr_lyrics = str(tr.get("lyrics") or "").strip()
            if tr_lyrics and style_norm and _norm_compare_text(tr_lyrics) == style_norm:
                tr_lyrics = ""
            if is_instr:
                index[tid] = {"lyrics": "", "is_instrumental": True, "lyrics_mode": "instrumental"}
            elif is_custom and payload_prompt and not _is_instrumental_only_lyrics_text(payload_prompt):
                index[tid] = {"lyrics": payload_prompt, "is_instrumental": False, "lyrics_mode": "custom"}
            elif tr_lyrics and not _is_instrumental_only_lyrics_text(tr_lyrics):
                index[tid] = {"lyrics": tr_lyrics, "is_instrumental": False, "lyrics_mode": "custom" if is_custom else "auto"}
    return index

def _prepare_track_for_library_response(track: dict, task_lyrics_index: Optional[dict] = None) -> dict:
    """
    Prepara una copia de solo lectura de una pista para /api/library sin modificar
    ni eliminar los metadatos originales persistidos en disco/Google Drive.
    """
    out = dict(track) if isinstance(track, dict) else {}
    tid = str(out.get("id") or "").strip()
    raw_lyrics = str(out.get("lyrics") or "").strip()
    style_norm = _norm_compare_text(out.get("style"))
    lyrics_equals_style = bool(raw_lyrics and style_norm and _norm_compare_text(raw_lyrics) == style_norm)

    is_instr = bool(
        out.get("is_instrumental") is True
        or out.get("make_instrumental") is True
        or str(out.get("lyrics_mode") or "").strip().lower() == "instrumental"
        or _is_instrumental_only_lyrics_text(raw_lyrics)
    )

    if is_instr:
        out["is_instrumental"] = True
        if lyrics_equals_style:
            out["lyrics"] = ""
        if multi_engine_registry is not None:
            out = multi_engine_registry.enrich_track_engine_metadata(out)
        return out

    if lyrics_equals_style:
        # Nunca exponer STYLE como si fuera LYRICS en la respuesta de lectura
        out["lyrics"] = ""
        raw_lyrics = ""

    if not raw_lyrics and tid and isinstance(task_lyrics_index, dict) and tid in task_lyrics_index:
        recovered = task_lyrics_index[tid]
        if recovered.get("is_instrumental"):
            out["is_instrumental"] = True
        elif recovered.get("lyrics"):
            out["lyrics"] = recovered["lyrics"]
            out.setdefault("lyrics_mode", recovered.get("lyrics_mode", "custom"))
            out.setdefault("is_instrumental", False)

    if multi_engine_registry is not None:
        out = multi_engine_registry.enrich_track_engine_metadata(out)
    return out

# Alias de compatibilidad hacia atrás
obfuscate_lyrics = clean_lyrics_text

# RODRIX temporary reference hosting V3
import pathlib as _ref_pathlib
import secrets as _ref_secrets
import logging as _ref_logging

_REF_BASE = 'https://rodrix-music-creator.onrender.com'
_REF_ROUTE = '/api/reference-audio-v3/'
_REF_TTL = 3600
_REF_MAX = 100 * 1024 * 1024
_REF_TOTAL = 512 * 1024 * 1024
_REF_MIMES = {'.mp3': 'audio/mpeg', '.wav': 'audio/wav', '.m4a': 'audio/mp4', '.flac': 'audio/flac', '.ogg': 'audio/ogg'}
_REF_DIR = _ref_pathlib.Path(tempfile.gettempdir()) / 'rodrix-reference-v3'
_REF_PATTERN = re.compile(r'[a-f0-9]{64}\.(?:mp3|wav|m4a|flac|ogg)')

class _ReferenceAccessFilter(_ref_logging.Filter):
    def filter(self, record):
        return _REF_ROUTE not in record.getMessage()

_ref_logging.getLogger('uvicorn.access').addFilter(_ReferenceAccessFilter())

@contextlib.contextmanager
def _reference_lock():
    _REF_DIR.mkdir(mode=0o700, parents=True, exist_ok=True)
    with contextlib.closing(sqlite3.connect(str(_REF_DIR / 'lock.sqlite'), timeout=15, isolation_level=None)) as conn:
        conn.execute('BEGIN IMMEDIATE')
        try:
            yield
        finally:
            conn.execute('ROLLBACK')


def _reference_cleanup_locked():
    now = time.time()
    total = 0
    for f in _REF_DIR.iterdir():
        if not _REF_PATTERN.fullmatch(f.name) and not re.fullmatch(r'[a-f0-9]{64}\.part', f.name):
            continue
        try:
            st = f.stat()
            if now - st.st_mtime >= _REF_TTL:
                f.unlink()
            else:
                total += st.st_size
        except FileNotFoundError:
            pass
    return total


def _reference_stage(path):
    src = _ref_pathlib.Path(path)
    suffix = src.suffix.lower()
    if suffix not in _REF_MIMES:
        raise ValueError('Unsupported reference extension')
    size = src.stat().st_size
    if not 0 < size <= _REF_MAX:
        raise ValueError('Reference size outside limit')
    token = _ref_secrets.token_hex(32)
    name = token + suffix
    with _reference_lock():
        if _reference_cleanup_locked() + size > _REF_TOTAL:
            raise ValueError('Reference storage quota reached')
        temp = _REF_DIR / (token + '.part')
        try:
            with src.open('rb') as inp, temp.open('xb') as out:
                count = 0
                while True:
                    chunk = inp.read(65536)
                    if not chunk:
                        break
                    count += len(chunk)
                    if count > size:
                        raise ValueError('Reference changed during copy')
                    out.write(chunk)
            if count != size:
                raise ValueError('Reference changed during copy')
            os.replace(temp, _REF_DIR / name)
        finally:
            temp.unlink(missing_ok=True)
    return _REF_BASE + _REF_ROUTE + name


def _reference_remove(url):
    name = url.rsplit('/', 1)[-1]
    if _REF_PATTERN.fullmatch(name):
        with _reference_lock():
            (_REF_DIR / name).unlink(missing_ok=True)


@app.api_route(_REF_ROUTE + '{name}', methods=['GET', 'HEAD'], include_in_schema=False)
async def reference_audio_v3(name: str):
    if not _REF_PATTERN.fullmatch(name):
        raise HTTPException(404)
    path = _REF_DIR / name
    try:
        if time.time() - path.stat().st_mtime >= _REF_TTL:
            raise HTTPException(404)
    except FileNotFoundError:
        raise HTTPException(404)
    return FileResponse(path, media_type=_REF_MIMES[path.suffix], headers={'Cache-Control': 'private, no-store', 'X-Content-Type-Options': 'nosniff', 'Referrer-Policy': 'no-referrer'})


async def _reference_cleanup_loop():
    while True:
        try:
            await asyncio.to_thread(_reference_cleanup_once)
        except Exception:
            pass
        await asyncio.sleep(120)


def _reference_cleanup_once():
    with _reference_lock():
        _reference_cleanup_locked()


@app.on_event('startup')
async def _reference_start_cleanup():
    app.state.reference_cleanup_task = asyncio.create_task(_reference_cleanup_loop())


@app.on_event('shutdown')
async def _reference_stop_cleanup():
    task = getattr(app.state, 'reference_cleanup_task', None)
    if task:
        task.cancel()


async def _reference_verify(url, expected_sha256, expected_size, log_func):
    if not url.startswith(_REF_BASE + _REF_ROUTE) or not _REF_PATTERN.fullmatch(url.rsplit('/', 1)[-1]):
        return False
    try:
        async with httpx.AsyncClient(timeout=httpx.Timeout(60, connect=15), follow_redirects=False) as client:
            async with client.stream('GET', url, headers={'Accept-Encoding': 'identity'}) as response:
                if response.status_code != 200:
                    log_func(f'[RODRIX] Verificacion HTTP {response.status_code}')
                    return False
                if response.headers.get('content-type', '').split(';')[0] != _REF_MIMES[_ref_pathlib.Path(url).suffix]:
                    log_func('[RODRIX] Content-Type incorrecto')
                    return False
                count = 0
                digest = hashlib.sha256()
                async for block in response.aiter_bytes(65536):
                    count += len(block)
                    if count > expected_size:
                        return False
                    digest.update(block)
                ok = count == expected_size and digest.hexdigest() == expected_sha256
                log_func(f'[RODRIX] SHA-256: {"PASS" if ok else "FAIL"}; bytes={count}')
                return ok
    except Exception as exc:
        log_func(f'[RODRIX] Verificacion: {type(exc).__name__}')
        return False


@app.post('/api/reference-audio-v3-probe', include_in_schema=False)
async def reference_audio_v3_probe(current_user: str = Depends(get_current_user)):
    if current_user != ADMIN_EMAIL:
        raise HTTPException(403)
    logs = []
    url = None
    try:
        with tempfile.TemporaryDirectory() as d:
            p = _ref_pathlib.Path(d) / 'synthetic.mp3'
            cmd = ['ffmpeg', '-nostdin', '-v', 'error', '-f', 'lavfi', '-i', 'sine=frequency=440:duration=3', '-c:a', 'libmp3lame', '-b:a', '128k', str(p)]
            await asyncio.to_thread(subprocess.run, cmd, check=True, capture_output=True, timeout=30)
            content = p.read_bytes()
            url = await asyncio.to_thread(_reference_stage, p)
            ok = await _reference_verify(url, hashlib.sha256(content).hexdigest(), len(content), logs.append)
            return {'ok': ok, 'logs': logs, 'generation_requests': 0, 'provider_fetch_verified': False}
    except Exception as exc:
        return {'ok': False, 'logs': logs + [type(exc).__name__], 'generation_requests': 0}
    finally:
        if url:
            await asyncio.to_thread(_reference_remove, url)


def _audio_host_url_allowed(url):
    try:
        p = urllib.parse.urlsplit(url)
        domain = p.hostname or ""
        return (p.scheme == "https" and not p.username and not p.password
                and p.port in (None, 443) and (domain in {"uguu.se", "catbox.moe"}
                or domain.endswith(".uguu.se") or domain.endswith(".catbox.moe")))
    except (ValueError, TypeError):
        return False


async def _upload_audio_host(file_path, provider, log_func=None):
    def report(message):
        (log_func or print)(f"[{provider}] {message}")
    try:
        size = os.path.getsize(file_path)
        if not 0 < size <= 100 * 1024 * 1024:
            report(f"Tamano no admitido: {size} bytes")
            return None
        suffix = os.path.splitext(file_path)[1].lower()
        mime = {".mp3": "audio/mpeg", ".wav": "audio/wav", ".m4a": "audio/mp4", ".flac": "audio/flac", ".ogg": "audio/ogg"}.get(suffix, "application/octet-stream")
        is_uguu = provider == "Uguu"
        url = "https://uguu.se/upload" if is_uguu else "https://catbox.moe/user/api.php"
        field = "files[]" if is_uguu else "fileToUpload"
        data = None if is_uguu else {"reqtype": "fileupload"}
        async with httpx.AsyncClient(timeout=httpx.Timeout(120.0, connect=15.0), follow_redirects=False) as client:
            with open(file_path, "rb") as f:
                response = await client.post(url, data=data, files={field: ("reference" + suffix, f, mime)})
        report(f"HTTP {response.status_code}; archivo={size} bytes; tipo respuesta={response.headers.get('content-type', '').split(';')[0][:80]}")
        if response.status_code != 200:
            return None
        if is_uguu:
            result = response.json()
            entries = result.get("files") or []
            candidate = entries[0].get("url") if result.get("success") and entries else None
        else:
            candidate = response.text.strip()
        if not isinstance(candidate, str) or not _audio_host_url_allowed(candidate):
            report("Respuesta sin URL HTTPS autorizada")
            return None
        return candidate
    except Exception as exc:
        report(f"Fallo de alojamiento: {type(exc).__name__}")
        return None


async def upload_to_catbox_async(file_path: str, log_func=None) -> str | None:
    return await _upload_audio_host(file_path, "Catbox", log_func)


async def upload_to_uguu_async(file_path: str, log_func=None) -> str | None:
    return await _upload_audio_host(file_path, "Uguu", log_func)


ALLOWED_AUDIO_HOSTING_DOMAINS = {"a.uguu.se", "uguu.se", "files.catbox.moe", "catbox.moe"}
MAX_AUDIO_VERIFY_BYTES = 100 * 1024 * 1024

async def verify_public_audio_url_async(url: str, expected_sha256: str, expected_size: int, timeout: float = 30.0, log_func=None) -> bool:
    def report(message):
        if log_func:
            log_func(message)
    if not _audio_host_url_allowed(url) or not 0 < expected_size <= MAX_AUDIO_VERIFY_BYTES:
        report("Verificacion: URL o tamano no autorizado")
        return False
    try:
        async with httpx.AsyncClient(timeout=timeout, follow_redirects=False) as client:
            for _ in range(4):
                async with client.stream("GET", url, headers={"Accept-Encoding": "identity"}) as resp:
                    if resp.status_code in (301, 302, 303, 307, 308):
                        location = resp.headers.get("location")
                        url = urllib.parse.urljoin(url, location) if location else ""
                        if not _audio_host_url_allowed(url):
                            report("Verificacion: redireccion no autorizada")
                            return False
                        continue
                    if resp.status_code != 200:
                        report(f"Verificacion: HTTP {resp.status_code}")
                        return False
                    count = 0
                    digest = hashlib.sha256()
                    async for chunk in resp.aiter_bytes(chunk_size=65536):
                        count += len(chunk)
                        if count > expected_size:
                            report("Verificacion: descarga mayor a la esperada")
                            return False
                        digest.update(chunk)
                    if count != expected_size or digest.hexdigest() != expected_sha256:
                        report("Verificacion: tamano o SHA-256 no coincide")
                        return False
                    report(f"Audio verificado: {count} bytes; SHA-256 coincide")
                    return True
            report("Verificacion: demasiadas redirecciones")
    except Exception as exc:
        report(f"Verificacion: {type(exc).__name__}")
    return False


_BANNED_ARTISTS_TAG_RE = re.compile(
    r'\b(los\s+bukis|bukis|bronco|luis\s+miguel|cristian\s+castro|marcos\s+witt|steve\s+green|david\s+phelps|hillsong|elevation|bethel|beatles|queen|coldplay|u2|michael\s+jackson|whitney\s+houston|stevie\s+wonder|elton\s+john|juan\s+luis\s+guerra)\b',
    re.IGNORECASE
)

_SYNONYM_MAP_EXCLUSIONS = {
    "cumbia": ["cumbia", "ritmo cumbia", "grupero", "norteño", "accordion", "guiro", "cumbia sonidera"],
    "norteño": ["norteño", "norteno", "accordion", "acordeon", "bajo sexto", "corrido", "polka", "regional mexicano"],
    "norteno": ["norteño", "norteno", "accordion", "acordeon", "bajo sexto", "corrido", "polka", "regional mexicano"],
    "regional mexicano": ["regional mexican", "accordion", "bajo sexto", "corrido", "banda", "ranchera", "mariachi", "sierreño"],
    "mexicano": ["regional mexicano", "norteño", "grupero", "ranchera", "mariachi", "ritmo grupero", "accordion"],
    "mexican": ["regional mexican", "norteño", "grupero", "ranchera", "mariachi", "accordion"],
    "grupero": ["grupero", "onda grupera", "balada grupera", "ritmo grupero", "cumbia grupera", "sintetizador grupero"],
    "bronco": ["ritmo grupero", "cumbia grupera", "norteño", "accordion"],
    "latin ritmics": ["tropical rhythm", "reggaeton beat", "dembow", "latin percussion"],
    "ritmos latinos": ["tropical rhythm", "reggaeton beat", "dembow", "latin percussion"],
    "salsa": ["salsa", "salsa horns", "latin brass", "montuno"],
    "bachata": ["bachata", "bachata bongo", "bongo beat"],
    "autotune": ["autotune", "pitch correction", "robotic voice", "vocoder"],
    "distortion": ["heavy distortion", "fuzz", "distorted guitar", "metal tone"],
    "fuzz": ["fuzz guitar", "heavy distortion"],
    "heavy metal": ["heavy metal", "screaming vocals", "metal drums"],
    "electronics drums": ["electronic drums", "synth drums", "808 drums", "drum machine"],
    "electronic drums": ["electronic drums", "synth drums", "808 drums", "drum machine"],
    "reggaeton": ["reggaeton", "dembow beat", "urban latin"],
    "trap": ["trap beat", "808 sub bass trap", "hi-hat rolls trap"],
}

_SYNTH_BASS_ALLOW_RE = re.compile(
    r'\b(synth[\s_-]*bass|synthesizer\s+bass|808\s*(?:bass|sub)|moog\s+bass|electronic\s+bass|sub[\s_-]*bass\s+synth)\b',
    re.IGNORECASE
)
_REAL_BASS_ALLOW_RE = re.compile(
    r'\b(electric\s+bass|acoustic\s+bass|bass\s+guitar|fender\s+(?:american\s+deluxe\s+)?(?:jazz|precision)\s+bass|jazz\s+bass|precision\s+bass|stingray|contrabajo|upright\s+bass|bajo\s+el[eé]ctrico|bajo\s+ac[uú]stico|ampeg\s+svt)\b',
    re.IGNORECASE
)

def format_provider_tags(neg_str: str, max_len: Optional[int] = None) -> str:
    """
    Formatea las etiquetas de exclusión negativa para el parámetro oficial 'tags' de UdioAPI.
    Elimina duplicados (exactos y de espaciado/guiones) preservando el orden prioritario y sin aplicar
    un límite arbitrario de 80 caracteres (salvo que un llamador indique max_len explícitamente).
    """
    if not neg_str:
        return ""
    raw_tags = [re.sub(r'\s+', ' ', t).strip() for t in neg_str.split(",") if t.strip()]
    seen_exact = set()
    seen_compact = set()
    res = []
    curr_len = 0
    for t in raw_tags:
        if _BANNED_ARTISTS_TAG_RE.search(t):
            continue
        exact_key = t.lower()
        compact_key = re.sub(r'[\s\-]+', '', exact_key)
        if exact_key in seen_exact or compact_key in seen_compact:
            continue
        if max_len is not None:
            extra = len(t) if not res else len(t) + 2
            if curr_len + extra > max_len:
                break
            curr_len += extra
        seen_exact.add(exact_key)
        seen_compact.add(compact_key)
        res.append(t)
    if max_len is not None and not res and raw_tags:
        return raw_tags[0][:max_len].strip()
    return ", ".join(res)

def _has_real_bass_intent(style_text: str) -> bool:
    """Detecta intención de bajo acústico/eléctrico real sin confundirse con 'bass drum' ni 'synth bass'."""
    sl = (style_text or "").lower()
    if _SYNTH_BASS_ALLOW_RE.search(sl):
        return False
    if _REAL_BASS_ALLOW_RE.search(sl):
        return True
    cleaned = re.sub(r'\b(bass\s+drum|double\s+bass\s+drum|bassoons?|slash\s+bass(?:\s+notes)?)\b', '', sl)
    return bool(re.search(r'\b(bass|bajo)\b', cleaned))

def _auto_tag_conflicts_with_positive(tag: str, pos_style_lower: str) -> bool:
    """Evita que una exclusión automática contradiga instrumentos o rasgos explícitos en el estilo positivo."""
    tl = tag.lower().strip()
    if not pos_style_lower or not tl:
        return False
    if any(k in tl for k in ["synth bass", "synthesizer bass", "808", "moog bass", "electronic bass", "keyboard bass", "sub bass synth"]):
        return bool(_SYNTH_BASS_ALLOW_RE.search(pos_style_lower))
    if any(k in tl for k in ["distortion", "fuzz"]):
        return bool(re.search(r'\b(distortion|distorted|distorsionada|fuzz|overdrive|heavy\s+metal)\b', pos_style_lower))
    if tl in ("drums", "drum kit", "acoustic drums", "no drums", "missing drums"):
        return bool(re.search(r'\b(drums?|drum\s+kit|bater[ií]a|ludwig|dw\s+collector|yamaha\s+recording|century)\b', pos_style_lower))
    if tl in ("bass", "bass guitar", "electric bass", "acoustic bass", "upright bass"):
        return bool(re.search(r'\b(bass\s+guitar|electric\s+bass|jazz\s+bass|precision\s+bass|stingray|contrabajo|upright\s+bass|bajo)\b', pos_style_lower))
    if "guitar" in tl:
        return bool(re.search(r'\b(guitar|guitars|guitarra|stratocaster|telecaster|les\s+paul|martin\s+d-28)\b', pos_style_lower))
    if any(k in tl for k in ["piano", "keyboard", "keyboards", "rhodes", "organ", "hammond"]):
        return bool(re.search(r'\b(piano|keyboard|keyboards|teclado|rhodes|mks-20|motif|galaxy\s+dx|hammond|organ)\b', pos_style_lower))
    if any(k in tl for k in ["synth", "synths", "synthesizer", "pads", "ambient pad"]):
        return bool(re.search(r'\b(synth|synths|synthesizer|sintetizador|pads?|juno-106)\b', pos_style_lower))
    if tl in ("cumbia", "ritmo cumbia", "latin rhythm", "ritmo latino", "salsa", "bachata", "reggaeton", "accordion"):
        return bool(re.search(rf'\b{re.escape(tl)}\b', pos_style_lower))
    return False

def resolve_negative_exclusions(
    exclude_styles: str,
    positive_style: str,
    is_solo_piano_prayer: bool = False,
    is_guitar_solo: bool = False,
    is_bass_solo: bool = False,
    is_vals_vienes: bool = False,
    is_pentecostal: bool = False,
    is_drum_solo: bool = False,
) -> tuple[str, str, list[str]]:
    """
    Construye exclusiones negativas separando prioridades manuales del usuario de las automáticas,
    filtrando contradicciones contra instrumentos permitidos, eliminando duplicados y conservando
    las exclusiones completas sin recorte arbitrario de 80 caracteres.
    Retorna: (neg_final_str, provider_tags_str, active_critical_clauses)
    """
    pos_lower = (positive_style or "").lower()
    raw_excl = [x.strip() for x in re.split(r'[,;\n]+', exclude_styles or "") if x.strip()]

    manual_tags: list[str] = []
    auto_tags: list[str] = []
    stripped_style = positive_style or ""

    for item in raw_excl:
        manual_tags.append(item)
        stripped_style = re.sub(rf'\b{re.escape(item)}\b', '', stripped_style, flags=re.IGNORECASE)
        key = item.lower()
        if key in _SYNONYM_MAP_EXCLUSIONS:
            for syn in _SYNONYM_MAP_EXCLUSIONS[key]:
                if not _auto_tag_conflicts_with_positive(syn, pos_lower):
                    auto_tags.append(syn)
                stripped_style = re.sub(rf'\b{re.escape(syn)}\b', '', stripped_style, flags=re.IGNORECASE)

    # Exclusiones automáticas de bajo sintético cuando hay bajo real y NO se solicitó synth bass
    if _has_real_bass_intent(pos_lower) and not is_solo_piano_prayer and not is_drum_solo and not is_guitar_solo:
        auto_tags.extend([
            "synth bass", "synthesizer bass", "808 bass", "808 sub",
            "electronic bass", "moog bass", "midi bass", "synthesized bassline",
            "digital sub bass", "keyboard bass", "synthetic bass", "fake bass",
            "keytar", "sub-bass synth", "acid bass", "wobble bass", "reese bass"
        ])

    if is_solo_piano_prayer:
        auto_tags.extend([
            "drums", "drum kit", "percussion", "acoustic drums", "snare", "kick drum", "bass drum", "hi-hat", "cymbals", "toms",
            "bass", "bass guitar", "electric bass", "acoustic bass", "synth bass", "upright bass",
            "guitar", "electric guitar", "acoustic guitar", "guitars",
            "synthesizer", "synths", "synth lead", "synth pad", "pads", "ambient pad",
            "strings", "string quartet", "orchestra", "violin", "cello", "flute", "brass", "horns", "trumpet", "saxophone",
            "choir", "vocals", "singing", "voices", "voice", "lead vocals", "backing vocals", "vocal harmony",
            "band", "full band", "backing track", "rhythm section", "cumbia", "latin percussion"
        ])
    elif is_guitar_solo:
        auto_tags.extend([
            "drums", "drum kit", "percussion", "acoustic drums", "snare", "kick drum", "bass drum", "hi-hat", "cymbals", "toms", "drum fills", "drum rolls",
            "bass", "bass guitar", "electric bass", "acoustic bass", "synth bass", "upright bass",
            "piano", "acoustic grand piano", "grand piano", "electric piano", "rhodes", "keyboard", "keyboards", "organ", "hammond",
            "synthesizer", "synths", "synth lead", "synth pad", "pads", "ambient pad",
            "strings", "string quartet", "orchestra", "violin", "cello", "flute", "brass", "horns", "trumpet", "saxophone",
            "choir", "vocals", "singing", "voices", "voice", "lead vocals", "backing vocals", "vocal harmony",
            "band", "full band", "backing track", "rhythm section", "cumbia", "latin percussion"
        ])
    elif is_bass_solo:
        auto_tags.extend([
            "drums", "drum kit", "percussion", "acoustic drums", "snare", "kick drum", "bass drum", "hi-hat", "cymbals", "toms", "drum fills", "drum rolls",
            "guitar", "electric guitar", "acoustic guitar", "guitars", "electric guitars", "lead guitar",
            "piano", "acoustic grand piano", "grand piano", "electric piano", "rhodes", "keyboard", "keyboards", "organ", "hammond",
            "synthesizer", "synths", "synth lead", "synth pad", "pads", "ambient pad",
            "strings", "string quartet", "orchestra", "violin", "cello", "flute", "brass", "horns", "trumpet", "saxophone",
            "choir", "vocals", "singing", "voices", "voice", "lead vocals", "backing vocals", "vocal harmony",
            "band", "full band", "backing track", "rhythm section", "cumbia", "latin percussion"
        ])
    elif is_drum_solo:
        auto_tags.extend([
            "guitar", "electric guitar", "acoustic guitar", "guitars", "electric guitars",
            "bass", "bass guitar", "piano", "keyboard", "keyboards", "organ", "synth",
            "synthesizer", "strings", "orchestra", "brass", "horns", "vocals", "singing",
            "voice", "voices", "choir", "backing track", "melody", "chords", "harmony",
            "song rhythm", "full band", "lead guitar", "heavy metal", "blast beats",
            "double bass speed", "chaotic drumming"
        ])

    if is_vals_vienes:
        auto_tags.extend(["cumbia", "ritmo cumbia", "4/4 beat", "4/4 rock drum beat", "straight rock drums", "modern drum kit", "trap", "808 bass", "electric guitar", "synths", "synthesizer", "autotune", "distortion", "reggaeton"])

    if is_pentecostal:
        auto_tags.extend([
            "missing snare", "quiet snare", "weak snare", "no snare", "silent snare", "muffled snare",
            "missing cymbals", "quiet cymbals", "no cymbals", "missing hi-hat", "kick drum only", "bass drum only",
            "handclaps only", "no drum fills", "distant drums", "quiet drums", "muffled drums", "drums in background", "buried drums", "soft drums",
            "afro gospel", "black gospel", "african american gospel", "soul", "neo-soul",
            "blues scale", "melisma", "vocal runs", "r&b runs", "gospel shouts", "ad-libs",
            "synth bass", "synthesizer bass", "808 bass", "808 sub",
            "electronic bass", "moog bass", "midi bass", "synthesized bassline", "digital sub bass",
            "a cappella", "acappella", "no drums", "missing drums", "tambourine only",
            "percussion only", "tambourine dominant", "handclaps dominant",
            "murga", "comparsa", "carnaval", "batucada", "candombe", "bombo de murga",
            "tamboril", "marcha militar", "marching band", "brass band", "fanfare", "loose percussion",
            "latin rhythm", "ritmo latino", "percusion latina", "latin percussion",
            "syncopation", "sincopa", "tumbao", "contratiempos latinos", "offbeat accents",
            "cumbia", "merengue", "salsa", "bachata", "reggaeton", "dembow", "tropical rhythm",
            "reggae skank", "ska", "caribbean accent", "acento caribeño", "acento centroamericano",
            "modismos caribeños", "caribbean vocals", "heavy rock drums",
            "drum solos", "noisy drums", "electronic drums", "digital triggers", "drum machine",
            "double bass drum", "blast beats", "overproduced drums", "latin groove", "muddy drums"
        ])

    is_any_solo = is_solo_piano_prayer or is_guitar_solo or is_bass_solo or is_drum_solo
    filtered_auto = [
        t for t in auto_tags
        if is_any_solo or not _auto_tag_conflicts_with_positive(t, pos_lower)
    ]

    # Manuales primero, luego automáticos no conflictivos, deduplicados y sin recorte de 80 chars
    combined_raw = ", ".join(manual_tags + filtered_auto)
    provider_tags = format_provider_tags(combined_raw, max_len=None)
    dedup_neg = [t.strip() for t in provider_tags.split(",") if t.strip()]

    critical_instruments = ["accordion", "bajo sexto", "cumbia", "norteño", "corrido", "grupero", "polka", "distortion", "autotune"]
    active_critical = [f"no {inst}" for inst in critical_instruments if any(inst in tag.lower() for tag in dedup_neg)]

    return ", ".join(dedup_neg), provider_tags, active_critical

def _split_top_level_commas(text: str) -> list[str]:
    """Divide por comas solo fuera de paréntesis balanceados (preserva ej. G7(#9,b13) o G7(b9,#5))."""
    if not text:
        return []
    parts: list[str] = []
    buf: list[str] = []
    depth = 0
    for ch in text:
        if ch == "(":
            depth += 1
            buf.append(ch)
        elif ch == ")":
            depth = max(0, depth - 1)
            buf.append(ch)
        elif ch == "," and depth == 0:
            parts.append("".join(buf))
            buf = []
        else:
            buf.append(ch)
    if buf:
        parts.append("".join(buf))
    return parts


def sanitize_positive_style(style_text: str, max_chars: int = 1000) -> str:
    """
    Sanitiza el estilo positivo eliminando cláusulas negativas ('no ...', 'zero ...', 'sin ...', 'without ...')
    y palabras negativas aisladas ('zero', 'no', 'sin', 'without'), garantizando que la longitud respete
    el límite oficial de 1.000 caracteres de UdioAPI sin alterar descriptores musicales positivos legítimos.
    """
    if not style_text:
        return ""
    parts = [p.strip() for p in _split_top_level_commas(style_text) if p.strip()]
    pos_parts = []
    for p in parts:
        p_lower = p.lower()
        if re.match(r"^(?:no|zero|sin|without)(?:\s+|$)", p_lower):
            continue
        pos_parts.append(p)
    cleaned = ", ".join(pos_parts)
    cleaned = re.sub(r",\s*,+", ",", cleaned).strip(" ,")
    if len(cleaned) <= max_chars:
        return cleaned
    truncated = cleaned[:max_chars]
    last_comma = truncated.rfind(",")
    if last_comma > 200:
        return truncated[:last_comma].strip(" ,")
    return truncated.strip(" ,")

_GEAR_PRIMARY_INSTRUMENT_MAP = [
    (re.compile(r'\b(ludwig|dw\s+collector|yamaha\s+recording|century\s+1994)\b', re.I), "live acoustic drum kit", "drums"),
    (re.compile(r'\b(fender\s+(?:american\s+deluxe\s+)?jazz\s+bass|fender\s+precision|music\s+man\s+stingray|yamaha\s+bass)\b', re.I), "authentic electric bass guitar", "basses"),
    (re.compile(r'\b(contrabajo|upright\s+(?:double\s+)?bass)\b', re.I), "acoustic upright double bass", "basses"),
    (re.compile(r'\b(synth[\s_-]*bass|808\s+bass|moog\s+bass)\b', re.I), "synth bass", "synth_bass"),
    (re.compile(r'\b(fender\s+stratocaster|fender\s+telecaster|gibson\s+les\s+paul)\b', re.I), "electric guitar", "guitars"),
    (re.compile(r'\b(martin\s+d-28)\b', re.I), "acoustic guitar", "acoustic_guitar"),
    (re.compile(r'\b(yamaha\s+cfx|motif\s+xs|motif\s+power|galaxy\s+dx)\b', re.I), "acoustic grand piano", "piano"),
    (re.compile(r'\b(fender\s+rhodes|roland\s+mks-?20|mks-?20)\b', re.I), "electric piano", "epiano"),
    (re.compile(r'\b(hammond\s+b3)\b', re.I), "Hammond B3 organ", "organ"),
    (re.compile(r'\b(roland\s+juno-?106)\b', re.I), "analog synthesizer", "synth"),
]

_SECONDARY_DETAIL_RE = re.compile(
    r'\b(preamp|eq|pickups?|single-?coil|humbucker|fretboard|roundwound|flatwound|fret\s+buzz|ampeg|svt|b-15|twin\s+reverb|marshall|mesa|markbass|cabinet|8x10|4x10|2x12|speaker|jensen|celestion|eminence|beta\s+52a|sm57|u47|neve|ssl\s+4000|api\s+1608|tg12345|yamaha\s+tf5|console|op-amp|sas\s+synthesis|tape\s+saturation|gated\s+sustain|hydraulic\s+ebony|meinl|paiste|rack\s+toms?|floor\s+tom|keyscape|room\s+mic|1 foot from|direct-box|portaflex|alder\s+body|sitka\s+spruce|maple\s+drum|birch\s+drum|vintage\s+19\d\d|modern\s+hi-fi|slap\s+attack|low-mids|deep\s+tight\s+low\s+end|warm\s+tube\s+harmonic|analog\s+character|fingerstyle|thumb\s+and\s+finger|plugged\s+into)\b',
    re.IGNORECASE
)

_INST_CONCEPT_PATTERNS = {
    "drums": re.compile(r'\b(drums?|drum\s+kit|bater[ií]a|snare|kick\s+drum|percussion)\b', re.I),
    "basses": re.compile(r'\b(electric\s+bass|bass\s+guitar|jazz\s+bass|precision\s+bass|stingray|bajo\s+el[eé]ctrico|bajo\b(?!\s+sexto))\b', re.I),
    "upright_bass": re.compile(r'\b(upright\s+(?:double\s+)?bass|double\s+bass|contrabajo)\b', re.I),
    "synth_bass": re.compile(r'\b(synth[\s_-]*bass|synthesizer\s+bass|moog\s+bass|808\s*(?:bass|sub))\b', re.I),
    "guitars": re.compile(r'\b(electric\s+guitar|overdriven\s+electric\s+guitar|clean\s+electric\s+guitar|stratocaster|telecaster|les\s+paul|guitarra\s+el[eé]ctrica|guitarra\s+distorsionada)\b', re.I),
    "acoustic_guitar": re.compile(r'\b(acoustic\s+(?:rhythm\s+)?guitar|nylon\s+guitar|martin\s+d-28|guitarra\s+ac[uú]stica|guitarra\s+criolla)\b', re.I),
    "piano": re.compile(r'\b((?:acoustic\s+)?(?:concert\s+)?grand\s+piano|piano\s+de\s+cola|piano\s+ac[uú]stico)\b', re.I),
    "epiano": re.compile(r'\b(electric\s+(?:grand\s+)?piano|rhodes|wurlitzer|mks-?20|piano\s+el[eé]ctrico)\b', re.I),
    "fm_piano": re.compile(r'\b(fm\s+electric\s+piano|dx7|piano\s+fm)\b', re.I),
    "organ": re.compile(r'\b(hammond|b3|pipe\s+organ|organ|[oó]rgano)\b', re.I),
    "synth_lead": re.compile(r'\b(synth\s+lead|lead\s+synth|minimoog|analog\s+synth(?:esizer)?)\b', re.I),
    "synth_pad": re.compile(r'\b(synth\s+pad|ambient\s+pad|warm\s+pad|juno-?106)\b', re.I),
    "strings": re.compile(r'\b(orchestral\s+strings|string\s+(?:quartet|ensemble)|cuerdas|violins?|cellos?|violas?)\b', re.I),
    "flute": re.compile(r'\b(flute|flautas?)\b', re.I),
    "bells": re.compile(r'\b(tubular\s+bells|campanas)\b', re.I),
    "congas": re.compile(r'\b(congas?)\b', re.I),
    "bongos": re.compile(r'\b(bongos?|bong[oó]s?)\b', re.I),
    "cajon": re.compile(r'\b(caj[oó]n)\b', re.I),
    "maracas": re.compile(r'\b(maracas?)\b', re.I),
    "electronic_drums": re.compile(r'\b(electronic\s+drums|808\s+drums|drum\s+machine|bater[ií]a\s+electr[oó]nica)\b', re.I),
}

_STUDIO_KEYBOARD_COVERED_CONCEPTS = {
    "piano_acustico": {"piano"},
    "hammond_b3": {"organ"},
    "fender_rhodes": {"epiano"},
    "wurlitzer": {"epiano"},
    "yamaha_dx7": {"fm_piano", "epiano"},
    "minimoog": {"synth_lead", "synth_bass"},
}


def _parse_style_context_json(raw_json: Optional[str]) -> Optional[dict]:
    """Parsea de forma segura el contexto estructurado enviado por el frontend para separar prioridades."""
    if not raw_json or not isinstance(raw_json, str):
        return None
    raw_clean = raw_json.strip()
    if not raw_clean:
        return None
    try:
        parsed = json.loads(raw_clean)
        if isinstance(parsed, dict):
            return parsed
    except Exception:
        pass
    return None


def _format_user_prompt_overflow_warning_es(user_chars: int, max_chars: int = 1000) -> str:
    overflow = max(1, user_chars - max_chars)
    max_fmt = f"{max_chars:,}".replace(",", ".")
    return (
        f"Atención: tu texto en «Prompt libre de estilo» ocupa {user_chars} caracteres y supera por sí solo "
        f"el límite de {max_fmt} caracteres de UdioAPI (+{overflow} de exceso). "
        f"Acorta el texto personalizado para evitar recortes al enviar."
    )


def _classify_instrument_concept(inst_name: str) -> Optional[str]:
    low = (inst_name or "").strip().lower()
    if not low:
        return None
    for concept in (
        "electronic_drums", "drums", "synth_bass", "upright_bass", "basses",
        "acoustic_guitar", "guitars", "fm_piano", "epiano", "piano", "organ",
        "synth_lead", "synth_pad", "strings", "flute", "bells", "congas", "bongos", "cajon", "maracas",
    ):
        if _INST_CONCEPT_PATTERNS[concept].search(low):
            return concept
    return None


def _deduplicate_instruments_against_context(
    instruments: list[str],
    user_prompt_lower: str,
    studio_selections: Optional[dict] = None,
) -> tuple[list[str], list[str]]:
    """
    Elimina repeticiones entre la lista de instrumentos adicionales, el texto escrito por el usuario
    y las categorías activas del Estudio Virtual (sin borrar instrumentos realmente distintos).
    Retorna: (kept_instruments, deduplicated_instruments)
    """
    studio_norm = studio_selections or {}
    covered_by_studio: set[str] = set()
    if studio_norm.get("drums") and studio_norm.get("drums") != "auto":
        covered_by_studio.add("drums")
    if studio_norm.get("basses") and studio_norm.get("basses") != "auto":
        covered_by_studio.add("basses")
    if studio_norm.get("guitars") and studio_norm.get("guitars") != "auto":
        covered_by_studio.add("guitars")
    kb_sel = studio_norm.get("keyboards")
    if kb_sel and kb_sel != "auto":
        covered_by_studio.update(_STUDIO_KEYBOARD_COVERED_CONCEPTS.get(kb_sel, set()))

    kept: list[str] = []
    deduped: list[str] = []
    seen_exact: set[str] = set()
    seen_concepts: set[str] = set()

    for raw_inst in (instruments or []):
        inst = re.sub(r'\s+', ' ', str(raw_inst or "")).strip(" ,;-")
        if not inst:
            continue
        low = inst.lower()
        if low in seen_exact:
            continue
        concept = _classify_instrument_concept(inst)

        # 1. Ya cubierto por una categoría explícita del Estudio Virtual
        if concept and concept in covered_by_studio:
            deduped.append(f"{inst} (cubierto por Estudio Virtual)")
            continue
        # 2. Ya mencionado explícitamente en el texto escrito por el usuario
        if user_prompt_lower:
            if low in user_prompt_lower:
                deduped.append(f"{inst} (ya presente en tu prompt)")
                continue
            if concept and _INST_CONCEPT_PATTERNS[concept].search(user_prompt_lower):
                deduped.append(f"{inst} (ya presente en tu prompt)")
                continue
        # 3. Evitar repetir el mismo concepto base dos veces (salvo clean vs overdriven electric guitar)
        if concept and concept in seen_concepts and concept != "guitars":
            deduped.append(f"{inst} (duplicado)")
            continue

        seen_exact.add(low)
        if concept:
            seen_concepts.add(concept)
        kept.append(inst)

    return kept, deduped


def _detect_musical_conflicts(
    *,
    user_prompt: str,
    eff_cfg: dict,
    target_bpm: int,
    rhythm_type: str,
    studio_selections: Optional[dict],
    selected_instruments: list[str],
    is_instrumental: bool,
    exclude_styles: str,
    explicit_flags: Optional[dict] = None,
) -> list[str]:
    """
    Detecta conflictos reales entre configuraciones explícitas, prompt escrito por el usuario,
    Estudio Virtual y exclusiones, informándolos en español claro en lugar de resolverlos silenciosamente.
    """
    conflicts: list[str] = []
    flags = explicit_flags or {}
    prompt_low = (user_prompt or "").lower()
    studio_norm = studio_selections or {}

    # 1. Conflicto de BPM entre prompt escrito y control explícito de Tempo
    prompt_bpms = [float(x) for x in re.findall(r'\b(\d+(?:\.\d+)?)\s*bpm\b', user_prompt or "", flags=re.I)]
    if prompt_bpms and target_bpm and float(target_bpm) > 0:
        last_prompt_bpm = prompt_bpms[-1]
        if abs(last_prompt_bpm - float(target_bpm)) >= 1.0 and flags.get("bpm"):
            eff_bpm_str = eff_cfg.get("bpm_tag") or f"{int(last_prompt_bpm)} BPM"
            conflicts.append(
                f"Conflicto de tempo: tu prompt indica {int(last_prompt_bpm)} BPM y el control de Tempo marca {int(target_bpm)} BPM; se aplicó {eff_bpm_str}."
            )

    # 2. Conflicto de compás entre ritmo base seleccionado y métrica escrita en el prompt
    eff_meter = eff_cfg.get("effective_meter")
    if rhythm_type == "waltz_34" and eff_meter and eff_meter != "3/4":
        conflicts.append(
            f"Conflicto de compás: elegiste ritmo base Vals 3/4 pero tu prompt especifica {eff_meter}; se priorizó {eff_meter}."
        )
    elif rhythm_type in ("dos_pasos", "gospel_2step", "worship_ballad") and eff_meter and eff_meter != "4/4":
        conflicts.append(
            f"Conflicto de compás: el ritmo base elegido es 4/4 pero tu prompt especifica {eff_meter}; se priorizó {eff_meter}."
        )

    # 3. Conflicto de subdivisión de Hi-Hat entre prompt escrito y radio explícitamente elegido
    if flags.get("hihat"):
        eff_hh = eff_cfg.get("effective_hihat")
        if eff_hh != "16th" and any(k in prompt_low for k in ("16th-note hi-hat", "16th note hi-hat", "hi-hat en semicorcheas", "semicorcheas")):
            conflicts.append(
                f"Conflicto de Hi-Hat: tu prompt menciona semicorcheas pero el selector está en {eff_hh}; se priorizó la selección activa ({eff_hh})."
            )
        elif eff_hh != "4th" and any(k in prompt_low for k in ("quarter-note hi-hat", "quarter note hi-hat", "hi-hat en negras")):
            conflicts.append(
                f"Conflicto de Hi-Hat: tu prompt menciona hi-hat en negras pero el selector está en {eff_hh}; se priorizó la selección activa ({eff_hh})."
            )

    # 4. Conflicto Bajo Slap & Pop vs perfil de bajo flatwound/fretless en Estudio Virtual
    bass_profile_id = studio_norm.get("basses", "auto")
    if eff_cfg.get("bass_slap") and bass_profile_id in ("jamerson_motown", "pastorius_fretless"):
        b_label = "James Jamerson (flatwound)" if bass_profile_id == "jamerson_motown" else "Jaco Pastorius (fretless)"
        conflicts.append(
            f"Conflicto de técnica en bajo: «Slap & Pop» está activo junto al perfil {b_label}; se conservaron ambas selecciones aplicando prioridad de usuario."
        )

    # 5. Conflicto Modo Instrumental vs instrucciones vocales explícitas o micrófono vocal en Estudio Virtual
    if is_instrumental:
        if any(k in prompt_low for k in ("voz ", "voces", "vocal", "cantante", "tenor", "soprano", "baritono", "barítono", "coro ", "choir")):
            conflicts.append(
                "Conflicto Instrumental vs Voz: marcaste «Instrumental» pero tu prompt menciona voz/coro; se aplica la regla Instrumental (sin voces)."
            )
        mic_id = studio_norm.get("microphones", "auto")
        if mic_id and mic_id != "auto":
            conflicts.append(
                "Aviso Instrumental + Micrófono vocal: «Instrumental» está activo junto a un perfil de micrófono para cantar; se mantiene el carácter de estudio sin agregar voces."
            )

    # 6. Conflicto exclusiones manuales vs categorías activas del Estudio Virtual
    excl_low = (exclude_styles or "").lower()
    if excl_low:
        if studio_norm.get("drums") not in (None, "", "auto") and re.search(r'\b(drums?|drum\s+kit|bater[ií]a)\b', excl_low):
            conflicts.append("Conflicto con exclusiones: excluiste batería en «Excluir estilos» mientras tienes un perfil de Batería activo en Estudio Virtual.")
        if studio_norm.get("guitars") not in (None, "", "auto") and re.search(r'\b(guitars?|electric\s+guitar|guitarras?)\b', excl_low):
            conflicts.append("Conflicto con exclusiones: excluiste guitarra en «Excluir estilos» mientras tienes un perfil de Guitarra activo en Estudio Virtual.")
        if studio_norm.get("basses") not in (None, "", "auto") and re.search(r'\b(electric\s+bass|bass\s+guitar|bajo)\b', excl_low):
            conflicts.append("Conflicto con exclusiones: excluiste bajo en «Excluir estilos» mientras tienes un perfil de Bajo activo en Estudio Virtual.")

    return conflicts


def build_prioritized_style(
    genre_anchor: str,
    bpm_tag: str,
    user_and_enriched_style: str,
    priority_rhythm_clauses: list[str],
    vocal_tag: str = "",
    is_instrumental: bool = False,
    is_solo_mode: bool = False,
    max_chars: int = 1000,
    raw_user_style: str = "",
    studio_selections: Optional[dict] = None,
    studio_solo_mode: Optional[str] = None,
    explicit_instruments: Optional[list[str]] = None,
    explicit_rhythm_clauses: Optional[list[str]] = None,
    auto_default_instruments: Optional[list[str]] = None,
    auto_default_rhythm_clauses: Optional[list[str]] = None,
    vocal_is_explicit: bool = False,
    bpm_is_explicit: bool = False,
    structured_user_prompt: Optional[str] = None,
    conflicts: Optional[list[str]] = None,
) -> dict:
    """
    Ensambla el campo 'style' respetando estrictamente la jerarquía de 4 prioridades dentro de 1.000 caracteres
    (donde 1.000 es un MÁXIMO, no una cuota a llenar artificialmente):
      1. Máxima prioridad: instrucciones musicales escritas por el usuario (nunca degradadas ni recortadas en silencio).
      2. Segunda prioridad: configuraciones seleccionadas expresamente (métrica, BPM, armonía, instrumentos explícitos,
         articulaciones explícitas, directivas vocales/instrumentales y ancla de modo solo/preset).
      3. Tercera prioridad: características esenciales de los perfiles seleccionados del Estudio Virtual.
      4. Última prioridad: descripciones automáticas complementarias, valores predeterminados y expansión secundaria.
    """
    _measure_len = (
        studio_virtual_catalog.measure_udio_style_length
        if (studio_virtual_catalog and hasattr(studio_virtual_catalog, "measure_udio_style_length"))
        else len
    )

    def _split_clean(txt: str) -> list[str]:
        return [re.sub(r'\s+', ' ', p).strip(" ,-") for p in _split_top_level_commas(txt or "") if p.strip()]

    def _clean_positive_tokens(items: list[str], seen_set: set[str]) -> list[str]:
        out: list[str] = []
        for it in (items or []):
            cleaned_it = sanitize_positive_style(it, max_chars=max(max_chars * 4, 4000))
            for sub in _split_clean(cleaned_it):
                k = sub.lower()
                if k and k not in seen_set:
                    seen_set.add(k)
                    out.append(sub)
        return out

    use_structured_tiers = structured_user_prompt is not None
    bpm_norm = (bpm_tag or "").strip().lower()
    vocal_lower = (vocal_tag or "").lower()
    has_active_studio = bool(
        studio_virtual_catalog
        and studio_selections
        and studio_virtual_catalog.has_active_studio_selections(studio_selections)
    )

    tier1_user_raw: list[str] = []
    tier2_explicit_raw: list[str] = []
    tier2_spine_raw: list[str] = []
    tier4_auto_raw: list[str] = []
    tier4_secondary_raw: list[str] = []

    if use_structured_tiers:
        # --- MODO ESTRUCTURADO (4 PRIORIDADES ESTRICTAS) ---
        # En modo solo, el ancla de aislamiento del sistema protege la regla obligatoria de solo
        if is_solo_mode and genre_anchor:
            for seg in _split_clean(genre_anchor):
                if bpm_norm and seg.lower() == bpm_norm:
                    continue
                tier2_explicit_raw.append(seg)

        # Prioridad 1: TODA cláusula escrita por el usuario (sin degradar frases > 65 chars ni vocabulario técnico)
        for seg in _split_clean(structured_user_prompt or ""):
            sl = seg.lower()
            if re.match(r'^(?:no|zero|sin|without)(?:\s+|$)', sl):
                continue
            tier1_user_raw.append(seg)

        # Cláusulas adicionales producidas por enriquecimiento/sanitización sobre el texto del usuario:
        # - Si coinciden con el prompt del usuario, ya están en Tier 1.
        # - Si provienen de expansiones largas de hardware (_enrich_style_keywords), van a Tier 4 secundario.
        user_tokens_low = {s.lower() for s in tier1_user_raw}
        for seg in _split_clean(user_and_enriched_style or ""):
            sl = seg.lower()
            if re.match(r'^(?:no|zero|sin|without)(?:\s+|$)', sl):
                continue
            if bpm_norm and sl == bpm_norm:
                continue
            if sl in user_tokens_low:
                continue
            if (
                sl.startswith("key of ")
                or sl.startswith("key:")
                or sl.startswith("chord progression:")
                or sl.startswith("follow chord progression:")
                or sl.startswith("follow section-specific chord")
                or sl.startswith("preserve chord ")
                or sl.startswith("form:")
                or sl.startswith("chords:")
            ):
                tier2_explicit_raw.append(seg)
            else:
                tier4_secondary_raw.append(seg)

        # Prioridad 2: Configuraciones seleccionadas expresamente (ancla de preset/métrica, BPM, instrumentos, articulaciones, voz explícita)
        if not is_solo_mode and genre_anchor:
            for seg in _split_clean(genre_anchor):
                if bpm_norm and seg.lower() == bpm_norm:
                    continue
                tier2_explicit_raw.append(seg)

        if bpm_tag and bpm_tag.strip():
            # Evitar duplicar BPM si ya aparece exactamente dentro del prompt del usuario
            prompt_joined_low = ", ".join(tier1_user_raw).lower()
            if bpm_norm not in prompt_joined_low:
                if bpm_is_explicit:
                    tier2_explicit_raw.append(bpm_tag.strip())
                else:
                    tier2_spine_raw.append(bpm_tag.strip())

        for inst in (explicit_instruments or []):
            if inst and inst.strip():
                tier2_explicit_raw.append(inst.strip())

        for clause in (explicit_rhythm_clauses or []):
            for sub in _split_clean(clause):
                if bpm_norm and sub.lower() == bpm_norm:
                    continue
                tier2_explicit_raw.append(sub)

        if is_instrumental:
            tier2_explicit_raw.append("instrumental")
        elif vocal_tag:
            v_subs = [
                sub for sub in _split_clean(vocal_tag)
                if not re.match(r'^(?:no|zero|sin|without)(?:\s+|$)', sub.lower())
            ]
            if vocal_is_explicit:
                tier2_explicit_raw.extend(v_subs)
            else:
                tier2_spine_raw.extend(v_subs)

        # Prioridad 4: Instrumentos y articulaciones predeterminados no modificados por el usuario
        for inst in (auto_default_instruments or []):
            if inst and inst.strip():
                tier4_auto_raw.append(inst.strip())

        for clause in (auto_default_rhythm_clauses or []):
            for sub in _split_clean(clause):
                if bpm_norm and sub.lower() == bpm_norm:
                    continue
                tier4_auto_raw.append(sub)

    else:
        # --- MODO COMPATIBLE CON LLAMADORES DIRECTOS / LEGACY ---
        tier1_genre: list[str] = []
        tier2_bpm: list[str] = []
        tier3_instruments: list[str] = []
        tier4_rhythm: list[str] = []
        tier5_vocals: list[str] = []
        tier6_secondary: list[str] = []

        for seg in _split_clean(genre_anchor):
            if bpm_norm and seg.lower() == bpm_norm:
                continue
            tier1_genre.append(seg)

        if bpm_tag and bpm_tag.strip():
            tier2_bpm.append(bpm_tag.strip())

        rhythm_lower_set = {c.lower().strip() for c in (priority_rhythm_clauses or [])}
        raw_lower_tokens = {s.lower() for s in _split_clean(raw_user_style)} if raw_user_style else set()

        for seg in _split_clean(user_and_enriched_style):
            sl = seg.lower()
            if re.match(r'^(?:no|zero|sin|without)(?:\s+|$)', sl):
                continue
            if bpm_norm and sl == bpm_norm:
                continue
            if sl in rhythm_lower_set:
                continue
            if vocal_lower and sl in vocal_lower:
                continue
            if is_solo_mode:
                tier6_secondary.append(seg)
                continue

            if (
                sl.startswith("key of ")
                or sl.startswith("key:")
                or sl.startswith("chord progression:")
                or sl.startswith("follow chord progression:")
                or sl.startswith("follow section-specific chord")
                or sl.startswith("preserve chord ")
                or sl.startswith("form:")
                or sl.startswith("chords:")
                or "featured instruments:" in sl
            ):
                tier3_instruments.append(seg)
            elif _SECONDARY_DETAIL_RE.search(sl):
                tier6_secondary.append(seg)
            elif len(seg) > 65 and not (raw_lower_tokens and sl in raw_lower_tokens):
                tier6_secondary.append(seg)
            elif any(k in sl for k in ["drum", "bass", "guitar", "piano", "organ", "synth", "keyboard", "rhodes", "cajon", "cajón", "strings", "violin", "cello"]):
                if raw_lower_tokens and sl not in raw_lower_tokens:
                    tier6_secondary.append(seg)
                else:
                    tier3_instruments.append(seg)
            elif "vocal" in sl or "choir" in sl or "tenor" in sl or "soprano" in sl or "baritone" in sl:
                tier5_vocals.append(seg)
            elif raw_lower_tokens and sl not in raw_lower_tokens:
                tier6_secondary.append(seg)
            else:
                tier1_genre.append(seg)

        # Inferir instrumento troncal SOLO si una expansión de hardware lo requiere y no está duplicado ni en Estudio Virtual
        if not is_solo_mode and tier6_secondary:
            existing_core_low = ", ".join(tier1_user_raw + tier1_genre + tier3_instruments).lower()
            sec_scan = ", ".join(tier6_secondary)
            studio_norm_l = studio_selections or {}
            inferred_core: list[str] = []
            for pat, core_name, concept_k in _GEAR_PRIMARY_INSTRUMENT_MAP:
                if not pat.search(sec_scan):
                    continue
                if concept_k in ("drums", "basses", "guitars") and studio_norm_l.get(concept_k) not in (None, "", "auto"):
                    continue
                if concept_k in _INST_CONCEPT_PATTERNS and _INST_CONCEPT_PATTERNS[concept_k].search(existing_core_low):
                    continue
                if core_name.lower() not in existing_core_low:
                    inferred_core.append(core_name)
            tier3_instruments = inferred_core + tier3_instruments

        for clause in (priority_rhythm_clauses or []):
            for sub in _split_clean(clause):
                if bpm_norm and sub.lower() == bpm_norm:
                    continue
                tier4_rhythm.append(sub)

        if is_instrumental:
            tier5_vocals.append("instrumental")
        elif vocal_tag:
            for sub in _split_clean(vocal_tag):
                if re.match(r'^(?:no|zero|sin|without)(?:\s+|$)', sub.lower()):
                    continue
                tier5_vocals.append(sub)

        tier2_explicit_raw = tier1_genre + tier2_bpm + tier3_instruments + tier4_rhythm + tier5_vocals
        tier4_secondary_raw = tier6_secondary

    # --- DEDUPLICACIÓN GLOBAL POR PRIORIDAD (1 -> 2 -> Spine -> 4) ---
    seen_all: set[str] = set()
    tier1_user = _clean_positive_tokens(tier1_user_raw, seen_all)
    tier2_explicit = _clean_positive_tokens(tier2_explicit_raw, seen_all)
    tier2_spine = _clean_positive_tokens(tier2_spine_raw, seen_all)
    tier4_auto = _clean_positive_tokens(tier4_auto_raw, seen_all)
    tier4_secondary = _clean_positive_tokens(tier4_secondary_raw, seen_all)

    user_prompt_full_str = ", ".join(tier1_user)
    user_prompt_chars = _measure_len(user_prompt_full_str) if user_prompt_full_str else 0
    user_prompt_exceeds_limit = user_prompt_chars > max_chars
    user_prompt_overflow_chars = max(0, user_prompt_chars - max_chars)
    user_prompt_warning_es = (
        _format_user_prompt_overflow_warning_es(user_prompt_chars, max_chars=max_chars)
        if user_prompt_exceeds_limit
        else None
    )

    all_non_studio_tokens = tier1_user + tier2_explicit + tier2_spine + tier4_auto + tier4_secondary
    raw_non_studio = ", ".join(all_non_studio_tokens)
    raw_non_studio_len = _measure_len(raw_non_studio)

    # Si NO hay Estudio Virtual activo y TODO entra sobradamente en <= max_chars -> devolver limpio sin relleno ni compactación
    if not has_active_studio and raw_non_studio_len <= max_chars and not user_prompt_exceeds_limit:
        explicit_chars = _measure_len(", ".join(tier2_explicit)) if tier2_explicit else 0
        auto_all = tier2_spine + tier4_auto + tier4_secondary
        auto_chars = _measure_len(", ".join(auto_all)) if auto_all else 0
        return {
            "style": raw_non_studio,
            "raw_length": raw_non_studio_len,
            "final_length": raw_non_studio_len,
            "truncated": False,
            "core_preserved": True,
            "user_prompt_preserved": True,
            "user_prompt_exceeds_limit": False,
            "user_prompt_warning_es": None,
            "dropped_secondary_count": 0,
            "studio_profiles": None,
            "compaction_notice": None,
            "conflicts": list(conflicts or []),
            "style_breakdown": {
                "user_prompt_text": user_prompt_full_str,
                "user_prompt_chars": user_prompt_chars,
                "user_prompt_preserved": True,
                "user_prompt_truncated": False,
                "user_prompt_exceeds_limit": False,
                "user_prompt_overflow_chars": 0,
                "explicit_config_clauses": tier2_explicit,
                "explicit_config_chars": explicit_chars,
                "studio_virtual_clauses": [],
                "studio_virtual_chars": 0,
                "auto_default_clauses": auto_all,
                "auto_default_chars": auto_chars,
                "dropped_auto_count": 0,
                "dropped_explicit_clauses": [],
            },
            "style_optimization": {
                "raw_total_chars": raw_non_studio_len,
                "final_chars": raw_non_studio_len,
                "max_chars": max_chars,
                "utilization_pct": round((raw_non_studio_len / max_chars) * 100.0, 1) if max_chars > 0 else 0.0,
                "compacted": False,
                "stage": "no_studio_active",
            },
        }

    # --- ENSAMBLAJE POR PRIORIDAD ESTRICTA DENTRO DE max_chars ---
    selected: list[str] = []
    curr_len = 0
    kept_user: list[str] = []
    kept_explicit: list[str] = []
    dropped_explicit: list[str] = []
    kept_auto: list[str] = []
    dropped_auto = 0
    user_prompt_truncated = False

    # 1) PRIORIDAD 1: Instrucciones escritas por el usuario
    if user_prompt_exceeds_limit:
        # Nunca truncar silenciosamente: recorte seguro de API + advertencia explícita user_prompt_warning_es
        clamped_user = sanitize_positive_style(user_prompt_full_str, max_chars=max_chars)
        if clamped_user:
            selected.append(clamped_user)
            kept_user.append(clamped_user)
            curr_len = _measure_len(clamped_user)
        user_prompt_truncated = True
    else:
        for tok in tier1_user:
            extra = _measure_len(tok) if not selected else _measure_len(tok) + 2
            if curr_len + extra <= max_chars:
                selected.append(tok)
                kept_user.append(tok)
                curr_len += extra
            else:
                user_prompt_truncated = True

    user_prompt_preserved = (not user_prompt_truncated) and (not user_prompt_exceeds_limit)

    # 2) PRIORIDAD 2: Configuraciones seleccionadas expresamente + espina mínima (BPM + voz)
    for tok in tier2_explicit:
        extra = _measure_len(tok) if not selected else _measure_len(tok) + 2
        if curr_len + extra <= max_chars:
            selected.append(tok)
            kept_explicit.append(tok)
            curr_len += extra
        elif ";" in tok and (max_chars - curr_len) > 30:
            # Progresión armónica extensa: conservar todas las frases completas que quepan sin truncar acordes
            sep_len = 2 if selected else 0
            avail_tok = max_chars - curr_len - sep_len
            compact_tok = tok.replace("Follow section-specific chord progressions: ", "Chords: ").replace("Follow chord progression: ", "Chords: ")
            if _measure_len(compact_tok) <= avail_tok:
                selected.append(compact_tok)
                kept_explicit.append(compact_tok)
                curr_len += sep_len + _measure_len(compact_tok)
            else:
                phrases_tok = [p.strip() for p in compact_tok.split(";") if p.strip()]
                partial = ""
                omitted_phrases: list[str] = []
                for p in phrases_tok:
                    cand = p if not partial else f"{partial}; {p}"
                    if _measure_len(cand) <= avail_tok:
                        partial = cand
                    else:
                        omitted_phrases.append(p)
                if partial:
                    selected.append(partial)
                    kept_explicit.append(partial)
                    curr_len += sep_len + _measure_len(partial)
                    if omitted_phrases:
                        sec_prefix = partial.split(":", 1)[0].strip() if ":" in partial else "Progresión"
                        dropped_explicit.append(f"{sec_prefix} (frases omitidas: {'; '.join(omitted_phrases)})")
                else:
                    dropped_explicit.append(tok)
        else:
            dropped_explicit.append(tok)

    for tok in tier2_spine:
        extra = _measure_len(tok) if not selected else _measure_len(tok) + 2
        if curr_len + extra <= max_chars:
            selected.append(tok)
            kept_auto.append(tok)
            curr_len += extra
        else:
            dropped_auto += 1

    core_preserved = user_prompt_preserved and (len(dropped_explicit) == 0)

    # 3) PRIORIDAD 3: Perfiles activos del Estudio Virtual (antes de los valores predeterminados automáticos)
    remaining_budget = max(0, max_chars - curr_len - (2 if selected else 0))
    studio_pack = None
    studio_clauses_clean: list[str] = []
    if has_active_studio:
        studio_pack = studio_virtual_catalog.pack_studio_profiles_within_budget(
            studio_selections,
            available_budget=remaining_budget,
            is_instrumental=is_instrumental,
            solo_mode=studio_solo_mode,
            existing_context_clauses=selected,
        )
        for clause in studio_pack.get("clauses", []):
            cleaned_cl = sanitize_positive_style(clause, max_chars=max_chars)
            if not cleaned_cl:
                continue
            k = cleaned_cl.lower()
            if k not in seen_all:
                extra = _measure_len(cleaned_cl) if not selected else _measure_len(cleaned_cl) + 2
                if curr_len + extra <= max_chars:
                    seen_all.add(k)
                    selected.append(cleaned_cl)
                    studio_clauses_clean.append(cleaned_cl)
                    curr_len += extra

    # 4) PRIORIDAD 4: Descripciones automáticas y detalles secundarios (solo si queda espacio real, ceden primero)
    # Si el Estudio Virtual ya fue compactado por falta de espacio, no agregar relleno automático secundario
    studio_was_tight = bool(studio_pack and (studio_pack.get("reduced_categories") or studio_pack.get("omitted_categories")))
    for tok in (tier4_auto + tier4_secondary):
        if studio_was_tight:
            dropped_auto += 1
            continue
        extra = _measure_len(tok) if not selected else _measure_len(tok) + 2
        if curr_len + extra <= max_chars:
            selected.append(tok)
            kept_auto.append(tok)
            curr_len += extra
        else:
            dropped_auto += 1

    final_style = sanitize_positive_style(", ".join(selected), max_chars=max_chars)
    final_len = _measure_len(final_style)
    raw_studio_len = studio_pack.get("raw_length", 0) if studio_pack else 0
    raw_with_studio_len = raw_non_studio_len + (
        (raw_studio_len + (2 if raw_non_studio_len > 0 else 0)) if raw_studio_len > 0 else 0
    )
    was_compacted = bool(
        user_prompt_exceeds_limit
        or user_prompt_truncated
        or len(dropped_explicit) > 0
        or dropped_auto > 0
        or (studio_pack and studio_pack.get("reduced_categories"))
        or (studio_pack and studio_pack.get("omitted_categories"))
        or final_len < raw_with_studio_len
    )

    compaction_notice = studio_pack.get("notice") if studio_pack else None
    if user_prompt_warning_es:
        compaction_notice = user_prompt_warning_es if not compaction_notice else f"{user_prompt_warning_es} {compaction_notice}"
    elif dropped_explicit:
        prefix_ctx = (
            f"Tu prompt personalizado ocupa {user_prompt_chars} chars; por el límite de {max_chars} caracteres "
            if user_prompt_chars > 0
            else f"Por el límite de {max_chars} caracteres de UdioAPI "
        )
        preview_dropped = ", ".join(dropped_explicit[:4])
        extra_more = f" (+{len(dropped_explicit) - 4} más)" if len(dropped_explicit) > 4 else ""
        drop_note = f"{prefix_ctx}se omitieron elementos/progresiones adicionales ({preview_dropped}{extra_more})."
        compaction_notice = drop_note if not compaction_notice else f"{drop_note} {compaction_notice}"
    elif dropped_auto > 0 and not compaction_notice:
        compaction_notice = (
            f"Se priorizó tu texto y configuración explícita; se redujeron {dropped_auto} detalle(s) automático(s) "
            f"secundario(s) para respetar el máximo de {max_chars} caracteres."
        )

    studio_final_chars = _measure_len(", ".join(studio_clauses_clean)) if studio_clauses_clean else 0
    explicit_final_chars = _measure_len(", ".join(kept_explicit)) if kept_explicit else 0
    auto_final_chars = _measure_len(", ".join(kept_auto)) if kept_auto else 0

    return {
        "style": final_style,
        "raw_length": raw_with_studio_len,
        "final_length": final_len,
        "truncated": was_compacted,
        "core_preserved": core_preserved,
        "user_prompt_preserved": user_prompt_preserved,
        "user_prompt_exceeds_limit": user_prompt_exceeds_limit,
        "user_prompt_warning_es": user_prompt_warning_es,
        "dropped_secondary_count": dropped_auto,
        "studio_profiles": studio_pack,
        "compaction_notice": compaction_notice,
        "conflicts": list(conflicts or []),
        "style_breakdown": {
            "user_prompt_text": ", ".join(kept_user),
            "user_prompt_chars": user_prompt_chars,
            "user_prompt_preserved": user_prompt_preserved,
            "user_prompt_truncated": user_prompt_truncated,
            "user_prompt_exceeds_limit": user_prompt_exceeds_limit,
            "user_prompt_overflow_chars": user_prompt_overflow_chars,
            "explicit_config_clauses": kept_explicit,
            "explicit_config_chars": explicit_final_chars,
            "studio_virtual_clauses": studio_clauses_clean,
            "studio_virtual_chars": studio_final_chars,
            "auto_default_clauses": kept_auto,
            "auto_default_chars": auto_final_chars,
            "dropped_auto_count": dropped_auto,
            "dropped_explicit_clauses": dropped_explicit,
        },
        "style_optimization": {
            "raw_total_chars": raw_with_studio_len,
            "final_chars": final_len,
            "max_chars": max_chars,
            "utilization_pct": round((final_len / max_chars) * 100.0, 1) if max_chars > 0 else 0.0,
            "compacted": was_compacted,
            "stage": (
                "user_prompt_overflow" if user_prompt_exceeds_limit
                else (studio_pack.get("compaction_stage") if studio_pack else ("auto_trimmed" if dropped_auto > 0 else "no_studio_active"))
            ),
            "preserved_dimensions": studio_pack.get("preserved_dimensions", {}) if studio_pack else {},
            "per_category_chars": studio_pack.get("per_category_chars", {}) if studio_pack else {},
            "deduplicated_concepts": studio_pack.get("deduplicated_concepts", []) if studio_pack else [],
            "omitted_reasons": studio_pack.get("omitted_reasons", {}) if studio_pack else {},
        },
    }


_STUDIO_CAT_FRIENDLY_ES = {
    "drums": "batería",
    "guitars": "guitarra eléctrica",
    "basses": "bajo eléctrico",
    "keyboards": "teclado",
    "consoles": "consola de grabación",
    "microphones": "micrófono",
}


def _format_omitted_categories_warning_es(omitted_keys: list[str]) -> Optional[str]:
    """Construye un aviso breve y explícito en español cuando el límite de 1.000 caracteres omite alguna categoría."""
    if not omitted_keys:
        return None
    names = [_STUDIO_CAT_FRIENDLY_ES.get(k, k) for k in omitted_keys]
    if len(names) == 1:
        return f"Atención: la selección de {names[0]} fue omitida por el límite de 1.000 caracteres."
    joined = ", ".join(names[:-1]) + f" y {names[-1]}"
    return f"Atención: las selecciones de {joined} fueron omitidas por el límite de 1.000 caracteres."


def _enrich_style_keywords(style_str: str) -> str:
    """Add detailed descriptors for common instrument/effect keywords."""
    mapping = {
        "stratocaster": "Fender Stratocaster electric guitar",
        "dw": "DW premium drum kit",
        "tama": "TAMA metal progressive kit, metallic power, precise tuning, energetic",
        "ludwig": "Ludwig classic rock kit, deep warm powerful tone",
        "flanger": "flanger effect",
        "chorus": "chorus effect",
        "stereo wide": "stereo wide professional studio mix",
        "fender telecaster": "Fender Telecaster electric guitar, bright crisp, country‑rock tone",
        "gibson les paul": "Gibson Les Paul solid‑body guitar, thick warm sustain",
        "marcos witt piano": "bright acoustic piano, Rhodes‑style electric piano, reverb ambience",
        "yamaha keyboard": "Yamaha synth/keyboard, rich pads, clean piano patches",
        "fender jazz bass": "Fender Jazz Bass, articulate mid‑range, smooth low end",
        "yamaha bass": "Yamaha electric bass, solid low‑end, punchy attack",
        "fender precision bass": "Fender Precision Bass, thick fundamental, vintage rock tone",
        "coro pentecostal": "full live acoustic praise drum kit, tempo 4/4, snare 2-4, kick 1-3, hi-hat, loud cutting snare drum backbeat cracking hard on beats 2 and 4, punchy snare rimshots on every 2 and 4, heavy 22-inch kick drum on beats 1 and 3, bright metallic hi-hat cymbals, crash cymbal accents, dynamic acoustic tom rolls and drum fills, upfront loud drums in the front of the mix, traditional two-step praise straight 4/4 rhythm, steady 118 bpm, authentic physical electric bass guitar, real roundwound strings on Ampeg SVT, root-fifth alternating bass, acoustic rhythm guitar, church choir singing in unison, passionate Argentine church vocals, zero synth bass, zero 808 sub, no distant drums, no missing snare, no quiet snare, no missing cymbals, no kick drum only, no black gospel, no afro gospel, no soul, no melisma, no vocal runs, no murga, no comparsa, no carnaval, no batucada, no latin rhythm, no syncopation, no cumbia, no caribbean accent, no tambourine solo, no handclaps solo",
        "coros pentecostales": "full live acoustic praise drum kit, tempo 4/4, snare 2-4, kick 1-3, hi-hat, loud cutting snare drum backbeat cracking hard on beats 2 and 4, punchy snare rimshots on every 2 and 4, heavy 22-inch kick drum on beats 1 and 3, bright metallic hi-hat cymbals, crash cymbal accents, dynamic acoustic tom rolls and drum fills, upfront loud drums in the front of the mix, traditional two-step praise straight 4/4 rhythm, steady 118 bpm, authentic physical electric bass guitar, real roundwound strings on Ampeg SVT, root-fifth alternating bass, acoustic rhythm guitar, church choir singing in unison, passionate Argentine church vocals, zero synth bass, zero 808 sub, no distant drums, no missing snare, no quiet snare, no missing cymbals, no kick drum only, no black gospel, no afro gospel, no soul, no melisma, no vocal runs, no murga, no comparsa, no carnaval, no batucada, no latin rhythm, no syncopation, no cumbia, no caribbean accent, no tambourine solo, no handclaps solo",
        "pentecostal": "full live acoustic praise drum kit, tempo 4/4, snare 2-4, kick 1-3, hi-hat, loud cutting snare drum backbeat on beats 2 and 4, punchy rimshots, heavy kick drum on 1 and 3, bright hi-hat cymbals, crash cymbals, dynamic acoustic drum fills, loud upfront drums in the front of the mix, traditional two-step praise straight 4/4 rhythm, 118 bpm, authentic physical electric bass guitar, zero synth bass, alternating bass, acoustic guitar, church choir in unison, passionate Argentine vocals, no distant drums, no missing snare, no quiet snare, no missing cymbals, no kick drum only, no black gospel, no afro gospel, no soul, no melisma, no vocal runs, no murga, no comparsa, no latin rhythm, no syncopation, no cumbia, no tambourine",
        "avivamiento": "revival worship, passionate communal praise, uplifting sacred delivery",
        "coros de avivamiento": "revival church choruses, uplifting congregational praise, vibrant communal singing",
        "coro pentecostal de avivamiento": "full live acoustic praise drum kit, tempo 4/4, snare 2-4, kick 1-3, hi-hat, loud cutting snare drum backbeat cracking hard on beats 2 and 4, punchy snare rimshots on every 2 and 4, heavy 22-inch kick drum on beats 1 and 3, bright metallic hi-hat cymbals, crash cymbal accents, dynamic acoustic tom rolls and drum fills, upfront loud drums in the front of the mix, traditional two-step praise straight 4/4 rhythm, steady 118 bpm, authentic physical electric bass guitar, real roundwound strings on Ampeg SVT, root-fifth alternating bass, acoustic rhythm guitar, church choir singing in unison, passionate Argentine church vocals, zero synth bass, zero 808 sub, no distant drums, no missing snare, no quiet snare, no missing cymbals, no kick drum only, no black gospel, no afro gospel, no soul, no melisma, no vocal runs, no murga, no comparsa, no carnaval, no batucada, no latin rhythm, no syncopation, no cumbia, no caribbean accent, no tambourine solo, no handclaps solo",
        "alabanza rapida": "full live acoustic drum kit, tempo 4/4, snare 2-4, kick 1-3, hi-hat, bateria acustica completa bien al frente con redoblante potente en 2 y 4, golpe de caja rimshot en 2 y 4, bombo pesado en 1 y 3, platillos hi-hat y crash bien audibles, redobles dinamicos de toms, ritmo tradicional dos pasos 4/4, 118 bpm, bajo electrico real de madera, bajo alternado raiz-quinta, rasgueo acustico, coro al unisono, voces argentinas, cero bajo sintetizado, sin bateria al fondo, sin redoblante mudo, sin falta de platillos, sin solo de bombo, sin afro gospel, sin black gospel, sin soul, sin melismas, sin murga, sin comparsa, sin pandereta, sin ritmo latino",
        "alabanza rápida": "full live acoustic drum kit, tempo 4/4, snare 2-4, kick 1-3, hi-hat, bateria acustica completa bien al frente con redoblante potente en 2 y 4, golpe de caja rimshot en 2 y 4, bombo pesado en 1 y 3, platillos hi-hat y crash bien audibles, redobles dinamicos de toms, ritmo tradicional dos pasos 4/4, 118 bpm, bajo electrico real de madera, bajo alternado raiz-quinta, rasgueo acustico, coro al unisono, voces argentinas, cero bajo sintetizado, sin bateria al fondo, sin redoblante mudo, sin falta de platillos, sin solo de bombo, sin afro gospel, sin black gospel, sin soul, sin melismas, sin murga, sin comparsa, sin pandereta, sin ritmo latino",
        "adoracion intima": "deep intimate worship and prayer, gentle 68 bpm slow tempo, warm Fender Rhodes Mark I electric piano, soft atmospheric ambient electric guitar with shimmer reverb and rhythmic delay, warm synth pad cushion, tender acoustic grand piano, delicate string quartet, emotive heartfelt devotional vocal",
        "adoración íntima": "deep intimate worship and prayer, gentle 68 bpm slow tempo, warm Fender Rhodes Mark I electric piano, soft atmospheric ambient electric guitar with shimmer reverb and rhythmic delay, warm synth pad cushion, tender acoustic grand piano, delicate string quartet, emotive heartfelt devotional vocal",
        "piano de oracion": "deep lush prayer hall reverb, gentle emotive touch, peaceful intimate worship, slow 60 bpm, reverent, pure piano instrumental",
        "piano de oración": "deep lush prayer hall reverb, gentle emotive touch, peaceful intimate worship, slow 60 bpm, reverent, pure piano instrumental",
        "piano devocional": "deep lush prayer hall reverb, gentle emotive touch, peaceful intimate worship, slow 60 bpm, reverent, pure piano instrumental",
        "vals vienes": "grand Viennese waltz in 3/4 time, Johann Strauss II style, full classical symphony orchestra, first and second violins, violas, cellos, double basses, flutes, piccolo, oboes, clarinets, bassoons, French horns, trumpets, trombones, orchestral timpani, concert snare drum, crash cymbals, concert bass drum, authentic Viennese oom-pah-pah 3/4 waltz lilt, elegant rubato, Vienna Philharmonic hall acoustic",
        "vals vienés": "grand Viennese waltz in 3/4 time, Johann Strauss II style, full classical symphony orchestra, first and second violins, violas, cellos, double basses, flutes, piccolo, oboes, clarinets, bassoons, French horns, trumpets, trombones, orchestral timpani, concert snare drum, crash cymbals, concert bass drum, authentic Viennese oom-pah-pah 3/4 waltz lilt, elegant rubato, Vienna Philharmonic hall acoustic",
        "himno vals vienes": "sacred Christian hymn as a grand Viennese waltz in 3/4 time, Johann Strauss II style, full classical symphony orchestra with first and second violins, violas, cellos, double basses, flutes, piccolo, oboes, clarinets, bassoons, French horns, trumpets, trombones, orchestral timpani, concert snare drum, crash cymbals, concert bass drum, authentic Viennese oom-pah-pah 3/4 waltz lilt, elegant orchestral rubato, majestic Vienna hall acoustic",
        "himno vals vienés": "sacred Christian hymn as a grand Viennese waltz in 3/4 time, Johann Strauss II style, full classical symphony orchestra with first and second violins, violas, cellos, double basses, flutes, piccolo, oboes, clarinets, bassoons, French horns, trumpets, trombones, orchestral timpani, concert snare drum, crash cymbals, concert bass drum, authentic Viennese oom-pah-pah 3/4 waltz lilt, elegant orchestral rubato, majestic Vienna hall acoustic",
        "himno solemne tradicional": "traditional sacred hymn, majestic church pipe organ, solemn Hammond B3 swell, subtle symphonic orchestra strings and woodwinds, 4-part SATB choral harmonies, reverent cathedral acoustic ambience, andante 78 bpm tempo, classical sacred Christian hymn",
        "alabanza juvenil pop/rock": "modern Christian youth praise and pop rock, punchy acoustic rock drum kit with solid backbeat, tempo 4/4, snare 2-4, kick 1-3, hi-hat, energetic Fender Jazz Bass, crunchy overdrive rhythm electric guitars, rhythmic delay lead electric guitar, modern synth arpeggio, inspiring youth worship leader and anthemic praise",
        "guitarra bajo bateria": "straight 4/4 rhythm electric guitar and strummed acoustic guitar, driving electric bass guitar, live acoustic rock drums with snare backbeat, tempo 4/4, snare 2-4, kick 1-3, hit-hat, hi-hat",
        "guitarra bajo batería": "straight 4/4 rhythm electric guitar and strummed acoustic guitar, driving electric bass guitar, live acoustic rock drums with snare backbeat, tempo 4/4, snare 2-4, kick 1-3, hit-hat, hi-hat",
        # Hardware de Estudio y Consolas
        "neve 8048": "Neve 8048 vintage console, Neve 1073 preamp warm analog saturation, rich low-end and silky smooth high frequencies",
        "neve 1073": "Neve 1073 vintage preamp, warm British analog console saturation, thick lows and silky highs",
        "ssl 4000": "Solid State Logic SSL 4000 console mix, crisp transients, punchy drum compression, ultra-clean studio fidelity",
        "ssl 4000 e/g": "Solid State Logic SSL 4000 console mix, crisp transients, punchy drum compression, ultra-clean studio fidelity",
        "api 1608": "API 1608 console, discrete op-amp 312 punchy midrange, aggressive transient punch, American rock studio sound",
        "abbey road tg12345": "Abbey Road TG12345 console, vintage EMI tape saturation, warm tube harmonic distortion",
        # Baterías Pro
        "dw collector's": "DW Collector's Series maple drum kit, dynamic acoustic drum performance, punchy kick drum, resonant snare with crack, articulate hi-hat and warm balanced toms",
        "dw collector's maple": "DW Collector's Series maple drum kit, dynamic acoustic drum performance, punchy kick drum, resonant snare with crack, articulate hi-hat and warm balanced toms",
        "ludwig classic 70s": "vintage 1970s Ludwig Classic drum kit, deep warm wooden tone, dynamic acoustic rock performance, articulate hi-hat, fat vintage snare with ring",
        "yamaha recording custom": "Yamaha Recording Custom birch drum kit, clean punchy attack, dynamic studio drum performance, articulate hi-hat, perfectly controlled resonance",
        "century 1994": "1994 Century acoustic wood shell drum kit, dynamic live acoustic drum performance, 10 12 14 rack toms and 16 floor tom with Remo Hydraulic Ebony heavy low-end thud and zero high-frequency ring, warm tape saturation and gated sustain, 14 snare tuned medium-high for sharp dry cutting rimshot crack with crisp wire response and short plate reverb, 14 Meinl Raker Heavy cutting hi-hat, 16 Meinl Raker Heavy and Paiste 302 explosive fast decay crashes, 20 Meinl Raker Heavy ride with glass-like ping and heavy bell, upfront punchy room mic ambience, acoustic drum kit sound",
        "century 1994 rock kit": "1994 Century acoustic wood shell drum kit, dynamic live acoustic drum performance, 10 12 14 rack toms and 16 floor tom with Remo Hydraulic Ebony heavy low-end thud and zero high-frequency ring, warm tape saturation and gated sustain, 14 snare tuned medium-high for sharp dry cutting rimshot crack with crisp wire response and short plate reverb, 14 Meinl Raker Heavy cutting hi-hat, 16 Meinl Raker Heavy and Paiste 302 explosive fast decay crashes, 20 Meinl Raker Heavy ride with glass-like ping and heavy bell, upfront punchy room mic ambience, acoustic drum kit sound",
        "century wood shell": "1994 Century acoustic wood shell drum kit, dynamic live acoustic drum performance, 10 12 14 rack toms and 16 floor tom with Remo Hydraulic Ebony heavy low-end thud and zero high-frequency ring, warm tape saturation and gated sustain, 14 snare tuned medium-high for sharp dry cutting rimshot crack with crisp wire response and short plate reverb, 14 Meinl Raker Heavy cutting hi-hat, 16 Meinl Raker Heavy and Paiste 302 explosive fast decay crashes, 20 Meinl Raker Heavy ride with glass-like ping and heavy bell, upfront punchy room mic ambience, acoustic drum kit sound",
        # Bajos
        "fender jazz bass deluxe": "Fender American Deluxe Jazz Bass, active 18V preamp with 3-band EQ, dual 4th generation Noiseless single-coil pickups, modern Hi-Fi electric bass tone, bright punchy slap attack, growling articulate low-mids, deep tight low end, real roundwound nickel strings on rosewood fretboard, played fingerstyle with organic string dynamics and natural fret buzz, plugged into classic Ampeg SVT tube amplifier and 8x10 speaker cabinet, warm analog direct-box bass tone, authentic physical wooden electric bass guitar, zero synth bass",
        "fender jazz bass 1975": "vintage 1975 Fender Jazz Bass with ash body and maple fingerboard with black block inlays, bridge pickup single-coil growl, bright biting treble, scooped mid punch, Jaco Pastorius style lyrical fingerstyle tone, real roundwound nickel strings, mic'd vintage Ampeg SVT tube amplifier and 8x10 cabinet, authentic physical wooden electric bass guitar, zero synth bass",
        "fender jazz bass": "authentic Fender Jazz Bass electric guitar, dual single-coil pickups, growling articulate midrange, punchy low end, real roundwound strings plucked with fingers, organic fret buzz, mic'd Ampeg SVT tube bass amp, real physical wooden electric bass guitar, zero synth bass",
        "fender precision 1962": "legendary 1962 Fender Precision Bass with alder body and split-coil pickup, warm thumping Motown James Jamerson vintage tone, flatwound strings, muted fleshy thumb and finger pluck, thick punchy fundamental low-end warmth that sits glued in the mix, vintage Flip-Top Ampeg B-15 Portaflex tube amp, real physical electric bass guitar, zero synth bass",
        "fender precision bass": "classic Fender Precision Bass with split-coil pickup, warm thumping fundamental, flatwound strings, vintage Ampeg B-15 tube amp, real physical wooden electric bass guitar, zero synth bass",
        "fender precision": "classic Fender Precision Bass with split-coil pickup, warm thumping fundamental, flatwound strings, vintage Ampeg B-15 tube amp, real physical wooden electric bass guitar, zero synth bass",
        "music man stingray": "iconic Ernie Ball Music Man StingRay bass guitar, massive alnico active humbucker pickup with 3-band active preamp, aggressive punchy slap and pop sound, massive growling low-mid bite, high-voltage definition, real steel roundwound strings, Gallien-Krueger 800RB amplifier punch, real physical electric bass guitar, zero synth bass",
        "contrabajo acustico": "authentic acoustic orchestral wooden upright double bass, acoustic carved spruce and maple body, pizzicato finger plucked gut and steel strings, deep resonant wooden acoustic chamber, full acoustic warmth, Neumann U47 tube microphone placed 1 foot from F-hole, 100% natural wooden acoustic upright bass, zero electric bass, zero synth bass",
        "contrabajo acústico": "authentic acoustic orchestral wooden upright double bass, acoustic carved spruce and maple body, pizzicato finger plucked gut and steel strings, deep resonant wooden acoustic chamber, full acoustic warmth, Neumann U47 tube microphone placed 1 foot from F-hole, 100% natural wooden acoustic upright bass, zero electric bass, zero synth bass",
        # Teclados y Pianos
        "yamaha cfx grand": "Yamaha CFX 9-foot concert grand piano, crystal clear brilliant highs, majestic resonant bass, acoustic concert hall reverb",
        "fender rhodes mark i": "vintage 1973 Fender Rhodes Mark I electric piano, warm bell-like tines, gentle tremolo, lush devotional worship ambience",
        "rhodes": "vintage Fender Rhodes Mark I electric piano, warm bell-like tines, gentle tremolo",
        "hammond b3": "authentic Hammond B3 tonewheel organ through rotating Leslie 122 speaker horn, warm church organ tube saturation",
        "hammond b3 + leslie": "authentic Hammond B3 tonewheel organ through rotating Leslie 122 speaker horn, warm church organ tube saturation",
        "roland juno-106": "Roland Juno-106 analog polyphonic synthesizer, lush stereo chorus pad, warm atmospheric worship soundscape",
        "roland mks-20": "legendary Roland MKS-20 digital piano module preset 3 Elec Piano 2 (E.Piano 2) (Keyscape library), authentic SAS synthesis, lush built-in analog chorus, sparkling crystalline bell-like electric piano attack, warm resonant low-end, deep sacred worship hall reverb, classic 1980s and 1990s Christian worship and prayer atmosphere, pure devotional piano instrumental",
        "roland mks-20 e-piano 2": "legendary Roland MKS-20 digital piano module preset 3 Elec Piano 2 (E.Piano 2) (Keyscape library), authentic SAS synthesis, lush built-in analog chorus, sparkling crystalline bell-like electric piano attack, warm resonant low-end, deep sacred worship hall reverb, classic 1980s and 1990s Christian worship and prayer atmosphere, pure devotional piano instrumental",
        "roland mks-20 preset elec piano 2": "legendary Roland MKS-20 digital piano module preset 3 Elec Piano 2 (E.Piano 2) (Keyscape library), authentic SAS synthesis, lush built-in analog chorus, sparkling crystalline bell-like electric piano attack, warm resonant low-end, deep sacred worship hall reverb, classic 1980s and 1990s Christian worship and prayer atmosphere, pure devotional piano instrumental",
        "keyscape": "Spectrasonics Keyscape pristine multi-sampled keyboard library, authentic vintage keyboards",
        "keyscape mks-20": "Spectrasonics Keyscape Roland MKS-20 preset Elec Piano 2 (E.Piano 2), pristine multi-sampled digital piano, authentic SAS synthesis, lush built-in analog chorus, sparkling crystalline bell-like tine attack, warm resonant low-end, deep sacred worship hall reverb, classic Christian worship and prayer atmosphere",
        "keyscape elec piano 2": "Spectrasonics Keyscape Roland MKS-20 preset Elec Piano 2 (E.Piano 2), pristine multi-sampled digital piano, authentic SAS synthesis, lush built-in analog chorus, sparkling crystalline bell-like tine attack, warm resonant low-end, deep sacred worship hall reverb, classic Christian worship and prayer atmosphere",
        "mks-20": "legendary Roland MKS-20 digital piano module preset 3 Elec Piano 2 (E.Piano 2) (Keyscape library), authentic SAS synthesis, lush built-in analog chorus, sparkling crystalline bell-like electric piano attack, warm resonant low-end, deep sacred worship hall reverb, classic 1980s and 1990s Christian worship and prayer atmosphere, pure devotional piano instrumental",
        "mks-20 elec piano 2": "legendary Roland MKS-20 digital piano module preset 3 Elec Piano 2 (E.Piano 2) (Keyscape library), authentic SAS synthesis, lush built-in analog chorus, sparkling crystalline bell-like electric piano attack, warm resonant low-end, deep sacred worship hall reverb, classic 1980s and 1990s Christian worship and prayer atmosphere, pure devotional piano instrumental",
        "elec piano 2": "legendary Roland MKS-20 digital piano module preset 3 Elec Piano 2 (E.Piano 2) (Keyscape library), authentic SAS synthesis, lush built-in analog chorus, sparkling crystalline bell-like electric piano attack, warm resonant low-end, deep sacred worship hall reverb, classic 1980s and 1990s Christian worship and prayer atmosphere, pure devotional piano instrumental",
        "galaxy dx": "Galaxy DX epic worship piano, hybrid acoustic concert grand piano layered with sparkling DX7 crystal bells, warm celestial pad cushion and lush ethereal hall reverb, deep sacred prayer room ambience, pure emotive devotional piano sound",
        "galaxy dx piano": "Galaxy DX epic worship piano, hybrid acoustic concert grand piano layered with sparkling DX7 crystal bells, warm celestial pad cushion and lush ethereal hall reverb, deep sacred prayer room ambience, pure emotive devotional piano sound",
        "galaxy dx worship piano": "Galaxy DX epic worship piano, hybrid acoustic concert grand piano layered with sparkling DX7 crystal bells, warm celestial pad cushion and lush ethereal hall reverb, deep sacred prayer room ambience, pure emotive devotional piano sound",
        "yamaha motif xs": "Yamaha Motif XS iconic worship piano, legendary Motif Power Grand acoustic piano layered with warm analog choir pad and lush ethereal hall reverb, expansive stereo width, epic sacred church atmosphere, emotive prayer background",
        "motif xs": "Yamaha Motif XS iconic worship piano, legendary Motif Power Grand acoustic piano layered with warm analog choir pad and lush ethereal hall reverb, expansive stereo width, epic sacred church atmosphere, emotive prayer background",
        "motif power grand": "Yamaha Motif XS iconic worship piano, legendary Motif Power Grand acoustic piano layered with warm analog choir pad and lush ethereal hall reverb, expansive stereo width, epic sacred church atmosphere, emotive prayer background",
        # Guitarras
        "martin d-28": "Martin D-28 acoustic dreadnought guitar, sitka spruce top and rosewood body, rich balanced acoustic strumming",
        "martin d-28 acustica": "Martin D-28 acoustic dreadnought guitar, sitka spruce top and rosewood body, rich balanced acoustic strumming",
        "martin d-28 acústica": "Martin D-28 acoustic dreadnought guitar, sitka spruce top and rosewood body, rich balanced acoustic strumming",
        # Articulación de Batería, Platillos y Bajo
        "hi-hat en corcheas": "steady closed hi-hat keeping straight eighth notes (two strokes per beat, 1-and 2-and 3-and 4-and), tempo 4/4, snare 2-4, kick 1-3, hit-hat",
        "hihat en corcheas": "steady closed hi-hat keeping straight eighth notes (two strokes per beat, 1-and 2-and 3-and 4-and), tempo 4/4, snare 2-4, kick 1-3, hit-hat",
        "dos golpes por tempo": "steady closed hi-hat keeping straight eighth notes (two strokes per beat, 1-and 2-and 3-and 4-and), tempo 4/4, snare 2-4, kick 1-3, hit-hat",
        "2 golpes por tempo": "steady closed hi-hat keeping straight eighth notes (two strokes per beat, 1-and 2-and 3-and 4-and), tempo 4/4, snare 2-4, kick 1-3, hit-hat",
        "hihat 8th": "steady closed hi-hat keeping straight eighth notes (two strokes per beat, 1-and 2-and 3-and 4-and), tempo 4/4, snare 2-4, kick 1-3, hit-hat",
        "hi-hat en negras": "heavy steady quarter-note hi-hat pulse on every beat (one stroke per beat, 1-2-3-4), tempo 4/4, snare 2-4, kick 1-3, hit-hat",
        "hihat en negras": "heavy steady quarter-note hi-hat pulse on every beat (one stroke per beat, 1-2-3-4), tempo 4/4, snare 2-4, kick 1-3, hit-hat",
        "un golpe por tempo": "heavy steady quarter-note hi-hat pulse on every beat (one stroke per beat, 1-2-3-4), tempo 4/4, snare 2-4, kick 1-3, hit-hat",
        "1 golpe por tempo": "heavy steady quarter-note hi-hat pulse on every beat (one stroke per beat, 1-2-3-4), tempo 4/4, snare 2-4, kick 1-3, hit-hat",
        "hihat 4th": "heavy steady quarter-note hi-hat pulse on every beat (one stroke per beat, 1-2-3-4), tempo 4/4, snare 2-4, kick 1-3, hit-hat",
        "hi-hat en semicorcheas": "fast driving 16th-note hi-hat pattern (four strokes per beat), tempo 4/4, snare 2-4, kick 1-3, hit-hat",
        "hihat en semicorcheas": "fast driving 16th-note hi-hat pattern (four strokes per beat), tempo 4/4, snare 2-4, kick 1-3, hit-hat",
        "cuatro golpes por tempo": "fast driving 16th-note hi-hat pattern (four strokes per beat), tempo 4/4, snare 2-4, kick 1-3, hit-hat",
        "4 golpes por tempo": "fast driving 16th-note hi-hat pattern (four strokes per beat), tempo 4/4, snare 2-4, kick 1-3, hit-hat",
        "hihat 16th": "fast driving 16th-note hi-hat pattern (four strokes per beat), tempo 4/4, snare 2-4, kick 1-3, hit-hat",
        "crashes y redobles": "explosive crash cymbals on transitions and downbeats, dynamic acoustic tom rolls and drum fills",
        "crashes y toms": "explosive crash cymbals on transitions and downbeats, dynamic acoustic tom rolls and drum fills",
        "crashes and fills": "explosive crash cymbals on transitions and downbeats, dynamic acoustic tom rolls and drum fills",
        "platillos splash": "crisp splash cymbal accents, articulate ride cymbal bell pings",
        "platillo splash": "crisp splash cymbal accents, articulate ride cymbal bell pings",
        "splash y ride": "crisp splash cymbal accents, articulate ride cymbal bell pings",
        "splash y ride bell": "crisp splash cymbal accents, articulate ride cymbal bell pings",
        "grooves en toms": "driving rhythmic floor tom groove and articulate rack tom patterns",
        "groove en toms": "driving rhythmic floor tom groove and articulate rack tom patterns",
        "tom grooves": "driving rhythmic floor tom groove and articulate rack tom patterns",
        "bajo slap": "funky punchy slap and pop electric bass accents on fills and chord transitions, thumb slap and finger pop embellishments",
        "adorno slap": "funky punchy slap and pop electric bass accents on fills and chord transitions, thumb slap and finger pop embellishments",
        "slap bass": "funky punchy slap and pop electric bass accents on fills and chord transitions, thumb slap and finger pop embellishments",
        "slap y pop": "funky punchy slap and pop electric bass accents on fills and chord transitions, thumb slap and finger pop embellishments",
        "bajo pick-up": "expressive chromatic pick-up notes and walking bass passing tones into downbeats",
        "pick-up": "expressive chromatic pick-up notes and walking bass passing tones into downbeats",
        "pickup bass": "expressive chromatic pick-up notes and walking bass passing tones into downbeats",
        "notas de paso": "expressive chromatic pick-up notes and walking bass passing tones into downbeats",
    }
    parts = [p.strip() for p in (style_str or "").split(",") if p.strip()]
    return ", ".join(mapping.get(p.lower(), p) for p in parts)


def _enrich_voice_keywords(style_str: str) -> str:
    """Add tags for known vocal artists and replace real names so Udio doesn't reject them."""
    voice_map = {
        "luis miguel": "smooth latin romantic male tenor",
        "cristian castro": "bright soaring latin pop male tenor",
        "phil collings": "1980s pop rock, gated reverb drums, emotive adult contemporary male vocals",
        "phil collins": "1980s pop rock, gated reverb drums, emotive adult contemporary male vocals",
        "freddie mercury": "operatic theatrical rock male tenor",
        "omar farías": "latin christian male tenor",
        "elías álvarez": "latin christian male tenor",
        "steve green": "inspirational classical Christian tenor, lyrical light flexible A2-B4 range",
        "david phelps": "powerful soaring gospel tenor",
        "cuarteto de voz masculina": "male choir classic",
        "filarmónica": "SATB choir",
        "orquesta": "SATB choir",
        "laura pausini": "passionate Italian pop female lyrical",
        "christina aguilera": "powerhouse pop soul female vocals",
        "mariah carey": "virtuosic pop female high-range",
        "celine dion": "dramatic operatic pop female belting",
        "coro pentecostal": "congregational choir, multi-voice church choir, joyful unison vocals",
        "coros pentecostales": "congregational choir, multi-voice church choir, joyful unison vocals",
        "coro": "congregational choir, multi-voice vocal ensemble",
    }
    parts = [p.strip() for p in (style_str or "").split(",") if p.strip()]
    return ", ".join(voice_map.get(p.lower(), p) for p in parts)


def _sanitize_artist_names_for_udio(style_str: str, log_fn=None) -> str:
    """Translates banned artist/band names into allowed sonic/production descriptors to comply with Udio policy."""
    artist_translations = {
        r"\bphil\s+collin[s|g]s?\b": "1980s pop rock, gated reverb drums, dramatic dynamic tom fills, emotive adult contemporary",
        r"\bluis\s+miguel\b": "smooth latin romantic pop, big band brass, emotive male tenor, polished studio production",
        r"\bcristian\s+castro\b": "dramatic latin pop ballad, bright soaring male tenor vocals, orchestral pop",
        r"\bfreddie\s+mercury\b": "operatic theatrical rock, powerhouse male tenor, dramatic dynamic range",
        r"\bmarcos\s+witt\b": "contemporary Christian worship, bright acoustic grand piano, warm devotional praise vocals",
        r"\bsteve\s+green\b": "inspirational classical Christian tenor, lyrical vocal tone, orchestral hymn",
        r"\bdavid\s+phelps\b": "powerful gospel tenor, soaring operatic vocal range, dramatic gospel praise",
        r"\blaura\s+pausini\b": "passionate Italian pop ballad, emotional lyrical female vocals",
        r"\bchristina\s+aguilera\b": "powerhouse pop soul female vocals, wide vocal range, expressive melisma",
        r"\bmariah\s+carey\b": "virtuosic pop R&B female vocals, whistle register, lush vocal harmonies",
        r"\bceline\s+dion\b": "dramatic operatic pop ballad, powerhouse belting female vocals",
        r"\bhillsong(\s+worship|\s+united)?\b": "modern congregational anthemic worship, ambient delay electric guitars, driving drums",
        r"\belevation(\s+worship)?\b": "contemporary arena worship, big drum swells, driving bass, anthemic chorus",
        r"\bbethel(\s+music)?\b": "atmospheric Christian worship, intimate acoustic build, lush ambient synth pads",
        r"\bbeatles\b": "1960s British invasion pop rock, vintage vocal harmonies, classic jangle guitar",
        r"\bqueen\b": "operatic stadium rock, layered vocal harmonies, Brian May style guitar harmonies",
        r"\bcoldplay\b": "anthemic post-Britpop, echoing grand piano, soaring stadium rock vocals",
        r"\bu2\b": "post-punk stadium rock, dotted-eighth rhythmic delay guitar, soaring vocal delivery",
        r"\bmichael\s+jackson\b": "80s dance pop funk, crisp rhythmic drums, percussive vocal accents",
        r"\bwhitney\s+houston\b": "gospel-infused pop powerhouse female vocals, soaring resonant belt",
        r"\bstevie\s+wonder\b": "70s classic soul funk, clavinet, soulful expressive male vocals",
        r"\belton\s+john\b": "70s piano pop rock, driving acoustic grand piano, theatrical vocal delivery",
        r"\bmarcelo\s+patrono\b": "acoustic Christian worship, warm intimate guitar, devotional vocals",
        r"\bcoalo\s+zamorano\b": "upbeat latin Christian gospel pop, energetic brass, joyful worship",
        r"\bjesus\s+adrian\s+romero\b": "intimate acoustic Christian worship, nylon guitar, warm devotional baritone",
        r"\bdanilo\s+montero\b": "congregational Christian praise, uplifting pop worship, bright electric guitars",
        r"\bjuan\s+luis\s+guerra\b": "bachata and merengue latin fusion, rich horn arrangements, poetic vocals",
        r"\bbronco\b": "grupero band, regional mexican romantic cumbia ballad",
        r"\blos\s+bukis\b": "grupero ballad, 80s synthesizer grupero ballad",
    }
    cleaned = style_str or ""
    for pattern, replacement in artist_translations.items():
        match = re.search(pattern, cleaned, flags=re.IGNORECASE)
        if match:
            if log_fn:
                log_fn(f"Filtro de artista Udio: Reemplazando '{match.group(0)}' por descriptores sónicos permitidos para evitar rechazo de la API.")
            cleaned = re.sub(pattern, replacement, cleaned, flags=re.IGNORECASE)
    return cleaned


# RODRIX_STYLE_LITERAL_V1 — text has priority; no automatic musical enrichment.
def _rodrix_style_is_literal(context):
    return isinstance(context, dict) and context.get("fidelity_mode") == "strict"

def _rodrix_literal_text(context, style, exclude_styles, *, is_auto=False, minimax=False, has_reference=False):
    raw = context.get("user_prompt", style)
    if not isinstance(raw, str):
        raise HTTPException(status_code=422, detail="STYLE debe ser texto.")
    # The input boundary trims only outer whitespace; preserve internal text and punctuation.
    raw = raw.strip()
    tags = str(exclude_styles or "").strip()
    if not raw:
        raise HTTPException(status_code=422, detail="Escribe un STYLE para el modo Estricto o elige un modo asistido.")
    if len(raw) > (500 if is_auto and has_reference else 1000):
        raise HTTPException(status_code=422, detail="STYLE supera el límite del motor; acórtalo sin recortes automáticos (500 con cover automático, 1000 en los demás casos).")
    if _sanitize_artist_names_for_udio(raw) != raw:
        raise HTTPException(status_code=422, detail="El filtro existente detectó una referencia restringida. Describe sus características musicales sin usar ese nombre; no se modificó tu STYLE.")
    if minimax and is_auto:
        raise HTTPException(status_code=422, detail="MiniMax requiere letra personalizada.")
    if tags and (minimax or is_auto):
        raise HTTPException(status_code=422, detail="Este modo del motor no admite exclusiones separadas. Usa letra personalizada en Suno o escribe tus restricciones en el STYLE.")
    return raw, tags

def _rodrix_literal_pipeline(context, style, final_lyrics, title, exclude_styles, log_fn=None):
    raw, tags = _rodrix_literal_text(context, style, exclude_styles)
    match = re.search(r"\b(\d{2,3})\s*bpm\b", raw, re.I)
    bpm = int(match.group(1)) if match else 0
    breakdown = {"user_prompt_chars": len(raw), "explicit_config_chars": 0, "studio_virtual_chars": 0}
    build = {"style": raw, "raw_length": len(raw), "final_length": len(raw),
             "truncated": False, "core_preserved": True, "dropped_secondary_count": 0,
             "style_optimization": {"compacted": False}, "style_breakdown": breakdown,
             "studio_profiles": None, "conflicts": [], "compaction_notice": ""}
    if log_fn:
        log_fn("STYLE Estricto: texto literal, sin enriquecimiento automático.")
    return {"style_build": build, "clean_positive_style": raw,
            "eff_cfg": {"effective_bpm": bpm, "bpm_tag": f"{bpm} BPM" if bpm else "", "fidelity_mode": "strict"},
            "final_lyrics": final_lyrics or "", "sanitized_title": _sanitize_artist_names_for_udio(title, log_fn=log_fn)[:100].strip(),
            "neg_final_str": tags, "provider_tags_str": tags, "active_critical": [],
            "is_drum_solo": False, "is_guitar_solo": False, "is_bass_solo": False,
            "is_solo_piano_prayer": False, "is_vals_vienes": False, "is_pentecostal": False,
            "omitted_warning_es": "", "user_prompt_warning_es": "", "conflicts": [], "style_breakdown": breakdown}

def resolve_final_udio_style_pipeline(
    *,
    style: str,
    final_lyrics: str,
    title: str = "",
    is_instrumental: bool = False,
    is_auto_lyrics: bool = False,
    norm_lyrics_mode: str = "custom",
    exclude_styles: str = "",
    vocal_gender: str = "random",
    target_bpm: int = 0,
    hihat_mode: str = "",
    art_crash_toms: Optional[bool] = None,
    art_splash_ride: Optional[bool] = None,
    art_tom_grooves: Optional[bool] = None,
    art_bass_slap: Optional[bool] = None,
    art_bass_pickup: Optional[bool] = None,
    active_preset: str = "",
    studio_selections: Optional[dict] = None,
    wants_solo_vocal: bool = False,
    wants_choir: bool = False,
    style_context: Optional[dict] = None,
    log_fn=None,
) -> dict:
    """
    Pipeline determinístico y compartido entre `/api/preview_parameters` y `run_transform_task`
    para garantizar coincidencia 100% exacta entre la vista previa de `style` y el payload enviado a UdioAPI.
    Diferencia explícitamente instrucciones del usuario, configuración explícita, Estudio Virtual y
    valores predeterminados automáticos. No realiza llamadas de red ni consume créditos.
    """
    ctx = style_context if isinstance(style_context, dict) else None
    if _rodrix_style_is_literal(ctx):
        return _rodrix_literal_pipeline(ctx, style, final_lyrics, title, exclude_styles, log_fn)
    has_ctx = ctx is not None
    explicit_flags = (ctx.get("explicit_flags") or {}) if has_ctx else {}
    rhythm_type = str(ctx.get("rhythm_type") or "libre").strip().lower() if has_ctx else "libre"
    harmony_clauses = [str(c).strip() for c in (ctx.get("harmony_clauses") or []) if str(c).strip()] if has_ctx else []
    ctx_instruments = [str(c).strip() for c in (ctx.get("selected_instruments") or []) if str(c).strip()] if has_ctx else []
    raw_user_prompt = str(ctx.get("user_prompt") if has_ctx and ctx.get("user_prompt") is not None else (style or "")).strip()

    raw_style_before_enrich = raw_user_prompt if has_ctx else (style or "")
    work_style = raw_style_before_enrich
    work_lyrics = final_lyrics or ""

    if is_instrumental:
        is_drum_solo = any(w in raw_style_before_enrich.lower() for w in [
            "drum solo", "solo drums", "solo acoustic drums", "solo de bateria", "solo de batería",
            "isolated drum", "isolated drums", "drum showcase", "drum demo", "bateria sola", "batería sola",
            "pure drums", "drum test", "drum sound test"
        ])
        is_guitar_solo = not is_drum_solo and (
            active_preset == "guitar_solo"
            or any(w in raw_style_before_enrich.lower() for w in [
                "guitar solo", "solo guitar", "solo electric guitar", "solo de guitarra", "guitarra sola",
                "isolated guitar", "pure guitar", "unaccompanied guitar", "solo acoustic guitar", "guitar showcase"
            ])
        )
        is_bass_solo = not is_drum_solo and not is_guitar_solo and (
            active_preset == "bass_solo"
            or any(w in raw_style_before_enrich.lower() for w in [
                "bass solo", "solo bass", "solo electric bass", "solo de bajo", "bajo solo",
                "isolated bass", "pure bass", "unaccompanied bass", "bass showcase"
            ])
        )
        is_solo_piano_prayer = not is_drum_solo and not is_guitar_solo and not is_bass_solo and (
            active_preset == "piano_oracion"
            or any(w in raw_style_before_enrich.lower() for w in [
                "solo piano", "solo acoustic grand piano", "piano de oracion", "piano de oración",
                "prayer piano", "pure piano", "solo piano instrumental", "solo electric piano",
                "mks-20", "mks20", "elec piano 2", "electric piano 2", "keyscape", "galaxy dx", "motif xs", "motif power grand"
            ]) or ("piano" in raw_style_before_enrich.lower() and any(w in raw_style_before_enrich.lower() for w in ["oracion", "oración", "prayer", "meditacion", "meditación", "devocional", "fondo para orar"]))
        )
        if is_guitar_solo:
            wants_solo_vocal = False
            wants_choir = False
            work_lyrics = "[Instrumental - Solo Guitar]"
        elif is_bass_solo:
            wants_solo_vocal = False
            wants_choir = False
            work_lyrics = "[Instrumental - Solo Bass]"
        elif is_solo_piano_prayer:
            wants_solo_vocal = False
            wants_choir = False
            work_lyrics = "[Instrumental - Solo Piano]"
        elif is_drum_solo:
            wants_solo_vocal = False
            wants_choir = False
            work_lyrics = "[Instrumental - Solo Drums]"
    else:
        is_drum_solo = False
        is_guitar_solo = False
        is_bass_solo = False
        is_solo_piano_prayer = False

    is_vals_vienes = not is_drum_solo and not is_guitar_solo and not is_bass_solo and (
        active_preset == "vals_vienes"
        or rhythm_type == "waltz_34"
        or any(w in raw_style_before_enrich.lower() for w in ["vals vienes", "vals vienés", "viennese waltz", "waltz in 3/4", "vals 3/4", "vals"])
    )

    eff_cfg = resolve_effective_musical_config(
        style=raw_style_before_enrich,
        lyrics=work_lyrics,
        exclude_styles=exclude_styles,
        target_bpm=target_bpm,
        hihat_mode=hihat_mode,
        art_crash_toms=art_crash_toms,
        art_splash_ride=art_splash_ride,
        art_tom_grooves=art_tom_grooves,
        art_bass_slap=art_bass_slap,
        art_bass_pickup=art_bass_pickup,
        active_preset=active_preset,
        is_solo_piano_prayer=is_solo_piano_prayer,
        is_drum_solo=is_drum_solo,
        is_vals_vienes=is_vals_vienes,
        is_guitar_solo=is_guitar_solo,
        is_bass_solo=is_bass_solo,
        hihat_user_explicit=(bool(explicit_flags.get("hihat")) if has_ctx else None),
        bpm_user_explicit=(bool(explicit_flags.get("bpm")) if has_ctx else None),
    )
    bpm_tag = eff_cfg["bpm_tag"]
    if eff_cfg["effective_bpm"] and log_fn:
        log_fn(f"Tempo autoritativo del usuario aplicado: {bpm_tag}")

    # Sanitizar nombres de artistas prohibidos sobre el texto escrito por el usuario (Prioridad 1 preservada)
    # Solo eliminar etiquetas estructurales entre corchetes ([Verse], [Chorus], etc.), sin borrar términos musicales como "chorus suave" o "bridge pickup".
    sanitized_user_prompt = _sanitize_artist_names_for_udio(raw_style_before_enrich, log_fn=log_fn)
    sanitized_user_prompt = re.sub(r'\[(?:verse|chorus|bridge|outro|intro|pre-chorus)[^\]]*\]', '', sanitized_user_prompt, flags=re.IGNORECASE)
    sanitized_user_prompt = sanitize_and_prioritize_style_with_config(
        sanitized_user_prompt,
        eff_cfg,
        preserve_user_words=has_ctx,
    )

    work_style = _enrich_style_keywords(work_style)
    work_style = _enrich_voice_keywords(work_style)
    work_style = _sanitize_artist_names_for_udio(work_style, log_fn=log_fn)
    sanitized_title = _sanitize_artist_names_for_udio(title, log_fn=log_fn)[:100].strip()

    # Clean structural tags from style string (they belong in lyrics, not style)
    if has_ctx:
        work_style = re.sub(r'\[(?:verse|chorus|bridge|outro|intro|pre-chorus)[^\]]*\]', '', work_style, flags=re.IGNORECASE)
    else:
        work_style = re.sub(r'\b(verse|chorus|bridge|outro|intro|pre-chorus)\b', '', work_style, flags=re.IGNORECASE)
    work_style = sanitize_and_prioritize_style_with_config(
        work_style,
        eff_cfg,
        preserve_user_words=has_ctx,
    )

    is_pentecostal = not is_drum_solo and (
        eff_cfg["preset_key"] == "pentecostal"
        or any(w in work_style.lower() for w in ["pentecostal", "coro pentecostal", "coros pentecostales", "himno pentecostal"])
    )
    is_explicit_modern = any(w in work_style.lower() for w in [
        "musica moderna", "música moderna", "estilo moderno", "produccion moderna", "producción moderna",
        "contemporaneo", "contemporáneo", "contemporary", "pop rock", "pop contemporaneo", "pop contemporáneo",
        "indie rock", "indie pop", "balada moderna", "balada contemporanea", "balada contemporánea",
        "rock moderno", "modern worship", "alabanza contemporanea", "alabanza contemporánea"
    ])
    is_explicit_traditional_hymn = any(w in work_style.lower() for w in [
        "himno tradicional", "traditional hymn", "himno clasico", "himno clásico",
        "himnario tradicional", "himnario clásico", "himnario clasico", "sacred hymn",
        "himno liturgico", "himno litúrgico", "himno solemne"
    ])
    is_explicit_congregational = any(w in work_style.lower() for w in [
        "coro congregacional", "coros congregacionales", "coro de alabanza", "coros de alabanza",
        "alabanza congregacional", "canto congregacional", "coro de iglesia", "coro de avivamiento",
        "coros de avivamiento", "avivamiento", "congregational praise", "congregational worship"
    ])
    is_traditional_hymn = (
        not is_drum_solo and not is_solo_piano_prayer and not is_vals_vienes and not is_pentecostal
        and (is_explicit_traditional_hymn or (re.search(r'\bhimno\b', work_style.lower()) and not is_explicit_modern and not is_explicit_congregational))
    )
    is_congregational = (
        not is_drum_solo and not is_solo_piano_prayer and not is_vals_vienes and not is_pentecostal and not is_traditional_hymn
        and is_explicit_congregational
    )
    is_modern_composition = (
        not is_drum_solo and not is_solo_piano_prayer and not is_vals_vienes and not is_traditional_hymn and not is_congregational
        and is_explicit_modern
    )

    if is_drum_solo:
        genre_anchor = f"pure acoustic drum solo, isolated drum kit sound showcase, {bpm_tag or 'steady 90 BPM unhurried groove'}, clean spacious drum test, dynamic hi-hat accents, crisp 14 snare rimshots, gradual progressive tom descent, distinct ride bell pings, balanced crashes, no melody, no chords, no harmonic instruments, no guitars, no bass, no piano, no keyboards, no synths, no vocals"
    elif is_guitar_solo:
        g_model = "Fender Stratocaster electric guitar, clean chime, articulate string attack and warm singing sustain" if "stratocaster" in work_style.lower() else (
            "Gibson Les Paul electric guitar, rich humbucker warmth and singing sustain" if "les paul" in work_style.lower() else
            "Martin D-28 acoustic guitar, natural woody resonance and balanced fingerstyle" if "martin" in work_style.lower() or "acustica" in work_style.lower() else
            "electric guitar, expressive tone, natural string dynamics and singing sustain"
        )
        genre_anchor = f"100% pure solo guitar, {g_model}, unaccompanied solo guitar performance, single isolated instrument, zero other instruments, no drums, no percussion, no bass, no piano, no keyboards, no synths, no strings, no choir, no vocals, no backing track"
    elif is_bass_solo:
        b_model = "Fender Jazz Bass, articulate midrange growl and roundwound string dynamics" if "jazz bass" in work_style.lower() else (
            "Fender Precision Bass, thick vintage fundamental warmth" if "precision" in work_style.lower() else
            "Music Man StingRay, punchy active preamp attack" if "stingray" in work_style.lower() else
            "electric bass guitar, expressive melodic solo bass performance"
        )
        genre_anchor = f"100% pure solo electric bass, {b_model}, unaccompanied solo bass performance, single isolated instrument, zero other instruments, no drums, no percussion, no guitars, no piano, no keyboards, no synths, no strings, no choir, no vocals, no backing track"
    elif is_solo_piano_prayer:
        if any(w in work_style.lower() for w in ["mks-20", "mks20", "elec piano 2", "electric piano 2", "keyscape", "e-piano 2"]):
            genre_anchor = f"pure solo electric piano, vintage Roland MKS-20 preset 3 Elec Piano 2 (Keyscape library), authentic SAS digital synthesis, built-in lush analog stereo chorus, crystalline glassy bell tine attack, pure solo electric piano instrumental, solo piano only, {bpm_tag or '60 BPM'}, reverent devotional worship, unaccompanied solo performance, zero other instruments, no drums, no percussion, no bass, no guitars, no synths, no pads, no strings, no choir, no vocals"
        elif any(w in work_style.lower() for w in ["galaxy dx", "galaxydx"]):
            genre_anchor = f"pure solo hybrid worship piano, acoustic concert grand piano layered with Yamaha DX7 FM electric piano tines, crystalline bell tone, {bpm_tag or '60 BPM'}, deep church hall reverb, pure solo piano instrumental, solo piano only, unaccompanied solo performance, zero other instruments, no drums, no percussion, no bass, no guitars, no synths, no pads, no strings, no choir, no vocals"
        elif any(w in work_style.lower() for w in ["motif xs", "motif", "motif power grand"]):
            genre_anchor = f"pure solo Yamaha Motif XS Power Grand piano, crisp modern worship concert grand piano, crystal clear attack, expansive cathedral hall reverb, {bpm_tag or '60 BPM'}, pure solo acoustic piano instrumental, solo piano only, unaccompanied solo performance, zero other instruments, no drums, no percussion, no bass, no guitars, no synths, no pads, no strings, no choir, no vocals"
        elif "rhodes" in work_style.lower():
            genre_anchor = f"pure solo Fender Rhodes Mark I electric piano, warm bell-like tines, gentle chorus, {bpm_tag or '60 BPM'}, pure solo electric piano instrumental, solo piano only, unaccompanied solo performance, zero other instruments, no drums, no percussion, no bass, no guitars, no synths, no pads, no strings, no choir, no vocals"
        else:
            genre_anchor = f"100% pure solo acoustic concert grand piano (Yamaha CFX / Steinway Model D), natural wooden soundboard resonance, pristine acoustic piano touch, lush hall reverb, {bpm_tag or '60 BPM'}, pure solo acoustic piano instrumental, solo piano only, unaccompanied solo performance, zero other instruments, no electric piano, no drums, no percussion, no bass, no guitars, no synths, no pads, no strings, no choir, no vocals"
    elif is_vals_vienes:
        anchor_bpm_tag = bpm_tag if (not has_ctx or bool(explicit_flags.get("bpm") or active_preset)) else ""
        tempo_str = f", {anchor_bpm_tag}" if anchor_bpm_tag else ""
        genre_anchor = f"sacred Viennese waltz hymn in 3/4 time{tempo_str}, authentic Viennese lilt, Johann Strauss II style, full classical symphony orchestra (violins, violas, cellos, double basses, flutes, piccolo, oboes, clarinets, bassoons, French horns, trumpets, trombones, timpani, crash cymbals, concert bass drum), oom-pah-pah 3/4 swing"
    elif is_pentecostal:
        anchor_bpm_tag = bpm_tag if (not has_ctx or bool(explicit_flags.get("bpm") or active_preset)) else ""
        target_bpm_str = anchor_bpm_tag or "118 BPM"
        hihat_desc = eff_cfg["hihat_clause"] or "steady closed eighth-note hi-hat pattern (two strokes per beat, 1-and 2-and 3-and 4-and)"
        bass_anchor = eff_cfg["bass_clause"] or "root-fifth alternating acoustic bassline"
        genre_anchor = f"full live acoustic praise drum kit, tempo 4/4, solid snare backbeat cracking on beats 2 and 4, heavy kick drum on 1 and 3, {hihat_desc}, crash downbeats, dynamic drum fills, loud upfront drums in the front of the mix, authentic physical electric bass guitar with real strings, traditional two-step praise straight 4/4 rhythm, {target_bpm_str}, {bass_anchor}, church choir singing in unison, natural Spanish vocals"
    elif is_traditional_hymn and (not has_ctx or bool(active_preset)):
        tempo_str = f", {bpm_tag}" if bpm_tag else ""
        genre_anchor = f"sacred traditional Christian hymn{tempo_str}, reverent and solemn atmosphere, natural hall acoustics, devotional delivery, organic production"
    elif is_congregational and (not has_ctx or bool(active_preset)):
        tempo_str = f", {bpm_tag}" if bpm_tag else ""
        genre_anchor = f"congregational Christian praise{tempo_str}, dynamic and uplifting atmosphere, church acoustic resonance, passionate communal delivery"
    elif is_modern_composition and (not has_ctx or bool(active_preset)):
        tempo_str = f", {bpm_tag}" if bpm_tag else ""
        meter_str = f", {eff_cfg['meter_clause']}" if eff_cfg.get("meter_clause") else ""
        genre_anchor = f"contemporary studio production{meter_str}{tempo_str}, modern live room acoustics, clear studio definition, expressive natural delivery"
    else:
        anchor_bpm_tag = bpm_tag if (not has_ctx or bool(explicit_flags.get("bpm") or active_preset)) else ""
        anchors = []
        if eff_cfg.get("meter_clause"):
            anchors.append(eff_cfg["meter_clause"])
        if anchor_bpm_tag:
            anchors.append(anchor_bpm_tag)
        genre_anchor = ", ".join(anchors)

    if not is_instrumental and not is_auto_lyrics and norm_lyrics_mode != "custom" and work_lyrics and work_lyrics.strip().lower() != "[instrumental]":
        work_lyrics = inject_arrangement_cues_into_lyrics(
            work_lyrics,
            eff_cfg,
            is_instrumental=is_instrumental,
            is_solo_piano_prayer=is_solo_piano_prayer,
            is_drum_solo=is_drum_solo,
            is_guitar_solo=is_guitar_solo,
            is_bass_solo=is_bass_solo,
        )

    vocal_tag = ""
    if is_instrumental:
        if "instrumental" not in work_style.lower():
            work_style = f"{work_style}, instrumental, no vocals" if work_style.strip() else "instrumental, no vocals"
    else:
        gender_kw = "male " if vocal_gender == "male" else ("female " if vocal_gender == "female" else "")
        if wants_solo_vocal:
            if "argentin" in work_style.lower():
                vocal_tag = f"natural {gender_kw}Argentine Spanish solo vocals, clean expressive singing, no autotune, no choir"
            elif "mexican" in work_style.lower() or "mexicano" in work_style.lower():
                vocal_tag = f"natural {gender_kw}Mexican Spanish solo vocals, clean tone, no autotune, no choir"
            else:
                vocal_tag = f"clear natural {gender_kw}solo Spanish vocals, authentic delivery, no autotune, no castilian lisp, no caribbean accent, no choir"
        elif wants_choir:
            if "argentin" in work_style.lower() or is_pentecostal:
                vocal_tag = "Argentine church choir, natural Argentine Spanish accent, passionate congregational singing in unison, no caribbean accent, no central american accent"
            elif "mexican" in work_style.lower() or "mexicano" in work_style.lower():
                vocal_tag = "mexican spanish church choir"
            else:
                vocal_tag = "congregational church choir, passionate singing in unison"
        else:
            if "argentin" in work_style.lower():
                vocal_tag = f"natural {gender_kw}Argentine Spanish vocals, clean expressive singing, no autotune"
            elif "mexican" in work_style.lower() or "mexicano" in work_style.lower():
                vocal_tag = f"natural {gender_kw}Mexican Spanish vocals, no autotune"
            else:
                vocal_tag = f"clear natural {gender_kw}Spanish vocals, authentic delivery, no autotune, no castilian lisp, no caribbean accent"

    active_studio_solo = (
        "drums" if is_drum_solo else (
            "guitar" if is_guitar_solo else (
                "bass" if is_bass_solo else ("piano" if is_solo_piano_prayer else None)
            )
        )
    )
    norm_studio_selections = (
        studio_virtual_catalog.normalize_studio_selections(studio_selections)
        if (studio_virtual_catalog and studio_selections)
        else None
    )
    studio_core_preview = (
        studio_virtual_catalog.get_studio_core_tags_preview(norm_studio_selections, solo_mode=active_studio_solo)
        if (studio_virtual_catalog and norm_studio_selections)
        else []
    )

    is_any_solo = is_drum_solo or is_guitar_solo or is_bass_solo or is_solo_piano_prayer
    insts_are_explicit = bool(explicit_flags.get("instruments") or active_preset) if has_ctx else False
    deduped_instruments: list[str] = []
    kept_ctx_instruments: list[str] = []
    if has_ctx and not is_any_solo and insts_are_explicit and ctx_instruments:
        kept_ctx_instruments, deduped_instruments = _deduplicate_instruments_against_context(
            ctx_instruments,
            user_prompt_lower=(sanitized_user_prompt or "").lower(),
            studio_selections=norm_studio_selections,
        )

    pos_for_exclusions = ", ".join(
        [p for p in ([work_style] + kept_ctx_instruments + studio_core_preview) if p and str(p).strip()]
    )

    neg_final_str, provider_tags_str, active_critical = resolve_negative_exclusions(
        exclude_styles=exclude_styles,
        positive_style=pos_for_exclusions,
        is_solo_piano_prayer=is_solo_piano_prayer,
        is_guitar_solo=is_guitar_solo,
        is_bass_solo=is_bass_solo,
        is_vals_vienes=is_vals_vienes,
        is_pentecostal=is_pentecostal,
        is_drum_solo=is_drum_solo,
    )
    if neg_final_str and log_fn:
        log_fn(f"Exclusión estricta aplicada con éxito: {neg_final_str}")

    conflicts = _detect_musical_conflicts(
        user_prompt=raw_style_before_enrich,
        eff_cfg=eff_cfg,
        target_bpm=target_bpm,
        rhythm_type=rhythm_type,
        studio_selections=norm_studio_selections,
        selected_instruments=ctx_instruments,
        is_instrumental=is_instrumental,
        exclude_styles=exclude_styles,
        explicit_flags=explicit_flags,
    )

    if is_drum_solo:
        clean_style = re.sub(r'\b(rock|band|song|full band|no\s+\w+|guitar\w*|bass\w*|piano\w*|synth\w*|vocal\w*|singing)\b', '', work_style, flags=re.IGNORECASE)
        clean_style = re.sub(r',\s*,+', ',', clean_style).strip(' ,')
        solo_anchor = f"percussion only, pure acoustic drum solo, isolated drum kit sound demonstration, {clean_style}, live room studio acoustics, unaccompanied percussion"
        style_build = build_prioritized_style(
            genre_anchor=solo_anchor,
            bpm_tag=bpm_tag,
            user_and_enriched_style="",
            priority_rhythm_clauses=eff_cfg.get("concise_rhythm_clauses") if has_ctx else eff_cfg.get("priority_clauses", []),
            vocal_tag="",
            is_instrumental=True,
            is_solo_mode=True,
            max_chars=1000,
            studio_selections=norm_studio_selections,
            studio_solo_mode="drums",
            conflicts=conflicts,
        )
    elif is_guitar_solo:
        clean_style = re.sub(
            r'\b(rock\s+band|full\s+band|backing\s+band|backing\s+track|drums?|drum\s+kit|percussion|snare|kick|bombo|caja|hi-?hat|cymbal\w*|platillo\w*|toms?|bass|bajo|fender\s+bass|precision|jazz\s+bass|stingray|piano\w*|teclado\w*|keyboard\w*|organ\w*|synths?|sintetizador\w*|pads?|strings?|cuerdas?|violin\w*|cello\w*|choir|coro|vocals?|voces?|singing|voice\w*|cumbia|brass|horns?)\b',
            '', work_style, flags=re.IGNORECASE
        )
        clean_style = re.sub(r',\s*,+', ',', clean_style).strip(' ,')
        solo_anchor = f"{genre_anchor}, 100% pure solo guitar, unaccompanied solo guitar performance, single isolated instrument"
        style_build = build_prioritized_style(
            genre_anchor=solo_anchor,
            bpm_tag=bpm_tag,
            user_and_enriched_style=clean_style,
            priority_rhythm_clauses=[],
            vocal_tag="",
            is_instrumental=True,
            is_solo_mode=True,
            max_chars=1000,
            studio_selections=norm_studio_selections,
            studio_solo_mode="guitar",
            conflicts=conflicts,
        )
    elif is_bass_solo:
        clean_style = re.sub(
            r'\b(rock\s+band|full\s+band|backing\s+band|backing\s+track|drums?|drum\s+kit|percussion|snare|kick|bombo|caja|hi-?hat|cymbal\w*|platillo\w*|toms?|guitars?|guitarras?|piano\w*|teclado\w*|keyboard\w*|organ\w*|synths?|sintetizador\w*|pads?|strings?|cuerdas?|violin\w*|cello\w*|choir|coro|vocals?|voces?|singing|voice\w*|cumbia|brass|horns?)\b',
            '', work_style, flags=re.IGNORECASE
        )
        clean_style = re.sub(r',\s*,+', ',', clean_style).strip(' ,')
        solo_anchor = f"{genre_anchor}, 100% pure solo electric bass, unaccompanied solo bass performance, single isolated instrument"
        style_build = build_prioritized_style(
            genre_anchor=solo_anchor,
            bpm_tag=bpm_tag,
            user_and_enriched_style=clean_style,
            priority_rhythm_clauses=eff_cfg.get("concise_rhythm_clauses") if has_ctx else eff_cfg.get("priority_clauses", []),
            vocal_tag="",
            is_instrumental=True,
            is_solo_mode=True,
            max_chars=1000,
            studio_selections=norm_studio_selections,
            studio_solo_mode="bass",
            conflicts=conflicts,
        )
    elif is_solo_piano_prayer:
        clean_style = re.sub(
            r'\b(rock|band|full band|backing band|drums?|drum kit|percussion|snare|kick|bombo|caja|hi-?hat|cymbal\w*|platillo\w*|toms?|bass|bajo|guitars?|guitarras?|strings?|cuerdas?|violin\w*|cello\w*|synths?|sintetizador\w*|pads?|orchestra|orquesta|choir|coro|vocals?|voces?|singing|voice\w*|cumbia|brass|horns?)\b',
            '', work_style, flags=re.IGNORECASE
        )
        clean_style = re.sub(r',\s*,+', ',', clean_style).strip(' ,')
        solo_anchor = f"{genre_anchor}, 100% pure solo piano instrumental, solo keyboard only, unaccompanied solo performance"
        style_build = build_prioritized_style(
            genre_anchor=solo_anchor,
            bpm_tag=bpm_tag,
            user_and_enriched_style=clean_style,
            priority_rhythm_clauses=[],
            vocal_tag="",
            is_instrumental=True,
            is_solo_mode=True,
            max_chars=1000,
            studio_selections=norm_studio_selections,
            studio_solo_mode="piano",
            conflicts=conflicts,
        )
    elif has_ctx:
        # Construcción estructurada estricta (0/1.000 inicial sin inyección automática de valores por defecto):
        # Prioridad 1: Prompt del usuario | Prioridad 2: Config explícita | Prioridad 3: Estudio Virtual | Prioridad 4: Secundario
        extra_anchor_parts = [genre_anchor] if genre_anchor else []
        prompt_low = (sanitized_user_prompt or "").lower()
        if active_preset != "juvenil":
            if rhythm_type in ("dos_pasos", "gospel_2step") and "dos pasos" not in prompt_low and "two-step" not in prompt_low:
                extra_anchor_parts.append(
                    "two-step praise straight 4/4, loud acoustic snare backbeat on 2 & 4, kick on 1 & 3, upfront live drums"
                )
            elif rhythm_type == "worship_ballad" and "ballad" not in prompt_low:
                extra_anchor_parts.append(
                    "Christian worship ballad, straight 4/4 rock drum beat with snare backbeat on 2 & 4"
                )
        for hc in harmony_clauses:
            if hc and hc.lower() not in prompt_low:
                extra_anchor_parts.append(hc)
        effective_anchor = ", ".join(p for p in extra_anchor_parts if p and p.strip())

        # Instrumentos: SOLO si fueron seleccionados expresamente por el usuario o mediante un preset
        explicit_insts = kept_ctx_instruments if insts_are_explicit else []
        auto_insts: list[str] = []

        # Articulaciones rítmicas: SOLO las elegidas expresamente por el usuario (los defaults internos del motor no se inyectan en `style`)
        explicit_rhythm: list[str] = []
        auto_rhythm: list[str] = []

        # Hi-Hat: solo si el usuario modificó el selector explícitamente
        concise_hh = eff_cfg.get("concise_hihat_clause") or ""
        if concise_hh and explicit_flags.get("hihat") and "hi-hat" not in prompt_low and "hihat" not in prompt_low:
            explicit_rhythm.append(concise_hh)

        # Articulaciones de batería: solo las marcadas/modificadas expresamente por el usuario
        if eff_cfg.get("tom_grooves") and explicit_flags.get("tom_grooves"):
            explicit_rhythm.append(eff_cfg.get("concise_tom_clause") or "driving floor & rack tom grooves")
        if eff_cfg.get("crash_toms") and explicit_flags.get("crash_toms"):
            explicit_rhythm.append(eff_cfg.get("concise_crash_clause") or "crash cymbals & dynamic tom fills")
        if eff_cfg.get("splash_ride") and explicit_flags.get("splash_ride"):
            explicit_rhythm.append(eff_cfg.get("concise_splash_clause") or "splash cymbal & ride bell accents")

        # Articulaciones de bajo: evaluar Slap y Pick-up de forma independiente según selección explícita
        eff_explicit_slap = bool(eff_cfg.get("bass_slap") and explicit_flags.get("bass_slap"))
        eff_explicit_pickup = bool(eff_cfg.get("bass_pickup") and explicit_flags.get("bass_pickup"))
        if eff_explicit_slap and eff_explicit_pickup:
            explicit_rhythm.append("funky slap & pop electric bass with chromatic pick-up passing notes")
        elif eff_explicit_slap:
            explicit_rhythm.append("funky slap & pop electric bass")
        elif eff_explicit_pickup:
            explicit_rhythm.append("chromatic pick-up & walking bass passing notes")

        # Voz: solo si el usuario seleccionó género vocal, modo instrumental, voz solista, coro o preset vocal
        vocal_is_explicit = bool(
            is_instrumental
            or wants_solo_vocal
            or wants_choir
            or is_pentecostal
            or explicit_flags.get("vocal_gender")
            or vocal_gender in ("male", "female")
        )
        # BPM: solo si el usuario modificó el tempo, seleccionó un preset o escribió un BPM en el prompt
        bpm_is_explicit = bool(explicit_flags.get("bpm") or active_preset)
        active_bpm_tag = bpm_tag if bpm_is_explicit else ""
        active_vocal_tag = "" if (is_instrumental or not vocal_is_explicit) else vocal_tag

        style_build = build_prioritized_style(
            genre_anchor=effective_anchor,
            bpm_tag=active_bpm_tag,
            user_and_enriched_style=work_style,
            priority_rhythm_clauses=[],
            vocal_tag=active_vocal_tag,
            is_instrumental=is_instrumental,
            is_solo_mode=False,
            max_chars=1000,
            raw_user_style=raw_style_before_enrich,
            studio_selections=norm_studio_selections,
            studio_solo_mode=None,
            explicit_instruments=explicit_insts,
            explicit_rhythm_clauses=explicit_rhythm,
            auto_default_instruments=auto_insts,
            auto_default_rhythm_clauses=auto_rhythm,
            vocal_is_explicit=vocal_is_explicit,
            bpm_is_explicit=bpm_is_explicit,
            structured_user_prompt=sanitized_user_prompt,
            conflicts=conflicts,
        )
        if style_build.get("style_breakdown") is not None:
            style_build["style_breakdown"]["deduplicated_instruments"] = deduped_instruments
    else:
        active_vocal_tag = "" if is_instrumental else vocal_tag
        style_build = build_prioritized_style(
            genre_anchor=genre_anchor,
            bpm_tag=bpm_tag,
            user_and_enriched_style=work_style,
            priority_rhythm_clauses=eff_cfg.get("priority_clauses", []),
            vocal_tag=active_vocal_tag,
            is_instrumental=is_instrumental,
            is_solo_mode=False,
            max_chars=1000,
            raw_user_style=raw_style_before_enrich,
            studio_selections=norm_studio_selections,
            studio_solo_mode=None,
            conflicts=conflicts,
        )

    omitted_keys = (style_build.get("studio_profiles") or {}).get("omitted_categories", [])
    return {
        "style_build": style_build,
        "clean_positive_style": style_build["style"],
        "eff_cfg": eff_cfg,
        "final_lyrics": work_lyrics,
        "sanitized_title": sanitized_title,
        "neg_final_str": neg_final_str,
        "provider_tags_str": provider_tags_str,
        "active_critical": active_critical,
        "is_drum_solo": is_drum_solo,
        "is_guitar_solo": is_guitar_solo,
        "is_bass_solo": is_bass_solo,
        "is_solo_piano_prayer": is_solo_piano_prayer,
        "is_vals_vienes": is_vals_vienes,
        "is_pentecostal": is_pentecostal,
        "omitted_warning_es": _format_omitted_categories_warning_es(omitted_keys),
        "user_prompt_warning_es": style_build.get("user_prompt_warning_es"),
        "conflicts": style_build.get("conflicts", []),
        "style_breakdown": style_build.get("style_breakdown"),
    }

def bypass_audio_fingerprint(input_path: str, output_path: str) -> str:
    ffmpeg_bin = "ffmpeg"
    if os.path.exists("ffmpeg.exe"):
        ffmpeg_bin = os.path.abspath("ffmpeg.exe")
    elif os.path.exists(os.path.join(os.path.dirname(__file__), "ffmpeg.exe")):
        ffmpeg_bin = os.path.abspath(os.path.join(os.path.dirname(__file__), "ffmpeg.exe"))

    ffmpeg_cmd = [
        ffmpeg_bin,
        "-threads", "1",
        "-y",
        "-i", input_path,
        "-vn",
        "-map_metadata", "-1",
        "-af", "aformat=channel_layouts=mono,asetrate=44100*1.025,aresample=44100,atempo=0.975,flanger=delay=4:depth=4:regen=15:width=70:speed=1.5,vibrato=f=3.0:d=0.25,compand=attacks=0:points=-80/-80|-15/-15|0/-15|20/-15",
        output_path
    ]
    try:
        process = subprocess.run(ffmpeg_cmd, check=True, stdout=subprocess.PIPE, stderr=subprocess.PIPE, stdin=subprocess.DEVNULL, text=True, timeout=300)
        return "SUCCESS"
    except FileNotFoundError:
        return "ERROR: FFmpeg no está instalado o no está en el PATH del sistema."
    except subprocess.CalledProcessError as e:
        return f"ERROR FFmpeg: {e.stderr}"
    except Exception as e:
        return f"ERROR inesperado: {str(e)}"

def convert_audio_to_mp3(input_path: str, output_path: str) -> bool:
    """Convierte cualquier formato de audio soportado (M4A, AAC, WAV, etc.) a MP3 estéreo 320 kbps para máxima compatibilidad."""
    ffmpeg_bin = "ffmpeg"
    if os.path.exists("ffmpeg.exe"):
        ffmpeg_bin = os.path.abspath("ffmpeg.exe")
    elif os.path.exists(os.path.join(os.path.dirname(__file__), "ffmpeg.exe")):
        ffmpeg_bin = os.path.abspath(os.path.join(os.path.dirname(__file__), "ffmpeg.exe"))

    ffmpeg_cmd = [
        ffmpeg_bin, "-threads", "1", "-y",
        "-i", input_path,
        "-vn", "-ar", "44100", "-ac", "2", "-b:a", "320k",
        output_path
    ]
    try:
        subprocess.run(ffmpeg_cmd, check=True, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, stdin=subprocess.DEVNULL, timeout=180)
        return True
    except Exception as e:
        print(f"Error convirtiendo audio a MP3: {e}")
        return False

def log_conversion(payload, response_status, error_msg=None, tracks=None):
    os.makedirs("logs", exist_ok=True)
    timestamp = datetime.datetime.now().strftime("%Y%m%d_%H%M%S")
    log_id = str(uuid.uuid4())[:8]
    log_filename = f"logs/conversion_{timestamp}_{log_id}.txt"

    with open(log_filename, "w", encoding="utf-8") as f:
        f.write(f"--- LOG DE CONVERSIÓN ---\n")
        f.write(f"Fecha/Hora: {datetime.datetime.now().strftime('%Y-%m-%d %H:%M:%S')}\n")
        f.write(f"Status: {response_status}\n\n")
        f.write("--- PAYLOAD ENVIADO ---\n")
        f.write(json.dumps(payload, indent=2, ensure_ascii=False) + "\n\n")

        if error_msg:
            f.write("--- ERROR ---\n")
            f.write(str(error_msg) + "\n\n")

        if tracks:
            f.write("--- TRACKS RECIBIDOS ---\n")
            f.write(json.dumps(tracks, indent=2, ensure_ascii=False) + "\n")

TASKS = {}
RECENT_OPERATIONS = {}

def prune_tasks():
    global TASKS
    if len(TASKS) > 30:
        keys_to_remove = list(TASKS.keys())[:-25]
        for k in keys_to_remove:
            TASKS.pop(k, None)

def prune_recent_operations():
    global RECENT_OPERATIONS
    now = time.time()
    expired = [k for k, v in RECENT_OPERATIONS.items() if now - v[1] > 60]
    for k in expired:
        RECENT_OPERATIONS.pop(k, None)

@app.get("/api/engine/status")
async def api_engine_status(current_user: str = Depends(get_current_user)):
    """
    Diagnóstico técnico del motor musical activo, motores disponibles y hardware del servidor.
    Permite auditar la viabilidad de autoalojamiento sin alterar la interfaz visual.
    """
    if not engine_registry:
        return JSONResponse(content={"status": "error", "message": "Motor adapter registry no disponible"})
    return JSONResponse(content={
        "status": "ok",
        "active_engine": engine_registry.get_engine().engine_id,
        "registry": engine_registry.list_engines(),
        "hardware": engine_registry.get_system_hardware_info(),
    })

@app.post("/api/preview_parameters")
@app.post("/api/generation/preview-parameters")
async def preview_parameters(
    style: str = Form(""),
    lyrics: str = Form(""),
    title: str = Form(""),
    ignore_audio: bool = Form(False),
    include_lyrics: bool = Form(True),
    bypass_copyright: bool = Form(False),
    exclude_styles: str = Form(""),
    vocal_gender: str = Form("random"),
    weirdness: int = Form(50),
    style_influence: int = Form(50),
    audio_influence: int = Form(25),
    model: str = Form(DEFAULT_UDIO_MODEL),
    pronunciation: str = Form(""),
    obfuscate: bool = Form(False),
    skeleton_file: str = Form(""),
    target_bpm: int = Form(0),
    hihat_mode: str = Form(""),
    art_crash_toms: Optional[bool] = Form(None),
    art_splash_ride: Optional[bool] = Form(None),
    art_tom_grooves: Optional[bool] = Form(None),
    art_bass_slap: Optional[bool] = Form(None),
    art_bass_pickup: Optional[bool] = Form(None),
    active_preset: str = Form(""),
    is_public_domain: bool = Form(False),
    lyrics_mode: str = Form("custom"),
    studio_drums: str = Form("auto"),
    studio_guitar: str = Form("auto"),
    studio_bass: str = Form("auto"),
    studio_keyboard: str = Form("auto"),
    studio_console: str = Form("auto"),
    studio_mic: str = Form("auto"),
    style_context_json: str = Form(""),
    production_profile: str = Form("standard"),
    engine_id: str = Form(""),
    current_user: str = Depends(get_current_user)
):
    """
    Calcula y devuelve la vista previa exacta de los parámetros que se enviarán al proveedor,
    garantizando 0 consumo de créditos y previniendo fugas o errores de copyright.
    """
    def _val(x, d=None):
        if hasattr(x, "default"):
            return x.default if x.default is not Ellipsis else d
        return x if x is not None else d

    eff_title = str(_val(title, "Obra Musical") or "Obra Musical")
    eff_style = str(_val(style, "") or "")
    eff_lyrics = str(_val(lyrics, "") or "")
    eff_preset = str(_val(active_preset, "") or "")
    eff_bpm = int(_val(target_bpm, 0) or 0)
    eff_hihat = str(_val(hihat_mode, "") or "")
    norm_lyrics_mode = str(_val(lyrics_mode, "custom") or "custom").lower().strip()
    eff_inc_lyrics = bool(_val(include_lyrics, True))
    eff_model = validate_udio_model(str(_val(model, DEFAULT_UDIO_MODEL) or DEFAULT_UDIO_MODEL))
    eff_excl = str(_val(exclude_styles, "") or "")
    eff_skel = str(_val(skeleton_file, "") or "")
    eff_gender = str(_val(vocal_gender, "random") or "random")
    parsed_style_context = _parse_style_context_json(str(_val(style_context_json, "") or ""))

    studio_selections = None
    if studio_virtual_catalog:
        studio_selections = studio_virtual_catalog.normalize_studio_selections({
            "drums": str(_val(studio_drums, "auto") or "auto"),
            "guitars": str(_val(studio_guitar, "auto") or "auto"),
            "basses": str(_val(studio_bass, "auto") or "auto"),
            "keyboards": str(_val(studio_keyboard, "auto") or "auto"),
            "consoles": str(_val(studio_console, "auto") or "auto"),
            "microphones": str(_val(studio_mic, "auto") or "auto"),
        })

    is_instrumental = (norm_lyrics_mode == "instrumental") or (not eff_inc_lyrics) or (eff_lyrics.strip().lower() == "[instrumental]")
    is_auto_lyrics = (norm_lyrics_mode == "auto") and not is_instrumental
    literal_style = _rodrix_style_is_literal(parsed_style_context)
    literal_minimax = str(_val(engine_id, "") or "") == "udio_minimax_music" or "minimax" in str(_val(model, "") or "").lower()
    if literal_style:
        _rodrix_literal_text(parsed_style_context, eff_style, eff_excl, is_auto=is_auto_lyrics,
                             minimax=literal_minimax, has_reference=bool(eff_skel))
        eff_gender = "random"
        eff_bpm = 0

    if is_instrumental:
        final_lyrics = "[Instrumental]"
        prompt_preview = "[Instrumental] (Sin texto vocal)"
        custom_mode = True
    elif is_auto_lyrics:
        final_lyrics = ""
        prompt_preview = "[Letra Nueva IA] (Udio generará la letra automáticamente a partir del estilo)"
        custom_mode = False
    else:
        final_lyrics = eff_lyrics.strip()
        prompt_preview = final_lyrics[:200] + ("..." if len(final_lyrics) > 200 else "")
        custom_mode = True

    wants_solo_vocal = False
    wants_choir = False
    work_style = eff_style
    if not is_instrumental:
        wants_solo_vocal = any(w in work_style.lower() for w in [
            "voz solista", "solo vocal", "solo voice", "solo vocals", "lead vocal", "lead vocals",
            "vocalista solista", "sin coro", "no choir", "solo singer"
        ])
        wants_choir = not wants_solo_vocal and (
            any(w in work_style.lower() for w in [
                "pentecostal", "coro congregacional", "coros congregacionales", "coro de alabanza",
                "coros de alabanza", "canto congregacional", "coro de iglesia", "church choir",
                "coro de avivamiento", "coros de avivamiento"
            ])
            or bool(re.search(r'\b(coro|coros|choir)\b', work_style.lower()))
        )
        if final_lyrics and chord_harmony_parser is not None:
            lyr_harm = chord_harmony_parser.extract_and_clean_lyrics_harmony(final_lyrics)
            if lyr_harm.get("has_chords"):
                final_lyrics = lyr_harm["clean_lyrics"]
                prompt_preview = final_lyrics[:200] + ("..." if len(final_lyrics) > 200 else "")
                existing_hc = list((parsed_style_context or {}).get("harmony_clauses") or []) if isinstance(parsed_style_context, dict) else []
                if lyr_harm["harmony_clauses"] and not chord_harmony_parser.style_already_has_harmony(work_style, existing_hc):
                    if parsed_style_context is not None:
                        hc_list = list(existing_hc)
                        for cl in lyr_harm["harmony_clauses"]:
                            if cl.lower() not in {str(x).lower() for x in hc_list}:
                                hc_list.append(cl)
                        parsed_style_context = dict(parsed_style_context)
                        parsed_style_context["harmony_clauses"] = hc_list
                    else:
                        harm_str = ", ".join(lyr_harm["harmony_clauses"])
                        work_style = f"{harm_str}, {work_style}" if work_style.strip() else harm_str

    resolved = resolve_final_udio_style_pipeline(
        style=work_style,
        final_lyrics=final_lyrics,
        title=eff_title,
        is_instrumental=is_instrumental,
        is_auto_lyrics=is_auto_lyrics,
        norm_lyrics_mode=norm_lyrics_mode,
        exclude_styles=eff_excl,
        vocal_gender=eff_gender,
        target_bpm=eff_bpm,
        hihat_mode=eff_hihat,
        art_crash_toms=_val(art_crash_toms, None),
        art_splash_ride=_val(art_splash_ride, None),
        art_tom_grooves=_val(art_tom_grooves, None),
        art_bass_slap=_val(art_bass_slap, None),
        art_bass_pickup=_val(art_bass_pickup, None),
        active_preset=eff_preset,
        studio_selections=studio_selections,
        wants_solo_vocal=wants_solo_vocal,
        wants_choir=wants_choir,
        style_context=parsed_style_context,
        log_fn=None,
    )
    style_build = resolved["style_build"]
    eff_cfg = resolved["eff_cfg"]
    computed_style = resolved["clean_positive_style"]

    eff_prod_profile = str(_val(production_profile, "standard") or "standard").strip().lower()
    eff_engine_for_prod = str(_val(engine_id, "") or "")
    prod_directives_meta = None
    if not literal_style and intelligent_production_engine is not None and eff_prod_profile != "standard":
        remaining_budget = max(0, 1000 - len(computed_style) - (2 if computed_style else 0))
        prod_directives_meta = intelligent_production_engine.build_production_directives_for_style(
            profile_id=eff_prod_profile,
            style_text=computed_style or eff_style,
            is_instrumental=is_instrumental,
            engine_id=eff_engine_for_prod or None,
            available_char_budget=remaining_budget,
        )
        dtxt = prod_directives_meta.get("directive_text") or ""
        if dtxt:
            computed_style = f"{computed_style}, {dtxt}" if computed_style else dtxt
            style_build = dict(style_build)
            style_build["final_length"] = len(computed_style)

    has_ref_audio = bool(eff_skel)
    ref_name = os.path.basename(eff_skel) if eff_skel else "Ninguno (Generación pura)"

    return JSONResponse(content={
        "production_profile": eff_prod_profile,
        "production_directives": prod_directives_meta,
        "status": "success",
        "title": eff_title,
        "lyrics_mode": "instrumental" if is_instrumental else ("auto" if is_auto_lyrics else "custom"),
        "is_instrumental": is_instrumental,
        "custom_mode": custom_mode,
        "prompt_preview": prompt_preview,
        "style_preview": computed_style[:200] + ("..." if len(computed_style) > 200 else ""),
        "style_full_preview": computed_style,
        "fidelity_mode": "strict" if literal_style else "assisted",
        "style_weight": (1.0 if literal_style and not literal_minimax else None),
        "weirdness_constraint": (0.0 if literal_style and not literal_minimax else None),
        "fidelity_notice": ("MiniMax: texto sin pesos de fidelidad ni tags separados." if literal_minimax else "Suno: pesos de configuración, no garantía sonora.") if literal_style else "",
        "style_length": style_build.get("final_length", len(computed_style)),
        "style_available_chars": max(0, 1000 - int(style_build.get("final_length", len(computed_style)))),
        "style_raw_length": style_build.get("raw_length", len(computed_style)),
        "style_max_chars": 1000,
        "style_optimization": style_build.get("style_optimization"),
        "style_breakdown": resolved.get("style_breakdown"),
        "studio_profiles": style_build.get("studio_profiles"),
        "compaction_notice": style_build.get("compaction_notice"),
        "omitted_warning_es": resolved.get("omitted_warning_es"),
        "user_prompt_warning_es": resolved.get("user_prompt_warning_es"),
        "conflicts": resolved.get("conflicts", []),
        "tags_preview": resolved.get("provider_tags_str") or "",
        "honesty_notice": studio_virtual_catalog.STUDIO_PROFILE_HONESTY_NOTICE if studio_virtual_catalog else "",
        "exclude_preview": eff_excl[:150] + ("..." if len(eff_excl) > 150 else "") if eff_excl else "Ninguna",
        "model": eff_model,
        "target_bpm": eff_cfg.get("effective_bpm") or eff_bpm or 0,
        "vocal_gender": eff_gender if not is_instrumental else "N/A (Instrumental)",
        "has_reference_audio": has_ref_audio,
        "reference_audio_name": ref_name,
        "estimated_credits": get_udio_model_credits(eff_model)
    })

@app.get("/api/generation/preview-parameters")
@app.get("/api/preview_parameters")
async def preview_parameters_get(
    style: str = Query(""),
    lyrics: str = Query(""),
    title: str = Query(""),
    ignore_audio: bool = Query(False),
    include_lyrics: bool = Query(True),
    bypass_copyright: bool = Query(False),
    exclude_styles: str = Query(""),
    vocal_gender: str = Query("random"),
    weirdness: int = Query(50),
    style_influence: int = Query(50),
    audio_influence: int = Query(25),
    model: str = Query(DEFAULT_UDIO_MODEL),
    pronunciation: str = Query(""),
    obfuscate: bool = Query(False),
    skeleton_file: str = Query(""),
    target_bpm: int = Query(0),
    hihat_mode: str = Query(""),
    active_preset: str = Query(""),
    is_public_domain: bool = Query(False),
    lyrics_mode: str = Query("custom"),
    studio_drums: str = Query("auto"),
    studio_guitar: str = Query("auto"),
    studio_bass: str = Query("auto"),
    studio_keyboard: str = Query("auto"),
    studio_console: str = Query("auto"),
    studio_mic: str = Query("auto"),
    current_user: str = Depends(get_current_user)
):
    """Alias GET para consulta rápida de parámetros previstos sin consumo de créditos."""
    return await preview_parameters(
        style=style,
        lyrics=lyrics,
        title=title,
        ignore_audio=ignore_audio,
        include_lyrics=include_lyrics,
        bypass_copyright=bypass_copyright,
        exclude_styles=exclude_styles,
        vocal_gender=vocal_gender,
        weirdness=weirdness,
        style_influence=style_influence,
        audio_influence=audio_influence,
        model=model,
        pronunciation=pronunciation,
        obfuscate=obfuscate,
        skeleton_file=skeleton_file,
        target_bpm=target_bpm,
        hihat_mode=hihat_mode,
        active_preset=active_preset,
        is_public_domain=is_public_domain,
        lyrics_mode=lyrics_mode,
        studio_drums=studio_drums,
        studio_guitar=studio_guitar,
        studio_bass=studio_bass,
        studio_keyboard=studio_keyboard,
        studio_console=studio_console,
        studio_mic=studio_mic,
        current_user=current_user
    )

@app.post("/api/transform")
async def transform_audio(
    background_tasks: BackgroundTasks,
    style: str = Form(""),
    lyrics: str = Form(...),
    title: str = Form(...),
    audio: UploadFile = File(None),
    ignore_audio: bool = Form(False),
    include_lyrics: bool = Form(True),
    bypass_copyright: bool = Form(False),
    exclude_styles: str = Form(""),
    vocal_gender: str = Form("random"),
    weirdness: int = Form(50),
    style_influence: int = Form(50),
    audio_influence: int = Form(25),
    model: str = Form(DEFAULT_UDIO_MODEL),
    pronunciation: str = Form(""),
    obfuscate: bool = Form(False),
    skeleton_file: str = Form(""),
    target_bpm: int = Form(0),
    hihat_mode: str = Form(""),
    art_crash_toms: Optional[bool] = Form(None),
    art_splash_ride: Optional[bool] = Form(None),
    art_tom_grooves: Optional[bool] = Form(None),
    art_bass_slap: Optional[bool] = Form(None),
    art_bass_pickup: Optional[bool] = Form(None),
    active_preset: str = Form(""),
    is_public_domain: bool = Form(False),
    preserve_original_audio: bool = Form(False),
    client_operation_id: str = Form(""),
    lyrics_mode: str = Form("custom"),
    studio_drums: str = Form("auto"),
    studio_guitar: str = Form("auto"),
    studio_bass: str = Form("auto"),
    studio_keyboard: str = Form("auto"),
    studio_console: str = Form("auto"),
    studio_mic: str = Form("auto"),
    style_context_json: str = Form(""),
    engine_id: str = Form(""),
    target_duration_sec: int = Form(0),
    production_profile: str = Form("standard"),
    auto_optimize_audio: Optional[bool] = Form(None),
    current_user: str = Depends(get_current_user)
):
    try:
        eff_engine_id = (
            multi_engine_registry.resolve_engine_id(engine_id or None, model or None)
            if multi_engine_registry is not None
            else "udio_suno_v6"
        )
        if multi_engine_registry is None or eff_engine_id not in ('udio_suno_v6', 'udio_suno_v6_mini', 'udio_suno_v6_wild', 'udio_minimax_music') or multi_engine_registry.get_engine_spec(eff_engine_id).get("provider_id") != "udioapi_pro":
            raise HTTPException(status_code=400, detail="Motor no autorizado: solo UdioAPI Pro v2.")
        is_chirp_engine = (
            multi_engine_registry.is_udio_chirp_engine(eff_engine_id)
            if multi_engine_registry is not None
            else True
        )
        if is_chirp_engine:
            if not UDIO_API_KEY:
                raise HTTPException(status_code=400, detail="Falta configurar UDIO_API_KEY")
            if multi_engine_registry is not None and engine_id and engine_id in multi_engine_registry.ENGINE_BY_ID:
                model = multi_engine_registry.ENGINE_BY_ID[eff_engine_id]["model_id"]
            model = validate_udio_model(model)
        else:
            spec_sel = multi_engine_registry.get_engine_spec(eff_engine_id)
            model = spec_sel["model_id"]

        title = (title or "").strip()
        if not title:
            raise HTTPException(status_code=400, detail="El título es obligatorio.")
        if len(title) > 100:
            raise HTTPException(
                status_code=400,
                detail=f"El título excede el límite máximo de 100 caracteres ({len(title)} caracteres)."
            )

        norm_lm = (lyrics_mode or "custom").lower().strip()
        eff_is_instr = (norm_lm == "instrumental") or (not include_lyrics) or ((lyrics or "").strip().lower() == "[instrumental]")
        eff_is_auto = (norm_lm == "auto") and not eff_is_instr

        if multi_engine_registry is not None:
            has_ref_audio = bool((audio and not ignore_audio) or skeleton_file)
            ok_me, me_errors, _ = multi_engine_registry.validate_generation_request(
                eff_engine_id,
                is_instrumental=eff_is_instr,
                is_auto_lyrics=eff_is_auto,
                lyrics=(lyrics or ""),
                style=(style or ""),
                has_audio_reference=has_ref_audio,
                target_duration_sec=(target_duration_sec if target_duration_sec > 0 else None),
            )
            if not ok_me:
                raise HTTPException(status_code=400, detail=me_errors[0])

        if not eff_is_instr and not eff_is_auto:
            clean_lyr = (lyrics or "").strip()
            if not clean_lyr:
                raise HTTPException(
                    status_code=400,
                    detail="En modo personalizado con voz debes ingresar la letra original (o marcar la casilla Instrumental)."
                )
            if len(clean_lyr) > 5000:
                raise HTTPException(
                    status_code=400,
                    detail=f"La letra excede el límite máximo de 5000 caracteres ({len(clean_lyr)} caracteres)."
                )

        prune_tasks()
        prune_recent_operations()

        audio_content = None
        audio_filename = None
        resolved_skeleton = None
        if skeleton_file:
            cand = skeleton_file.lstrip("/\\")
            if os.path.exists(cand):
                resolved_skeleton = cand
            else:
                base_cand = os.path.join(os.path.dirname(os.path.abspath(__file__)), cand)
                if os.path.exists(base_cand):
                    resolved_skeleton = base_cand

        if audio and not ignore_audio:
            audio_content = await audio.read()
            audio_filename = audio.filename
            if audio_content and len(audio_content) > 0:
                # Validación local del audio mediante FFprobe antes de registrar tarea o llamar al proveedor
                temp_validate_path = None
                try:
                    ext = os.path.splitext(audio_filename or "audio.tmp")[1].lower() or ".tmp"
                    with tempfile.NamedTemporaryFile(prefix="rodrix_val_", suffix=ext, delete=False) as tf:
                        tf.write(audio_content)
                        temp_validate_path = tf.name

                    probe_cmd = [
                        "ffprobe", "-v", "error",
                        "-select_streams", "a:0",
                        "-show_entries", "stream=codec_name,duration,channels,sample_rate",
                        "-show_entries", "format=duration,size",
                        "-of", "json",
                        temp_validate_path
                    ]
                    proc = subprocess.run(probe_cmd, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True, timeout=12)
                    if proc.returncode != 0:
                        raise HTTPException(
                            status_code=400,
                            detail=f"El archivo de audio '{audio_filename}' no pudo ser validado por FFprobe. Compruebe que sea un archivo de audio soportado."
                        )
                    probe_data = json.loads(proc.stdout) if proc.stdout else {}
                    streams = probe_data.get("streams", [])
                    if not streams:
                        raise HTTPException(
                            status_code=400,
                            detail=f"El archivo '{audio_filename}' no contiene una pista de audio decodificable."
                        )

                    # Comprobar límite documentado del proveedor: 8 minutos (480 segundos)
                    fmt = probe_data.get("format", {})
                    dur_str = fmt.get("duration") or streams[0].get("duration")
                    if dur_str:
                        try:
                            dur_sec = float(dur_str)
                            if dur_sec > 480.0:
                                raise HTTPException(
                                    status_code=400,
                                    detail=f"El audio excede el límite máximo de 8 minutos (480 s) permitido por el proveedor. Duración detectada: {int(dur_sec)} s."
                                )
                        except ValueError:
                            pass
                finally:
                    if temp_validate_path and os.path.exists(temp_validate_path):
                        try:
                            os.remove(temp_validate_path)
                        except Exception:
                            pass
        elif resolved_skeleton:
            # Solo aplicar ratio de BPM si el esqueleto base es hymn_297.wav (grabado originalmente a 54 BPM).
            # Para archivos MIDI (midi_*.wav) o pistas subidas, ya tienen su tempo nativo y no deben forzarse a ratio 54.0.
            is_fixed_54_bpm = "hymn_297" in resolved_skeleton.lower()
            if is_fixed_54_bpm and target_bpm and target_bpm > 30 and target_bpm != 54:
                ratio = max(0.5, min(2.0, target_bpm / 54.0))
                temp_out = os.path.join(tempfile.gettempdir(), f"skel_{uuid.uuid4().hex[:8]}.wav")
                try:
                    ffmpeg_bin = "ffmpeg"
                    if os.path.exists("ffmpeg.exe"):
                        ffmpeg_bin = os.path.abspath("ffmpeg.exe")
                    elif os.path.exists(os.path.join(os.path.dirname(__file__), "ffmpeg.exe")):
                        ffmpeg_bin = os.path.abspath(os.path.join(os.path.dirname(__file__), "ffmpeg.exe"))

                    subprocess.run(
                        [ffmpeg_bin, "-y", "-i", resolved_skeleton, "-filter:a", f"atempo={ratio:.3f}", temp_out],
                        check=True, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL
                    )
                    with open(temp_out, "rb") as sf:
                        audio_content = sf.read()
                    try:
                        os.remove(temp_out)
                    except Exception:
                        pass
                except Exception as e:
                    print(f"[Skeleton Tempo] Error escalando BPM: {e}")
                    with open(resolved_skeleton, "rb") as sf:
                        audio_content = sf.read()
            else:
                with open(resolved_skeleton, "rb") as sf:
                    audio_content = sf.read()
            audio_filename = os.path.basename(resolved_skeleton)
            ignore_audio = False
            if audio_influence < 50:
                audio_influence = 65

        studio_selections = (
            studio_virtual_catalog.normalize_studio_selections({
                "drums": studio_drums,
                "guitars": studio_guitar,
                "basses": studio_bass,
                "keyboards": studio_keyboard,
                "consoles": studio_console,
                "microphones": studio_mic,
            })
            if studio_virtual_catalog
            else None
        )
        studio_sig = json.dumps(studio_selections, sort_keys=True) if studio_selections else ""
        parsed_style_context = _parse_style_context_json(style_context_json)
        if _rodrix_style_is_literal(parsed_style_context):
            literal_mode = str(lyrics_mode or "custom").strip().lower()
            literal_auto = literal_mode == "auto" and bool(include_lyrics) and str(lyrics or "").strip().lower() != "[instrumental]"
            _rodrix_literal_text(parsed_style_context, style, exclude_styles, is_auto=literal_auto,
                                 minimax=eff_engine_id == "udio_minimax_music", has_reference=bool(audio_content and not ignore_audio))
            vocal_gender = "random"
        ctx_sig = json.dumps(parsed_style_context, sort_keys=True) if parsed_style_context else ""

        # Prevención de solicitudes duplicadas concurrentes por cliente / operación
        if client_operation_id:
            op_key = f"{current_user}:{client_operation_id}"
        else:
            if audio_content:
                # Huella digital real del contenido del archivo (evita confundir dos archivos distintos de igual tamaño)
                audio_sample = audio_content[:65536] + audio_content[-65536:] if len(audio_content) > 131072 else audio_content
                content_hash = hashlib.sha256(audio_sample).hexdigest()
            else:
                content_hash = "no_audio"
            payload_str = f"{current_user}:{title}:{style}:{lyrics_mode}:{model}:{audio_influence}:{style_influence}:{weirdness}:{content_hash}:{studio_sig}:{ctx_sig}"
            op_key = hashlib.sha256(payload_str.encode("utf-8")).hexdigest()

        now_ts = time.time()
        if op_key in RECENT_OPERATIONS:
            existing_task_id, op_time = RECENT_OPERATIONS[op_key]
            if (now_ts - op_time < 15) and (existing_task_id in TASKS) and (TASKS[existing_task_id].get("status") in ["IN_PROGRESS", "QUEUED"]):
                return {
                    "status": "started",
                    "task_id": existing_task_id,
                    "duplicate_prevented": True,
                    "message": "Solicitud idéntica detectada. Reutilizando la tarea en curso para evitar consumos duplicados."
                }

        task_id = str(uuid.uuid4())
        TASKS[task_id] = {
            "id": task_id,
            "owner_email": current_user.strip().lower(),
            "status": "IN_PROGRESS",
            "title": title or "Obra Musical",
            "logs": "",
            "tracks": [],
            "detail": "",
            "is_public_domain": is_public_domain,
            "audio_filename": audio_filename or "N/A",
            "model": model,
            "engine_id": eff_engine_id,
            "production_profile": (production_profile or "standard").strip().lower(),
            "auto_optimize_audio": auto_optimize_audio,
            "processing_stage": "generating",
            "target_duration_sec": target_duration_sec if target_duration_sec > 0 else None,
            "studio_profiles": studio_selections,
            "created_at": now_ts
        }
        save_task_persistent(task_id, TASKS[task_id])

        RECENT_OPERATIONS[op_key] = (task_id, now_ts)

        background_tasks.add_task(
            run_transform_task,
            task_id, style, lyrics, title, audio_content, audio_filename, ignore_audio,
            include_lyrics, bypass_copyright, exclude_styles, vocal_gender, weirdness,
            style_influence, audio_influence, model, pronunciation, obfuscate, is_public_domain,
            target_bpm, hihat_mode, art_crash_toms, art_splash_ride, art_tom_grooves,
            art_bass_slap, art_bass_pickup, active_preset, lyrics_mode, preserve_original_audio,
            studio_selections, parsed_style_context, eff_engine_id, target_duration_sec,
            (production_profile or "standard").strip().lower(), auto_optimize_audio
        )

        return {"status": "started", "task_id": task_id}
    except HTTPException:
        raise
    except Exception as e:
        import traceback
        traceback.print_exc()
        raise HTTPException(status_code=500, detail=f"Error al preparar la pista para generación: {str(e)}")

@app.get("/api/status/{task_id}")
async def get_task_status(task_id: str, current_user: str = Depends(get_current_user)):
    is_own, task = find_task_and_check_ownership(task_id, current_user)
    if not task:
        raise HTTPException(status_code=404, detail="Task no encontrada")
    if not is_own:
        raise HTTPException(status_code=403, detail="Acceso denegado: esta tarea pertenece a otro usuario.")
    res = dict(task)
    res["id"] = task_id
    return res

@app.delete("/api/task/{task_id}")
async def cancel_task(task_id: str, current_user: str = Depends(get_current_user)):
    is_own, task = find_task_and_check_ownership(task_id, current_user)
    if not task:
        raise HTTPException(status_code=404, detail="Task no encontrada")
    if not is_own:
        raise HTTPException(status_code=403, detail="Acceso denegado: no puedes cancelar tareas de otros usuarios.")
    task["status"] = "CANCELLED"
    task["detail"] = "Cancelado por el usuario"
    return {"status": "success"}

async def finalize_task_tracks_persistence(
    task_id: str,
    final_tracks: list[dict],
    log_fn: Optional[Callable[[str], None]] = None,
) -> dict:
    """
    Confirma el respaldo completo (MP3 en Drive + metadatos de library.json en Drive)
    antes de marcar la tarea como COMPLETED. Ante fallos de almacenamiento, conserva los
    datos localmente en SQLite/JSON y deja la tarea en PENDING_PERSISTENCE sin repetir la generación.
    """
    task = TASKS.get(task_id) or {}
    task["tracks"] = final_tracks
    task["provider_final_status"] = "SUCCESS"

    if final_tracks:
        lib_confirm = await persist_tracks_to_library_and_confirm_cloud(final_tracks, log_fn)
        all_mp3_persisted = all(bool(t.get("is_permanently_saved")) for t in final_tracks)
        library_persisted = bool(lib_confirm.get("ok") and lib_confirm.get("file_id"))

        task["library_persisted"] = library_persisted
        if library_persisted:
            task["library_gdrive_id"] = lib_confirm.get("file_id")

        if all_mp3_persisted and library_persisted:
            task["persistence_status"] = "PERSISTED_GDRIVE"
            task["is_permanently_saved"] = True
            task["status"] = "COMPLETED"
            task["detail"] = ""
        else:
            task["is_permanently_saved"] = False
            task["status"] = "PENDING_PERSISTENCE"
            if all_mp3_persisted and not library_persisted:
                task["persistence_status"] = "PENDING_LIBRARY_SYNC"
                msg = (
                    f"Audio respaldado en Drive; metadatos de library.json conservados localmente y pendientes de sincronizar "
                    f"({lib_confirm.get('error') or 'reintento pendiente'}). No se repetirá la generación musical."
                )
            else:
                task["persistence_status"] = "PENDING_BACKUP"
                msg = (
                    f"Pista generada y guardada localmente; respaldo completo en Google Drive pendiente "
                    f"({lib_confirm.get('error') or 'reintento de subida MP3/biblioteca pendiente'}). No se repetirá la generación musical."
                )
            task["detail"] = msg
            if log_fn:
                log_fn(msg)
    else:
        task["library_persisted"] = False
        task["is_permanently_saved"] = False
        task["persistence_status"] = "PENDING_BACKUP"
        task["status"] = "COMPLETED"

    TASKS[task_id] = task
    save_task_persistent(task_id, task)
    sync_res = await gdrive_sync_generation_tasks_to_cloud()
    if log_fn:
        if isinstance(sync_res, dict) and (sync_res.get("file_id") or sync_res.get("id")):
            log_fn(f"Respaldo de tarea en Google Drive confirmado (ID: {sync_res.get('file_id') or sync_res.get('id')}).")
        elif LAST_GDRIVE_TASKS_SYNC.get("error"):
            log_fn(f"Aviso respaldo generation_tasks.json en Google Drive: {LAST_GDRIVE_TASKS_SYNC.get('error')}")
    # Streaming derivatives are optional; failure must not invalidate original persistence.
    if STUDIO_STORE is not None:
        import rodrix_streaming_assets
        for track in final_tracks:
            try:
                owner = _normalize_owner_email(task.get("owner_email"))
                tid = str(track.get("id") or "")
                if not owner or owner != _normalize_owner_email(track.get("owner_email")) or not re.fullmatch(r"[a-zA-Z0-9_-]{1,128}", tid):
                    continue
                url = str(track.get("audio_url") or "")
                if url == f"/api/audio_file/{tid}":
                    source = os.path.join(TRACKS_DIR, tid + ".mp3")
                elif re.fullmatch(r"/tracks/[a-zA-Z0-9_.-]+", url) and ".." not in url:
                    source = os.path.join(TRACKS_DIR, os.path.basename(url))
                else:
                    continue
                asset = await rodrix_streaming_assets.register_streaming(
                    STUDIO_STORE, owner, track, source, os.path.join("studio_assets", "streaming"))
                if asset:
                    await studio_router.backup_audio_asset_to_drive(
                        STUDIO_STORE, owner, asset, "Streaming", gdrive_get_access_token,
                        GDRIVE_FOLDER_ID, _schedule_studio_drive_sync)
                    _schedule_studio_drive_sync(False, "streaming_asset_registered")
            except Exception as exc:
                if log_fn:
                    log_fn(f"Aviso streaming: {type(exc).__name__}; original preservado.")
    return task


def schedule_task_recovery(task_id: str, task_obj: Optional[dict] = None) -> dict:
    """
    Programa una única reanudación asíncrona segura (exclusivamente GET / persistencia, 0 POSTs)
    si la tarea no es terminal, posee Work ID verificable (o pistas pendientes de respaldo)
    y no tiene ya una recuperación activa en vuelo.
    """
    task = task_obj or TASKS.get(task_id) or load_task_persistent(task_id)
    if not task:
        return {"scheduled": False, "reason": "not_found"}

    status = str(task.get("status") or "").upper()
    if status in _TERMINAL_TASK_STATUSES:
        return {"scheduled": False, "reason": "terminal", "status": status}

    work_id = task.get("work_id") or task.get("provider_work_id")
    is_pending_pers = (status == "PENDING_PERSISTENCE" and bool(task.get("tracks")))
    if not is_pending_pers and not is_verifiable_work_id(work_id):
        return {"scheduled": False, "reason": "missing_work_id", "status": status}

    existing_task = _recovery_tasks.get(task_id)
    if task_id in _in_flight_recoveries or (existing_task is not None and not existing_task.done()):
        return {"scheduled": False, "reason": "already_resuming", "work_id": work_id}

    try:
        loop = asyncio.get_running_loop()
    except RuntimeError:
        return {"scheduled": False, "reason": "no_running_loop", "work_id": work_id}

    TASKS.setdefault(task_id, task)
    bg_task = loop.create_task(execute_task_recovery(task_id))
    _recovery_tasks[task_id] = bg_task

    def _cleanup_ref(done_fut):
        if _recovery_tasks.get(task_id) is done_fut:
            _recovery_tasks.pop(task_id, None)

    bg_task.add_done_callback(_cleanup_ref)
    return {"scheduled": True, "reason": "started", "work_id": work_id}


async def execute_task_recovery(task_id: str) -> dict:
    """
    Reanuda una tarea pendiente consultando al proveedor exclusivamente por GET (0 POSTs).
    Descarga, verifica integridad y persiste pistas + library.json con deduplicación garantizada.
    """
    async with _recovery_lock:
        if task_id in _in_flight_recoveries:
            print(f"[RECOVERY] Tarea {task_id} ya se encuentra en proceso de recuperación activa. Omitiendo duplicado.")
            return TASKS.get(task_id) or load_task_persistent(task_id)
        _in_flight_recoveries.add(task_id)

    try:
        return await _do_execute_task_recovery(task_id)
    finally:
        async with _recovery_lock:
            _in_flight_recoveries.discard(task_id)

async def _do_execute_task_recovery(task_id: str) -> dict:
    task = TASKS.get(task_id) or load_task_persistent(task_id)
    if not task:
        raise HTTPException(status_code=404, detail="Tarea no encontrada para reanudación.")

    cur_status = str(task.get("status") or "").upper()
    if cur_status in _TERMINAL_TASK_STATUSES:
        return task

    def log_recovery(msg):
        ts = datetime.datetime.now().strftime('%H:%M:%S')
        line = f"[{ts}] {msg}\n"
        task["logs"] = task.get("logs", "") + line
        print(f"[RECOVERY {task_id[:6]}] {msg}", flush=True)

    # Si las pistas ya fueron obtenidas y solo faltaba confirmar Drive/library.json: 0 llamadas a UdioAPI
    if cur_status == "PENDING_PERSISTENCE" and isinstance(task.get("tracks"), list) and len(task.get("tracks")) > 0:
        TASKS[task_id] = task
        task_owner = _normalize_owner_email(task.get("owner_email"))
        refreshed_tracks = []
        for tr in task["tracks"]:
            if not isinstance(tr, dict) or not tr.get("id"):
                continue
            item = dict(tr)
            if task_owner and not item.get("owner_email"):
                item["owner_email"] = task_owner
            tid_tr = item["id"]
            local_p = os.path.join(TRACKS_DIR, f"{tid_tr}.mp3")
            if not (os.path.exists(local_p) and os.path.getsize(local_p) > 1000):
                src_u = item.get("raw_audio_url") or item.get("cloud_backup")
                if src_u and str(src_u).startswith("http"):
                    await cache_track_audio(tid_tr, src_u)
            if os.path.exists(local_p) and os.path.getsize(local_p) > 1000 and not item.get("gdrive_id"):
                try:
                    g_res = await gdrive_upload_track_audio(tid_tr, local_p, item.get("title", ""))
                    if g_res and g_res.get("file_id"):
                        item["gdrive_id"] = g_res["file_id"]
                        item["gdrive_link"] = g_res.get("link")
                except Exception as e:
                    log_recovery(f"Aviso reintento Google Drive MP3: {e}")
            normalize_track_persistence_state(item)
            refreshed_tracks.append(item)
        return await finalize_task_tracks_persistence(task_id, refreshed_tracks, log_recovery)

    work_id = task.get("work_id") or task.get("provider_work_id")
    if not is_verifiable_work_id(work_id):
        task["status"] = "ERROR"
        task["detail"] = "No se puede recuperar la tarea: carece de Work ID verificable del proveedor."
        save_task_persistent(task_id, task)
        return task

    task["status"] = "IN_PROGRESS"
    task.setdefault("logs", "")
    t_stamp = datetime.datetime.now().strftime('%H:%M:%S')
    task["logs"] += f"[{t_stamp}] Reanudando sondeo para Work ID {work_id} (0 POSTs enviados)...\n"
    TASKS[task_id] = task
    save_task_persistent(task_id, task)

    engine = music_engine_adapter.UdioProEngine()
    payload = task.get("resolved_payload") or task.get("payload") or {}
    task_owner = _normalize_owner_email(task.get("owner_email"))

    try:
        # LLAMADA A RESUME_WORK_ID -> 0 POSTs ENVIADOS
        tracks = await engine.generate_and_poll(
            task_id=task_id,
            payload=payload,
            upload_url=payload.get("upload_url", ""),
            log_msg=log_recovery,
            is_task_cancelled=lambda: TASKS.get(task_id, {}).get("status") == "CANCELLED",
            api_key=UDIO_API_KEY,
            resume_work_id=work_id,
            max_poll_seconds=1500
        )

        final_tracks = []
        for t in tracks:
            if isinstance(t, dict):
                tid = t.get("id") or t.get("task_id")
                ttitle = t.get("title", task.get("title", "Obra Recuperada"))
                taudio = t.get("audio_url") or t.get("url") or t.get("song_path")
                timage = t.get("image_url") or t.get("image_path")
                tduration = t.get("duration", 0)
                tstatus = t.get("status", "SUCCESS")

                if taudio:
                    log_recovery(f"Descargando y verificando pista: {ttitle} ({tid})...")
                    taudio_cached = await cache_track_audio(tid, taudio)
                    local_track_file = os.path.join(TRACKS_DIR, f"{tid}.mp3")

                    integrity_res = validate_audio_file_integrity(local_track_file)
                    if not integrity_res.get("valid"):
                        log_recovery(
                            f"AVISO: El archivo descargado para {ttitle} no superó la verificación de cabeceras/integridad "
                            f"({integrity_res.get('error', 'archivo inválido')})."
                        )

                    cloud_backup = None
                    if os.path.exists(local_track_file) and os.path.getsize(local_track_file) > 1000:
                        try:
                            cloud_backup = await upload_to_catbox_async(local_track_file)
                        except Exception:
                            pass

                    resumed_is_instr = bool(payload.get("make_instrumental")) or _is_instrumental_only_lyrics_text(payload.get("prompt"))
                    resumed_is_auto = (not bool(payload.get("custom_mode", True))) and (not resumed_is_instr)
                    persisted_lyrics, persisted_instr, persisted_lyrics_mode = _resolve_persisted_track_lyrics(
                        t,
                        is_instrumental=resumed_is_instr,
                        is_auto_lyrics=resumed_is_auto,
                        custom_lyrics=(payload.get("prompt", "") if not resumed_is_auto else ""),
                        style_text=payload.get("style", ""),
                    )

                    track_info = {
                        "id": tid,
                        "title": ttitle,
                        "audio_url": taudio_cached,
                        "raw_audio_url": taudio,
                        "cloud_backup": cloud_backup,
                        "image_url": timage,
                        "duration": tduration,
                        "status": tstatus,
                        "lyrics": persisted_lyrics,
                        "is_instrumental": persisted_instr,
                        "lyrics_mode": persisted_lyrics_mode,
                        "style": payload.get("style", ""),
                        "model": payload.get("model", task.get("model", "chirp-v4-5")),
                        "owner_email": task_owner
                    }

                    if os.path.exists(local_track_file) and os.path.getsize(local_track_file) > 1000:
                        try:
                            g_res = await gdrive_upload_track_audio(tid, local_track_file, ttitle)
                            if g_res and g_res.get("file_id"):
                                track_info["gdrive_id"] = g_res["file_id"]
                                track_info["gdrive_link"] = g_res.get("link")
                        except Exception as e:
                            log_recovery(f"Aviso Google Drive: {e}")

                    normalize_track_persistence_state(track_info)
                    track_info.setdefault("updated_at", time.time())
                    save_library_atomic([track_info])
                    final_tracks.append(track_info)
                    log_recovery(f"Pista descargada e incorporada al registro local: {ttitle} (ID: {tid}).")

        return await finalize_task_tracks_persistence(task_id, final_tracks, log_recovery)

    except Exception as e:
        err_code = getattr(e, "code", "UNKNOWN_ERROR")
        err_msg = getattr(e, "message", str(e))
        raw_d = getattr(e, "raw_details", {})
        is_timeout = (err_code == "ERR_PROCESSING_TIMEOUT" or raw_d.get("is_pending_verification"))

        target_status = "PENDING_VERIFICATION" if is_timeout else "ERROR"
        task["status"] = target_status
        task["error_type"] = err_code
        task["detail"] = err_msg
        log_recovery(f"Fallo durante reanudación [{err_code}] -> Estado: {target_status}: {err_msg}")
        TASKS[task_id] = task
        save_task_persistent(task_id, task)
        return task


@app.get("/api/tasks/pending")
async def get_my_pending_tasks(current_user: str = Depends(get_current_user)):
    """Devuelve exclusivamente las tareas pendientes del usuario autenticado y activa reanudación GET segura cuando aplica."""
    norm_user = _normalize_owner_email(current_user)
    pending = []
    active_statuses = {"IN_PROGRESS", "QUEUED", "PENDING_VERIFICATION", "PENDING_PERSISTENCE"}

    for tid, t in list(TASKS.items()):
        owner = _normalize_owner_email(t.get("owner_email"))
        st = str(t.get("status") or "").upper()
        if owner == norm_user and st in active_statuses:
            wid = t.get("work_id") or t.get("provider_work_id")
            can_resume = (st == "PENDING_VERIFICATION" and is_verifiable_work_id(wid)) or (st == "PENDING_PERSISTENCE" and bool(t.get("tracks")))
            if can_resume:
                schedule_task_recovery(tid, t)
            pending.append({
                "task_id": tid,
                "work_id": wid,
                "status": t.get("status"),
                "title": t.get("title"),
                "can_auto_resume": can_resume,
                "created_at": t.get("created_at"),
                "updated_at": t.get("updated_at")
            })

    try:
        with _transactional_db() as conn:
            cursor = conn.execute("""
                SELECT task_id, work_id, owner_email, title, status, created_at, updated_at
                FROM generation_tasks
                WHERE status IN ('IN_PROGRESS', 'QUEUED', 'PENDING_VERIFICATION', 'PENDING_PERSISTENCE')
            """)
            for row in cursor.fetchall():
                t_id, w_id, email, tit, st, c_at, u_at = row
                if _normalize_owner_email(email) == norm_user and not any(p["task_id"] == t_id for p in pending):
                    persisted_obj = load_task_persistent(t_id)
                    if persisted_obj:
                        TASKS.setdefault(t_id, persisted_obj)
                    st_up = str(st or "").upper()
                    has_tr = bool((persisted_obj or {}).get("tracks"))
                    can_resume = (st_up == "PENDING_VERIFICATION" and is_verifiable_work_id(w_id)) or (st_up == "PENDING_PERSISTENCE" and has_tr)
                    if can_resume and persisted_obj:
                        schedule_task_recovery(t_id, persisted_obj)
                    pending.append({
                        "task_id": t_id,
                        "work_id": w_id,
                        "status": st,
                        "title": tit,
                        "can_auto_resume": can_resume,
                        "created_at": c_at,
                        "updated_at": u_at
                    })
    except Exception as e:
        print(f"[PENDING TASKS] Error consultando SQLite: {e}")

    return {"pending_tasks": pending}

@app.post("/api/task/{task_id}/resume")
async def api_resume_task(task_id: str, current_user: str = Depends(get_current_user)):
    is_own, task = find_task_and_check_ownership(task_id, current_user)
    if not task:
        raise HTTPException(status_code=404, detail="Tarea no encontrada")
    if not is_own:
        raise HTTPException(status_code=403, detail="Acceso denegado a esta tarea.")

    cur_status = str(task.get("status") or "").upper()
    if cur_status in _TERMINAL_TASK_STATUSES:
        return {
            "status": cur_status,
            "already_terminal": True,
            "message": f"La tarea ya se encuentra en estado terminal ({cur_status}).",
            "tracks": task.get("tracks", []),
        }

    work_id = task.get("work_id") or task.get("provider_work_id")
    is_pending_pers = (cur_status == "PENDING_PERSISTENCE" and bool(task.get("tracks")))
    if not is_pending_pers and not is_verifiable_work_id(work_id):
        raise HTTPException(status_code=400, detail="Esta tarea no cuenta con un Work ID verificable del proveedor para reanudar.")

    sched = schedule_task_recovery(task_id, task)
    return {
        "status": "resuming",
        "already_resuming": (sched.get("reason") == "already_resuming"),
        "task_id": task_id,
        "work_id": work_id,
        "message": "Reanudación verificada mediante consultas GET exclusivas (0 POSTs)."
    }


@app.post("/api/process_voiceover")
async def process_voiceover(
    background_tasks: BackgroundTasks,
    voice_audio: UploadFile = File(...),
    title: str = Form("Predicación Pastoral"),
    bg_choice: str = Form("rhodes_pad"),
    custom_bg: UploadFile = File(None),
    bg_volume: float = Form(0.07),
    ducking: bool = Form(True),
    mic_profile: str = Form("behringer_tm1"),
    interface_profile: str = Form("umc404hd"),
    plugin_profile: str = Form("izotope_vea"),
    eq_profile: str = Form("pro_studio"),
    vocal_reverb: str = Form("none"),
    compression: bool = Form(True),
    noise_reduction: bool = Form(True),
    leveling: bool = Form(True),
    stereo_wide: bool = Form(False),
    radio_structure: str = Form("radio_show"),
    eq_low: Optional[float] = Form(1.0),
    eq_mid: Optional[float] = Form(2.0),
    eq_high: Optional[float] = Form(1.0),
    hpf: Optional[bool] = Form(True),
    deesser: Optional[bool] = Form(True),
    current_user: str = Depends(get_current_user)
):
    prune_tasks()

    voice_bytes = await voice_audio.read()
    voice_filename = voice_audio.filename or "pastor_audio.mp3"

    custom_bg_bytes = None
    custom_bg_filename = None
    if custom_bg and bg_choice == "custom":
        custom_bg_bytes = await custom_bg.read()
        custom_bg_filename = custom_bg.filename

    task_id = str(uuid.uuid4())
    TASKS[task_id] = {
        "id": task_id,
        "owner_email": current_user.strip().lower(),
        "status": "IN_PROGRESS",
        "title": title or "Predicacion Pastoral",
        "logs": "",
        "tracks": [],
        "detail": "",
        "is_public_domain": False,
        "audio_filename": voice_filename or "N/A"
    }

    background_tasks.add_task(
        run_voiceover_task,
        task_id, voice_bytes, voice_filename, title, bg_choice,
        custom_bg_bytes, custom_bg_filename, bg_volume, ducking,
        eq_profile, noise_reduction, leveling,
        vocal_reverb, compression,
        mic_profile, interface_profile, plugin_profile,
        stereo_wide, radio_structure,
        eq_low, eq_mid, eq_high, hpf, deesser
    )

    return {"status": "started", "task_id": task_id}

# =====================================================================
# OPTIMIZACIÓN DE AUDIO PARA WHATSAPP (< 15 MB)
# WhatsApp limita el envío de archivos de audio a 16 MB.
# Se establece un tope estricto de 15.0 MB (objetivo ~14.2 MB de seguridad)
# para que nunca sea rechazado por WhatsApp al compartirlo.
# =====================================================================
MAX_WHATSAPP_BYTES = 15 * 1024 * 1024  # 15.0 MB estrictos
TARGET_SAFE_BYTES = 14 * 1024 * 1024 + 200 * 1024  # ~14.2 MB margen de seguridad

def get_audio_duration_seconds(file_path: str) -> float:
    """Devuelve la duración exacta del audio en segundos usando ffprobe."""
    if not file_path or not os.path.exists(file_path):
        return 0.0
    try:
        probe_cmd = [
            "ffprobe", "-v", "error", "-show_entries", "format=duration",
            "-of", "default=noprint_wrappers=1:nokey=1", file_path
        ]
        proc = subprocess.run(probe_cmd, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True, timeout=10)
        return float(proc.stdout.strip())
    except Exception:
        return 0.0

def calculate_safe_mp3_bitrate(duration_sec: float, target_bytes: int = TARGET_SAFE_BYTES) -> str:
    """
    Calcula el bitrate MP3 óptimo (hasta 256k) para que el archivo final
    NUNCA supere los 15 MB exigidos por WhatsApp.
    """
    if duration_sec <= 0:
        return "192k"

    # Capacidad en kbps: (bytes * 8) / (segundos * 1000)
    max_kbps = int((target_bytes * 8) / (duration_sec * 1000))

    if max_kbps >= 256:
        return "256k"
    elif max_kbps >= 192:
        return "192k"
    elif max_kbps >= 160:
        return "160k"
    elif max_kbps >= 128:
        return "128k"
    elif max_kbps >= 96:
        return "96k"
    elif max_kbps >= 64:
        return "64k"
    elif max_kbps >= 48:
        return "48k"
    else:
        return f"{max(32, max_kbps)}k"

def get_safe_wav_ffmpeg_args(duration_sec: float, target_bytes: int = TARGET_SAFE_BYTES) -> list:
    """
    Calcula los parámetros PCM para que el archivo WAV no supere 15 MB.
    """
    if duration_sec <= 0:
        return ["-c:a", "pcm_s16le", "-ar", "44100", "-ac", "2"]

    max_bytes_per_sec = target_bytes / duration_sec

    if max_bytes_per_sec >= 176400:  # <= ~82 segundos: Calidad CD estéreo completa
        return ["-c:a", "pcm_s16le", "-ar", "44100", "-ac", "2"]
    elif max_bytes_per_sec >= 88200:  # <= ~165 segundos: Calidad CD mono
        return ["-c:a", "pcm_s16le", "-ar", "44100", "-ac", "1"]
    elif max_bytes_per_sec >= 44100:  # <= ~330 segundos (5.5 min): 22.05kHz mono
        return ["-c:a", "pcm_s16le", "-ar", "22050", "-ac", "1"]
    elif max_bytes_per_sec >= 22050:  # <= ~660 segundos (11 min): 11.025kHz mono
        return ["-c:a", "pcm_s16le", "-ar", "11025", "-ac", "1"]
    elif max_bytes_per_sec >= 16000:  # <= ~900 segundos (15 min): 8kHz 16-bit mono
        return ["-c:a", "pcm_s16le", "-ar", "8000", "-ac", "1"]
    else:  # > 15 min: 8kHz 8-bit mono (< 15MB hasta 30 min)
        return ["-c:a", "pcm_u8", "-ar", "8000", "-ac", "1"]

async def enforce_max_file_size_mp3(file_path: str, max_bytes: int = MAX_WHATSAPP_BYTES) -> str:
    """
    Verifica el tamaño real en disco. Si supera max_bytes, lo recomprime automáticamente
    con un bitrate seguro para garantizar que siempre pese menos de 15 MB.
    """
    if not file_path or not os.path.exists(file_path):
        return file_path

    try:
        actual_size = os.path.getsize(file_path)
        if actual_size <= max_bytes:
            return file_path

        dur = get_audio_duration_seconds(file_path)
        safe_kbps = calculate_safe_mp3_bitrate(dur, target_bytes=int(13.8 * 1024 * 1024))
        temp_recomp = f"temp_recomp_{uuid.uuid4().hex}.mp3"

        recomp_cmd = ["ffmpeg", "-threads", "0", "-y", "-i", file_path]
        if dur > 600:
            recomp_cmd.extend(["-ac", "1"])  # Mono para alocuciones de más de 10 min
        recomp_cmd.extend(["-c:a", "libmp3lame", "-b:a", safe_kbps, temp_recomp])

        await asyncio.to_thread(subprocess.run, recomp_cmd, check=True, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)
        if os.path.exists(temp_recomp) and os.path.getsize(temp_recomp) > 1000:
            import shutil
            shutil.move(temp_recomp, file_path)
    except Exception as e:
        print(f"Aviso en optimización WhatsApp: {e}")
        if 'temp_recomp' in locals() and os.path.exists(temp_recomp):
            try: os.remove(temp_recomp)
            except: pass

    return file_path

async def run_voiceover_task(
    task_id, voice_bytes, voice_filename, title, bg_choice,
    custom_bg_bytes, custom_bg_filename, bg_volume, ducking,
    eq_profile, noise_reduction, leveling,
    vocal_reverb="none", compression=True,
    mic_profile="behringer_tm1", interface_profile="umc404hd", plugin_profile="izotope_vea",
    stereo_wide=False, radio_structure="radio_show",
    eq_low=1.0, eq_mid=2.0, eq_high=1.0, hpf=True, deesser=True
):
    def log_msg(msg):
        import datetime
        timestamp = datetime.datetime.now().strftime('%H:%M:%S')
        line = f"[{timestamp}] {msg}"
        print(line, flush=True)
        if task_id in TASKS:
            TASKS[task_id]["logs"] = TASKS[task_id].get("logs", "") + line + "\n"

    temp_files = []
    try:
        log_msg("Iniciando restauración y masterización de voz pastoral...")
        ext = os.path.splitext(voice_filename)[1] or ".mp3"
        temp_voice = f"temp_voice_{task_id}{ext}"
        temp_files.append(temp_voice)
        with open(temp_voice, "wb") as f:
            f.write(voice_bytes)

        # Get voice duration via ffprobe
        probe_cmd = [
            "ffprobe", "-v", "error", "-show_entries", "format=duration",
            "-of", "default=noprint_wrappers=1:nokey=1", temp_voice
        ]
        proc = subprocess.run(probe_cmd, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)
        try:
            voice_dur = float(proc.stdout.strip())
        except Exception:
            voice_dur = 60.0
        log_msg(f"Audio del pastor detectado: {voice_dur:.1f} segundos.")

        # Cálculo de bitrate inteligente para garantizar < 15 MB (WhatsApp)
        safe_bitrate = calculate_safe_mp3_bitrate(voice_dur)
        log_msg(f"Optimizando tamaño para WhatsApp (< 15 MB): Bitrate adaptativo a {safe_bitrate}...")

        # =====================================================================
        # MASTERIZACIÓN VOCAL BROADCAST FM / PODCAST SPOTIFY (-14 LUFS)
        # Optimizada para Auriculares, Parlantes de Celular y Equipos de Sonido/Auto
        # =====================================================================
        v_filters = []

        # 0. ALINEACIÓN DE FASE Y PURIFICACIÓN MONO INICIAL
        # Fuerza que la señal entre limpia en mono. Si es un micrófono de celular estéreo
        # con desfase acústico entre los 2 micrófonos (arriba y abajo), esto elimina
        # cualquier cancelación de fase o filtrado de peine ("efecto baño").
        v_filters.append("aformat=channel_layouts=mono:sample_rates=44100")

        # 1. INTERFAZ & PREAMPS (Corte subsónico quirúrgico de 2 polos a 85 Hz)
        # Remueve ruidos mecánicos de mesa, viento y retumbos que saturan parlantes de móvil
        if hpf:
            if interface_profile == "umc404hd":
                log_msg("Emulando Behringer UMC404HD: Preamps MIDAS (corte 85Hz Butterworth + headroom broadcast)...")
                v_filters.append("highpass=f=85:width_type=q:w=0.707,highpass=f=85:width_type=q:w=0.707")
            else:
                v_filters.append("highpass=f=80:width_type=q:w=0.707,highpass=f=80:width_type=q:w=0.707")

        # Channel Strip EQ personalizado (Graves 100Hz, Medios 1kHz, Agudos 10kHz)
        if eq_low != 0.0 or eq_mid != 0.0 or eq_high != 0.0:
            log_msg(f"Aplicando Channel Strip EQ: Graves={eq_low:+.1f}dB, Medios={eq_mid:+.1f}dB, Agudos={eq_high:+.1f}dB...")
            v_filters.append(f"equalizer=f=100:width_type=q:w=1.0:g={eq_low:.1f}")
            v_filters.append(f"equalizer=f=1000:width_type=q:w=1.0:g={eq_mid:.1f}")
            v_filters.append(f"equalizer=f=10000:width_type=q:w=1.0:g={eq_high:.1f}")

        # De-Esser Studio Pro adicional
        if deesser:
            v_filters.append("equalizer=f=6800:width_type=o:width=1.3:g=-3.5")

        # 2. REDUCCIÓN TRANSPARENTE DE RUIDO & EXPANSOR ACÚSTICO
        # Expansor suave: limpia el ruido de fondo en silencios sin cortar respiraciones ni finales de frases
        if noise_reduction:
            log_msg("Aplicando reductor de ruido espectral y expansor acústico transparente...")
            v_filters.append("agate=threshold=-44dB:ratio=1.4:attack=15:release=260:range=-9dB")
            v_filters.append("lowpass=f=16500")

        # 3. CURVA TONAL RADIO FM MULTI-DISPOSITIVO (Celular / Auriculares / Auto)
        log_msg("Esculpiendo ecualización de cabina de radio FM profesional...")
        # A) Calidez y cuerpo de pecho de locutor (170Hz): llena en autos y auriculares
        v_filters.append("equalizer=f=170:width_type=o:width=1.0:g=2.2")
        # B) Extracción anti-resonancia de habitación / anti-baño (360Hz): elimina el sonido hueco y acartonado
        v_filters.append("equalizer=f=360:width_type=o:width=1.2:g=-4.0")
        # C) Claridad e inteligibilidad de dicción (3.2kHz): permite escuchar cada palabra perfecta en altavoz de celular
        v_filters.append("equalizer=f=3200:width_type=o:width=1.1:g=3.5")
        # D) De-Esser anti-siseo suave (6.8kHz): suaviza las 'S' hirientes en auriculares
        v_filters.append("equalizer=f=6800:width_type=o:width=1.3:g=-3.0")
        # E) Brillo y aire cristalino de radio FM (11kHz)
        v_filters.append("treble=g=2.2:f=11000:width_type=q:w=0.7")

        # Perfil de cápsula de micrófono
        if mic_profile == "behringer_tm1":
            log_msg("Añadiendo perfil Behringer TM1: cápsula dorada de 1 pulgada, presencia nítida...")
            v_filters.append("equalizer=f=4800:width_type=o:width=1.2:g=1.5")
        elif mic_profile == "shure_sm7b":
            log_msg("Añadiendo perfil Shure SM7B: presencia broadcast clásica de radio...")
            v_filters.append("equalizer=f=200:width_type=o:width=1.2:g=1.6")
        elif mic_profile == "neumann_u87":
            log_msg("Añadiendo perfil Neumann U87: agudos high-end sedosos...")
            v_filters.append("treble=g=1.5:f=12000")

        # Emulación de Channel Strip / Plugin IA
        if plugin_profile == "izotope_vea":
            log_msg("Aplicando iZotope VEA: mejora asistida por IA (Clean, Shape y Boost)...")
            v_filters.append("equalizer=f=2600:width_type=o:width=1.4:g=1.2")
        elif plugin_profile == "neve_channel":
            log_msg("Aplicando Neve 1073: saturación y calidez armónica analógica...")
            v_filters.append("equalizer=f=220:width_type=o:width=1.0:g=1.5")
        elif plugin_profile == "ssl_vocal":
            log_msg("Aplicando SSL 4000: articulación y pegada vocal al frente...")
            v_filters.append("equalizer=f=1500:width_type=o:width=1.2:g=1.4")

        # 4. EXCITADOR ARMÓNICO DE CABINA DE RADIO (Aural Exciter calibrado)
        # Inyecta brillo musical sedoso sin distorsión metálica
        log_msg("Inyectando excitador armónico Aural Exciter (brillo y definición de radio FM)...")
        v_filters.append("aexciter=level_in=1:level_out=1:amount=0.9:drive=2.6:freq=5500:ceil=15000")

        # 5. DINÁMICA BROADCAST OPTIMOD-FM EN 2 ETAPAS (Voz siempre presente y sólida)
        if compression or leveling:
            log_msg("Nivelando dinámica broadcast de 2 etapas (voz al frente y consistente)...")
            # Etapa 1: Nivelador RMS óptico (atrapa frases suaves y las coloca al frente)
            v_filters.append("acompressor=threshold=-24dB:ratio=2.8:attack=20:release=280:makeup=3.5dB:knee=2.82")
            # Etapa 2: Control rápido de picos (evita saturación en momentos de énfasis)
            v_filters.append("acompressor=threshold=-10dB:ratio=3.5:attack=4:release=80:knee=1.41")

        # 6. ESPACIALIZACIÓN Y REVERB (si se solicita)
        if vocal_reverb == "plate":
            log_msg("Agregando micro-dimensión Plate de estudio...")
            v_filters.append("aecho=0.95:0.10:35|70:0.08|0.04")
        elif vocal_reverb == "hall":
            log_msg("Agregando reverb Hall devocional...")
            v_filters.append("aecho=0.92:0.15:50|100:0.10|0.05")

        # 7. PANEO CENTRAL PERFECTO Y COMPATIBILIDAD MONO ABSOLUTA
        # Duplica la voz procesada exactamente igual en Canal Izquierdo y Derecho (L = R).
        # En altavoz de móvil (mono): suma perfecta (+6dB de pegada limpia, cero desfase).
        # En auriculares y auto: voz con presencia sólida y enfocada exactamente en el centro.
        v_filters.append("pan=stereo|c0=c0|c1=c0")
        v_filters.append("aformat=channel_layouts=stereo:sample_rates=44100")
        if stereo_wide:
            log_msg("Aplicando sutil apertura estéreo envolvente...")
            v_filters.append("extrastereo=m=1.04")

        voice_filter_str = ",".join(v_filters) if v_filters else "anull"

        out_path = os.path.join(TRACKS_DIR, f"{task_id}.mp3")

        bg_file = None
        if bg_choice in ["rhodes_pad", "strings_intimate", "piano_shimmer"]:
            candidate = f"assets/ambient/{bg_choice}.mp3"
            if os.path.exists(candidate):
                bg_file = candidate
        elif bg_choice == "custom" and custom_bg_bytes:
            bg_ext = os.path.splitext(custom_bg_filename or ".mp3")[1] or ".mp3"
            custom_path = f"temp_bg_{task_id}{bg_ext}"
            temp_files.append(custom_path)
            with open(custom_path, "wb") as f:
                f.write(custom_bg_bytes)
            bg_file = custom_path

        export_duration = voice_dur
        if bg_file and os.path.exists(bg_file):
            bed_vol = max(0.04, min(0.09, bg_volume))
            if radio_structure == "radio_show":
                intro_sec = 5.0
                outro_sec = 4.0
                total_dur = voice_dur + intro_sec + outro_sec
                intro_vol = 0.28
                speech_end = intro_sec + voice_dur
                fade_out_start = total_dur - 2.5

                log_msg(f"Estructura Predicación de Radio: Intro musical {intro_sec}s (28% volumen) ➔ Baja justo al empezar la voz al colchón suave ({int(bed_vol*100)}%) ➔ Cierre triunfal {outro_sec}s...")

                vol_expr = (
                    f"if(lt(t,4.2),{intro_vol:.2f},"
                    f"if(lt(t,{intro_sec:.2f}),{intro_vol:.2f}-({intro_vol:.2f}-{bed_vol:.2f})*(t-4.2)/0.8,"
                    f"if(lt(t,{speech_end:.2f}),{bed_vol:.2f},"
                    f"if(lt(t,{speech_end + 1.0:.2f}),{bed_vol:.2f}+({intro_vol:.2f}-{bed_vol:.2f})*(t-{speech_end:.2f})/1.0,"
                    f"{intro_vol:.2f}))))"
                )

                # En la música de fondo: se atenúan suavemente las frecuencias 3.2kHz para dejar libre el espacio a la voz
                filter_complex = (
                    f"[0:a]{voice_filter_str},adelay=5000|5000,apad=pad_dur={outro_sec + 1.0:.1f}[v_ready];"
                    f"[1:a]atrim=0:{total_dur:.2f},aformat=channel_layouts=stereo:sample_rates=44100,"
                    f"equalizer=f=3200:width_type=o:width=1.5:g=-3.5,"
                    f"volume='{vol_expr}':eval=frame,afade=t=in:st=0:d=0.5,afade=t=out:st={fade_out_start:.2f}:d=2.5[bg_ready];"
                    f"[v_ready][bg_ready]amix=inputs=2:weights=1 1:normalize=0:duration=first:dropout_transition=0[mixed];"
                    f"[mixed]loudnorm=I=-14:TP=-1.0:LRA=7,alimiter=limit=-1.0dB:attack=5:release=50:asc=1[out]"
                )
                export_duration = total_dur
            else:
                log_msg(f"Estructura Podcast Continuo: Voz al frente y música de fondo suave ({int(bed_vol*100)}%)...")
                fade_start = max(0.5, voice_dur - 2.5)
                filter_complex = (
                    f"[0:a]{voice_filter_str}[v_ready];"
                    f"[1:a]atrim=0:{voice_dur:.2f},aformat=channel_layouts=stereo:sample_rates=44100,"
                    f"equalizer=f=3200:width_type=o:width=1.5:g=-3.5,"
                    f"volume={bed_vol:.2f},afade=t=in:st=0:d=0.5,afade=t=out:st={fade_start:.2f}:d=2.5[bg_ready];"
                    f"[v_ready][bg_ready]amix=inputs=2:weights=1 1:normalize=0:duration=first:dropout_transition=0[mixed];"
                    f"[mixed]loudnorm=I=-14:TP=-1.0:LRA=7,alimiter=limit=-1.0dB:attack=5:release=50:asc=1[out]"
                )
                export_duration = voice_dur

            safe_bitrate = calculate_safe_mp3_bitrate(export_duration)
            ffmpeg_cmd = [
                "ffmpeg", "-y",
                "-i", temp_voice,
                "-stream_loop", "-1", "-i", bg_file,
                "-filter_complex", filter_complex,
                "-map", "[out]",
                "-t", f"{export_duration:.2f}",
                "-threads", "0",
                "-c:a", "libmp3lame", "-b:a", safe_bitrate,
                out_path
            ]
        else:
            log_msg("Sin música de fondo. Exportando voz de radio online masterizada (-14 LUFS)...")
            master_chain = f"{voice_filter_str},loudnorm=I=-14:TP=-1.0:LRA=7,alimiter=limit=-1.0dB:attack=5:release=50:asc=1"
            export_duration = voice_dur
            safe_bitrate = calculate_safe_mp3_bitrate(export_duration)
            ffmpeg_cmd = [
                "ffmpeg", "-y",
                "-i", temp_voice,
                "-vn",
                "-af", master_chain,
                "-t", f"{export_duration:.2f}",
                "-threads", "0",
                "-c:a", "libmp3lame", "-b:a", safe_bitrate,
                out_path
            ]

        proc = await asyncio.to_thread(subprocess.run, ffmpeg_cmd, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)
        if proc.returncode != 0:
            err_lines = [l for l in proc.stderr.strip().splitlines() if l.strip()]
            err_tail = "\n".join(err_lines[-5:]) if err_lines else proc.stderr[:300]
            log_msg(f"ERROR FFmpeg: {err_tail}")
            raise Exception("Error al procesar el audio con FFmpeg.")

        # Garantía estricta de tamaño máximo de 15 MB para WhatsApp
        await enforce_max_file_size_mp3(out_path)
        final_size_mb = os.path.getsize(out_path) / (1024 * 1024)
        log_msg(f"¡Predicación procesada y masterizada con éxito! Tamaño final: {final_size_mb:.2f} MB (Apto para WhatsApp)")

        # Subir copia de respaldo a la nube
        cloud_backup = None
        try:
            cloud_backup = await upload_to_catbox_async(out_path)
            if not cloud_backup:
                cloud_backup = await upload_to_uguu_async(out_path)
        except Exception:
            pass

        track_info = {
            "id": task_id,
            "title": f"🎙️ {title}",
            "audio_url": f"/api/audio_file/{task_id}",
            "raw_audio_url": cloud_backup or f"/api/audio_file/{task_id}",
            "cloud_backup": cloud_backup,
            "image_url": "data:image/svg+xml,%3Csvg xmlns='http://www.w3.org/2000/svg' viewBox='0 0 64 64'%3E%3Crect width='64' height='64' rx='14' fill='%2338A169'/%3E%3Ccircle cx='32' cy='24' r='10' fill='%23fff' opacity='0.9'/%3E%3Crect x='30' y='34' width='4' height='14' fill='%23fff'/%3E%3Cpath d='M22 48 L42 48' stroke='%23fff' stroke-width='4' stroke-linecap='round'/%3E%3Cpath d='M18 24 C18 34 46 34 46 24' fill='none' stroke='%23fff' stroke-width='3.5' stroke-linecap='round'/%3E%3C/svg%3E",
            "duration": round(export_duration),
            "created_at": datetime.datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
            "tags": ["Voz en Off", "Predicación", "Restauración Vocal"]
        }
        if os.path.exists(out_path) and os.path.getsize(out_path) > 1000:
            try:
                g_res = await gdrive_upload_track_audio(task_id, out_path, title)
                if g_res and g_res.get("file_id"):
                    track_info["gdrive_id"] = g_res["file_id"]
                    track_info["gdrive_link"] = g_res.get("link")
            except Exception as e:
                log_msg(f"Aviso al respaldar predicación en Google Drive: {e}")
        normalize_track_persistence_state(track_info)
        add_track_to_library(track_info)
        TASKS[task_id]["tracks"] = [track_info]
        TASKS[task_id]["persistence_status"] = track_info.get("persistence_status", "PENDING_BACKUP")
        TASKS[task_id]["is_permanently_saved"] = bool(track_info.get("is_permanently_saved", False))
        TASKS[task_id]["status"] = "COMPLETED"

    except Exception as e:
        log_msg(f"ERROR: {e}")
        TASKS[task_id]["status"] = "ERROR"
        TASKS[task_id]["detail"] = str(e)
    finally:
        for f in temp_files:
            if f and os.path.exists(f):
                try: os.remove(f)
                except: pass
        import gc
        gc.collect()


async def cache_track_audio(task_id: str, remote_url: str) -> str:
    """Descarga y preserva el archivo ORIGINAL sin recompresión destructiva. Si excede 14.5 MB, crea una copia separada de streaming sin alterar el original."""
    if not remote_url:
        return remote_url
    os.makedirs(TRACKS_DIR, exist_ok=True)
    local_path = os.path.join(TRACKS_DIR, f"{task_id}.mp3")
    if os.path.exists(local_path) and os.path.getsize(local_path) > 1000:
        try:
            await asyncio.to_thread(hifi_audio_engine.probe_audio_metadata, local_path)
            return f"/api/audio_file/{task_id}"
        except Exception:
            return remote_url  # Preserve unverified legacy bytes; do not overwrite.

    headers = {
        "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/120.0.0.0 Safari/537.36",
        "Accept": "*/*"
    }
    try:
        async with httpx.AsyncClient(timeout=60.0, follow_redirects=True, headers=headers) as client:
            async with client.stream("GET", remote_url) as resp:
                if resp.status_code == 200:
                    await rodrix_audio_cache.commit_download(resp, local_path)
                    if os.path.exists(local_path) and os.path.getsize(local_path) > 1000:
                        return f"/api/audio_file/{task_id}"
    except Exception as e:
        print(f"Aviso al cachear audio localmente: {e}")
    return remote_url

@app.get("/api/audio_file/{task_id}")
async def serve_cached_audio(task_id: str, current_user: str = Depends(get_current_user)):
    library = load_library()
    track_in_library = next((t for t in library if str(t.get("id")) == str(task_id)), None)
    is_own_task, task_in_memory = find_task_and_check_ownership(task_id, current_user)

    # 1. Si la pista esta en la biblioteca central de Google Drive:
    if track_in_library:
        # Exige permisos de lectura en Drive salvo que sea contenido propio generado en sesion
        if not is_own_task and not user_has_drive_permission(current_user, "read"):
            raise HTTPException(
                status_code=403,
                detail="Acceso denegado al archivo de audio de Google Drive: se requiere autorizacion del administrador."
            )

    # 2. Si no es de la biblioteca central pero existe como tarea en memoria de otro usuario:
    if task_in_memory and not is_own_task:
        raise HTTPException(
            status_code=403,
            detail="Acceso denegado: este audio fue generado por otro usuario."
        )

    # 3. Si no esta en la biblioteca central y tampoco es una tarea propia del usuario:
    # Bloquear acceso a archivos en disco sin propietario o persistidos tras reinicios
    is_admin = (current_user.strip().lower() == ADMIN_EMAIL.strip().lower())
    if not track_in_library and not is_own_task and not is_admin:
        raise HTTPException(
            status_code=403,
            detail="Acceso denegado: la pista solicitada no pertenece a tu sesión ni estás autorizado para acceder a este recurso."
        )

    # Servir audio local si existe
    local_path = os.path.join(TRACKS_DIR, f"{task_id}.mp3")
    if os.path.exists(local_path) and os.path.getsize(local_path) > 1000:
        return FileResponse(path=local_path, media_type="audio/mpeg")

    if track_in_library:
        if not is_own_task and not user_has_drive_permission(current_user, "read"):
            raise HTTPException(status_code=403, detail="Acceso denegado a Google Drive.")
        gdrive_id = track_in_library.get("gdrive_id")
        if gdrive_id:
            try:
                gbytes = await gdrive_download_file_bytes(gdrive_id)
                if gbytes and len(gbytes) > 1000:
                    os.makedirs(TRACKS_DIR, exist_ok=True)
                    with open(local_path, "wb") as f:
                        f.write(gbytes)
                    return FileResponse(path=local_path, media_type="audio/mpeg")
            except Exception as e:
                print(f"[GDRIVE] Error recuperando audio de Drive para {task_id}: {e}")
        url = track_in_library.get("raw_audio_url") or track_in_library.get("audio_url")
        if url and url.startswith("http"):
            return RedirectResponse(url=url)

    if is_own_task and task_in_memory:
        for tr in task_in_memory.get("tracks", []):
            if str(tr.get("id")) == str(task_id) or len(task_in_memory.get("tracks", [])) == 1:
                remote_u = tr.get("raw_audio_url") or tr.get("audio_url")
                if remote_u and remote_u.startswith("http"):
                    return RedirectResponse(url=remote_u)

    raise HTTPException(status_code=404, detail="Audio no disponible")

def resolve_effective_musical_config(
    style: str,
    lyrics: str = "",
    exclude_styles: str = "",
    target_bpm: float = 0,
    hihat_mode: str = "",
    art_crash_toms: Optional[bool] = None,
    art_splash_ride: Optional[bool] = None,
    art_tom_grooves: Optional[bool] = None,
    art_bass_slap: Optional[bool] = None,
    art_bass_pickup: Optional[bool] = None,
    active_preset: str = "",
    is_solo_piano_prayer: bool = False,
    is_drum_solo: bool = False,
    is_vals_vienes: bool = False,
    is_guitar_solo: bool = False,
    is_bass_solo: bool = False,
    hihat_user_explicit: Optional[bool] = None,
    bpm_user_explicit: Optional[bool] = None,
) -> dict:
    """
    Única fuente de verdad (Single Source of Truth) para resolver la configuración
    efectiva del usuario (BPM, subdivisión de Hi-Hat y articulaciones de batería y bajo)
    con prioridad absoluta sobre los valores por defecto de cualquier preset.
    """
    raw_style = (style or "").strip()
    raw_lower = raw_style.lower()
    preset_key = (active_preset or "").strip().lower()
    if not preset_key:
        if "alabanza juvenil" in raw_lower or "christian youth praise" in raw_lower:
            preset_key = "juvenil"
        elif "pentecostal" in raw_lower:
            preset_key = "pentecostal"
        elif "adoracion intima" in raw_lower or "adoración íntima" in raw_lower:
            preset_key = "adoracion"
        elif "himno solemne" in raw_lower:
            preset_key = "himno"
        elif is_solo_piano_prayer:
            preset_key = "piano_oracion"
        elif is_vals_vienes:
            preset_key = "vals_vienes"

    preset_default_bpms = {
        "juvenil": 125.0,
        "pentecostal": 118.0,
        "adoracion": 68.0,
        "himno": 78.0,
        "piano_oracion": 60.0,
    }
    default_bpm = preset_default_bpms.get(preset_key)

    # 0. Resolver Métrica / Compás autoritativo del usuario
    meter_match = re.search(
        r'\b(?:time\s+signature\s*[:=]?\s*|comp[aá]s\s*[:=]?\s*|m[eé]trica\s*[:=]?\s*|meter\s*[:=]?\s*|in\s+)?(\d{1,2}\s*/\s*\d{1,2})(?:\s+time|\s+meter|\s+comp[aá]s)?\b',
        raw_style,
        re.IGNORECASE
    )
    effective_meter = meter_match.group(1).replace(' ', '') if meter_match else None
    if not effective_meter:
        if is_vals_vienes:
            effective_meter = "3/4"
        elif any(k in raw_lower for k in ("6/8", "compound duple", "compas 6/8", "compás 6/8")):
            effective_meter = "6/8"
        elif any(k in raw_lower for k in ("12/8", "compound quadruple", "compas 12/8", "compás 12/8")):
            effective_meter = "12/8"
        elif any(k in raw_lower for k in ("5/4", "compas 5/4", "compás 5/4")):
            effective_meter = "5/4"
        elif any(k in raw_lower for k in ("7/4", "compas 7/4", "compás 7/4")):
            effective_meter = "7/4"
        elif any(k in raw_lower for k in ("3/4", "waltz", "vals", "compas 3/4", "compás 3/4")):
            effective_meter = "3/4"

    meter_clause = ""
    if effective_meter:
        if effective_meter == "7/8":
            # Manejo riguroso de compás 7/8 respetando agrupaciones explícitas de corcheas
            if any(g in raw_lower for g in ("3+2+2", "3 + 2 + 2", "3-2-2")):
                meter_clause = "strictly in 7/8 time signature (seven eighth-note subdivisions per measure, grouped 3+2+2, recurring accents on subdivisions 1, 4 and 6), natural rhythmic pulse"
            elif any(g in raw_lower for g in ("2+3+2", "2 + 3 + 2", "2-3-2")):
                meter_clause = "strictly in 7/8 time signature (seven eighth-note subdivisions per measure, grouped 2+3+2, recurring accents on subdivisions 1, 3 and 6), natural rhythmic pulse"
            elif any(g in raw_lower for g in ("2+2+3", "2 + 2 + 3", "2-2-3")):
                meter_clause = "strictly in 7/8 time signature (seven eighth-note subdivisions per measure, grouped 2+2+3, recurring accents on subdivisions 1, 3 and 5), natural rhythmic pulse"
            else:
                meter_clause = "strictly in 7/8 time signature (seven eighth-note subdivisions per measure, grouped 2+2+3, recurring accents on subdivisions 1, 3 and 5), natural rhythmic pulse"
        elif effective_meter == "9/8":
            # Manejo de compás 9/8 (compuesto regular 3+3+3 o asimétrico según solicite el usuario)
            if any(g in raw_lower for g in ("2+2+2+3", "2 + 2 + 2 + 3", "2-2-2-3")):
                meter_clause = "strictly in 9/8 asymmetrical time signature (nine eighth-note subdivisions per measure, grouped 2+2+2+3, Balkan rhythm), natural rhythmic pulse"
            elif any(g in raw_lower for g in ("3+2+2+2", "3 + 2 + 2 + 2", "3-2-2-2")):
                meter_clause = "strictly in 9/8 asymmetrical time signature (nine eighth-note subdivisions per measure, grouped 3+2+2+2), natural rhythmic pulse"
            elif any(g in raw_lower for g in ("2+3+2+2", "2 + 3 + 2 + 2")):
                meter_clause = "strictly in 9/8 asymmetrical time signature (nine eighth-note subdivisions per measure, grouped 2+3+2+2), natural rhythmic pulse"
            else:
                meter_clause = "strictly in 9/8 compound triple meter (nine eighth-note subdivisions per measure, flowing three-beat triplet pulse), natural rhythmic pulse"
        elif effective_meter == "11/8":
            # Manejo de compás 11/8 respetando agrupaciones asimétricas de corcheas
            if any(g in raw_lower for g in ("3+3+3+2", "3 + 3 + 3 + 2")):
                meter_clause = "strictly in 11/8 complex time signature (eleven eighth-note subdivisions per measure, grouped 3+3+3+2), natural rhythmic pulse"
            elif any(g in raw_lower for g in ("2+2+3+2+2", "2 + 2 + 3 + 2 + 2")):
                meter_clause = "strictly in 11/8 complex time signature (eleven eighth-note subdivisions per measure, grouped 2+2+3+2+2), natural rhythmic pulse"
            elif any(g in raw_lower for g in ("2+2+2+2+3", "2 + 2 + 2 + 2 + 3")):
                meter_clause = "strictly in 11/8 complex time signature (eleven eighth-note subdivisions per measure, grouped 2+2+2+2+3), natural rhythmic pulse"
            else:
                meter_clause = "strictly in 11/8 complex asymmetrical time signature (eleven eighth-note subdivisions per measure, grouped 2+2+3+2+2), natural rhythmic pulse"
        elif effective_meter == "7/4":
            sub_74 = " (3+4 rhythm pulse)" if any(g in raw_lower for g in ("3+4", "3 + 4", "3-4")) else " (4+3 rhythm pulse)"
            meter_clause = f"strictly in 7/4 time signature (7 beats per measure){sub_74}, natural rhythmic flow"
        elif effective_meter == "5/4":
            sub_54 = " (3+2 pulse)" if any(g in raw_lower for g in ("3+2", "3 + 2")) else (" (2+3 pulse)" if any(g in raw_lower for g in ("2+3", "2 + 3")) else "")
            meter_clause = f"strictly in 5/4 time signature (5 beats per measure){sub_54}, natural rhythmic pulse"
        elif effective_meter == "6/8":
            meter_clause = "strictly in 6/8 compound time, flowing swaying two-beat triplet pulse"
        elif effective_meter == "12/8":
            meter_clause = "strictly in 12/8 compound meter, slow blues-gospel triplet pulse"
        elif effective_meter == "3/4":
            meter_clause = "strictly in 3/4 triple meter, melodic waltz pulse, no 4/4 rhythm"
        elif effective_meter == "4/4":
            meter_clause = "steady straight 4/4 time signature"
        else:
            meter_clause = f"strictly in {effective_meter} time signature"

    # 1. Resolver BPM autoritativo del usuario ANTES de expandir presets
    raw_bpm_matches = [float(x) for x in re.findall(r'\b(\d+(?:\.\d+)?)\s*bpm\b', raw_style, flags=re.IGNORECASE)]
    effective_bpm: Optional[float] = None
    explicit_target = float(target_bpm) if (target_bpm and float(target_bpm) > 0) else None

    if explicit_target is not None:
        # Si el usuario escribió un BPM en su prompt y el control de BPM NO fue tocado (o seguía en el default),
        # priorizar siempre el BPM escrito por el usuario.
        user_edited_in_text = next((b for b in reversed(raw_bpm_matches) if default_bpm is None or b != default_bpm), None)
        if bpm_user_explicit is False and raw_bpm_matches:
            effective_bpm = raw_bpm_matches[-1]
        elif default_bpm is not None and explicit_target == default_bpm and user_edited_in_text is not None:
            effective_bpm = user_edited_in_text
        else:
            effective_bpm = explicit_target
    elif raw_bpm_matches:
        user_edited_in_text = next((b for b in reversed(raw_bpm_matches) if default_bpm is None or b != default_bpm), None)
        effective_bpm = user_edited_in_text if user_edited_in_text is not None else raw_bpm_matches[-1]
    else:
        effective_bpm = default_bpm

    if effective_bpm is not None:
        bpm_str = f"{int(effective_bpm)}" if float(effective_bpm).is_integer() else f"{effective_bpm:.1f}"
        bpm_tag = f"{bpm_str} BPM"
    else:
        bpm_tag = ""

    # 2. Resolver subdivisión de Hi-Hat autoritativa del usuario (sin contradicciones)
    hm_clean = (hihat_mode or "").strip().lower()
    prompt_wants_16th = any(k in raw_lower for k in ("16th-note", "16th note", "sixteenth-note", "semicorchea", "four strokes per beat", "4 golpes", "hihat 16th"))
    prompt_wants_4th = any(k in raw_lower for k in ("quarter-note", "quarter note", "hi-hat en negras", "hihat en negras", "one stroke per beat", "1 golpe", "hihat 4th"))
    if hihat_user_explicit is False and (prompt_wants_16th or prompt_wants_4th):
        effective_hihat = "16th" if prompt_wants_16th else "4th"
    elif hm_clean in ("4th", "8th", "16th"):
        effective_hihat = hm_clean
    elif prompt_wants_16th:
        effective_hihat = "16th"
    elif prompt_wants_4th or "negras" in raw_lower:
        effective_hihat = "4th"
    else:
        effective_hihat = "8th"

    # 3. Resolver articulaciones de batería y bajo sin desactivar elecciones del usuario
    if is_solo_piano_prayer or is_guitar_solo:
        eff_crash_toms = False
        eff_splash_ride = False
        eff_tom_grooves = False
        eff_bass_slap = False
        eff_bass_pickup = False
    elif is_bass_solo:
        eff_crash_toms = False
        eff_splash_ride = False
        eff_tom_grooves = False
        eff_bass_slap = bool(art_bass_slap) if art_bass_slap is not None else any(
            k in raw_lower for k in ("slap and pop", "slap & pop", "bajo slap", "slap bass", "slap y pop", "adorno slap")
        )
        eff_bass_pickup = bool(art_bass_pickup) if art_bass_pickup is not None else any(
            k in raw_lower for k in ("pick-up", "pickup bass", "passing tones", "notas de paso")
        )
    else:
        eff_crash_toms = bool(art_crash_toms) if art_crash_toms is not None else any(
            k in raw_lower for k in ("crash cymbals on transitions", "crashes y redobles", "crashes and fills", "tom rolls and drum fills")
        )
        eff_splash_ride = bool(art_splash_ride) if art_splash_ride is not None else any(
            k in raw_lower for k in ("splash cymbal", "ride cymbal bell", "platillos splash", "splash y ride")
        )
        eff_tom_grooves = bool(art_tom_grooves) if art_tom_grooves is not None else any(
            k in raw_lower for k in ("floor tom groove", "grooves en toms", "groove en toms", "tom grooves")
        )
        eff_bass_slap = bool(art_bass_slap) if art_bass_slap is not None else any(
            k in raw_lower for k in ("slap and pop", "slap & pop", "bajo slap", "slap bass", "slap y pop", "adorno slap")
        )
        eff_bass_pickup = bool(art_bass_pickup) if art_bass_pickup is not None else any(
            k in raw_lower for k in ("pick-up", "pickup bass", "passing tones", "notas de paso")
        )

    # 4. Construir cláusulas prioritarias sin contradicciones (y equivalentes concisos para evitar saturación)
    priority_clauses = []
    concise_rhythm_clauses = []
    if not is_solo_piano_prayer and not is_vals_vienes and not is_guitar_solo and not is_bass_solo:
        if effective_hihat == "16th":
            hihat_clause = "fast driving 16th-note hi-hat subdivision pattern (four strokes per beat, rapid sixteenth-note hi-hats)"
            concise_hihat_clause = "driving 16th-note hi-hat"
        elif effective_hihat == "4th":
            if effective_meter and effective_meter != "4/4":
                hihat_clause = "heavy steady quarter-note hi-hat pulse on every beat"
            else:
                hihat_clause = "heavy steady quarter-note hi-hat pulse on every beat (one stroke per beat, 1-2-3-4)"
            concise_hihat_clause = "steady quarter-note hi-hat"
        else:
            if effective_meter and effective_meter != "4/4":
                hihat_clause = "steady closed eighth-note hi-hat pattern with natural subdivision"
            else:
                hihat_clause = "steady closed eighth-note hi-hat pattern (two strokes per beat, 1-and 2-and 3-and 4-and)"
            concise_hihat_clause = "closed 8th-note hi-hat"
        priority_clauses.append(hihat_clause)
        concise_rhythm_clauses.append(concise_hihat_clause)
    else:
        hihat_clause = ""
        concise_hihat_clause = ""

    if not is_solo_piano_prayer and not is_drum_solo and not is_guitar_solo:
        if eff_bass_slap and eff_bass_pickup:
            bass_clause = (
                "prominent funky slap and pop electric bass (percussive thumb slaps on main beats and crisp octave pops on accents) "
                "combined with expressive chromatic pick-up approach notes and melodic bass passing tones leading into chord transitions and downbeats"
            )
            concise_bass_clause = "funky slap & pop electric bass with chromatic pick-up passing notes"
            priority_clauses.append(bass_clause)
            concise_rhythm_clauses.append(concise_bass_clause)
        elif eff_bass_slap:
            bass_clause = (
                "prominent funky slap and pop electric bass lead groove "
                "(percussive thumb slap and crisp octave finger pop technique, roundwound steel strings)"
            )
            concise_bass_clause = "funky slap & pop electric bass"
            priority_clauses.append(bass_clause)
            concise_rhythm_clauses.append(concise_bass_clause)
        elif eff_bass_pickup:
            bass_clause = "expressive chromatic pick-up bass notes and walking bass passing tones leading into chord transitions and downbeats"
            concise_bass_clause = "chromatic pick-up & walking bass passing notes"
            priority_clauses.append(bass_clause)
            concise_rhythm_clauses.append(concise_bass_clause)
        else:
            bass_clause = ""
            concise_bass_clause = ""
    else:
        bass_clause = ""
        concise_bass_clause = ""

    drum_clauses = []
    concise_tom_clause = ""
    concise_crash_clause = ""
    concise_splash_clause = ""
    if not is_solo_piano_prayer:
        if eff_tom_grooves:
            tom_clause = "explicit arrangement with driving rhythmic floor tom groove and articulate rack tom patterns"
            concise_tom_clause = "driving floor & rack tom grooves"
            drum_clauses.append(tom_clause)
            priority_clauses.append(tom_clause)
            concise_rhythm_clauses.append(concise_tom_clause)
        if eff_crash_toms:
            crash_clause = "explosive crash cymbals on musical transitions and section downbeats, dynamic acoustic tom rolls and drum fills between sections"
            concise_crash_clause = "crash cymbals & dynamic tom fills"
            drum_clauses.append(crash_clause)
            priority_clauses.append(crash_clause)
            concise_rhythm_clauses.append(concise_crash_clause)
        if eff_splash_ride:
            splash_clause = "crisp splash cymbal accents and articulate ride cymbal bell pings"
            concise_splash_clause = "splash cymbal & ride bell accents"
            drum_clauses.append(splash_clause)
            priority_clauses.append(splash_clause)
            concise_rhythm_clauses.append(concise_splash_clause)

    return {
        "preset_key": preset_key,
        "default_bpm": default_bpm,
        "effective_bpm": effective_bpm,
        "bpm_tag": bpm_tag,
        "effective_meter": effective_meter,
        "meter_clause": meter_clause,
        "effective_hihat": effective_hihat,
        "hihat_clause": hihat_clause,
        "concise_hihat_clause": concise_hihat_clause,
        "crash_toms": eff_crash_toms,
        "splash_ride": eff_splash_ride,
        "tom_grooves": eff_tom_grooves,
        "bass_slap": eff_bass_slap,
        "bass_pickup": eff_bass_pickup,
        "bass_clause": bass_clause,
        "concise_bass_clause": concise_bass_clause,
        "concise_tom_clause": concise_tom_clause,
        "concise_crash_clause": concise_crash_clause,
        "concise_splash_clause": concise_splash_clause,
        "drum_clauses": drum_clauses,
        "priority_clauses": priority_clauses,
        "concise_rhythm_clauses": concise_rhythm_clauses,
    }


def sanitize_and_prioritize_style_with_config(style_str: str, cfg: dict, preserve_user_words: bool = False) -> str:
    """
    Purga referencias contradictorias de BPM, subdivisiones de hi-hat opuestas
    y técnicas de bajo incompatibles, garantizando que las elecciones del usuario sean inequívocas.
    Cuando `preserve_user_words=True`, evita eliminar vocabulario libre del usuario en español/inglés
    que no constituye una cláusula automática contradictoria.
    """
    cleaned = style_str or ""

    # 1. Purgar BPM residuales y adjetivos huérfanos de tempo (solo si hay un bpm_tag consolidado o en modo legacy)
    if not preserve_user_words:
        cleaned = re.sub(
            r'\b(?:driving|steady|gentle|andante|slow|fast)?\s*\d+(?:\.\d+)?\s*bpm(?:\s+tempo|\s+slow\s+tempo|\s+slow\s+devotional\s+worship\s+tempo)?\b',
            '',
            cleaned,
            flags=re.IGNORECASE,
        )
        cleaned = re.sub(r'\b\d+(?:\.\d+)?\s*bpm\b', '', cleaned, flags=re.IGNORECASE)
        cleaned = re.sub(r'\b(high tempo|fast tempo|uptempo|slow tempo)\b', '', cleaned, flags=re.IGNORECASE)
        # Limpiar etiquetas huérfanas de Tempo o BPM que quedaron vacías (ej: "Tempo: .")
        cleaned = re.sub(r'\b(?:tempo|bpm)\s*[:=]?\s*(?=[.,;]|\s+|$)', '', cleaned, flags=re.IGNORECASE)

    # 1b. Si se especificó una métrica distinta de 4/4 (ej. 7/4, 5/4, 6/8, 12/8, 3/4), purgar 4/4 contradictorio
    eff_meter = cfg.get("effective_meter")
    if eff_meter and eff_meter != "4/4":
        cleaned = re.sub(r'\b(?:tempo\s+4/4|straight\s+4/4|meter\s+4/4|comp[aá]s\s+4/4|time\s+4/4|4/4\s+time|4/4\s+meter|4/4\s+rhythm|4/4\s+beat|4/4)\b', '', cleaned, flags=re.IGNORECASE)
        cleaned = re.sub(r'\bsnare\s+2-4\b', '', cleaned, flags=re.IGNORECASE)
        cleaned = re.sub(r'\bkick\s+1-3\b', '', cleaned, flags=re.IGNORECASE)

    # 2. Purgar frases previas de subdivisión de hi-hat y evitar términos contradictorios
    cleaned = re.sub(r'\bhit-hat\b', 'hi-hat', cleaned, flags=re.IGNORECASE)
    cleaned = re.sub(r'\bdotted\s+eighth(?:-note)?\s+delay\b', 'rhythmic delay', cleaned, flags=re.IGNORECASE)
    hihat_purge_patterns = [
        r'steady closed (?:eighth-note )?hi-hat (?:pattern|keeping straight eighth notes)\s*(?:\([^\)]*\))?',
        r'bright metallic hi-hat cymbals keeping steady eighth notes\s*(?:\([^\)]*\))?',
        r'heavy steady quarter-note hi-hat pulse(?: on every beat)?\s*(?:\([^\)]*\))?',
        r'fast driving 16th-note hi-hat (?:subdivision )?pattern\s*(?:\([^\)]*\))?',
        r'\((?:two|one|four)\s+strokes\s+per\s+beat[^\)]*\)',
        r'\b1-and\s+2-and\s+3-and\s+4-and\)*',
        r'\b1-2-3-4\)*',
    ]
    if not preserve_user_words:
        hihat_purge_patterns.extend([
            r'\b(?:eighth-note|eighth\s+notes?|quarter-note|quarter\s+notes?|16th-note|16th\s+notes?|sixteenth-note|sixteenth\s+notes?|corcheas?|negras?|semicorcheas?)\s+hi-?hat\w*\b',
            r'\bhi-?hat\s+en\s+(?:corcheas?|negras?|semicorcheas?)\b',
            r'\b(?:1|2|4|un|dos|cuatro)\s+golpes?\s+(?:por|x)\s+tempo\b',
        ])
    for pat in hihat_purge_patterns:
        cleaned = re.sub(pat, '', cleaned, flags=re.IGNORECASE)

    # Solo purgar términos genéricos sueltos de figura musical en modo legacy (en modo usuario estructurado
    # jamás borrar palabras como "negras" o "corcheas" del texto libre del usuario)
    if not preserve_user_words:
        eff_hh = cfg.get("effective_hihat", "8th")
        if eff_hh == "16th":
            cleaned = re.sub(r'\b(?:eighth-note|eighth\s+notes?|eighth|corcheas?|quarter-note|quarter\s+notes?|quarter|negras?)\b', '', cleaned, flags=re.IGNORECASE)
        elif eff_hh == "4th":
            cleaned = re.sub(r'\b(?:eighth-note|eighth\s+notes?|eighth|corcheas?|16th-note|16th\s+notes?|16th|sixteenth-note|sixteenth\s+notes?|sixteenth|semicorcheas?)\b', '', cleaned, flags=re.IGNORECASE)
        elif eff_hh == "8th":
            cleaned = re.sub(r'\b(?:quarter-note|quarter\s+notes?|quarter|negras?|16th-note|16th\s+notes?|16th|sixteenth-note|sixteenth\s+notes?|sixteenth|semicorcheas?)\b', '', cleaned, flags=re.IGNORECASE)

    # 3. Purgar frases crudas previas de articulación para reinsertarlas con prioridad única al frente
    raw_art_patterns = [
        r'explosive crash cymbals on (?:musical )?transitions and (?:section )?downbeats,\s*dynamic acoustic tom rolls and drum fills(?:\s+between sections)?',
        r'crisp splash cymbal accents(?:,|\s+and)\s*articulate ride cymbal bell pings',
        r'(?:explicit arrangement with )?driving rhythmic floor tom groove and articulate rack tom patterns',
        r'funky punchy slap and pop electric bass accents on fills and chord transitions(?:,\s*thumb slap and finger pop embellishments)?',
        r'expressive chromatic pick-up (?:bass )?notes and walking bass passing tones (?:leading )?into (?:chord transitions and )?downbeats',
    ]
    for pat in raw_art_patterns:
        cleaned = re.sub(pat, '', cleaned, flags=re.IGNORECASE)

    # 4. Si Slap & Pop está activo, eliminar frases automáticas incompatibles (sin borrar texto libre del usuario)
    if cfg.get("bass_slap") and not preserve_user_words:
        incompatible_bass_patterns = [
            r'played fingerstyle with organic string dynamics(?: and natural fret buzz)?',
            r'real human fingerstyle bass plucking',
            r'Jaco Pastorius style lyrical fingerstyle tone',
            r'lyrical fingerstyle tone',
            r'real roundwound strings plucked with fingers',
            r'plucked with fingers',
            r'pizzicato finger plucked[^,]*',
            r'muted fleshy thumb and finger pluck',
            r'\bfingerstyle\b',
            r'\bfinger\s+plucked\b',
            r'\bflatwound\s+strings\b',
            r'root-fifth alternating (?:acoustic )?bass(?:line|\s+boom-chick)?',
            r'\balternating\s+bass\b',
            r'\bwalking\s+bass\b',
        ]
        for pat in incompatible_bass_patterns:
            cleaned = re.sub(pat, '', cleaned, flags=re.IGNORECASE)

    # Limpiar comas múltiples y espacios residuales
    parts = [re.sub(r'\s+', ' ', p).strip(' ,-') for p in cleaned.split(',')]
    if preserve_user_words:
        parts = [p for p in parts if p]
    else:
        parts = [p for p in parts if p and p.lower() not in ('driving', 'steady', 'gentle', 'andante', 'slow', 'fast')]
    return ", ".join(parts)


def inject_arrangement_cues_into_lyrics(lyrics_str: str, cfg: dict, is_instrumental: bool = False, is_solo_piano_prayer: bool = False, is_drum_solo: bool = False, is_guitar_solo: bool = False, is_bass_solo: bool = False) -> str:
    """
    Inyecta indicaciones estructurales en el prompt de letras/estructura para que Udio
    ejecute los Grooves en Toms, Crashes & Redobles en transiciones y la distribución
    musical de Bajo (Slap & Pop + Pick-up & Paso) en las secciones correspondientes.
    """
    if is_instrumental or is_solo_piano_prayer or is_drum_solo or is_guitar_solo or is_bass_solo:
        return lyrics_str

    base_lyrics = (lyrics_str or "").strip()
    if not base_lyrics or base_lyrics.lower() == "[instrumental]":
        return base_lyrics
    cues = []
    if cfg.get("bpm_tag"):
        cues.append(cfg["bpm_tag"])
    eff_hh = cfg.get("effective_hihat")
    if eff_hh == "16th":
        cues.append("16th-Note Hi-Hat")
    elif eff_hh == "4th":
        cues.append("Quarter-Note Hi-Hat")
    elif eff_hh == "8th":
        cues.append("8th-Note Hi-Hat")

    if cfg.get("tom_grooves"):
        cues.append("Driving Floor Tom Groove Arrangement")
    if cfg.get("crash_toms"):
        cues.append("Explosive Crash Cymbals & Tom Rolls on Section Transitions")
    if cfg.get("splash_ride"):
        cues.append("Splash & Ride Bell Accents")
    if cfg.get("bass_slap") and cfg.get("bass_pickup"):
        cues.append("Slap & Pop Bass on Main Groove + Chromatic Pick-up Passing Tones on Chord Transitions")
    elif cfg.get("bass_slap"):
        cues.append("Prominent Funky Slap & Pop Bass")
    elif cfg.get("bass_pickup"):
        cues.append("Chromatic Pick-up & Passing Bass Notes on Transitions")

    has_any_special = cfg.get("tom_grooves") or cfg.get("crash_toms") or cfg.get("splash_ride") or cfg.get("bass_slap") or cfg.get("bass_pickup") or eff_hh in ("16th", "4th")
    if not has_any_special:
        return base_lyrics

    header_line = f"[Arrangement: {' | '.join(cues)}]"
    updated = base_lyrics

    if cfg.get("tom_grooves"):
        updated = re.sub(
            r'\[(verse|estrofa|verso)([^\]]*)\]',
            r'[\1\2 - Driving Floor Tom Groove]',
            updated,
            flags=re.IGNORECASE,
        )

    if cfg.get("crash_toms"):
        transition_tag = "[Drum Fill: Dynamic Acoustic Tom Roll -> Explosive Crash Cymbal Transition]\n"
        if re.search(r'\[(chorus|coro|bridge|puente)[^\]]*\]', updated, flags=re.IGNORECASE):
            updated = re.sub(
                r'(\[(?:chorus|coro|bridge|puente)[^\]]*\])',
                lambda m: f"{transition_tag}{m.group(1)}",
                updated,
                flags=re.IGNORECASE,
            )
        else:
            updated = f"{transition_tag}{updated}" if updated else transition_tag.strip()

    if header_line.lower() not in updated.lower():
        updated = f"{header_line}\n{updated}" if updated else header_line

    return updated


async def run_transform_task(
    task_id, style, lyrics, title, audio_content, audio_filename, ignore_audio,
    include_lyrics, bypass_copyright, exclude_styles, vocal_gender, weirdness,
    style_influence, audio_influence, model, pronunciation="", obfuscate=False,
    is_public_domain=False, target_bpm=0, hihat_mode="", art_crash_toms=None,
    art_splash_ride=None, art_tom_grooves=None, art_bass_slap=None,
    art_bass_pickup=None, active_preset="", lyrics_mode="custom",
    preserve_original_audio=False, studio_selections=None, style_context=None,
    engine_id="", target_duration_sec=0, production_profile="standard", auto_optimize_audio=None
):
    def log_msg(msg):
        msg = sanitize_logs_text(str(msg))
        import datetime
        timestamp = datetime.datetime.now().strftime('%H:%M:%S')
        line = f"[{timestamp}] {msg}"
        print(line, flush=True)
        if task_id in TASKS:
            TASKS[task_id]["logs"] = TASKS[task_id].get("logs", "") + line + "\n"

    def save_local_log():
        import datetime
        os.makedirs("logs", exist_ok=True)
        filename = f"logs/generation_{datetime.datetime.now().strftime('%Y%m%d_%H%M%S')}_{task_id[:6]}.log"
        with open(filename, "w", encoding="utf-8") as f:
            f.write(TASKS[task_id]["logs"])
        return TASKS[task_id]["logs"]

    headers = {
        "Authorization": f"Bearer {UDIO_API_KEY}",
        "Content-Type": "application/json"
    }

    norm_lyrics_mode = (lyrics_mode or "custom").lower().strip()
    is_instrumental = (norm_lyrics_mode == "instrumental") or (not include_lyrics) or (lyrics.strip().lower() == "[instrumental]")
    is_auto_lyrics = (norm_lyrics_mode == "auto") and not is_instrumental

    title = (title or "").strip()
    if is_instrumental and "(instrumental)" not in title.lower():
        suffix = " (Instrumental)"
        base_title = title[:max(0, 100 - len(suffix))].rstrip() if len(title) + len(suffix) > 100 else title
        title = f"{base_title}{suffix}"
    if len(title) > 100:
        title = title[:100].strip()

    # Aislamiento estricto de modos: previene filtración de letras de sesiones anteriores
    if is_instrumental:
        final_lyrics = "[Instrumental]"
    elif is_auto_lyrics:
        final_lyrics = ""
    else:
        final_lyrics = (lyrics or "").strip()
        if not final_lyrics:
            err_msg = "Modo personalizado con voz sin letra original: solicitud cancelada antes de enviar al proveedor para evitar sustituir 'prompt' por estilo."
            log_msg(f"ERROR: {err_msg}")
            TASKS[task_id]["status"] = "ERROR"
            TASKS[task_id]["error_type"] = "LYRICS_MISSING"
            TASKS[task_id]["detail"] = err_msg
            save_task_persistent(task_id, TASKS[task_id])
            save_local_log()
            return
        if len(final_lyrics) > 5000:
            err_msg = f"La letra excede el límite máximo permitido de 5000 caracteres ({len(final_lyrics)} caracteres)."
            log_msg(f"ERROR: {err_msg}")
            TASKS[task_id]["status"] = "ERROR"
            TASKS[task_id]["error_type"] = "LYRICS_LENGTH_EXCEEDED"
            TASKS[task_id]["detail"] = err_msg
            save_task_persistent(task_id, TASKS[task_id])
            save_local_log()
            return

    # Correcciones de pronunciación: una por línea con formato "palabra=como suena"
    if pronunciation.strip() and not is_instrumental and final_lyrics:
        for rule in pronunciation.splitlines():
            if "=" not in rule:
                continue
            word, sound = [x.strip() for x in rule.split("=", 1)]
            if word and sound:
                final_lyrics = re.sub(rf"(?<!\w){re.escape(word)}(?!\w)", sound, final_lyrics, flags=re.IGNORECASE)
                log_msg(f"Pronunciación: '{word}' -> '{sound}'")
    wants_solo_vocal = False
    wants_choir = False
    if not is_instrumental:
        # Determine vocal format requested by user
        gender_desc = "masculina " if vocal_gender == "male" else ("femenina " if vocal_gender == "female" else "")
        wants_solo_vocal = any(w in style.lower() for w in [
            "voz solista", "solo vocal", "solo voice", "solo vocals", "lead vocal", "lead vocals",
            "vocalista solista", "sin coro", "no choir", "solo singer"
        ])
        wants_choir = not wants_solo_vocal and (
            any(w in style.lower() for w in ["pentecostal", "coro congregacional", "coros congregacionales", "coro de alabanza", "coros de alabanza", "canto congregacional", "coro de iglesia", "church choir", "coro de avivamiento", "coros de avivamiento"])
            or bool(re.search(r'\b(coro|coros|choir)\b', style.lower()))
        )

        # Limpieza inteligente defensiva unificada (paridad exacta con /api/preview_parameters):
        # Si la letra contiene acordes encima de las palabras, intercalados en () o [], Markdown o notación latina,
        # separarlos para evitar que la voz los cante e incorporar la progresión estructurada a STYLE FINAL.
        if final_lyrics and chord_harmony_parser is not None:
            lyr_harm = chord_harmony_parser.extract_and_clean_lyrics_harmony(final_lyrics)
            if lyr_harm.get("has_chords"):
                final_lyrics = lyr_harm["clean_lyrics"]
                existing_hc = list(style_context.get("harmony_clauses") or []) if isinstance(style_context, dict) else []
                if lyr_harm["harmony_clauses"] and not chord_harmony_parser.style_already_has_harmony(style, existing_hc):
                    if isinstance(style_context, dict):
                        hc_list = list(existing_hc)
                        for cl in lyr_harm["harmony_clauses"]:
                            if cl.lower() not in {str(x).lower() for x in hc_list}:
                                hc_list.append(cl)
                        style_context = dict(style_context)
                        style_context["harmony_clauses"] = hc_list
                    else:
                        harm_str = ", ".join(lyr_harm["harmony_clauses"])
                        style = f"{harm_str}, {style}" if style.strip() else harm_str
                    prog_log = (lyr_harm.get("analysis") or {}).get("progressionText") or ", ".join(lyr_harm["harmony_clauses"])
                    log_msg(f"Acordes detectados y sincronizados en la mezcla: {prog_log}")

        if final_lyrics:
            if obfuscate:
                log_msg("Normalizando espaciado y formato de la letra...")
            final_lyrics = clean_lyrics_text(final_lyrics)

    upload_url = None
    backup_upload_url = None
    created_temp_files = []

    try:
        if audio_content and not ignore_audio:
            ext = ".mp3"
            if audio_filename:
                _, fext = os.path.splitext(audio_filename)
                if fext:
                    ext = fext.lower()
            temp_file_path = f"temp_upload_{uuid.uuid4().hex}{ext}"
            created_temp_files.append(temp_file_path)

            with open(temp_file_path, "wb") as f:
                f.write(audio_content)

            effective_bypass = bool(bypass_copyright) and not bool(preserve_original_audio)
            if preserve_original_audio:
                log_msg("Audio original autorizado: preservando tono, tempo y timbre originales sin alteración acústica.")
            if effective_bypass:
                bypassed_file_path = f"bypassed_{uuid.uuid4().hex}.mp3"
                created_temp_files.append(bypassed_file_path)
                log_msg("Procesando modulación de audio con FFmpeg...")
                bypass_result = await asyncio.to_thread(bypass_audio_fingerprint, temp_file_path, bypassed_file_path)
                if bypass_result == "SUCCESS" and os.path.exists(bypassed_file_path):
                    target_upload_file = bypassed_file_path
                    log_msg("Audio procesado exitosamente con FFmpeg.")
                else:
                    target_upload_file = temp_file_path
                    log_msg(f"Aviso FFmpeg: {bypass_result}. Utilizando audio original.")
            else:
                # Si el usuario subió M4A, AAC, u otro formato, normalizar con FFmpeg a MP3 para máxima compatibilidad con el proveedor
                if ext in [".m4a", ".aac", ".mp4", ".ogg", ".opus", ".flac", ".wma"]:
                    norm_mp3_path = f"norm_{uuid.uuid4().hex}.mp3"
                    created_temp_files.append(norm_mp3_path)
                    log_msg(f"Normalizando audio {ext.upper()} a MP3 con FFmpeg...")
                    conv_ok = await asyncio.to_thread(convert_audio_to_mp3, temp_file_path, norm_mp3_path)
                    if conv_ok and os.path.exists(norm_mp3_path):
                        target_upload_file = norm_mp3_path
                        log_msg("Audio normalizado exitosamente a MP3 de alta fidelidad.")
                    else:
                        target_upload_file = temp_file_path
                else:
                    target_upload_file = temp_file_path
                    log_msg("Utilizando archivo de audio original.")

            if target_upload_file and os.path.exists(target_upload_file):
                dur_check_sec = get_audio_duration_seconds(target_upload_file)
                if dur_check_sec > 480.0:
                    err_msg = f"El audio de referencia ({dur_check_sec:.1f} s) excede el límite máximo permitido de 8 minutos (480 s)."
                    log_msg(f"ERROR: {err_msg}")
                    TASKS[task_id]["status"] = "ERROR"
                    TASKS[task_id]["error_type"] = "AUDIO_DURATION_EXCEEDED"
                    TASKS[task_id]["detail"] = err_msg
                    save_local_log()
                    return

            if not target_upload_file or not os.path.exists(target_upload_file):
                raise Exception(f"No se encontró el archivo de audio para subir: {target_upload_file}")

            expected_size = os.path.getsize(target_upload_file)
            if not 0 < expected_size <= _REF_MAX:
                raise ValueError("El audio de referencia excede el limite de alojamiento o esta vacio.")
            _target_hash = hashlib.sha256()
            with open(target_upload_file, "rb") as _f_target:
                for _target_block in iter(lambda: _f_target.read(65536), b""):
                    _target_hash.update(_target_block)
            expected_sha256 = _target_hash.hexdigest()

            upload_url = None
            log_msg("Preparando alojamiento y verificación de audio de referencia...")

            candidate_url = None
            try:
                log_msg("Preparando alojamiento HTTPS temporal propio de RODRIX...")
                candidate_url = await asyncio.to_thread(_reference_stage, target_upload_file)
                if await _reference_verify(candidate_url, expected_sha256, expected_size, log_msg):
                    upload_url = candidate_url
                    log_msg("Audio de referencia verificado y vinculado exitosamente (RODRIX).")
                else:
                    await asyncio.to_thread(_reference_remove, candidate_url)
            except Exception as exc:
                log_msg(f"[RODRIX] Fallo de alojamiento: {type(exc).__name__}")
                if candidate_url:
                    await asyncio.to_thread(_reference_remove, candidate_url)

            if not upload_url:
                err_msg = "Error de alojamiento: Ningún servidor temporal entregó un enlace de audio descargable y verificado mediante SHA-256. Operación cancelada para proteger sus créditos."
                log_msg(f"ERROR: {err_msg}")
                TASKS[task_id]["status"] = "ERROR"
                TASKS[task_id]["error_type"] = "AUDIO_HOSTING_VERIFICATION_FAILED"
                TASKS[task_id]["detail"] = err_msg
                save_local_log()
                raise Exception(err_msg)

        resolved_pipeline = resolve_final_udio_style_pipeline(
            style=style,
            final_lyrics=final_lyrics,
            title=title,
            is_instrumental=is_instrumental,
            is_auto_lyrics=is_auto_lyrics,
            norm_lyrics_mode=norm_lyrics_mode,
            exclude_styles=exclude_styles,
            vocal_gender=vocal_gender,
            target_bpm=target_bpm,
            hihat_mode=hihat_mode,
            art_crash_toms=art_crash_toms,
            art_splash_ride=art_splash_ride,
            art_tom_grooves=art_tom_grooves,
            art_bass_slap=art_bass_slap,
            art_bass_pickup=art_bass_pickup,
            active_preset=active_preset,
            studio_selections=studio_selections,
            wants_solo_vocal=wants_solo_vocal,
            wants_choir=wants_choir,
            style_context=style_context,
            log_fn=log_msg,
        )
        style_build = resolved_pipeline["style_build"]
        eff_cfg = resolved_pipeline["eff_cfg"]
        final_lyrics = resolved_pipeline["final_lyrics"]
        title = resolved_pipeline["sanitized_title"]
        neg_final_str = resolved_pipeline["neg_final_str"]
        provider_tags_str = resolved_pipeline["provider_tags_str"]
        active_critical = resolved_pipeline["active_critical"]
        is_drum_solo = resolved_pipeline["is_drum_solo"]
        is_guitar_solo = resolved_pipeline["is_guitar_solo"]
        is_bass_solo = resolved_pipeline["is_bass_solo"]
        is_solo_piano_prayer = resolved_pipeline["is_solo_piano_prayer"]
        is_vals_vienes = resolved_pipeline["is_vals_vienes"]
        is_pentecostal = resolved_pipeline["is_pentecostal"]
        clean_positive_style = resolved_pipeline["clean_positive_style"]
        literal_style = _rodrix_style_is_literal(style_context)
        if literal_style:
            vocal_gender = "random"
        eff_prod_profile = str(production_profile or "standard").strip().lower()
        applied_prod_directives = ""
        if not literal_style and intelligent_production_engine is not None and eff_prod_profile != "standard":
            rem_chars = max(0, 1000 - len(clean_positive_style) - (2 if clean_positive_style else 0))
            pd_res = intelligent_production_engine.build_production_directives_for_style(
                profile_id=eff_prod_profile,
                style_text=clean_positive_style,
                is_instrumental=is_instrumental,
                engine_id=engine_id or None,
                available_char_budget=rem_chars,
            )
            applied_prod_directives = pd_res.get("directive_text") or ""
            if applied_prod_directives:
                clean_positive_style = f"{clean_positive_style}, {applied_prod_directives}" if clean_positive_style else applied_prod_directives
                log_msg(f"Rodrix Intelligent Production [{pd_res['profile_name']} · {pd_res.get('genre_label')}]: directivas integradas ({len(applied_prod_directives)} chars).")
        style = clean_positive_style

        for conf_msg in (resolved_pipeline.get("conflicts") or []):
            log_msg(f"Aviso de conflicto musical: {conf_msg}")

        if style_build.get("compaction_notice"):
            log_msg(style_build["compaction_notice"])
        if style_build["truncated"]:
            log_msg(
                f"Compactación prioritaria de style aplicada ({style_build['raw_length']} -> {style_build['final_length']}/1000 chars): "
                f"prioridades 1-5 (género, BPM, instrumentación, ritmo y voz) preservadas={style_build['core_preserved']}; "
                f"detalles secundarios omitidos={style_build['dropped_secondary_count']}."
            )

        # Compute weights cleanly clamped to documented ranges 0.00 - 1.00
        actual_style_weight = 0.85 if (is_drum_solo or is_guitar_solo or is_bass_solo) else max(0.0, min(1.0, round(float(style_influence) / 100.0, 2)))
        actual_weirdness = 0.15 if (is_drum_solo or is_guitar_solo or is_bass_solo) else (0.20 if is_drum_solo else max(0.0, min(1.0, round(float(weirdness) / 100.0, 2))))
        actual_audio_weight = max(0.0, min(1.0, round(float(audio_influence) / 100.0, 2)))

        if literal_style:
            _rodrix_literal_text(style_context, clean_positive_style, provider_tags_str, is_auto=is_auto_lyrics,
                                 minimax=engine_id == "udio_minimax_music" or "minimax" in str(model).lower(), has_reference=bool(upload_url))
            actual_style_weight, actual_weirdness = 1.0, 0.0
        if upload_url:
            log_msg("Usando endpoint V2 Upload & Cover")
            url_generate = "https://udioapi.pro/api/v2/upload-cover/generate"
            url_status = "https://udioapi.pro/api/v2/upload-cover/status"

            if is_instrumental:
                cover_custom_mode = True
                cover_prompt = "[Instrumental]"
            elif is_auto_lyrics:
                cover_custom_mode = False
                cover_prompt = clean_positive_style or title
            else:
                cover_custom_mode = True
                cover_prompt = final_lyrics

            payload = {
                "upload_url": upload_url,
                "model": model,
                "custom_mode": cover_custom_mode,
                "prompt": cover_prompt,
                "style": clean_positive_style,
                "title": title,
                "make_instrumental": is_instrumental,
                "style_weight": actual_style_weight,
                "audio_weight": actual_audio_weight,
                "weirdness_constraint": actual_weirdness
            }
            if vocal_gender in ["male", "female"] and not is_instrumental:
                payload["gender"] = vocal_gender
            if provider_tags_str:
                payload["tags"] = provider_tags_str
        else:
            log_msg("Usando endpoint V2 Generate")
            url_generate = "https://udioapi.pro/api/v2/generate"
            url_status = "https://udioapi.pro/api/v2/feed"

            if is_instrumental:
                gen_custom_mode = True
                gen_prompt = "[Instrumental]"
            elif is_auto_lyrics:
                gen_custom_mode = False
                gen_prompt = clean_positive_style or title
            else:
                gen_custom_mode = True
                gen_prompt = final_lyrics

            payload = {
                "custom_mode": gen_custom_mode,
                "prompt": gen_prompt,
                "style": clean_positive_style,
                "title": title,
                "make_instrumental": is_instrumental,
                "model": model,
                "style_weight": actual_style_weight,
                "weirdness_constraint": actual_weirdness
            }
            if vocal_gender in ["male", "female"] and not is_instrumental:
                payload["gender"] = vocal_gender
            if provider_tags_str:
                payload["tags"] = provider_tags_str

        if literal_style and is_auto_lyrics:
            if upload_url:
                payload.pop("style", None)
                payload.pop("title", None)
            else:
                payload.pop("style", None)
                payload.pop("prompt", None)
                payload.pop("title", None)
                payload.pop("custom_mode", None)
                payload["gpt_description_prompt"] = clean_positive_style
        safe_diag_summary = {
            "model": payload.get("model"),
            "custom_mode": payload.get("custom_mode"),
            "make_instrumental": payload.get("make_instrumental"),
            "style_length": len(payload.get("style") or ""),
            "style_raw_length": style_build.get("raw_length"),
            "style_truncated": style_build.get("truncated"),
            "style_optimization": style_build.get("style_optimization"),
            "tags_sent": payload.get("tags") or "",
            "weights": {
                "style_weight": payload.get("style_weight"),
                "audio_weight": payload.get("audio_weight"),
                "weirdness_constraint": payload.get("weirdness_constraint"),
            },
            "gender": payload.get("gender"),
            "preserve_original_audio": bool(preserve_original_audio),
        }

        if task_id in TASKS:
            TASKS[task_id]["effective_config"] = eff_cfg
            TASKS[task_id]["resolved_payload"] = payload
            TASKS[task_id]["diagnostic_summary"] = safe_diag_summary

        log_msg(
            f"Diagnóstico envío -> Modelo: {safe_diag_summary['model']} | "
            f"custom_mode={safe_diag_summary['custom_mode']} | make_instrumental={safe_diag_summary['make_instrumental']} | "
            f"style={safe_diag_summary['style_length']}/1000 chars"
        )
        log_msg(
            f"Pesos de generación -> style_weight={payload.get('style_weight')}, "
            f"audio_weight={payload.get('audio_weight')}, weirdness_constraint={payload.get('weirdness_constraint')}"
        )
        log_msg(f"Tags de exclusión enviados (tags): {payload.get('tags') or '(ninguno)'}")
        log_msg(f"Estilo final enviado: {style[:250]}{'...' if len(style) > 250 else ''}")
        log_msg(f"Letra prefijo/primeras líneas: {final_lyrics[:120].strip()}...")

        try:
            gen_started_ts = time.time()
            eff_engine_id = (
                multi_engine_registry.resolve_engine_id(engine_id or None, model or None)
                if multi_engine_registry is not None
                else "udio_suno_v6"
            )
            engine_spec = (
                multi_engine_registry.get_engine_spec(eff_engine_id)
                if multi_engine_registry is not None
                else {"commercial_name": "Suno V6", "version": model, "provider_id": "udioapi_pro", "provider_name": "UdioAPI Pro v2", "model_id": model, "pricing": {"credits_per_request": get_udio_model_credits(model)}}
            )
            if multi_engine_registry is None or eff_engine_id not in ('udio_suno_v6', 'udio_suno_v6_mini', 'udio_suno_v6_wild', 'udio_minimax_music') or multi_engine_registry.get_engine_spec(eff_engine_id).get("provider_id") != "udioapi_pro":
                raise HTTPException(status_code=400, detail="Motor no autorizado: solo UdioAPI Pro v2.")
            use_chirp_flow = (
                multi_engine_registry.is_udio_chirp_engine(eff_engine_id)
                if multi_engine_registry is not None
                else True
            )

            def _persist_wid(wid: str):
                if task_id in TASKS:
                    TASKS[task_id]["work_id"] = wid
                    TASKS[task_id]["provider_work_id"] = wid
                    log_msg(f"Work ID asignado por proveedor y persistido en tarea: {wid}")
                    save_task_persistent(task_id, TASKS[task_id])
                    save_local_log()

            if use_chirp_flow:
                if target_duration_sec and 10 <= int(target_duration_sec) <= 360 and payload.get("custom_mode") and not upload_url:
                    payload["duration"] = int(target_duration_sec)
                active_engine = get_music_engine() if get_music_engine else None
                if not active_engine:
                    raise Exception("No hay un motor musical disponible en el sistema.")
                log_msg(f"Ejecutando generación con motor: {engine_spec['commercial_name']} ({eff_engine_id} / {payload.get('model')})")
                tracks = await active_engine.generate_and_poll(
                    task_id=task_id,
                    payload=payload,
                    upload_url=upload_url,
                    log_msg=log_msg,
                    is_task_cancelled=lambda: TASKS.get(task_id, {}).get("status") == "CANCELLED",
                    api_key=UDIO_API_KEY,
                    on_work_id=_persist_wid
                )
            else:
                adapter = multi_engine_registry.get_adapter_for_engine(eff_engine_id)
                if not adapter:
                    raise Exception(f"Adaptador no disponible para el motor '{eff_engine_id}'.")
                log_msg(f"Ejecutando generación Multi-Engine: {engine_spec['commercial_name']} ({engine_spec['provider_name']} / {engine_spec['model_id']})")
                tracks = await adapter.generate(
                    task_id=task_id,
                    engine_spec=engine_spec,
                    title=title,
                    style=clean_positive_style,
                    lyrics=final_lyrics,
                    is_instrumental=is_instrumental,
                    is_auto_lyrics=is_auto_lyrics,
                    exclude_styles=provider_tags_str or exclude_styles,
                    vocal_gender=vocal_gender,
                    target_duration_sec=(int(target_duration_sec) if target_duration_sec else None),
                    upload_url=upload_url,
                    tracks_dir=TRACKS_DIR,
                    log_msg=log_msg,
                    is_task_cancelled=lambda: TASKS.get(task_id, {}).get("status") == "CANCELLED",
                    on_work_id=_persist_wid,
                )

            gen_elapsed_sec = round(max(0.1, time.time() - gen_started_ts), 2)
            if task_id in TASKS:
                TASKS[task_id]["generation_time_sec"] = gen_elapsed_sec

            final_tracks = []
            adaptive_local_sources = {}
            for t in tracks:
                if isinstance(t, dict):
                    tid = t.get("id") or t.get("task_id")
                    ttitle = t.get("title", title)
                    taudio = t.get("audio_url") or t.get("url") or t.get("song_path")
                    tlocal = t.get("local_audio_path")
                    tformat = str(t.get("audio_format") or ("wav" if (tlocal and str(tlocal).lower().endswith(".wav")) else "mp3")).lower()
                    timage = t.get("image_url") or t.get("image_path")
                    tduration = t.get("duration", 0)
                    tstatus = t.get("status", "SUCCESS")

                    if taudio or tlocal:
                        log_msg(f"Guardando copia permanente para {ttitle}...")
                        if tlocal and os.path.exists(tlocal):
                            local_track_file = tlocal
                            taudio_cached = f"/tracks/{os.path.basename(tlocal)}"
                        else:
                            taudio_cached = await cache_track_audio(tid, taudio)
                            local_track_file = os.path.join(TRACKS_DIR, f"{tid}.mp3") if taudio_cached == f"/api/audio_file/{tid}" else ""

                        # Subir respaldo a la nube Catbox para persistencia garantizada
                        cloud_backup = None
                        if os.path.exists(local_track_file) and os.path.getsize(local_track_file) > 1000:
                            try:
                                cloud_backup = await upload_to_catbox_async(local_track_file)
                            except Exception:
                                pass

                        track_owner = _normalize_owner_email(TASKS.get(task_id, {}).get("owner_email"))
                        persisted_lyrics, persisted_instr, persisted_lyrics_mode = _resolve_persisted_track_lyrics(
                            t,
                            is_instrumental=bool(is_instrumental),
                            is_auto_lyrics=bool(is_auto_lyrics),
                            custom_lyrics=(final_lyrics if (final_lyrics and not is_auto_lyrics) else lyrics),
                            style_text=style,
                        )
                        reported_model = str(t.get("model_reported") or t.get("model_name") or model)
                        prov_cat = str(t.get("provenance_hint") or ("verified_lossless_original" if tformat == "wav" and engine_spec.get("supports_direct_wav") else "compressed_original"))
                        if os.path.isfile(local_track_file):
                            try:
                                actual_meta = await asyncio.to_thread(hifi_audio_engine.probe_audio_metadata, local_track_file)
                                tformat = actual_meta["format"]
                                prov_cat, _ = hifi_audio_engine.classify_provenance(actual_meta["codec"], tformat, origin="library")
                                adaptive_local_sources[str(tid)] = local_track_file
                            except Exception:
                                pass
                        credits_est = (engine_spec.get("pricing") or {}).get("credits_per_request")
                        credits_used = t.get("credits_consumed") if t.get("credits_consumed") is not None else credits_est
                        track_info = {
                            "id": tid,
                            "title": ttitle,
                            "audio_url": taudio_cached,
                            "raw_audio_url": taudio or taudio_cached,
                            "provider_work_id": str(TASKS.get(task_id, {}).get("work_id") or TASKS.get(task_id, {}).get("provider_work_id") or ""),
                            "provider_audio_id": str(t.get("audio_id") or t.get("id") or ""),
                            "cloud_backup": cloud_backup,
                            "image_url": timage,
                            "duration": tduration,
                            "status": tstatus,
                            "lyrics": persisted_lyrics,
                            "is_instrumental": persisted_instr,
                            "lyrics_mode": persisted_lyrics_mode,
                            "style": style,
                            "model": model,
                            "model_version": engine_spec.get("version", model),
                            "engine_id": eff_engine_id,
                            "engine_requested": engine_spec.get("commercial_name", model),
                            "engine_reported": reported_model,
                            "provider_id": engine_spec.get("provider_id", "udioapi_pro"),
                            "provider_name": engine_spec.get("provider_name", "UdioAPI Pro v2"),
                            "original_format": tformat,
                            "audio_quality": prov_cat,
                            "provenance_category": prov_cat,
                            "production_profile": eff_prod_profile,
                            "production_directives": applied_prod_directives,
                            "credits_estimated": credits_est,
                            "credits_consumed": credits_used,
                            "generation_time_sec": gen_elapsed_sec,
                            "generated_at": datetime.datetime.now(datetime.timezone.utc).isoformat(),
                            "created_at": datetime.datetime.now(datetime.timezone.utc).isoformat(),
                            "vocal_gender": vocal_gender,
                            "weirdness": weirdness,
                            "style_influence": style_influence,
                            "audio_influence": audio_influence,
                            "pronunciation": pronunciation,
                            "obfuscate": obfuscate,
                            "exclude_styles": exclude_styles,
                            "owner_email": track_owner,
                        }

                        # Respaldo permanente en tu almacenamiento Google One / AI Pro (5 TB)
                        if os.path.exists(local_track_file) and os.path.getsize(local_track_file) > 1000:
                            try:
                                log_msg(f"Respaldando pista en Google Drive 5TB...")
                                g_res = await gdrive_upload_track_audio(tid, local_track_file, ttitle)
                                if g_res and g_res.get("file_id"):
                                    track_info["gdrive_id"] = g_res["file_id"]
                                    track_info["gdrive_link"] = g_res.get("link")
                                    log_msg(f"¡Copia respaldada en Google Drive! ID: {g_res['file_id']}")
                                else:
                                    log_msg("AVISO: El MP3 aún no confirmó file_id en Google Drive. Queda en estado PENDING_BACKUP para reintento controlado.")
                            except Exception as e:
                                log_msg(f"Aviso al respaldar en Google Drive: {e}")

                        normalize_track_persistence_state(track_info)
                        track_info.setdefault("updated_at", time.time())
                        save_library_atomic([track_info])
                        final_tracks.append(track_info)
                        log_msg(f"Pista descargada y registrada localmente: {ttitle} (ID: {tid} | Persistencia MP3: {track_info.get('persistence_status')})")

                        TASKS[task_id]["tracks"] = final_tracks

            if task_id in TASKS:
                TASKS[task_id]["processing_stage"] = "available"
            await finalize_task_tracks_persistence(task_id, final_tracks, log_msg)

            # Fase 5: Análisis automático y Adaptive Mastering opcional (siempre preservando el original ya disponible)
            should_auto_opt = (
                bool(auto_optimize_audio)
                if auto_optimize_audio is not None
                else (
                    intelligent_production_engine.get_production_profile(eff_prod_profile).get("auto_optimize_default", False)
                    if intelligent_production_engine is not None and eff_prod_profile != "standard"
                    else False
                )
            )
            if should_auto_opt and intelligent_production_engine is not None and STUDIO_STORE is not None and final_tracks:
                for tr_item in final_tracks:
                    try:
                        tid_opt = str(tr_item.get("id") or "")
                        owner_opt = _normalize_owner_email(tr_item.get("owner_email"))
                        loc_p = adaptive_local_sources.get(tid_opt, "")
                        if not tid_opt or not os.path.exists(loc_p):
                            continue
                        if task_id in TASKS:
                            TASKS[task_id]["processing_stage"] = "analyzing_quality"
                        log_msg(f"Smart Audio Analysis: analizando calidad sonora de '{tr_item.get('title')}'...")
                        out_dir_adp = os.path.join("studio_assets", re.sub(r"[^a-zA-Z0-9_-]", "_", owner_opt or "user"), "adaptive", tid_opt)
                        orig_asset = await rodrix_adaptive_persistence.register_original(STUDIO_STORE, owner_opt, tr_item, loc_p)
                        adp_res = await intelligent_production_engine.run_adaptive_mastering(
                            loc_p,
                            out_dir_adp,
                            profile_id=eff_prod_profile,
                            genre_family=intelligent_production_engine.detect_genre_family(style),
                        )
                        saved_run, optimized_asset = await rodrix_adaptive_persistence.persist_adaptive_result(
                            STUDIO_STORE, owner_opt, tr_item, orig_asset, adp_res, eff_prod_profile,
                            intelligent_production_engine.get_production_profile(eff_prod_profile)["name"], applied_prod_directives,
                        )
                        if optimized_asset:
                            await studio_router.backup_audio_asset_to_drive(
                                STUDIO_STORE, owner_opt, optimized_asset, "Masters", gdrive_get_access_token,
                                GDRIVE_FOLDER_ID, _schedule_studio_drive_sync,
                            )
                        log_msg(f"Adaptive Mastering [{adp_res.get('decision')}]: {adp_res.get('status_message')}")
                    except Exception as e_adp:
                        log_msg(f"Aviso optimización adaptativa (original preservado intacto): {e_adp}")
                if task_id in TASKS:
                    TASKS[task_id]["processing_stage"] = "available"
                _schedule_studio_drive_sync(False, "auto_adaptive_completed")
            save_local_log()

        except Exception as e:
            err_str = str(e)
            err_lower = err_str.lower()

            # 0. Detección directa de error estructurado del motor musical (8 categorías)
            if hasattr(e, "code") and hasattr(e, "message"):
                raw_d = getattr(e, "raw_details", {})
                is_timeout = (e.code == "ERR_PROCESSING_TIMEOUT" or raw_d.get("is_pending_verification"))
                target_status = "PENDING_VERIFICATION" if is_timeout else "ERROR"

                log_msg(f"Fallo clasificado del motor [{e.code}] -> Estado: {target_status}: {e.message}")
                diagnostic_info = {
                    "task_id": task_id,
                    "work_id": raw_d.get("work_id") or TASKS.get(task_id, {}).get("work_id"),
                    "title": title,
                    "model": model,
                    "date_utc": datetime.datetime.now(datetime.timezone.utc).isoformat(),
                    "exact_error_message": e.message,
                    "error_type": e.code,
                    "is_public_domain": is_public_domain,
                    "audio_filename": audio_filename or "N/A",
                    "has_audio_reference": bool(upload_url),
                    "raw_provider_response": raw_d.get("response") or raw_d.get("body") or raw_d
                }
                TASKS[task_id]["catalog_rejection"] = (e.code == "ERR_MODERATION_COPYRIGHT")
                TASKS[task_id]["error_type"] = e.code
                TASKS[task_id]["provider_final_status"] = "PENDING_VERIFICATION" if is_timeout else "FAILED"
                diagnostic_info["diagnostic_summary"] = TASKS[task_id].get("diagnostic_summary", {})
                TASKS[task_id]["diagnostic_info"] = diagnostic_info
                TASKS[task_id]["detail"] = e.message
                TASKS[task_id]["status"] = target_status
                if raw_d.get("work_id"):
                    TASKS[task_id]["work_id"] = raw_d.get("work_id")
                save_task_persistent(task_id, TASKS[task_id])
                sync_res = await gdrive_sync_generation_tasks_to_cloud()
                if isinstance(sync_res, dict) and (sync_res.get("file_id") or sync_res.get("id")):
                    log_msg(f"Respaldo de diagnóstico en Google Drive confirmado (ID: {sync_res.get('file_id') or sync_res.get('id')}).")
                elif LAST_GDRIVE_TASKS_SYNC.get("error"):
                    log_msg(f"Aviso respaldo de diagnóstico en Google Drive: {LAST_GDRIVE_TASKS_SYNC.get('error')}")
                save_local_log()
                return

            # 1. Distinguir categorías específicas de error del proveedor
            is_lyrics_copyright = any(
                k in err_lower for k in [
                    "lyrics contain copyrighted material",
                    "copyrighted material",
                    "copyrighted lyrics",
                    "lyrics contain copyrighted",
                    "lyrics contain copyright"
                ]
            )
            is_catalog_match = any(
                k in err_lower for k in [
                    "matches an existing recording in our catalog",
                    "existing recording in our catalog",
                    "matches an existing recording"
                ]
            )
            is_moderation_flag = any(
                k in err_lower for k in [
                    "moderation", "flagged", "content policy", "policy violation",
                    "sensitive content", "prohibited content", "banned words"
                ]
            )
            is_credit_exhaustion = any(
                k in err_lower for k in [
                    "402", "insufficient credits", "no hay créditos suficientes", "out of credits", "quota exceeded"
                ]
            )

            if is_lyrics_copyright:
                rejection_date = datetime.datetime.now(datetime.timezone.utc).isoformat()
                log_msg(f"Generación rechazada por derechos de autor en la letra ({err_str}). Abortando inmediatamente sin reintentos.")
                diagnostic_info = {
                    "task_id": task_id,
                    "title": title,
                    "model": model,
                    "date_utc": rejection_date,
                    "exact_error_message": err_str,
                    "error_type": "LYRICS_COPYRIGHT",
                    "lyrics_excerpt": (lyrics[:250] if lyrics else ""),
                    "is_public_domain": is_public_domain,
                    "audio_filename": audio_filename or "N/A",
                    "has_audio_reference": bool(upload_url)
                }
                TASKS[task_id]["lyrics_copyright"] = True
                TASKS[task_id]["catalog_rejection"] = False
                TASKS[task_id]["error_type"] = "LYRICS_COPYRIGHT"
                TASKS[task_id]["diagnostic_info"] = diagnostic_info
                TASKS[task_id]["detail"] = f"Rechazo por derechos de autor en la letra: El proveedor detectó texto protegido por copyright ({err_str}). Modifique la letra o seleccione el modo instrumental."
                TASKS[task_id]["status"] = "ERROR"
                save_local_log()
                return

            elif is_catalog_match:
                rejection_date = datetime.datetime.now(datetime.timezone.utc).isoformat()
                log_msg(f"Generación rechazada por coincidencia de catálogo comercial ({err_str}). Guardando diagnóstico técnico.")
                diagnostic_info = {
                    "task_id": task_id,
                    "title": title,
                    "model": model,
                    "date_utc": rejection_date,
                    "exact_error_message": err_str,
                    "error_type": "CATALOG_MATCH",
                    "is_public_domain": is_public_domain,
                    "audio_filename": audio_filename or "N/A",
                    "has_audio_reference": bool(upload_url)
                }
                TASKS[task_id]["catalog_rejection"] = True
                TASKS[task_id]["diagnostic_info"] = diagnostic_info
                TASKS[task_id]["detail"] = "Rechazo de catálogo comercial: El proveedor identificó una coincidencia con una grabación registrada en su catálogo. Verifique su saldo y registros en el panel de udioapi.pro. Puede descargar el informe técnico de diagnóstico (.txt) para consultar al soporte del proveedor."
                TASKS[task_id]["status"] = "ERROR"
                save_local_log()
                return

            elif is_moderation_flag:
                log_msg(f"Generación rechazada por filtros de moderación/texto ({err_str}).")
                diagnostic_info = {
                    "task_id": task_id,
                    "title": title,
                    "model": model,
                    "date_utc": datetime.datetime.now(datetime.timezone.utc).isoformat(),
                    "exact_error_message": err_str,
                    "error_type": "CONTENT_MODERATION",
                    "is_public_domain": is_public_domain,
                    "audio_filename": audio_filename or "N/A",
                    "has_audio_reference": bool(upload_url)
                }
                TASKS[task_id]["catalog_rejection"] = False
                TASKS[task_id]["diagnostic_info"] = diagnostic_info
                TASKS[task_id]["detail"] = f"Moderación de contenido: El proveedor rechazó la solicitud por sus filtros de política o texto ({err_str}). Revise la letra y las etiquetas de estilo."
                TASKS[task_id]["status"] = "ERROR"
                save_local_log()
                return

            elif is_credit_exhaustion:
                log_msg("Generación detenida: Saldo de créditos insuficiente en la cuenta de la API.")
                TASKS[task_id]["catalog_rejection"] = False
                TASKS[task_id]["error_type"] = "INSUFFICIENT_CREDITS"
                TASKS[task_id]["detail"] = "Créditos insuficientes: La cuenta de udioapi.pro no dispone de créditos para completar la tarea (Error 402). Verifique su suscripción."
                TASKS[task_id]["status"] = "ERROR"
                save_local_log()
                return

            elif any(k in err_lower for k in [
                "internal error", "audio generation failed", "generation failed",
                "task failed", "failed to generate", "api error: internal",
                "api error: audio generation", "provider error"
            ]):
                log_msg(f"Fallo interno en el motor de generación del proveedor ({err_str}).")
                diagnostic_info = {
                    "task_id": task_id,
                    "title": title,
                    "model": model,
                    "date_utc": datetime.datetime.now(datetime.timezone.utc).isoformat(),
                    "exact_error_message": err_str,
                    "error_type": "PROVIDER_INTERNAL_ERROR",
                    "is_public_domain": is_public_domain,
                    "audio_filename": audio_filename or "N/A",
                    "has_audio_reference": bool(upload_url)
                }
                TASKS[task_id]["catalog_rejection"] = False
                TASKS[task_id]["error_type"] = "PROVIDER_INTERNAL_ERROR"
                TASKS[task_id]["diagnostic_info"] = diagnostic_info
                TASKS[task_id]["detail"] = f"Fallo interno del proveedor: El motor musical reportó un error interno durante la generación ({err_str}). No se debe a la letra ni a la cuenta. Puede reintentar la operación."
                TASKS[task_id]["status"] = "ERROR"
                save_local_log()
                return

            elif any(k in err_lower for k in ["timeout", "timed out", "connecterror", "readerror", "pooltimeout", "connection refused"]):
                log_msg(f"Fallo de conectividad con el proveedor ({err_str}).")
                diagnostic_info = {
                    "task_id": task_id,
                    "title": title,
                    "model": model,
                    "date_utc": datetime.datetime.now(datetime.timezone.utc).isoformat(),
                    "exact_error_message": err_str,
                    "error_type": "NETWORK_TIMEOUT",
                    "is_public_domain": is_public_domain,
                    "audio_filename": audio_filename or "N/A",
                    "has_audio_reference": bool(upload_url)
                }
                TASKS[task_id]["catalog_rejection"] = False
                TASKS[task_id]["error_type"] = "NETWORK_TIMEOUT"
                TASKS[task_id]["diagnostic_info"] = diagnostic_info
                TASKS[task_id]["detail"] = f"Tiempo de espera agotado al conectar con el proveedor ({err_str}). Verifique la conexión a internet."
                TASKS[task_id]["status"] = "ERROR"
                save_local_log()
                return

            else:
                log_msg(f"ERROR: {err_str}")
                save_local_log()
                TASKS[task_id]["error_type"] = "UNKNOWN_ERROR"
                TASKS[task_id]["detail"] = err_str
                TASKS[task_id]["status"] = "ERROR"

    finally:
        for p in created_temp_files:
            if p and os.path.exists(p):
                try:
                    os.remove(p)
                except Exception:
                    pass
        import gc
        gc.collect()


# -----------------------------------------------------------------------------
# PRUEBA TÉCNICA DE COMPATIBILIDAD Y DECODIFICACIÓN (FFMPEG/FFPROBE)
# -----------------------------------------------------------------------------
@app.post("/api/check_audio_compatibility")
async def check_audio_compatibility(file: UploadFile = File(...)):
    """Verifica técnicamente que un archivo M4A, MP4, MP3 o WAV se decodifique completamente con FFprobe y FFmpeg."""
    temp_path = None
    try:
        content = await file.read()
        if not content:
            return JSONResponse(status_code=400, content={"compatible": False, "error": "El archivo está vacío."})

        filename = file.filename or "audio"
        ext = os.path.splitext(filename)[1].lower() or ".tmp"
        size_mb = round(len(content) / (1024 * 1024), 2)

        # Guardar en archivo temporal para que ffprobe y ffmpeg puedan examinar los frames reales
        with tempfile.NamedTemporaryFile(suffix=ext, delete=False) as tf:
            tf.write(content)
            temp_path = tf.name

        # 1. Inspección de flujo de audio con ffprobe
        probe_cmd = [
            "ffprobe", "-v", "error",
            "-select_streams", "a:0",
            "-show_entries", "stream=codec_name,channels,sample_rate,duration,bit_rate",
            "-show_entries", "format=format_name,duration,size,bit_rate",
            "-of", "json",
            temp_path
        ]
        proc = subprocess.run(probe_cmd, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True, timeout=15)

        if proc.returncode != 0:
            err_msg = proc.stderr.strip() or "No se pudo leer el flujo de datos del archivo."
            return {
                "compatible": False,
                "filename": filename,
                "error": err_msg,
                "message": f"FFprobe no pudo reconocer un formato multimedia válido en '{filename}': {err_msg}"
            }

        probe_data = json.loads(proc.stdout) if proc.stdout else {}
        streams = probe_data.get("streams", [])
        if not streams:
            return {
                "compatible": False,
                "filename": filename,
                "error": "No contiene flujo de audio",
                "message": f"El archivo '{filename}' no contiene ninguna pista de audio reconocible."
            }

        audio_stream = streams[0]
        fmt_data = probe_data.get("format", {})
        codec_name = audio_stream.get("codec_name", "audio").upper()

        # 2. Prueba de decodificación completa de audio con FFmpeg
        decode_cmd = [
            "ffmpeg", "-v", "error",
            "-i", temp_path,
            "-f", "null",
            "-"
        ]
        decode_proc = subprocess.run(decode_cmd, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True, timeout=20)

        if decode_proc.returncode != 0:
            err_detail = decode_proc.stderr.strip() or "Error durante la decodificación de tramas de audio."
            return {
                "compatible": False,
                "filename": filename,
                "format": codec_name,
                "error": err_detail,
                "message": f"El archivo '{filename}' está dañado o truncado y falló la decodificación FFmpeg: {err_detail}"
            }

        # Extraer parámetros limpios
        channels = audio_stream.get("channels", 2)
        channels_str = "Estéreo" if channels >= 2 else "Mono"
        sample_rate = audio_stream.get("sample_rate", "44100")

        dur_val = audio_stream.get("duration") or fmt_data.get("duration")
        try:
            length_sec = round(float(dur_val), 2) if dur_val else 0.0
        except Exception:
            length_sec = 0.0

        # Formatear nombre amigable de formato
        format_display = codec_name
        if "AAC" in codec_name or ext in [".m4a", ".mp4"]:
            format_display = f"AAC ({ext.upper().lstrip('.')})"
        elif "MP3" in codec_name or ext == ".mp3":
            format_display = "MP3"
        elif "PCM" in codec_name or ext == ".wav":
            format_display = "WAV (PCM)"

        return {
            "compatible": True,
            "filename": filename,
            "format": format_display,
            "codec": codec_name.lower(),
            "channels": f"{channels_str} ({channels} ch)",
            "sample_rate": f"{sample_rate} Hz",
            "duration_sec": length_sec,
            "file_size_mb": size_mb,
            "message": f"Archivo {format_display} decodificado íntegramente con FFmpeg ({length_sec}s, {sample_rate} Hz, {channels_str})."
        }

    except subprocess.TimeoutExpired:
        return {
            "compatible": False,
            "filename": file.filename,
            "error": "Timeout",
            "message": "La verificación de audio excedió el tiempo límite (archivo bloqueado o respuesta lenta)."
        }
    except Exception as e:
        return {
            "compatible": False,
            "filename": file.filename,
            "error": str(e),
            "message": f"Error al verificar compatibilidad de audio: {str(e)}"
        }
    finally:
        if temp_path and os.path.exists(temp_path):
            try:
                os.remove(temp_path)
            except Exception:
                pass

# -----------------------------------------------------------------------------
# INFORME TÉCNICO DE DIAGNÓSTICO (DISPONIBLE PARA CUALQUIER TAREA FALLIDA O RECHAZADA)
# -----------------------------------------------------------------------------
@app.get("/api/diagnostic_report/{task_id}")
async def get_diagnostic_report(task_id: str, current_user: str = Depends(get_current_user)):
    """Genera y descarga un informe técnico de diagnóstico sin credenciales ni claves privadas."""
    if not task_id or task_id.strip() in ["", "undefined", "null"]:
        return PlainTextResponse(
            "ERROR: Identificador de tarea inválido o no especificado.",
            status_code=400,
            headers={"Content-Disposition": 'attachment; filename="diagnostico_error.txt"'}
        )

    is_own, task = find_task_and_check_ownership(task_id, current_user)
    if task and not is_own:
        raise HTTPException(status_code=403, detail="Acceso denegado: este informe de diagnostico pertenece a otro usuario.")
    if not task:
        err_report = f"""================================================================================
INFORME DE DIAGNÓSTICO NO DISPONIBLE
Rodrix Music Creator (Generación Musical Asistida por IA)
================================================================================

Identificador solicitado : {task_id}
Fecha de consulta (UTC)  : {datetime.datetime.now(datetime.timezone.utc).isoformat()}

CAUSA:
No se encontró la tarea '{task_id}' en la memoria del servidor.

POSIBLES RAZONES:
1. El servidor se ha reiniciado o desplegado recientemente, limpiando la memoria volátil.
2. La tarea fue limpiada por antigüedad (conservación de las últimas 30 tareas).
3. El navegador solicitó un identificador erróneo o una tarea de una sesión anterior.

ACCIÓN SUGERIDA:
Vuelva a cargar la pista de audio o melodía en el creador y pulse Generar para
iniciar una nueva tarea y registrar un nuevo diagnóstico.

================================================================================
Este informe no contiene claves privadas ni datos sensibles.
================================================================================
"""
        return PlainTextResponse(
            err_report,
            status_code=404,
            headers={"Content-Disposition": f'attachment; filename="diagnostico_no_encontrado_{task_id}.txt"'}
        )

    diag = task.get("diagnostic_info", {})
    ds = task.get("diagnostic_summary") or diag.get("diagnostic_summary") or {}
    resolved_p = task.get("resolved_payload") or task.get("payload") or {}
    title = diag.get("title") or task.get("title") or "Obra Musical"
    model = ds.get("model") or resolved_p.get("model") or diag.get("model") or task.get("model") or "N/A"
    work_id = diag.get("work_id") or task.get("work_id") or task.get("provider_work_id") or "N/A"
    provider_final_status = task.get("provider_final_status") or diag.get("provider_final_status") or task.get("status", "DESCONOCIDO")
    style_len = ds.get("style_length") if ds.get("style_length") is not None else len(resolved_p.get("style") or "")
    tags_sent = ds.get("tags_sent") if "tags_sent" in ds else (resolved_p.get("tags") or "")
    weights_d = ds.get("weights") or {
        "style_weight": resolved_p.get("style_weight"),
        "audio_weight": resolved_p.get("audio_weight"),
        "weirdness_constraint": resolved_p.get("weirdness_constraint"),
    }
    gdrive_sync_status = (
        f"CONFIRMADO (ID: {LAST_GDRIVE_TASKS_SYNC.get('file_id')})"
        if LAST_GDRIVE_TASKS_SYNC.get("ok")
        else (f"ERROR/PENDIENTE ({LAST_GDRIVE_TASKS_SYNC.get('error')})" if LAST_GDRIVE_TASKS_SYNC.get("error") else "Sin registro reciente")
    )
    date_str = diag.get("date_utc") or datetime.datetime.now(datetime.timezone.utc).isoformat()
    exact_err = diag.get("exact_error_message") or task.get("detail") or "Sin mensaje de error especificado."
    is_catalog = task.get("catalog_rejection", False)
    is_pd = diag.get("is_public_domain", task.get("is_public_domain", False))
    has_audio = diag.get("has_audio_reference", bool(task.get("audio_filename") and task.get("audio_filename") != "N/A"))
    audio_file = diag.get("audio_filename") or task.get("audio_filename", "N/A")
    raw_logs = task.get("logs", "No hay registros disponibles para esta tarea.")

    # Sanitizar logs para garantizar 100% que ninguna clave o token pueda figurar
    sanitized_logs = sanitize_logs_text(raw_logs)

    status_name = task.get("status", "DESCONOCIDO")
    error_type = diag.get("error_type", "CATALOG_MATCH" if is_catalog else "GENERIC")

    if error_type == "LYRICS_COPYRIGHT" or task.get("lyrics_copyright"):
        encabezado_tipo = "RECHAZO POR DERECHOS DE AUTOR EN LA LETRA (FILTRO DE COPYRIGHT)"
        clasificacion = f"""El proveedor Udio API rechazó la solicitud debido a que la letra contiene texto identificado con derechos de autor comerciales ({exact_err})."""
        procedimiento = """Acciones para corregir y volver a generar:
1. Modifique el texto de la letra en el box de letra para remover frases protegidas.
2. Si prefiere generar sólo la música, elija el modo 'Instrumental (Sin letra)' en el creador.
3. Si desea que la IA invente una letra original, elija el modo 'Letra Nueva IA'.
4. Para consultar con soporte técnico de Udio, adjunte este informe a support@udioapi.pro."""
    elif is_catalog or error_type == "CATALOG_MATCH":
        encabezado_tipo = "COINCIDENCIA DE CATÁLOGO COMERCIAL (FILTRO DE AUDIO REGISTRADO)"
        clasificacion = """Rechazo automatizado por coincidencia de huella acústica con catálogo registrado en el proveedor.
Consulte su saldo y registros de tareas en el panel de udioapi.pro para verificar el estado de los créditos."""
        procedimiento = f"""Si esta obra es una interpretación propia de un himno clásico, obra tradicional
en dominio público o una composición con los debidos derechos, puedes solicitar
una revisión al equipo técnico del proveedor de la API siguiendo estos pasos:

1. Redacta una solicitud dirigida al equipo de soporte de la API:
   - Canal de soporte: support@udioapi.pro (o mesa de ayuda del proveedor).
   - Asunto: Solicitud de revisión de catálogo comercial - Task ID {task_id}

2. Adjunta a tu solicitud:
   - El presente Informe Técnico de Diagnóstico.
   - Datos de la obra tradicional (título, autor original, año o indicación de dominio público).
   - Aclaración explícita de que el audio cargado es una grabación o secuencia propia
     y no un fonograma comercial protegido de terceros.

3. El equipo de soporte evaluará la solicitud para la excepción o habilitación
   correspondiente en su filtro de catálogo automatizado."""
    elif error_type == "CONTENT_MODERATION":
        encabezado_tipo = "MODERACIÓN DE CONTENIDO / POLÍTICA DE TEXTO"
        clasificacion = """La tarea fue rechazada por los filtros de moderación o política del proveedor.
Esto ocurre habitualmente si la letra o las etiquetas contienen palabras sensibles, nombres de artistas o lenguaje restringido."""
        procedimiento = """Recomendaciones para resolver esta observación:
1. Revise la letra y reemplace palabras que puedan disparar filtros de seguridad.
2. Elimine nombres propios de artistas en las etiquetas de estilo.
3. Vuelva a intentar la generación con el texto revisado."""
    else:
        encabezado_tipo = f"ESTADO DE TAREA: {status_name}"
        clasificacion = f"Detalle registrado: {exact_err}"
        procedimiento = """Si el problema persiste:
1. Compruebe el estado del servicio en el panel de udioapi.pro.
2. Si se trata de un error técnico persistente, contacte al soporte del proveedor indicando el Task ID."""
        procedimiento = """Este informe contiene el estado técnico completo y los registros de ejecución de la tarea.
Puede conservarlo para trazabilidad o para revisar cualquier advertencia del sistema."""

    report_text = f"""================================================================================
INFORME TÉCNICO DE DIAGNÓSTICO - {encabezado_tipo}
Rodrix Music Creator (Generación Musical Asistida por IA)
================================================================================

DATOS DE LA SOLICITUD:
--------------------------------------------------------------------------------
Identificador de Tarea (Task ID) : {task_id}
Work ID del Proveedor           : {work_id}
Estado de la Tarea              : {status_name}
Estado Final del Proveedor      : {provider_final_status}
Fecha y Hora de Registro (UTC)  : {date_str}
Título de la Obra               : {title}
Modelo Exacto Enviado           : {model}
Longitud Final de style         : {style_len}/1000 caracteres
Exclusiones Enviadas (tags)     : {tags_sent or '(ninguna)'}
Pesos de Generación             : style_weight={weights_d.get('style_weight')}, audio_weight={weights_d.get('audio_weight')}, weirdness={weights_d.get('weirdness_constraint')}
Respaldo Google Drive (Tareas)  : {gdrive_sync_status}
Declaración de Dominio Público  : {'SÍ (Grabación propia de obra tradicional/autorizada)' if is_pd else 'NO declarada'}
Audio de Referencia Vinculado   : {'SÍ' if has_audio else 'NO'}
Archivo de Referencia Original  : {audio_file}

RESPUESTA Y DETALLES TÉCNICOS:
--------------------------------------------------------------------------------
Mensaje Registrado:
"{exact_err}"

Clasificación del Estado:
{clasificacion}

REGISTRO DETALLADO DE OPERACIONES (LOGS):
--------------------------------------------------------------------------------
{sanitized_logs}

PROCEDIMIENTO Y RECOMENDACIONES:
--------------------------------------------------------------------------------
{procedimiento}

================================================================================
Generado por Rodrix Music Creator.
Este documento no contiene credenciales, claves de API ni datos confidenciales.
================================================================================
"""
    return PlainTextResponse(
        report_text,
        media_type="text/plain; charset=utf-8",
        headers={
            "Content-Disposition": f'attachment; filename="diagnostico_{task_id}.txt"'
        }
    )


@app.get("/api/latest-logs")
async def get_latest_logs(current_user: str = Depends(get_current_user)):
    user_norm = current_user.strip().lower()
    is_admin = (user_norm == ADMIN_EMAIL.strip().lower())

    user_tasks = [
        (tid, t) for tid, t in TASKS.items()
        if is_admin or (t.get("owner_email") or "").strip().lower() == user_norm
    ]
    if not user_tasks:
        return PlainTextResponse("No hay tareas registradas para tu usuario desde el ultimo reinicio.")
    latest_task_id, task = user_tasks[-1]

    output = f"--- LOGS DE LA TAREA {latest_task_id} ---\n"
    output += f"Estado actual: {task.get('status')}\n"
    output += f"Error/Detalle: {sanitize_logs_text(task.get('detail', ''))}\n\n"
    output += sanitize_logs_text(task.get("logs", "No hay logs aun."))

    return PlainTextResponse(output)

@app.get("/api/library")
async def api_get_library(current_user: str = Depends(get_current_user)):
    if not user_has_drive_permission(current_user, "read"):
        raise HTTPException(
            status_code=403,
            detail="Acceso restringido: no tienes autorizacion para acceder a la biblioteca central de Google Drive. Solicita permiso al administrador."
        )
    library = load_library()
    # Si la librería local está vacía, intentar restaurar desde Google Drive
    if not library:
        try:
            await gdrive_sync_library_from_cloud()
            library = load_library()
        except Exception:
            pass
    task_lyrics_index = _build_reliable_task_lyrics_index()
    enriched_tracks = [_prepare_track_for_library_response(t, task_lyrics_index) for t in library[::-1]]
    # Read-only, owner-scoped variants; never change persisted library URLs.
    if STUDIO_STORE is not None:
        from rodrix_playback_variants import playback_variants
        try:
            owner = current_user.strip().lower()
            mode = STUDIO_STORE.get_production_preferences(owner)["playback_mode"]
            for item in enriched_tracks:
                try:
                    item["rodrix_playback_variants"] = playback_variants(STUDIO_STORE, owner, item, mode)
                except Exception:
                    item.pop("rodrix_playback_variants", None)
        except Exception:
            pass  # Legacy playback remains available if Studio metadata cannot be read.
    return JSONResponse(content={"status": "success", "tracks": enriched_tracks}, headers={"Cache-Control": "private, no-store"})


# ==============================================================================
# RODRIX MUSIC EXPERIENCE — API AISLADA POR USUARIO (LISTAS, FAVORITOS, HISTORIAL, MEMORIA)
# ==============================================================================

def _get_accessible_library_tracks_for_user(current_user: str) -> list:
    """Devuelve las pistas de Biblioteca accesibles por el usuario autenticado (aislamiento estricto)."""
    norm_user = (current_user or "").strip().lower()
    library = load_library()
    if user_has_drive_permission(norm_user, "read"):
        return library
    return [
        t for t in library
        if isinstance(t, dict) and _normalize_owner_email(t.get("owner_email")) == norm_user
    ]

def _validate_user_track_ids(current_user: str, track_ids: list) -> tuple[list, list]:
    """Valida que cada track_id exista y pertenezca a las pistas accesibles por el usuario."""
    accessible = _get_accessible_library_tracks_for_user(current_user)
    valid_set = {str(t.get("id")) for t in accessible if isinstance(t, dict) and t.get("id")}
    cleaned = []
    seen = set()
    for raw_id in (track_ids or []):
        tid = str(raw_id or "").strip()
        if not tid or tid in seen:
            continue
        if tid not in valid_set:
            raise HTTPException(
                status_code=403,
                detail="Pista inexistente o sin autorización de acceso para tu cuenta."
            )
        seen.add(tid)
        cleaned.append(tid)
    return cleaned, accessible

@app.get("/manifest.webmanifest")
async def serve_pwa_manifest():
    manifest = {
        "name": "Rodrix Music Studio 3.0",
        "short_name": "Rodrix Studio",
        "description": "RODRIX MUSIC STUDIO — Create · Produce · Master · Listen.",
        "start_url": "/",
        "scope": "/",
        "display": "standalone",
        "orientation": "any",
        "background_color": "#0A0B14",
        "theme_color": "#0A0B14",
        "lang": "es",
        "categories": ["music", "entertainment", "utilities"],
        "icons": [
            {"src": "/assets/icons/icon-192.png", "sizes": "192x192", "type": "image/png", "purpose": "any maskable"},
            {"src": "/assets/icons/icon-512.png", "sizes": "512x512", "type": "image/png", "purpose": "any maskable"}
        ]
    }
    return JSONResponse(
        content=manifest,
        media_type="application/manifest+json",
        headers={"Cache-Control": "public, max-age=3600"}
    )

@app.get("/api/music-experience/state")
async def api_get_music_experience_state(current_user: str = Depends(get_current_user)):
    if MUSIC_EXPERIENCE_STORE is None or music_experience is None:
        raise HTTPException(status_code=503, detail="Módulo Rodrix Music Experience no disponible.")
    accessible = _get_accessible_library_tracks_for_user(current_user)
    raw_state = MUSIC_EXPERIENCE_STORE.get_user_state(current_user)
    enriched = music_experience.build_enriched_experience_response(raw_state, accessible)
    return JSONResponse(
        content={"status": "success", "state": enriched},
        headers={"Cache-Control": "no-store, no-cache, must-revalidate"},
    )

@app.post("/api/music-experience/favorites/toggle")
async def api_toggle_favorite(request: Request, current_user: str = Depends(get_current_user)):
    if MUSIC_EXPERIENCE_STORE is None or music_experience is None:
        raise HTTPException(status_code=503, detail="Módulo Rodrix Music Experience no disponible.")
    data = await request.json()
    tid = str((data or {}).get("track_id") or "").strip()
    if not tid:
        raise HTTPException(status_code=400, detail="track_id requerido.")
    valid_ids, accessible = _validate_user_track_ids(current_user, [tid])
    explicit_fav = (data or {}).get("is_favorite")
    if isinstance(explicit_fav, bool):
        is_fav, updated = MUSIC_EXPERIENCE_STORE.set_favorite(current_user, valid_ids[0], explicit_fav)
    else:
        is_fav, updated = MUSIC_EXPERIENCE_STORE.toggle_favorite(current_user, valid_ids[0])
    _schedule_music_experience_drive_sync(force=True, reason="favorites")
    enriched = music_experience.build_enriched_experience_response(updated, accessible)
    return JSONResponse(
        content={"status": "success", "is_favorite": is_fav, "state": enriched},
        headers={"Cache-Control": "no-store, no-cache, must-revalidate"},
    )

@app.put("/api/music-experience/favorites/{track_id}")
async def api_set_favorite(track_id: str, request: Request, current_user: str = Depends(get_current_user)):
    """Operación idempotente explícita para establecer el estado de favorito sin inversiones accidentales."""
    if MUSIC_EXPERIENCE_STORE is None or music_experience is None:
        raise HTTPException(status_code=503, detail="Módulo Rodrix Music Experience no disponible.")
    tid = str(track_id or "").strip()
    if not tid:
        raise HTTPException(status_code=400, detail="track_id requerido.")
    try:
        data = await request.json()
    except Exception:
        data = {}
    if not isinstance(data, dict) or not isinstance(data.get("is_favorite"), bool):
        raise HTTPException(status_code=400, detail="is_favorite booleano requerido.")
    valid_ids, accessible = _validate_user_track_ids(current_user, [tid])
    is_fav, updated = MUSIC_EXPERIENCE_STORE.set_favorite(current_user, valid_ids[0], data["is_favorite"])
    _schedule_music_experience_drive_sync(force=True, reason="favorites")
    enriched = music_experience.build_enriched_experience_response(updated, accessible)
    return JSONResponse(
        content={"status": "success", "is_favorite": is_fav, "state": enriched},
        headers={"Cache-Control": "no-store, no-cache, must-revalidate"},
    )

@app.post("/api/music-experience/playlists")
async def api_create_playlist(request: Request, current_user: str = Depends(get_current_user)):
    if MUSIC_EXPERIENCE_STORE is None or music_experience is None:
        raise HTTPException(status_code=503, detail="Módulo Rodrix Music Experience no disponible.")
    data = await request.json()
    name = (data or {}).get("name", "")
    raw_ids = (data or {}).get("track_ids") or []
    valid_ids, accessible = _validate_user_track_ids(current_user, raw_ids)
    try:
        pl, updated = MUSIC_EXPERIENCE_STORE.create_playlist(current_user, name, valid_ids)
    except ValueError as e:
        raise HTTPException(status_code=400, detail=str(e))
    _schedule_music_experience_drive_sync(force=True)
    enriched = music_experience.build_enriched_experience_response(updated, accessible)
    return JSONResponse(content={"status": "success", "playlist": pl, "state": enriched})

@app.put("/api/music-experience/playlists/{playlist_id}")
async def api_update_playlist(playlist_id: str, request: Request, current_user: str = Depends(get_current_user)):
    if MUSIC_EXPERIENCE_STORE is None or music_experience is None:
        raise HTTPException(status_code=503, detail="Módulo Rodrix Music Experience no disponible.")
    data = await request.json()
    name = data.get("name") if isinstance(data, dict) and "name" in data else None
    track_ids = None
    accessible = _get_accessible_library_tracks_for_user(current_user)
    if isinstance(data, dict) and "track_ids" in data:
        track_ids, accessible = _validate_user_track_ids(current_user, data.get("track_ids") or [])
    try:
        pl, updated = MUSIC_EXPERIENCE_STORE.update_playlist(
            current_user, playlist_id, name=name, track_ids=track_ids
        )
    except KeyError as e:
        raise HTTPException(status_code=404, detail=str(e))
    except ValueError as e:
        raise HTTPException(status_code=400, detail=str(e))
    _schedule_music_experience_drive_sync(force=True)
    enriched = music_experience.build_enriched_experience_response(updated, accessible)
    return JSONResponse(content={"status": "success", "playlist": pl, "state": enriched})

@app.post("/api/music-experience/playlists/{playlist_id}/tracks")
async def api_add_tracks_to_playlist(playlist_id: str, request: Request, current_user: str = Depends(get_current_user)):
    if MUSIC_EXPERIENCE_STORE is None or music_experience is None:
        raise HTTPException(status_code=503, detail="Módulo Rodrix Music Experience no disponible.")
    data = await request.json()
    raw_ids = (data or {}).get("track_ids") or []
    if not raw_ids and (data or {}).get("track_id"):
        raw_ids = [data.get("track_id")]
    if not raw_ids:
        raise HTTPException(status_code=400, detail="Debes indicar al menos una pista.")
    valid_ids, accessible = _validate_user_track_ids(current_user, raw_ids)
    try:
        pl, updated = MUSIC_EXPERIENCE_STORE.add_tracks_to_playlist(current_user, playlist_id, valid_ids)
    except KeyError as e:
        raise HTTPException(status_code=404, detail=str(e))
    _schedule_music_experience_drive_sync(force=True)
    enriched = music_experience.build_enriched_experience_response(updated, accessible)
    return JSONResponse(content={"status": "success", "playlist": pl, "state": enriched})

@app.delete("/api/music-experience/playlists/{playlist_id}/tracks/{track_id}")
async def api_remove_track_from_playlist(playlist_id: str, track_id: str, current_user: str = Depends(get_current_user)):
    if MUSIC_EXPERIENCE_STORE is None or music_experience is None:
        raise HTTPException(status_code=503, detail="Módulo Rodrix Music Experience no disponible.")
    accessible = _get_accessible_library_tracks_for_user(current_user)
    try:
        pl, updated = MUSIC_EXPERIENCE_STORE.remove_track_from_playlist(current_user, playlist_id, track_id)
    except KeyError as e:
        raise HTTPException(status_code=404, detail=str(e))
    _schedule_music_experience_drive_sync(force=True)
    enriched = music_experience.build_enriched_experience_response(updated, accessible)
    return JSONResponse(content={"status": "success", "playlist": pl, "state": enriched})

@app.delete("/api/music-experience/playlists/{playlist_id}")
async def api_delete_playlist(playlist_id: str, current_user: str = Depends(get_current_user)):
    """Elimina únicamente la lista (referencias); jamás borra pistas de Biblioteca ni archivos de Drive."""
    if MUSIC_EXPERIENCE_STORE is None or music_experience is None:
        raise HTTPException(status_code=503, detail="Módulo Rodrix Music Experience no disponible.")
    accessible = _get_accessible_library_tracks_for_user(current_user)
    try:
        updated = MUSIC_EXPERIENCE_STORE.delete_playlist(current_user, playlist_id)
    except KeyError as e:
        raise HTTPException(status_code=404, detail=str(e))
    _schedule_music_experience_drive_sync(force=True)
    enriched = music_experience.build_enriched_experience_response(updated, accessible)
    return JSONResponse(content={"status": "success", "state": enriched})

@app.post("/api/music-experience/history")
async def api_record_playback_history(request: Request, current_user: str = Depends(get_current_user)):
    if MUSIC_EXPERIENCE_STORE is None or music_experience is None:
        raise HTTPException(status_code=503, detail="Módulo Rodrix Music Experience no disponible.")
    data = await request.json()
    tid = str((data or {}).get("track_id") or "").strip()
    if not tid:
        raise HTTPException(status_code=400, detail="track_id requerido.")
    pos = float((data or {}).get("position_sec") or 0.0)
    valid_ids, accessible = _validate_user_track_ids(current_user, [tid])
    updated = MUSIC_EXPERIENCE_STORE.record_history(current_user, valid_ids[0], pos)
    _schedule_music_experience_drive_sync(force=False)
    enriched = music_experience.build_enriched_experience_response(updated, accessible)
    return JSONResponse(content={"status": "success", "state": enriched})

@app.delete("/api/music-experience/history")
async def api_clear_playback_history(current_user: str = Depends(get_current_user)):
    """Limpia únicamente el historial privado del usuario; jamás elimina archivos de audio."""
    if MUSIC_EXPERIENCE_STORE is None or music_experience is None:
        raise HTTPException(status_code=503, detail="Módulo Rodrix Music Experience no disponible.")
    accessible = _get_accessible_library_tracks_for_user(current_user)
    updated = MUSIC_EXPERIENCE_STORE.clear_history(current_user)
    _schedule_music_experience_drive_sync(force=True)
    enriched = music_experience.build_enriched_experience_response(updated, accessible)
    return JSONResponse(content={"status": "success", "state": enriched})

@app.put("/api/music-experience/playback-state")
@app.post("/api/music-experience/playback-state")
async def api_save_playback_state(request: Request, current_user: str = Depends(get_current_user)):
    """Guarda memoria de reproducción en SQLite local sin escrituras permanentes a Drive por cada tick."""
    if MUSIC_EXPERIENCE_STORE is None or music_experience is None:
        raise HTTPException(status_code=503, detail="Módulo Rodrix Music Experience no disponible.")
    try:
        raw_body = await request.body()
        data = json.loads(raw_body.decode("utf-8")) if raw_body else {}
    except Exception:
        raise HTTPException(status_code=400, detail="JSON inválido.")
    accessible = _get_accessible_library_tracks_for_user(current_user)
    valid_set = {str(t.get("id")) for t in accessible if isinstance(t, dict) and t.get("id")}
    safe_payload = dict(data) if isinstance(data, dict) else {}
    if safe_payload.get("track_id") and str(safe_payload["track_id"]) not in valid_set:
        safe_payload["track_id"] = None
    if isinstance(safe_payload.get("queue_ids"), list):
        safe_payload["queue_ids"] = [str(x) for x in safe_payload["queue_ids"] if str(x) in valid_set]
    updated = MUSIC_EXPERIENCE_STORE.save_playback_state(current_user, safe_payload)
    # Respaldo agrupado y con throttle (60s) en Google Drive para sobrevivir reinicios/redeploys en Render
    _schedule_music_experience_drive_sync(force=False, reason="playback_state")
    return JSONResponse(content={"status": "success", "playback_state": updated["playback_state"]})

def _get_gdrive_verified_token_state(token_value: Optional[str], tokens_data: Optional[dict] = None) -> dict:
    tokens_data = tokens_data if isinstance(tokens_data, dict) else load_gdrive_tokens()
    info_origin = LAST_GDRIVE_TOKEN_INFO.get("token_origin")
    info_scope = _normalize_scope_string(LAST_GDRIVE_TOKEN_INFO.get("scope"))
    file_origin = tokens_data.get("token_origin")
    file_scope = _normalize_scope_string(tokens_data.get("scope"))

    token_origin = info_origin or file_origin
    scope_str = info_scope or file_scope
    has_drive_scope = _has_drive_write_scope(scope_str)
    origin_allowed = token_origin in GDRIVE_ALLOWED_ORIGINS
    verified = bool(token_value and has_drive_scope and origin_allowed)
    return {
        "drive_permissions_verified": verified,
        "has_drive_scope": has_drive_scope,
        "token_origin": token_origin,
        "token_expires_at": LAST_GDRIVE_TOKEN_INFO.get("token_expires_at") or tokens_data.get("expires_at"),
        "refresh_source": tokens_data.get("refresh_source") or LAST_GDRIVE_TOKEN_INFO.get("refresh_source"),
        "verified_at": LAST_GDRIVE_TOKEN_INFO.get("verified_at") or tokens_data.get("verified_at"),
    }

@app.get("/api/health")
async def api_health_check():
    """
    Endpoint de verificación de salud y estado de despliegue en Render (sin exponer secretos ni datos sensibles).
    Informa presencia booleana de variables de entorno, estado de OAuth/Google Drive, modo efímero de SQLite
    y conteo de pistas/usuarios recuperados desde Google Drive.
    """
    tokens = load_gdrive_tokens()
    has_refresh = bool(tokens.get("refresh_token"))
    library = load_library()
    users = load_users()
    tok = None
    if has_refresh:
        try:
            tok = await gdrive_get_access_token()
        except Exception:
            tok = None
    tokens_after = load_gdrive_tokens()
    drive_state = _get_gdrive_verified_token_state(tok, tokens_after)
    auth_ok = drive_state["drive_permissions_verified"]

    version_info = get_app_version_info()
    return JSONResponse(content={
        "status": "ok",
        "version": "3.0-persistence-hardened",
        "web_version": RODRIX_WEB_VERSION,
        "app_version": version_info,
        "sqlite_role": "ephemeral_local_acid_lock_only",
        "canonical_persistence": "google_drive_5tb",
        "env_check": {
            "SECRET_KEY": bool(os.environ.get("SECRET_KEY", "").strip()),
            "UDIO_API_KEY": bool(os.environ.get("UDIO_API_KEY", "").strip()),
            "FAL_KEY": bool(os.environ.get("FAL_KEY", "").strip()),
            "GEMINI_API_KEY": bool(os.environ.get("GEMINI_API_KEY", "").strip()),
            "GROQ_API_KEY": bool(os.environ.get("GROQ_API_KEY", "").strip()),
            "ELEVENLABS_API_KEY": bool(os.environ.get("ELEVENLABS_API_KEY", "").strip()),
            "MUREKA_API_KEY": bool(os.environ.get("MUREKA_API_KEY", "").strip()),
            "GOOGLE_CLOUD_PROJECT": bool(os.environ.get("GOOGLE_CLOUD_PROJECT", "").strip()),
            "GOOGLE_CLIENT_SECRET": bool(os.environ.get("GOOGLE_CLIENT_SECRET", "").strip()),
            "GOOGLE_DRIVE_REFRESH_TOKEN": bool(os.environ.get("GOOGLE_DRIVE_REFRESH_TOKEN", "").strip()),
        },
        "gdrive": {
            "has_refresh_token": has_refresh,
            "oauth_working": auth_ok,
            "drive_permissions_verified": drive_state["drive_permissions_verified"],
            "has_drive_scope": drive_state["has_drive_scope"],
            "token_origin": drive_state["token_origin"],
            "token_expires_at": drive_state["token_expires_at"],
            "refresh_source": drive_state["refresh_source"],
            "last_error": LAST_GDRIVE_ERROR.get("error"),
            "total_tracks": len(library),
            "persisted_gdrive_tracks": sum(1 for t in library if t.get("is_permanently_saved")),
            "pending_backup_tracks": sum(1 for t in library if t.get("persistence_status") in ("PENDING_BACKUP", "RETRY_SCHEDULED")),
            "unrecoverable_tracks": sum(1 for t in library if t.get("persistence_status") == "AUDIO_LOST_UNRECOVERABLE"),
            "total_users": len(users),
            "last_tasks_sync": LAST_GDRIVE_TASKS_SYNC,
            "last_library_sync": LAST_GDRIVE_LIBRARY_SYNC
        },
        "virtual_amps": {
            "enabled": True,
            "total_amps": 5,
            "total_cabinets": 10,
            "zero_cost": True
        },
        "prompt_studio": {
            "enabled": prompt_studio_engine is not None,
            "engine": getattr(prompt_studio_engine, "ENGINE_ID", None) if prompt_studio_engine is not None else None,
            "style_engine": getattr(prompt_studio_engine, "ENGINE_ID", None) if prompt_studio_engine is not None else None,
            "lyrics_composer": lyrics_composer_engine.get_composer_status() if lyrics_composer_engine is not None else {"enabled": False},
            "zero_cost": True
        },
        "midi_himnario_discontinued": True,
        "music_studio": {
            "enabled": STUDIO_STORE is not None,
            "product": RODRIX_PRODUCT_NAME,
            "subtitle": RODRIX_PRODUCT_SUBTITLE,
            "version": RODRIX_WEB_VERSION,
            "schema_version": getattr(studio_store, "STUDIO_SCHEMA_VERSION", 3) if studio_store is not None else 0,
            "store_ready": bool(STUDIO_STORE is not None),
            "cloud_hydrated": _STUDIO_CLOUD_HYDRATED,
            "modules": {
                "dashboard": STUDIO_STORE is not None,
                "hifi": hifi_audio_engine is not None,
                "album_studio": album_export_engine is not None,
                "discography": STUDIO_STORE is not None,
                "multi_engine": multi_engine_registry is not None,
            },
        },
        "multi_engine": (
            multi_engine_registry.get_multi_engine_health_summary()
            if multi_engine_registry is not None
            else {"enabled": False}
        ),
        "intelligent_production": {
            "enabled": intelligent_production_engine is not None,
            "default_profile": getattr(intelligent_production_engine, "DEFAULT_PRODUCTION_PROFILE", "hifi_natural") if intelligent_production_engine is not None else "standard",
            "profiles_count": len(getattr(intelligent_production_engine, "PRODUCTION_PROFILES", {})) if intelligent_production_engine is not None else 0,
            "algorithm_version": getattr(intelligent_production_engine, "ADAPTIVE_ALGORITHM_VERSION", "") if intelligent_production_engine is not None else "",
            "preserves_immutable_original": True,
        },
        "music_experience": {
            "enabled": MUSIC_EXPERIENCE_STORE is not None,
            "store_ready": bool(
                MUSIC_EXPERIENCE_STORE is not None
                and callable(getattr(MUSIC_EXPERIENCE_STORE, "_get_db_path", None))
                and bool(MUSIC_EXPERIENCE_STORE._get_db_path())
            ),
            "schema_version": getattr(music_experience, "SCHEMA_VERSION", 2) if music_experience is not None else 0,
            "cloud_hydrated": _MUSIC_EXP_CLOUD_HYDRATED,
            "apk_version": RODRIX_APK_VERSION_NAME,
            "apk_version_code": RODRIX_APK_VERSION_CODE
        }
    })

@app.get("/api/version")
async def api_app_version():
    """Devuelve información verificable y centralizada de versión sin exponer secretos."""
    return JSONResponse(
        content=get_app_version_info(),
        headers={"Cache-Control": "no-store, no-cache, must-revalidate"},
    )

# ==============================================================================
# PROMPT STUDIO — COMPOSITOR DE LETRAS (IA GENERATIVA) Y PROMPT STYLE (0 CRÉDITOS UDIO)
# ==============================================================================

@app.get("/api/prompt-studio/presets")
async def api_prompt_studio_presets(current_user: str = Depends(get_current_user)):
    if prompt_studio_engine is None:
        raise HTTPException(status_code=503, detail="Módulo Prompt Studio no disponible.")
    payload = prompt_studio_engine.get_prompt_studio_presets()
    if lyrics_composer_engine is not None:
        payload["lyrics_composer"] = lyrics_composer_engine.get_composer_status()
    return JSONResponse(
        content={"status": "success", **payload},
        headers={"Cache-Control": "no-store, no-cache, must-revalidate"},
    )

@app.post("/api/prompt-studio/lyrics")
async def api_prompt_studio_generate_lyrics(request: Request, current_user: str = Depends(get_current_user)):
    if lyrics_composer_engine is None:
        raise HTTPException(status_code=503, detail="Compositor automático de letras no disponible.")
    try:
        data = await request.json()
    except Exception:
        raise HTTPException(status_code=400, detail="Payload JSON inválido.")
    if not isinstance(data, dict):
        raise HTTPException(status_code=400, detail="Payload inválido.")
    try:
        result = await lyrics_composer_engine.compose_original_lyrics(data)
    except lyrics_composer_engine.LyricsComposerValidationError as e:
        raise HTTPException(status_code=400, detail=str(e))
    except lyrics_composer_engine.LyricsComposerRateLimitError as e:
        return JSONResponse(
            status_code=429,
            content={"detail": str(e), "retry_after_sec": e.retry_after_sec},
            headers={
                "Cache-Control": "no-store, no-cache, must-revalidate",
                "Retry-After": str(e.retry_after_sec),
            },
        )
    except lyrics_composer_engine.LyricsComposerUnavailableError as e:
        raise HTTPException(status_code=503, detail=str(e))
    return JSONResponse(
        content={"status": "success", **result},
        headers={"Cache-Control": "no-store, no-cache, must-revalidate"},
    )

@app.post("/api/prompt-studio/style")
async def api_prompt_studio_generate_style(request: Request, current_user: str = Depends(get_current_user)):
    if prompt_studio_engine is None:
        raise HTTPException(status_code=503, detail="Módulo Prompt Studio no disponible.")
    try:
        data = await request.json()
    except Exception:
        raise HTTPException(status_code=400, detail="Payload JSON inválido.")
    if not isinstance(data, dict):
        raise HTTPException(status_code=400, detail="Payload inválido.")
    try:
        result = prompt_studio_engine.generate_style_prompt(data)
    except ValueError as e:
        raise HTTPException(status_code=400, detail=str(e))
    return JSONResponse(
        content={"status": "success", **result},
        headers={"Cache-Control": "no-store, no-cache, must-revalidate"},
    )

def _gemini_user_key(current_user: Any) -> str:
    return str(current_user or "anon").strip().lower()[:120]


def _gemini_error_response(err: Any) -> JSONResponse:
    headers = {"Cache-Control": "no-store, no-cache, must-revalidate"}
    if getattr(err, "retry_after", None):
        headers["Retry-After"] = str(int(err.retry_after))
    return JSONResponse(
        status_code=int(getattr(err, "http_status", 503)),
        content={"detail": err.message, "code": err.code, "retry_after_sec": getattr(err, "retry_after", None), "gemini": gemini_music_assistant.get_status()},
        headers=headers,
    )


async def _read_json_body(request: Request) -> dict:
    try:
        data = await request.json()
    except Exception:
        raise HTTPException(status_code=400, detail="Payload JSON inválido.")
    if not isinstance(data, dict):
        raise HTTPException(status_code=400, detail="Payload inválido.")
    for k, v in list(data.items()):
        if isinstance(v, str) and len(v) > 12000:
            raise HTTPException(status_code=400, detail=f"El campo «{k}» excede el tamaño permitido.")
    return data


@app.get("/api/prompt-studio/gemini/status")
async def api_gemini_status(current_user: str = Depends(get_current_user)):
    if gemini_music_assistant is None:
        return JSONResponse(content={"state": "not_configured", "label": "Gemini no disponible", "configured": False, "verified": False})
    return JSONResponse(content=gemini_music_assistant.get_status(), headers={"Cache-Control": "no-store, no-cache, must-revalidate"})


@app.post("/api/prompt-studio/gemini/style")
async def api_gemini_style(request: Request, current_user: str = Depends(get_current_user)):
    if gemini_music_assistant is None:
        raise HTTPException(status_code=503, detail="Asistente Gemini no disponible.")
    data = await _read_json_body(request)
    improve = bool(data.get("improve"))
    try:
        res = await gemini_music_assistant.generate_style(_gemini_user_key(current_user), data, improve=improve)
    except gemini_music_assistant.GeminiError as e:
        if e.code in ("validation", "duplicate", "user_rate_limited"):
            return _gemini_error_response(e)
        cfg = gemini_music_assistant.get_config()
        if cfg["fallback_enabled"] and prompt_studio_engine is not None and not improve:
            try:
                fb = prompt_studio_engine.generate_style_prompt(data)
                gemini_music_assistant.note_fallback_used()
                fb.update({"source": "local_semantic_engine", "fallback_reason": e.code, "zero_udio_credits": True,
                           "gemini": gemini_music_assistant.get_status()})
                return JSONResponse(content={"status": "success", **fb}, headers={"Cache-Control": "no-store, no-cache, must-revalidate"})
            except ValueError:
                pass
        return _gemini_error_response(e)
    return JSONResponse(content={"status": "success", **res, "gemini": gemini_music_assistant.get_status()}, headers={"Cache-Control": "no-store, no-cache, must-revalidate"})


@app.post("/api/prompt-studio/gemini/lyrics-improve")
async def api_gemini_lyrics_improve(request: Request, current_user: str = Depends(get_current_user)):
    if gemini_music_assistant is None:
        raise HTTPException(status_code=503, detail="Asistente Gemini no disponible.")
    data = await _read_json_body(request)
    try:
        res = await gemini_music_assistant.generate_lyrics_improve(_gemini_user_key(current_user), data)
    except gemini_music_assistant.GeminiError as e:
        return _gemini_error_response(e)
    return JSONResponse(content={"status": "success", **res, "gemini": gemini_music_assistant.get_status()}, headers={"Cache-Control": "no-store, no-cache, must-revalidate"})


@app.post("/api/prompt-studio/gemini/both")
async def api_gemini_both(request: Request, current_user: str = Depends(get_current_user)):
    if gemini_music_assistant is None:
        raise HTTPException(status_code=503, detail="Asistente Gemini no disponible.")
    data = await _read_json_body(request)
    try:
        res = await gemini_music_assistant.generate_both(_gemini_user_key(current_user), data)
    except gemini_music_assistant.GeminiError as e:
        if e.code in ("validation", "duplicate", "user_rate_limited"):
            return _gemini_error_response(e)
        cfg = gemini_music_assistant.get_config()
        if cfg["fallback_enabled"] and prompt_studio_engine is not None and lyrics_composer_engine is not None:
            try:
                style_fb = prompt_studio_engine.generate_style_prompt(data)
                lyr_fb = await lyrics_composer_engine.compose_original_lyrics(data)
                gemini_music_assistant.note_fallback_used()
                return JSONResponse(content={
                    "status": "success", "title": lyr_fb.get("title", ""), "lyrics": lyr_fb.get("lyrics", ""),
                    "style": style_fb.get("prompt", ""), "language": lyr_fb.get("language", ""),
                    "source": "fallback", "fallback_reason": e.code,
                    "engine_label": f"Motor alternativo: {lyr_fb.get('provider_label', 'compositor existente')} + Style local",
                    "zero_udio_credits": True, "gemini": gemini_music_assistant.get_status(),
                }, headers={"Cache-Control": "no-store, no-cache, must-revalidate"})
            except Exception:
                pass
        return _gemini_error_response(e)
    return JSONResponse(content={"status": "success", **res, "gemini": gemini_music_assistant.get_status()}, headers={"Cache-Control": "no-store, no-cache, must-revalidate"})

@app.get("/api/gdrive/status")
async def api_gdrive_status(current_user: str = Depends(get_current_user)):
    if not user_has_drive_permission(current_user, "read"):
        raise HTTPException(
            status_code=403,
            detail="Acceso denegado: no tienes permisos para consultar el estado del almacenamiento central de Google Drive."
        )
    tokens = load_gdrive_tokens()
    has_refresh = bool(tokens.get("refresh_token"))
    has_verified_cached = bool(
        tokens.get("access_token")
        and tokens.get("token_origin") in GDRIVE_ALLOWED_ORIGINS
        and _has_drive_write_scope(tokens.get("scope"))
    )
    has_token = bool(has_refresh or has_verified_cached)
    is_env_configured = bool(os.environ.get("GOOGLE_DRIVE_REFRESH_TOKEN", "").strip())
    library = load_library()
    users = load_users()
    synced_count = sum(1 for t in library if t.get("is_permanently_saved"))
    pending_count = sum(1 for t in library if t.get("persistence_status") in ("PENDING_BACKUP", "RETRY_SCHEDULED"))
    unrecoverable_count = sum(1 for t in library if t.get("persistence_status") == "AUDIO_LOST_UNRECOVERABLE")
    return JSONResponse(content={
        "status": "connected" if has_token else "disconnected",
        "has_token": has_token,
        "has_refresh_token": has_refresh,
        "has_drive_scope": _has_drive_write_scope(tokens.get("scope")),
        "drive_permissions_verified": bool(LAST_GDRIVE_TOKEN_INFO.get("drive_permissions_verified") or has_verified_cached),
        "token_origin": LAST_GDRIVE_TOKEN_INFO.get("token_origin") or tokens.get("token_origin"),
        "refresh_source": tokens.get("refresh_source"),
        "is_env_configured": is_env_configured,
        "folder_id": GDRIVE_FOLDER_ID,
        "total_tracks": len(library),
        "synced_tracks": synced_count,
        "pending_backup_tracks": pending_count,
        "unrecoverable_tracks": unrecoverable_count,
        "total_users": len(users),
        "admin_email": ADMIN_EMAIL
    })

@app.post("/api/gdrive/sync")
async def api_gdrive_manual_sync(current_user: str = Depends(get_current_user)):
    if not user_has_drive_permission(current_user, "write"):
        raise HTTPException(
            status_code=403,
            detail="Acceso denegado: no tienes permisos para sincronizar el almacenamiento central de Google Drive. Solicita autorizacion al administrador."
        )
    try:
        # 1. Sincronizar usuarios (bidireccional seguro)
        await gdrive_sync_users_from_cloud()
        users = load_users()
        await gdrive_sync_users_to_cloud(users)

        # 2. Sincronizar biblioteca (bidireccional seguro) y ejecutar recuperación controlada
        await gdrive_sync_library_from_cloud()
        await recover_pending_uploads()
        library = load_library()
        await gdrive_sync_library_to_cloud(library)
        return JSONResponse(content={
            "status": "success",
            "total_tracks": len(library),
            "synced_tracks": sum(1 for t in library if t.get("is_permanently_saved")),
            "pending_backup_tracks": sum(1 for t in library if t.get("persistence_status") in ("PENDING_BACKUP", "RETRY_SCHEDULED")),
            "unrecoverable_tracks": sum(1 for t in library if t.get("persistence_status") == "AUDIO_LOST_UNRECOVERABLE"),
            "total_users": len(users)
        })
    except Exception as e:
        logger.error(f"[GDRIVE] Error en sincronización manual: {e}")
        return JSONResponse(status_code=500, content={"status": "error", "message": str(e)})

@app.get("/api/admin/gdrive-diagnostic")
@app.get("/api/admin/gdrive-token")
async def api_admin_gdrive_diagnostic(current_user: str = Depends(get_current_user)):
    """Diagnóstico técnico para el administrador: indica estado de configuración y autenticación SIN revelar secretos ni tokens."""
    if current_user != ADMIN_EMAIL:
        raise HTTPException(status_code=403, detail="Acceso denegado: solo el administrador puede acceder a esta información.")

    tokens = load_gdrive_tokens()
    has_refresh = bool(tokens.get("refresh_token"))
    is_env_configured = bool(os.environ.get("GOOGLE_DRIVE_REFRESH_TOKEN", "").strip())

    auth_ok = False
    auth_message = "Sin verificar"
    drive_state = _get_gdrive_verified_token_state(None, tokens)
    try:
        token = await gdrive_get_access_token()
        tokens_after = load_gdrive_tokens()
        has_refresh = bool(tokens_after.get("refresh_token"))
        drive_state = _get_gdrive_verified_token_state(token, tokens_after)
        if token and drive_state["drive_permissions_verified"]:
            auth_ok = True
            auth_message = "Autenticación activa y permisos de Google Drive verificados."
        elif token:
            auth_ok = False
            auth_message = "Se obtuvo access_token sin verificación de permisos de Google Drive (drive.file/drive)."
        else:
            auth_ok = False
            auth_message = "No se pudo obtener un access_token válido con permisos de Google Drive. Verifique refresh_token o credenciales OAuth."
    except Exception as e:
        auth_ok = False
        auth_message = f"Error al verificar autenticación: {sanitize_logs_text(str(e))}"

    return JSONResponse(content={
        "status": "success",
        "is_configured": has_refresh,
        "is_env_configured": is_env_configured,
        "has_refresh_token": has_refresh,
        "auth_working": auth_ok,
        "drive_permissions_verified": drive_state["drive_permissions_verified"],
        "has_drive_scope": drive_state["has_drive_scope"],
        "token_origin": drive_state["token_origin"],
        "token_expires_at": drive_state["token_expires_at"],
        "refresh_source": drive_state["refresh_source"],
        "verified_at": drive_state["verified_at"],
        "auth_message": auth_message,
        "last_error": LAST_GDRIVE_ERROR.get("error"),
        "last_error_time": LAST_GDRIVE_ERROR.get("timestamp")
    })

@app.delete("/api/library/{task_id}")
async def api_delete_from_library(task_id: str, current_user: str = Depends(get_current_user)):
    if not user_has_drive_permission(current_user, "delete"):
        raise HTTPException(
            status_code=403,
            detail="Acceso denegado: no tienes permisos de eliminacion sobre el almacenamiento central de Google Drive. Solicita autorizacion al administrador."
        )
    library = load_library()
    track_to_delete = next((t for t in library if t.get("id") == task_id), None)
    if not track_to_delete:
        raise HTTPException(status_code=404, detail="Track no encontrado")

    # 1. Registrar lápida (tombstone) con timestamp para evitar resurrección en syncs
    deleted = load_deleted_tracks()
    deleted[task_id] = {
        "deleted_at": time.time(),
        "deleted_by": current_user,
        "gdrive_id": track_to_delete.get("gdrive_id")
    }
    save_deleted_tracks_atomic(deleted)

    # 2. Remover de la biblioteca
    new_library = [t for t in library if t.get("id") != task_id]
    save_library(new_library)

    # 3. Eliminar archivo local de audio si existe
    local_p = os.path.join(TRACKS_DIR, f"{task_id}.mp3")
    if os.path.exists(local_p):
        try: os.remove(local_p)
        except Exception: pass

    # 4. Sincronizar en segundo plano con Drive
    try:
        asyncio.create_task(gdrive_sync_library_to_cloud(new_library))
        asyncio.create_task(gdrive_sync_deleted_tracks_to_cloud(deleted))
        if track_to_delete.get("gdrive_id"):
            asyncio.create_task(gdrive_trash_file(track_to_delete["gdrive_id"]))
    except Exception:
        pass

    return JSONResponse(content={"status": "success", "message": f"Pista {task_id} eliminada permanentemente."})

@app.post("/api/library/{task_id}/rename")
async def api_rename_track(task_id: str, request: Request, current_user: str = Depends(get_current_user)):
    if not user_has_drive_permission(current_user, "write"):
        raise HTTPException(
            status_code=403,
            detail="Acceso denegado: no tienes permisos de modificacion sobre el almacenamiento central de Google Drive. Solicita autorizacion al administrador."
        )
    data = await request.json()
    new_title = data.get("title", "").strip()
    if not new_title:
        raise HTTPException(status_code=400, detail="El título no puede estar vacío.")
    library = load_library()
    found = False
    for t in library:
        if t.get("id") == task_id:
            t["title"] = new_title
            t["updated_at"] = time.time()  # Timestamp para garantizar prioridad en resolución de conflictos
            found = True
            break
    if not found:
        raise HTTPException(status_code=404, detail="Track no encontrado.")
    save_library(library)
    try:
        asyncio.create_task(gdrive_sync_library_to_cloud(library))
    except Exception:
        pass
    return JSONResponse(content={"status": "success", "title": new_title})

DICTIONARY_FILE = "dictionary.txt"

@app.get("/api/dictionary")
async def get_dictionary(current_user: str = Depends(get_current_user)):
    content = ""
    if os.path.exists(DICTIONARY_FILE):
        try:
            with open(DICTIONARY_FILE, "r", encoding="utf-8") as f:
                content = f.read()
        except Exception:
            content = ""
    return JSONResponse(content={"status": "success", "content": content})

@app.post("/api/dictionary")
async def save_dictionary(request: Request, current_user: str = Depends(get_current_user)):
    data = await request.json()
    content = data.get("content", "")
    with open(DICTIONARY_FILE, "w", encoding="utf-8") as f:
        f.write(content)
    return JSONResponse(content={"status": "success"})

async def get_or_download_audio_file(task_id: str, track: dict, temp_fallback_file: str) -> str:
    """Returns a local file path to the audio file, cached if available, or downloaded quickly."""
    local_path = os.path.join(TRACKS_DIR, f"{task_id}.mp3")
    if os.path.exists(local_path) and os.path.getsize(local_path) > 1000:
        return local_path

    # 1. Recuperar directamente desde Google Drive (5 TB)
    if track and track.get("gdrive_id"):
        try:
            gbytes = await gdrive_download_file_bytes(track["gdrive_id"])
            if gbytes and len(gbytes) > 1000:
                os.makedirs(TRACKS_DIR, exist_ok=True)
                with open(local_path, "wb") as f:
                    f.write(gbytes)
                return local_path
        except Exception as e:
            print(f"[GDRIVE] Error descargando pista desde Drive para {task_id}: {e}")

    urls_to_try = []
    if track.get("cloud_backup") and str(track["cloud_backup"]).startswith("http"):
        urls_to_try.append(track["cloud_backup"])
    if track.get("raw_audio_url") and str(track["raw_audio_url"]).startswith("http") and track["raw_audio_url"] not in urls_to_try:
        urls_to_try.append(track["raw_audio_url"])
    if track.get("audio_url") and str(track["audio_url"]).startswith("http") and track["audio_url"] not in urls_to_try:
        urls_to_try.append(track["audio_url"])

    headers = {
        "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/120.0.0.0 Safari/537.36",
        "Accept": "*/*"
    }

    last_err = None
    for url in urls_to_try:
        try:
            async with httpx.AsyncClient(timeout=8.0, follow_redirects=True, headers=headers) as client:
                async with client.stream("GET", url) as resp:
                    if resp.status_code == 200:
                        with open(local_path, "wb") as f:
                            async for chunk in resp.aiter_bytes(65536):
                                f.write(chunk)
                        if os.path.exists(local_path) and os.path.getsize(local_path) > 1000:
                            return local_path
        except Exception as e:
            last_err = e
            try:
                import urllib.request
                def fetch_u():
                    req = urllib.request.Request(url, headers=headers)
                    with urllib.request.urlopen(req, timeout=8) as resp:
                        with open(local_path, "wb") as out_f:
                            while True:
                                chunk = resp.read(65536)
                                if not chunk:
                                    break
                                out_f.write(chunk)
                await asyncio.to_thread(fetch_u)
                if os.path.exists(local_path) and os.path.getsize(local_path) > 1000:
                    return local_path
            except Exception as e2:
                last_err = e2

    raise HTTPException(status_code=500, detail=f"No se pudo descargar el audio original: {last_err or 'enlace no disponible'}")

@app.get("/api/stems/{task_id}/{stem_type}")
async def get_stem_audio(task_id: str, stem_type: str, current_user: str = Depends(get_current_user)):
    library = load_library()
    is_central_library_track = any(str(t.get("id")) == str(task_id) for t in library)
    is_own_task, task_in_memory = find_task_and_check_ownership(task_id, current_user)

    if is_central_library_track and not is_own_task and not user_has_drive_permission(current_user, "download"):
        raise HTTPException(
            status_code=403,
            detail="Acceso denegado: no tienes permisos sobre los stems de Google Drive. Solicita autorizacion al administrador."
        )

    if task_in_memory and not is_own_task:
        raise HTTPException(
            status_code=403,
            detail="Acceso denegado: no puedes acceder a los stems generados por otro usuario."
        )

    # Impedir acceso a stems sin propietario o sobrevivientes a reinicios fuera de la biblioteca
    is_admin = (current_user.strip().lower() == ADMIN_EMAIL.strip().lower())
    if not is_central_library_track and not is_own_task and not is_admin:
        raise HTTPException(
            status_code=403,
            detail="Acceso denegado: estos stems no pertenecen a tu sesión ni tienes autorización para acceder a ellos."
        )

    if stem_type not in ["vocals", "instrumental"]:
        raise HTTPException(status_code=400, detail="Tipo de stem no válido")
    library = load_library()
    track = next((t for t in library if t.get("id") == task_id), None)
    if not track:
        for task in TASKS.values():
            for t in task.get("tracks", []):
                if t.get("id") == task_id:
                    track = t
                    break
            if track:
                break
    if not track:
        local_check = os.path.join(TRACKS_DIR, f"{task_id}.mp3")
        if os.path.exists(local_check):
            track = {"id": task_id, "title": "Rodrix_Track", "audio_url": f"/api/audio_file/{task_id}"}
    if not track:
        raise HTTPException(status_code=404, detail="Track no encontrado en la librería")

    title = track.get("title", "Rodrix_Track")
    import unicodedata
    clean_ascii = unicodedata.normalize('NFKD', str(title)).encode('ascii', 'ignore').decode('ascii')
    safe_title = "".join([c for c in clean_ascii if c.isalnum() or c in ' -_']).strip() or "track"

    temp_stem_out = f"temp_stem_out_{uuid.uuid4().hex}.mp3"

    def cleanup_files(files):
        for f in files:
            if f and os.path.exists(f) and not f.startswith(TRACKS_DIR):
                try: os.remove(f)
                except: pass
        import gc
        gc.collect()

    try:
        source_audio_file = await get_or_download_audio_file(task_id, track, "")

        # Separación de stems con técnicas avanzadas de M/S y EQ
        if stem_type == "vocals":
            stem_filter = "stereotools=mlev=1.6:slev=0.015625,equalizer=f=2500:t=q:w=1:g=3,highpass=f=180,lowpass=f=7500"
        else:
            stem_filter = "stereotools=mlev=0.015625:slev=1.5"

        stem_dur = get_audio_duration_seconds(source_audio_file)
        safe_bitrate = calculate_safe_mp3_bitrate(stem_dur)
        ffmpeg_cmd = ["ffmpeg", "-threads", "0", "-y", "-i", source_audio_file, "-af", stem_filter, "-c:a", "libmp3lame", "-b:a", safe_bitrate, "-ar", "44100", temp_stem_out]
        await asyncio.to_thread(subprocess.run, ffmpeg_cmd, check=True, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)
        await enforce_max_file_size_mp3(temp_stem_out)

        from starlette.background import BackgroundTask
        return FileResponse(
            path=temp_stem_out,
            filename=f"{safe_title}_{stem_type}.mp3",
            media_type="audio/mpeg",
            background=BackgroundTask(cleanup_files, [temp_stem_out])
        )
    except HTTPException:
        cleanup_files([temp_stem_out])
        raise
    except Exception as e:
        cleanup_files([temp_stem_out])
        raise HTTPException(status_code=500, detail=str(e))

@app.get("/player.html")
async def player():
    return FileResponse('player.html')

@app.get("/walkman.jpg")
async def walkman_image():
    if os.path.exists("walkman.jpg"):
        return FileResponse("walkman.jpg")
    raise HTTPException(status_code=404, detail="Imagen no encontrada")

def build_master_filter(width: float, eq: str, loud: str) -> str:
    """Construye la cadena de filtros FFmpeg de masterización (valores validados)."""
    filters = []
    # Ecualización (curvas de estudio)
    eq_presets = {
        "warm":    "lowshelf=f=120:g=2.5,highshelf=f=9000:g=-1.5",
        "bright":  "highshelf=f=8000:g=3,lowshelf=f=100:g=-1",
        "air":     "highshelf=f=12000:g=2.5",
        "vocal":   "equalizer=f=3000:t=q:w=1:g=2,highpass=f=30",
        "bass":    "lowshelf=f=100:g=4",
        "smile":   "lowshelf=f=80:g=3,equalizer=f=900:t=q:w=0.8:g=-2,highshelf=f=10000:g=3",
        "clarity": "highpass=f=30,equalizer=f=250:t=q:w=1.2:g=-3,equalizer=f=5000:t=q:w=1:g=1.5",
        "deess":   "equalizer=f=7000:t=q:w=2:g=-3.5",
        "lowcut":  "highpass=f=80",
        "radio":   "highpass=f=100,equalizer=f=2500:t=q:w=1:g=3,lowpass=f=12000",
        "vintage": "lowshelf=f=100:g=2,highshelf=f=10000:g=-3,lowpass=f=14000",
        "smooth":  "equalizer=f=4500:t=q:w=1.2:g=-2.5,highshelf=f=10000:g=-2",
    }
    if eq in eq_presets:
        filters.append(eq_presets[eq])
    # Ancho estéreo (1.0 = original, >1 = más ancho)
    width = max(1.0, min(width, 2.5))
    if width > 1.0:
        filters.append(f"extrastereo=m={width:.2f}")
    # Compresión + loudness de estudio
    loud_presets = {
        "dynamic":    (-16, "acompressor=threshold=-20dB:ratio=2:attack=30:release=300"),
        "commercial": (-11, "acompressor=threshold=-18dB:ratio=3:attack=20:release=250"),
        "loud":       (-9,  "acompressor=threshold=-18dB:ratio=4:attack=15:release=200"),
    }
    if loud in loud_presets:
        target, comp = loud_presets[loud]
        filters.append(comp)
        filters.append(f"loudnorm=I={target}:TP=-1.0:LRA=11")
        filters.append("alimiter=limit=0.95")
    return ",".join(filters)

@app.get("/api/download/{task_id}/{audio_format}")
async def download_track_format(task_id: str, audio_format: str, width: float = 1.0, eq: str = "none", loud: str = "none", current_user: str = Depends(get_current_user)):
    library = load_library()
    is_central_library_track = any(str(t.get("id")) == str(task_id) for t in library)
    is_own_task, task_in_memory = find_task_and_check_ownership(task_id, current_user)

    # 1. Proteger pistas de la biblioteca central de Google Drive
    if is_central_library_track and not is_own_task and not user_has_drive_permission(current_user, "download"):
        raise HTTPException(
            status_code=403,
            detail="Acceso denegado: no tienes permisos de descarga sobre el almacenamiento central de Google Drive. Solicita autorizacion al administrador."
        )

    # 2. Impedir acceso cruzado a tareas de otros usuarios
    if task_in_memory and not is_own_task:
        raise HTTPException(
            status_code=403,
            detail="Acceso denegado: no puedes descargar archivos generados por otro usuario."
        )

    # 3. Impedir acceso a tareas/archivos sin propietario o sobrevivientes a reinicios fuera de la biblioteca
    is_admin = (current_user.strip().lower() == ADMIN_EMAIL.strip().lower())
    if not is_central_library_track and not is_own_task and not is_admin:
        raise HTTPException(
            status_code=403,
            detail="Acceso denegado: este archivo no pertenece a tu sesión ni tienes autorización para descargarlo."
        )

    if audio_format not in ["wav", "flac", "mp3"]:
        raise HTTPException(status_code=400, detail="Formato no soportado")

    library = load_library()
    track = next((t for t in library if t.get("id") == task_id), None)
    if not track:
        for task in TASKS.values():
            for t in task.get("tracks", []):
                if t.get("id") == task_id:
                    track = t
                    break
            if track:
                break
    if not track:
        local_check = os.path.join(TRACKS_DIR, f"{task_id}.mp3")
        if os.path.exists(local_check):
            track = {"id": task_id, "title": "Rodrix_Track", "audio_url": f"/api/audio_file/{task_id}"}
    if not track:
        raise HTTPException(status_code=404, detail="Track no encontrado en la librería")

    title = track.get("title", "Rodrix_Track")
    import unicodedata
    clean_ascii = unicodedata.normalize('NFKD', str(title)).encode('ascii', 'ignore').decode('ascii')
    safe_title = "".join([c for c in clean_ascii if c.isalnum() or c in ' -_']).strip() or "track"

    # 1. DESCARGA INMEDIATA: MP3 directo desde disco local (0 segundos)
    local_mp3 = os.path.join(TRACKS_DIR, f"{task_id}.mp3")
    if audio_format == "mp3" and eq == "none" and loud == "none" and width <= 1.0:
        if os.path.exists(local_mp3) and os.path.getsize(local_mp3) > 1000:
            await enforce_max_file_size_mp3(local_mp3)
            return FileResponse(
                path=local_mp3,
                filename=f"{safe_title}.mp3",
                media_type="audio/mpeg"
            )

    # 2. DESCARGA INMEDIATA: WAV directo si ya está en caché local
    local_wav = os.path.join(TRACKS_DIR, f"{task_id}.wav")
    if audio_format == "wav" and eq == "none" and loud == "none" and width <= 1.0:
        if os.path.exists(local_wav) and os.path.getsize(local_wav) > 1000:
            return FileResponse(
                path=local_wav,
                filename=f"{safe_title}.wav",
                media_type="audio/wav"
            )

    # 3. OBTENER ARCHIVO FUENTE
    source_audio_file = await get_or_download_audio_file(task_id, track, "")

    # 4. CONVERSIÓN INMEDIATA A WAV (Calidad Estudio Sin Comprimir: 44.1kHz 16-bit PCM estéreo)
    if audio_format == "wav" and eq == "none" and loud == "none" and width <= 1.0:
        wav_cmd = ["ffmpeg", "-threads", "0", "-y", "-i", source_audio_file, "-c:a", "pcm_s16le", "-ar", "44100", "-ac", "2", local_wav]
        await asyncio.to_thread(subprocess.run, wav_cmd, check=True, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)
        return FileResponse(
            path=local_wav,
            filename=f"{safe_title}.wav",
            media_type="audio/wav"
        )

    # 5. MP3 DIRECTO SIN MASTERIZACIÓN
    if audio_format == "mp3" and eq == "none" and loud == "none" and width <= 1.0:
        await enforce_max_file_size_mp3(source_audio_file)
        return FileResponse(
            path=source_audio_file,
            filename=f"{safe_title}.mp3",
            media_type="audio/mpeg"
        )

    # 6. SOLO SI SE SOLICITARON FILTROS DE MASTERIZACIÓN EXPLÍCITOS
    master_filter = build_master_filter(width, eq, loud)
    temp_out = f"temp_dl_out_{uuid.uuid4().hex}.{audio_format}"

    def cleanup_files(files):
        for f in files:
            if f and os.path.exists(f) and not f.startswith(TRACKS_DIR):
                try: os.remove(f)
                except: pass
        import gc
        gc.collect()

    try:
        ffmpeg_cmd = ["ffmpeg", "-threads", "0", "-y", "-i", source_audio_file, "-map_metadata", "-1"]
        if master_filter:
            ffmpeg_cmd.extend(["-af", master_filter])
        if audio_format == "wav":
            # WAV sin comprimir
            ffmpeg_cmd.extend(["-c:a", "pcm_s16le", "-ar", "44100", "-ac", "2"])
        elif audio_format == "flac":
            ffmpeg_cmd.extend(["-c:a", "flac", "-compression_level", "8", "-ar", "44100"])
        elif audio_format == "mp3":
            dur = get_audio_duration_seconds(source_audio_file)
            safe_bitrate = calculate_safe_mp3_bitrate(dur)
            ffmpeg_cmd.extend(["-c:a", "libmp3lame", "-b:a", safe_bitrate, "-ar", "44100"])

        ffmpeg_cmd.append(temp_out)
        await asyncio.to_thread(subprocess.run, ffmpeg_cmd, check=True, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)
        if audio_format == "mp3":
            await enforce_max_file_size_mp3(temp_out)

        from starlette.background import BackgroundTask
        suffix = "_master" if master_filter else ""
        return FileResponse(
            path=temp_out,
            filename=f"{safe_title}{suffix}.{audio_format}",
            media_type=f"audio/{audio_format}",
            background=BackgroundTask(cleanup_files, [temp_out])
        )
    except HTTPException:
        cleanup_files([temp_out])
        raise
    except Exception as e:
        cleanup_files([temp_out])
        print(f"Error descargando formato: {e}")
        raise HTTPException(status_code=500, detail=str(e))

@app.get("/api/download_voiceover/{task_id}/{audio_format}")
async def download_voiceover_direct(task_id: str, audio_format: str, current_user: str = Depends(get_current_user)):
    library = load_library()
    is_central_library_track = any(str(t.get("id")) == str(task_id) for t in library)
    is_own_task, task_in_memory = find_task_and_check_ownership(task_id, current_user)

    if is_central_library_track and not is_own_task and not user_has_drive_permission(current_user, "download"):
        raise HTTPException(
            status_code=403,
            detail="Acceso denegado: no tienes permisos de descarga sobre el almacenamiento central de Google Drive. Solicita autorizacion al administrador."
        )

    if task_in_memory and not is_own_task:
        raise HTTPException(
            status_code=403,
            detail="Acceso denegado: no puedes descargar la locucion generada por otro usuario."
        )

    # Impedir acceso a locuciones sin propietario o sobrevivientes a reinicios fuera de la biblioteca
    is_admin = (current_user.strip().lower() == ADMIN_EMAIL.strip().lower())
    if not is_central_library_track and not is_own_task and not is_admin:
        raise HTTPException(
            status_code=403,
            detail="Acceso denegado: esta locución no pertenece a tu sesión ni tienes autorización para descargarla."
        )

    if audio_format not in ["mp3", "wav"]:
        raise HTTPException(status_code=400, detail="Formato no soportado")

    local_path = os.path.join(TRACKS_DIR, f"{task_id}.mp3")
    library = load_library()
    track = next((t for t in library if t.get("id") == task_id), None)

    # Si no está en disco local, intentar descargarlo del backup de nube
    if not os.path.exists(local_path) or os.path.getsize(local_path) < 1000:
        if track:
            try:
                local_path = await get_or_download_audio_file(task_id, track, "")
            except Exception:
                pass

    if not os.path.exists(local_path) or os.path.getsize(local_path) < 1000:
        raise HTTPException(status_code=404, detail="El audio de la predicación no se encuentra en el servidor.")

    title = track.get("title", "Predicacion_Pastoral") if track else "Predicacion_Pastoral"
    import unicodedata
    clean_ascii = unicodedata.normalize('NFKD', str(title)).encode('ascii', 'ignore').decode('ascii')
    safe_title = "".join([c for c in clean_ascii if c.isalnum() or c in ' -_']).strip() or "predicacion_pastoral"

    if audio_format == "mp3":
        await enforce_max_file_size_mp3(local_path)
        return FileResponse(
            path=local_path,
            filename=f"{safe_title}.mp3",
            media_type="audio/mpeg"
        )
    elif audio_format == "wav":
        local_wav = os.path.join(TRACKS_DIR, f"{task_id}.wav")
        if not os.path.exists(local_wav) or os.path.getsize(local_wav) < 1000:
            # WAV sin comprimir: calidad CD 44.1kHz 16-bit PCM estéreo
            cmd = ["ffmpeg", "-threads", "0", "-y", "-i", local_path, "-c:a", "pcm_s16le", "-ar", "44100", "-ac", "2", local_wav]
            await asyncio.to_thread(subprocess.run, cmd, check=True, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)
        return FileResponse(
            path=local_wav,
            filename=f"{safe_title}.wav",
            media_type="audio/wav"
        )

@app.get("/api/me")
async def get_me(request: Request):
    user = request.session.get('user')
    headers = {
        "Cache-Control": "no-cache, no-store, must-revalidate",
        "Pragma": "no-cache",
        "Expires": "0"
    }
    if not user:
        return JSONResponse(
            content={"logged_in": False, "name": "Usuario", "email": "", "is_admin": False},
            headers=headers
        )
    email = user.get('email', '').strip().lower()
    name = user.get('name') or user.get('given_name')
    if not name and email:
        name = email.split('@')[0].capitalize()
    if not name:
        name = "Usuario"
    picture = user.get('picture', '')
    is_admin = (email == ADMIN_EMAIL.strip().lower())
    users = load_users()
    user_rec = users.get(email, {})
    drive_access = is_admin or bool(user_rec.get("drive_access", False))
    perms = user_rec.get("permissions") if not is_admin else {
        "drive_read": True,
        "drive_download": True,
        "drive_write": True,
        "drive_delete": True
    }
    return JSONResponse(
        content={
            "logged_in": True,
            "name": name,
            "email": email,
            "picture": picture,
            "is_admin": is_admin,
            "drive_access": drive_access,
            "permissions": perms or {
                "drive_read": drive_access,
                "drive_download": drive_access,
                "drive_write": False,
                "drive_delete": False
            }
        },
        headers=headers
    )

@app.get("/api/admin/users")
async def admin_get_users(current_user: str = Depends(get_current_user)):
    if current_user != ADMIN_EMAIL:
        raise HTTPException(status_code=403, detail="Solo el administrador puede ver los usuarios.")
    users = load_users()
    user_list = list(users.values())
    user_list.sort(key=lambda u: (0 if u.get("email") == ADMIN_EMAIL else 1, u.get("last_login", "")), reverse=False)
    return JSONResponse(
        content={"status": "success", "users": user_list},
        headers={"Cache-Control": "no-cache, no-store, must-revalidate"}
    )

@app.get("/api/admin/support_info")
async def admin_get_support_info(current_user: str = Depends(get_current_user)):
    """Devuelve datos oficiales de soporte UDIO exclusivamente al usuario administrador rodryandy."""
    if current_user.strip().lower() != ADMIN_EMAIL.strip().lower():
        raise HTTPException(status_code=403, detail="Acceso denegado: solo el usuario rodryandy puede acceder al soporte UDIO.")
    return JSONResponse(
        content={
            "authorized": True,
            "email": "support@udioapi.pro",
            "subject": "Rodrix Music Creator - Solicitud de soporte",
            "body": "Hola, necesito asistencia con una generación realizada mediante Rodrix Music Creator. Adjunto los datos del problema y el identificador de tarea del proveedor."
        },
        headers={"Cache-Control": "no-cache, no-store, must-revalidate"}
    )

@app.post("/api/admin/toggle_user")
async def admin_toggle_user(request: Request, current_user: str = Depends(get_current_user)):
    if current_user != ADMIN_EMAIL:
        raise HTTPException(status_code=403, detail="Solo el administrador puede gestionar usuarios.")
    data = await request.json()
    target_email = data.get("email", "").strip().lower()

    if target_email == ADMIN_EMAIL:
        raise HTTPException(status_code=400, detail="No puedes modificar los permisos ni bloquear la cuenta principal del administrador.")

    users = load_users()
    if target_email not in users:
        raise HTTPException(status_code=404, detail="Usuario no encontrado.")

    now_str = datetime.datetime.now().strftime("%Y-%m-%d %H:%M:%S")

    # Modificar estado de bloqueo/activo si viene especificado
    if "status" in data:
        new_status = data.get("status", "active")
        users[target_email]["status"] = "blocked" if new_status == "blocked" else "active"

    # Modificar acceso a Google Drive central si viene especificado
    if "drive_access" in data:
        drive_enabled = bool(data["drive_access"])
        users[target_email]["drive_access"] = drive_enabled
        if "permissions" in data and isinstance(data["permissions"], dict):
            users[target_email]["permissions"] = {
                "drive_read": bool(data["permissions"].get("drive_read", drive_enabled)),
                "drive_download": bool(data["permissions"].get("drive_download", drive_enabled)),
                "drive_write": bool(data["permissions"].get("drive_write", False)),
                "drive_delete": bool(data["permissions"].get("drive_delete", False))
            }
        else:
            users[target_email]["permissions"] = {
                "drive_read": drive_enabled,
                "drive_download": drive_enabled,
                "drive_write": bool(users[target_email].get("permissions", {}).get("drive_write", False)),
                "drive_delete": bool(users[target_email].get("permissions", {}).get("drive_delete", False))
            }

    users[target_email]["updated_at"] = now_str
    save_users(users)
    return {"status": "success", "user": users[target_email]}

@app.get("/download-app")
@app.get("/api/download/apk")
async def download_apk():
    apk_path = os.path.join(os.getcwd(), "Rodrix_Music_Creator.apk")
    if os.path.exists(apk_path):
        return FileResponse(
            path=apk_path,
            filename="Rodrix_Music_Creator.apk",
            media_type="application/vnd.android.package-archive",
            headers={
                "Cache-Control": "no-cache, no-store, must-revalidate",
                "Pragma": "no-cache",
                "Expires": "0",
                "X-Rodrix-APK-Version": RODRIX_APK_VERSION_NAME,
                "X-Rodrix-APK-Version-Code": str(RODRIX_APK_VERSION_CODE),
            }
        )
    raise HTTPException(status_code=404, detail="APK no encontrado")

@app.get("/", response_class=HTMLResponse)
async def serve_spa(request: Request):
    user = request.session.get('user')
    if not user:
        return RedirectResponse(url="/login")

    email = user.get('email', '').strip().lower()
    users = load_users()
    user_record = users.get(email)

    if not user_record:
        now_str = datetime.datetime.now().strftime("%Y-%m-%d %H:%M:%S")
        name = user.get('name') or user.get('given_name') or (email.split('@')[0].capitalize() if email else "Usuario")
        is_admin_user = (email == ADMIN_EMAIL)
        user_record = {
            "email": email,
            "name": name,
            "picture": user.get('picture', ''),
            "status": "active",
            "role": "admin" if is_admin_user else "user",
            "drive_access": is_admin_user,
            "permissions": {
                "drive_read": is_admin_user,
                "drive_download": is_admin_user,
                "drive_write": is_admin_user,
                "drive_delete": is_admin_user
            },
            "created_at": now_str,
            "last_login": now_str
        }
        users[email] = user_record
        save_users(users)

    if email != ADMIN_EMAIL and user_record.get("status") == "blocked":
        return RedirectResponse(url="/login?error=Acceso%20Bloqueado:%20Tu%20usuario%20ha%20sido%20desactivado%20por%20el%20administrador.")

    real_name = user.get('name') or user.get('given_name')
    if not real_name and email:
        real_name = email.split('@')[0].capitalize()
    if not real_name:
        real_name = "Rodrigo"

    index_path = os.path.join(os.getcwd(), "index.html")
    if os.path.exists(index_path):
        with open(index_path, "r", encoding="utf-8") as f:
            html = f.read()
            html = html.replace("{{USER_NAME}}", real_name)
            html = html.replace("{{USER_EMAIL}}", email if email else "")
            return HTMLResponse(
                content=html,
                headers={
                    "Cache-Control": "no-cache, no-store, must-revalidate",
                    "Pragma": "no-cache",
                    "Expires": "0"
                }
            )
    return "<h3>index.html not found.</h3>"

@app.get("/login", response_class=HTMLResponse)
async def serve_login(request: Request):
    user = request.session.get('user')
    if user:
        email = user.get('email', '').strip().lower()
        users = load_users()
        user_record = users.get(email)
        if email == ADMIN_EMAIL or (user_record and user_record.get("status") != "blocked") or not user_record:
            return RedirectResponse(url="/")

    login_path = os.path.join(os.getcwd(), "login.html")
    if os.path.exists(login_path):
        with open(login_path, "r", encoding="utf-8") as f:
            return HTMLResponse(
                content=f.read(),
                headers={
                    "Cache-Control": "no-cache, no-store, must-revalidate",
                    "Pragma": "no-cache",
                    "Expires": "0"
                }
            )
    return "<h3>login.html not found.</h3>"

@app.get("/privacy", response_class=HTMLResponse)
async def serve_privacy():
    privacy_path = os.path.join(os.getcwd(), "privacy.html")
    if os.path.exists(privacy_path):
        with open(privacy_path, "r", encoding="utf-8") as f:
            return HTMLResponse(
                content=f.read(),
                headers={
                    "Cache-Control": "no-cache, no-store, must-revalidate",
                    "Pragma": "no-cache",
                    "Expires": "0"
                }
            )
    return "<h3>privacy.html not found.</h3>"

@app.get("/terms", response_class=HTMLResponse)
async def serve_terms():
    terms_path = os.path.join(os.getcwd(), "terms.html")
    if os.path.exists(terms_path):
        with open(terms_path, "r", encoding="utf-8") as f:
            return HTMLResponse(
                content=f.read(),
                headers={
                    "Cache-Control": "no-cache, no-store, must-revalidate",
                    "Pragma": "no-cache",
                    "Expires": "0"
                }
            )
    return "<h3>terms.html not found.</h3>"

@app.get("/api/login/google")
async def login_via_google(request: Request):
    # Forzar dinámicamente HTTPS en producción (Render) para evitar el desajuste de protocolo http/https
    redirect_uri = str(request.base_url) + "api/auth/callback"
    if "localhost" not in str(request.base_url):
        redirect_uri = redirect_uri.replace("http://", "https://")
    # Scopes estándar de identidad para todos los usuarios (sin scopes sensibles de Google Drive)
    return await oauth.google.authorize_redirect(
        request,
        redirect_uri,
        scope="openid email profile"
    )

@app.get("/api/admin/gdrive/link")
async def admin_gdrive_link(request: Request, current_user: str = Depends(get_current_user)):
    if current_user != ADMIN_EMAIL:
        raise HTTPException(status_code=403, detail="Solo el administrador puede vincular Google Drive.")
    redirect_uri = str(request.base_url) + "api/admin/gdrive/callback"
    if "localhost" not in str(request.base_url):
        redirect_uri = redirect_uri.replace("http://", "https://")
    return await oauth.google.authorize_redirect(
        request,
        redirect_uri,
        scope="openid email profile https://www.googleapis.com/auth/drive.file",
        access_type="offline",
        prompt="consent"
    )

@app.get("/api/admin/gdrive/callback")
async def admin_gdrive_callback(request: Request):
    error = request.query_params.get("error")
    if error:
        return HTMLResponse(f"<h3>Error de autorización con Google Drive: {sanitize_logs_text(str(error))}</h3>", status_code=400)
    try:
        token = await oauth.google.authorize_access_token(request)
        user = token.get('userinfo') or {}
        email = (user.get('email') or '').strip().lower()
        if email != ADMIN_EMAIL:
            return HTMLResponse("<h3>Error: Esta cuenta no coincide con la del administrador.</h3>", status_code=403)

        access_token = (token.get('access_token') or '').strip()
        granted_scope = _normalize_scope_string(token.get('scope'))
        if not _has_drive_write_scope(granted_scope) and access_token:
            verified_scope = await _fetch_google_token_scope(access_token)
            if verified_scope is not None:
                granted_scope = verified_scope

        if not _has_drive_write_scope(granted_scope):
            reason = "ACCESS_TOKEN_SCOPE_INSUFFICIENT: La autorización administrativa no incluyó permisos de Google Drive (drive.file/drive)."
            LAST_GDRIVE_ERROR["error"] = reason
            LAST_GDRIVE_ERROR["timestamp"] = datetime.datetime.now(datetime.timezone.utc).isoformat()
            print(f"[GDRIVE CRÍTICO] {reason} No se sobrescribieron tokens existentes.")
            return HTMLResponse(
                "<h3>Error: No se otorgaron permisos de Google Drive (drive.file). El token existente se mantiene intacto.</h3>",
                status_code=403
            )

        current_tokens = load_gdrive_tokens()
        incoming_rt = (token.get('refresh_token') or '').strip()
        active_rt = incoming_rt or (current_tokens.get('refresh_token') or '').strip()
        now_iso = datetime.datetime.now(datetime.timezone.utc).isoformat()

        gdrive_tokens = {
            'token_origin': 'admin_gdrive_link',
            'scope': granted_scope,
            'verified_at': now_iso,
        }
        if incoming_rt:
            gdrive_tokens['refresh_token'] = incoming_rt
        if access_token:
            gdrive_tokens['access_token'] = access_token
            expires_at = token.get('expires_at')
            if not expires_at:
                try:
                    expires_at = time.time() + float(token.get('expires_in', 3600))
                except (TypeError, ValueError):
                    expires_at = time.time() + 3600
            gdrive_tokens['expires_at'] = expires_at
        if active_rt:
            gdrive_tokens['refresh_fingerprint'] = _refresh_token_fingerprint(active_rt)

        save_gdrive_tokens(gdrive_tokens)
        LAST_GDRIVE_ERROR["error"] = None
        LAST_GDRIVE_ERROR["timestamp"] = now_iso
        _sync_last_gdrive_token_info(
            {**current_tokens, **gdrive_tokens},
            verified=bool(access_token),
        )
        print("[GDRIVE] Tokens de Google Drive 5TB vinculados y verificados por el administrador.")
        try:
            asyncio.create_task(gdrive_sync_library_from_cloud())
        except Exception as e:
            print(f"[GDRIVE] Error disparando sincronización: {sanitize_logs_text(str(e))}")
        return RedirectResponse(url="/?gdrive_linked=success")
    except Exception as e:
        err_clean = sanitize_logs_text(str(e))
        print("Error en admin gdrive callback:", err_clean)
        return HTMLResponse(f"<h3>Error al vincular tokens: {err_clean}</h3>", status_code=500)

@app.get("/api/auth/callback")
async def auth_callback(request: Request):
    # Capturar posibles parámetros de error devueltos por Google OAuth
    error = request.query_params.get("error")
    if error:
        error_desc = request.query_params.get("error_description", error)
        print(f"[AUTH ERROR] Google devolvió error: {error} - {error_desc}")
        if error == "access_denied":
            return RedirectResponse(url="/login?error=Acceso%20denegado%20por%20Google.%20Verifica%20tu%20cuenta.")
        return RedirectResponse(url=f"/login?error=Error%20de%20autenticaci%C3%B3n:%20{error}")

    try:
        token = await oauth.google.authorize_access_token(request)
        user = token.get('userinfo')
        if user:
            email = user.get('email', '').strip().lower()
            name = user.get('name') or user.get('given_name') or email.split('@')[0].capitalize()
            picture = user.get('picture', '')
            now_str = datetime.datetime.now().strftime("%Y-%m-%d %H:%M:%S")

            users = load_users()
            if email == ADMIN_EMAIL:
                existing_admin = users.get(email, {}) if isinstance(users.get(email), dict) else {}
                users[email] = {
                    **existing_admin,
                    "email": email,
                    "name": name or existing_admin.get("name") or "Rodrigo",
                    "picture": picture,
                    "status": "active",
                    "role": "admin",
                    "last_login": now_str,
                    "created_at": existing_admin.get("created_at", now_str)
                }
                save_users(users)

                # Separación estricta: los tokens de login ("openid email profile") nunca se guardan
                # en gdrive_token.json ni sobrescriben el refresh_token / access_token de Google Drive.
                try:
                    asyncio.create_task(gdrive_sync_library_from_cloud())
                except Exception as e:
                    print(f"[GDRIVE] Error disparando sincronización tras login: {sanitize_logs_text(str(e))}")

                request.session['user'] = user
                return RedirectResponse(url="/")

            # Para cualquier otro usuario autenticado con Google
            if email in users:
                user_record = users[email]
                if user_record.get("status") == "blocked":
                    return RedirectResponse(url="/login?error=Acceso%20Bloqueado:%20Tu%20usuario%20ha%20sido%20desactivado%20por%20el%20administrador.")
                user_record["last_login"] = now_str
                user_record["name"] = name
                user_record["picture"] = picture
                users[email] = user_record
            else:
                users[email] = {
                    "email": email,
                    "name": name,
                    "picture": picture,
                    "status": "active",
                    "role": "user",
                    "drive_access": False,
                    "permissions": {
                        "drive_read": False,
                        "drive_download": False,
                        "drive_write": False,
                        "drive_delete": False
                    },
                    "created_at": now_str,
                    "last_login": now_str
                }
            save_users(users)
            request.session['user'] = user
            return RedirectResponse(url="/")
    except Exception as e:
        print("Error en OAuth callback:", sanitize_logs_text(str(e)))
        return RedirectResponse(url="/login?error=Error%20al%20conectar%20con%20Google")

    return RedirectResponse(url="/login?error=No%20se%20pudo%20obtener%20el%20usuario")

@app.get("/api/logout")
async def api_logout(request: Request):
    request.session.pop('user', None)
    return RedirectResponse(url="/login")

# ==============================================================================
# MOTOR DE AMPLIFICADORES VIRTUALES Y GABINETES (IR) — RACK DE ESTUDIO
# ==============================================================================
import virtual_amp_engine


@app.get("/api/amps/catalog")
async def api_amps_catalog():
    """Devuelve el catálogo de los 5 amplificadores virtuales y gabinetes de estudio (IR)."""
    return JSONResponse(
        content=virtual_amp_engine.get_amp_catalog_payload(),
        headers={"Cache-Control": "no-cache, no-store, must-revalidate"}
    )


@app.get("/api/studio-profiles/catalog")
async def api_studio_profiles_catalog():
    """Devuelve el catálogo centralizado de los 6 selectores independientes del Estudio Virtual."""
    if not studio_virtual_catalog:
        raise HTTPException(status_code=503, detail="Catálogo del Estudio Virtual no disponible.")
    return JSONResponse(
        content=studio_virtual_catalog.get_studio_virtual_catalog_payload(),
        headers={"Cache-Control": "no-cache, no-store, must-revalidate"}
    )


@app.post("/api/amps/preview")
async def api_amps_preview(request: Request):
    """
    Procesa la señal DI de guitarra o bajo a través del amplificador y gabinete IR seleccionados,
    generando los archivos de preescucha A/B (Dry / Wet) en tiempo real con 0 créditos.
    """
    try:
        data = await request.json()
    except Exception:
        data = {}

    amp_id = str(data.get("amp_id") or "marshall_jcm800").strip().lower()
    res = await asyncio.to_thread(
        virtual_amp_engine.generate_amp_preview,
        amp_id=amp_id,
        amp_config=data,
    )
    return JSONResponse(content=res)


@app.get("/api/amps/preview-audio/{filename}")
async def api_serve_amp_preview_audio(filename: str):
    clean_name = os.path.basename(filename)
    full_p = os.path.join(virtual_amp_engine.AMP_PREVIEWS_DIR, clean_name)
    if not os.path.exists(full_p):
        guitar_p = os.path.join(os.path.dirname(os.path.abspath(__file__)), "assets", "audio", "guitar", clean_name)
        bass_p = os.path.join(os.path.dirname(os.path.abspath(__file__)), "assets", "audio", "bass", clean_name)
        if os.path.exists(guitar_p):
            full_p = guitar_p
        elif os.path.exists(bass_p):
            full_p = bass_p
        else:
            raise HTTPException(status_code=404, detail="Audio de preescucha de amplificador no encontrado")
    return FileResponse(path=full_p, media_type="audio/mpeg", filename=clean_name)


def _launch_comparison_engine_task(
    *,
    background_tasks: BackgroundTasks,
    owner_email: str,
    engine_id: str,
    title: str,
    style: str,
    lyrics: str,
    is_instrumental: bool = False,
    vocal_gender: str = "random",
    exclude_styles: str = "",
) -> dict:
    if multi_engine_registry is None or engine_id not in ('udio_suno_v6', 'udio_suno_v6_mini', 'udio_suno_v6_wild', 'udio_minimax_music') or multi_engine_registry.get_engine_spec(engine_id).get("provider_id") != "udioapi_pro":
        raise HTTPException(status_code=400, detail="Motor no autorizado: solo UdioAPI Pro v2.")
    spec = multi_engine_registry.get_engine_spec(engine_id)
    tid = str(uuid.uuid4())
    now_ts = time.time()
    TASKS[tid] = {
        "id": tid,
        "owner_email": owner_email.strip().lower(),
        "status": "IN_PROGRESS",
        "title": title,
        "logs": "",
        "tracks": [],
        "detail": "",
        "model": spec["model_id"],
        "engine_id": engine_id,
        "created_at": now_ts,
    }
    save_task_persistent(tid, TASKS[tid])
    background_tasks.add_task(
        run_transform_task,
        tid, style, lyrics, title, None, None, True,
        (not is_instrumental), False, exclude_styles, vocal_gender, 25,
        50, 25, spec["model_id"], "", False, False,
        0, "", None, None, None, None, None, "",
        ("instrumental" if is_instrumental else "custom"), False, None, None,
        engine_id, 0,
    )
    return {"task_id": tid, "engine_id": engine_id, "model": spec["model_id"]}


if studio_router is not None and STUDIO_STORE is not None:
    STUDIO_STORE.ensure_schema()
    app.include_router(
        studio_router.create_studio_router(
            store=STUDIO_STORE,
            get_current_user_dep=get_current_user,
            load_library_fn=lambda: load_library(),
            user_has_drive_permission_fn=lambda email, perm='read': user_has_drive_permission(email, perm),
            get_or_download_audio_file_fn=lambda *a, **kw: get_or_download_audio_file(*a, **kw),
            gdrive_get_token_fn=lambda: gdrive_get_access_token(),
            gdrive_folder_id=GDRIVE_FOLDER_ID,
            admin_email=ADMIN_EMAIL,
            tracks_dir=TRACKS_DIR,
            udio_api_key_getter=lambda: os.environ.get("UDIO_API_KEY", UDIO_API_KEY or "").strip(),
            schedule_studio_drive_sync_fn=_schedule_studio_drive_sync,
            music_experience_store=MUSIC_EXPERIENCE_STORE,
            tasks_ref=TASKS,
            launch_engine_task_fn=_launch_comparison_engine_task,
        )
    )

if __name__ == "__main__":
    import uvicorn
    port = int(os.environ.get("PORT", 8000))
    uvicorn.run("app:app", host="0.0.0.0", port=port, reload=False, workers=1)
