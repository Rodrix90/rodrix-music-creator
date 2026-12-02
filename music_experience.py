# -*- coding: utf-8 -*-
"""
RODRIX MUSIC CREATOR 4.0 — MÓDULO DE PERSISTENCIA Y LÓGICA DE RODRIX MUSIC EXPERIENCE.

Responsabilidades aisladas y modulares:
- Listas de reproducción basadas únicamente en referencias a track_id (nunca duplica audios).
- Favoritos por usuario autenticado.
- Historial de reproducción privado («Escuchadas recientemente») con prevención de duplicados por Play/Pausa.
- Memoria de reproducción eficiente (última pista, posición, cola, lista activa, shuffle, repetición, volumen)
  sin escrituras frecuentes a Google Drive en cada actualización del contador.
- Aislamiento estricto por usuario autenticado (owner_email).
- Compatibilidad no destructiva: eliminar listas o limpiar historial jamás borra pistas ni archivos de Drive.
"""

from __future__ import annotations

import copy
import datetime
import json
import os
import re
import sqlite3
import threading
import time
import uuid
from typing import Any, Callable, Dict, Iterable, List, Optional, Tuple

MUSIC_EXPERIENCE_FILE = "music_experience_state.json"
SCHEMA_VERSION = 2
MAX_PLAYLIST_NAME_LEN = 120
MAX_PLAYLISTS_PER_USER = 200
MAX_TRACKS_PER_PLAYLIST = 1000
MAX_HISTORY_ENTRIES = 100
HISTORY_DEDUP_WINDOW_SECONDS = 60.0
VALID_REPEAT_MODES = {"none", "all", "one"}
VALID_CONTEXT_TYPES = {"library", "favorites", "playlist", "history", "single", "queue"}

_STATE_LOCK = threading.RLock()


def normalize_owner_email(email: Optional[str]) -> str:
    return str(email or "").strip().lower()


def _utc_now_iso() -> str:
    return datetime.datetime.now(datetime.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def _clean_playlist_name(raw_name: Any) -> str:
    cleaned = re.sub(r"\s+", " ", str(raw_name or "")).strip()
    if len(cleaned) > MAX_PLAYLIST_NAME_LEN:
        cleaned = cleaned[:MAX_PLAYLIST_NAME_LEN].strip()
    return cleaned


def _dedupe_str_ids(ids: Iterable[Any], limit: int = MAX_TRACKS_PER_PLAYLIST) -> List[str]:
    out: List[str] = []
    seen = set()
    for raw in ids or []:
        tid = str(raw or "").strip()
        if not tid or tid in seen:
            continue
        seen.add(tid)
        out.append(tid)
        if len(out) >= limit:
            break
    return out


def default_user_experience(owner_email: str) -> Dict[str, Any]:
    return {
        "version": SCHEMA_VERSION,
        "revision": 0,
        "owner_email": normalize_owner_email(owner_email),
        "updated_at": 0.0,
        "favorites_updated_at": 0.0,
        "playlists_updated_at": 0.0,
        "history_updated_at": 0.0,
        "playback_state_updated_at": 0.0,
        "favorites": [],
        "playlists": [],
        "history": [],
        "playback_state": {
            "track_id": None,
            "position_sec": 0.0,
            "queue_ids": [],
            "active_playlist_id": None,
            "context_type": "library",
            "shuffle": False,
            "repeat_mode": "none",
            "volume": 0.9,
            "updated_at": 0.0,
        },
    }


def is_record_meaningfully_populated(rec: Optional[Dict[str, Any]]) -> bool:
    if not isinstance(rec, dict):
        return False
    if rec.get("favorites") or rec.get("playlists") or rec.get("history"):
        return True
    ps = rec.get("playback_state") if isinstance(rec.get("playback_state"), dict) else {}
    if ps.get("track_id") or ps.get("queue_ids") or float(ps.get("updated_at") or 0.0) > 0.0:
        return True
    return float(rec.get("updated_at") or 0.0) > 0.0


def _normalize_user_record(owner_email: str, raw: Optional[Dict[str, Any]]) -> Dict[str, Any]:
    email = normalize_owner_email(owner_email)
    base = default_user_experience(email)
    if not isinstance(raw, dict):
        return base

    base["version"] = SCHEMA_VERSION
    try:
        base["revision"] = max(0, int(raw.get("revision") or 0))
    except Exception:
        base["revision"] = 0
    base["updated_at"] = float(raw.get("updated_at") or 0.0)
    fallback_ts = base["updated_at"]
    base["favorites"] = _dedupe_str_ids(raw.get("favorites") or [], limit=2000)
    base["favorites_updated_at"] = float(
        raw.get("favorites_updated_at")
        if raw.get("favorites_updated_at") is not None
        else (fallback_ts if base["favorites"] else 0.0)
    )

    clean_playlists: List[Dict[str, Any]] = []
    seen_pids = set()
    for pl in (raw.get("playlists") or []):
        if not isinstance(pl, dict):
            continue
        pid = str(pl.get("id") or "").strip() or f"pl_{uuid.uuid4().hex[:12]}"
        if pid in seen_pids:
            continue
        seen_pids.add(pid)
        name = _clean_playlist_name(pl.get("name")) or "Lista sin título"
        clean_playlists.append({
            "id": pid,
            "name": name,
            "track_ids": _dedupe_str_ids(pl.get("track_ids") or [], limit=MAX_TRACKS_PER_PLAYLIST),
            "created_at": str(pl.get("created_at") or _utc_now_iso()),
            "updated_at": str(pl.get("updated_at") or _utc_now_iso()),
        })
        if len(clean_playlists) >= MAX_PLAYLISTS_PER_USER:
            break
    base["playlists"] = clean_playlists
    base["playlists_updated_at"] = float(
        raw.get("playlists_updated_at")
        if raw.get("playlists_updated_at") is not None
        else (fallback_ts if clean_playlists else 0.0)
    )

    clean_history: List[Dict[str, Any]] = []
    for item in (raw.get("history") or []):
        if not isinstance(item, dict):
            continue
        tid = str(item.get("track_id") or "").strip()
        if not tid:
            continue
        try:
            pos = max(0.0, float(item.get("position_sec") or 0.0))
        except Exception:
            pos = 0.0
        clean_history.append({
            "track_id": tid,
            "played_at": str(item.get("played_at") or _utc_now_iso()),
            "played_ts": float(item.get("played_ts") or 0.0),
            "position_sec": round(pos, 2),
        })
        if len(clean_history) >= MAX_HISTORY_ENTRIES:
            break
    base["history"] = clean_history
    base["history_updated_at"] = float(
        raw.get("history_updated_at")
        if raw.get("history_updated_at") is not None
        else (fallback_ts if clean_history else 0.0)
    )

    ps_raw = raw.get("playback_state") if isinstance(raw.get("playback_state"), dict) else {}
    repeat_mode = str(ps_raw.get("repeat_mode") or "none").strip().lower()
    if repeat_mode not in VALID_REPEAT_MODES:
        repeat_mode = "none"
    context_type = str(ps_raw.get("context_type") or "library").strip().lower()
    if context_type not in VALID_CONTEXT_TYPES:
        context_type = "library"
    try:
        pos_sec = max(0.0, float(ps_raw.get("position_sec") or 0.0))
    except Exception:
        pos_sec = 0.0
    try:
        vol = max(0.0, min(1.0, float(ps_raw.get("volume") if ps_raw.get("volume") is not None else 0.9)))
    except Exception:
        vol = 0.9

    ps_updated_at = float(ps_raw.get("updated_at") or 0.0)
    base["playback_state"] = {
        "track_id": str(ps_raw.get("track_id") or "").strip() or None,
        "position_sec": round(pos_sec, 2),
        "queue_ids": _dedupe_str_ids(ps_raw.get("queue_ids") or [], limit=MAX_TRACKS_PER_PLAYLIST),
        "active_playlist_id": str(ps_raw.get("active_playlist_id") or "").strip() or None,
        "context_type": context_type,
        "shuffle": bool(ps_raw.get("shuffle", False)),
        "repeat_mode": repeat_mode,
        "volume": round(vol, 3),
        "updated_at": ps_updated_at,
    }
    base["playback_state_updated_at"] = float(
        raw.get("playback_state_updated_at")
        if raw.get("playback_state_updated_at") is not None
        else ps_updated_at
    )
    return base


def merge_user_records(local_rec: Optional[Dict[str, Any]], cloud_rec: Optional[Dict[str, Any]], owner_email: str) -> Dict[str, Any]:
    """
    Resolución controlada de conflictos por sección (favoritos, listas, historial, memoria).
    Impide que un estado vacío tras reinicio efímero sobrescriba datos válidos en la nube,
    y preserva cambios independientes realizados desde dos dispositivos distintos.
    """
    email = normalize_owner_email(owner_email)
    loc = _normalize_user_record(email, local_rec)
    cld = _normalize_user_record(email, cloud_rec)

    if not is_record_meaningfully_populated(loc):
        return cld
    if not is_record_meaningfully_populated(cld):
        return loc

    out = default_user_experience(email)
    out["revision"] = max(loc["revision"], cld["revision"])

    # Favoritos por timestamp de sección
    if cld["favorites_updated_at"] > loc["favorites_updated_at"] or (
        cld["favorites_updated_at"] == loc["favorites_updated_at"] and len(cld["favorites"]) > len(loc["favorites"])
    ):
        out["favorites"] = copy.deepcopy(cld["favorites"])
        out["favorites_updated_at"] = cld["favorites_updated_at"]
    else:
        out["favorites"] = copy.deepcopy(loc["favorites"])
        out["favorites_updated_at"] = loc["favorites_updated_at"]

    # Listas por timestamp de sección
    if cld["playlists_updated_at"] > loc["playlists_updated_at"] or (
        cld["playlists_updated_at"] == loc["playlists_updated_at"] and len(cld["playlists"]) > len(loc["playlists"])
    ):
        out["playlists"] = copy.deepcopy(cld["playlists"])
        out["playlists_updated_at"] = cld["playlists_updated_at"]
    else:
        out["playlists"] = copy.deepcopy(loc["playlists"])
        out["playlists_updated_at"] = loc["playlists_updated_at"]

    # Historial por timestamp de sección
    if cld["history_updated_at"] > loc["history_updated_at"] or (
        cld["history_updated_at"] == loc["history_updated_at"] and len(cld["history"]) > len(loc["history"])
    ):
        out["history"] = copy.deepcopy(cld["history"])
        out["history_updated_at"] = cld["history_updated_at"]
    else:
        out["history"] = copy.deepcopy(loc["history"])
        out["history_updated_at"] = loc["history_updated_at"]

    # Memoria de reproducción por timestamp propio
    loc_ps_ts = max(float(loc["playback_state"].get("updated_at") or 0.0), loc["playback_state_updated_at"])
    cld_ps_ts = max(float(cld["playback_state"].get("updated_at") or 0.0), cld["playback_state_updated_at"])
    if cld_ps_ts > loc_ps_ts:
        out["playback_state"] = copy.deepcopy(cld["playback_state"])
        out["playback_state_updated_at"] = cld_ps_ts
    else:
        out["playback_state"] = copy.deepcopy(loc["playback_state"])
        out["playback_state_updated_at"] = loc_ps_ts

    out["updated_at"] = max(
        loc["updated_at"],
        cld["updated_at"],
        out["favorites_updated_at"],
        out["playlists_updated_at"],
        out["history_updated_at"],
        out["playback_state_updated_at"],
    )
    return out


class MusicExperienceStore:
    """Almacenamiento transaccional SQLite + respaldo atómico JSON aislado por usuario."""

    def __init__(
        self,
        db_path_getter: Callable[[], str],
        json_file_path: str = MUSIC_EXPERIENCE_FILE,
    ):
        self._get_db_path = db_path_getter
        self._json_file_path = json_file_path

    def _connect(self) -> sqlite3.Connection:
        db_path = self._get_db_path()
        os.makedirs(os.path.dirname(os.path.abspath(db_path)), exist_ok=True)
        conn = sqlite3.connect(db_path, timeout=30.0, isolation_level=None)
        conn.execute("PRAGMA busy_timeout = 30000")
        conn.execute("PRAGMA synchronous = NORMAL")
        conn.execute("""
            CREATE TABLE IF NOT EXISTS user_music_experience (
                owner_email TEXT PRIMARY KEY,
                data_json TEXT NOT NULL,
                updated_at REAL NOT NULL
            )
        """)
        return conn

    def _load_json_fallback_all(self) -> Dict[str, Dict[str, Any]]:
        if not os.path.exists(self._json_file_path):
            return {}
        try:
            with open(self._json_file_path, "r", encoding="utf-8") as f:
                data = json.load(f)
            if isinstance(data, dict):
                return {
                    normalize_owner_email(k): _normalize_user_record(k, v)
                    for k, v in data.items()
                    if normalize_owner_email(k) and isinstance(v, dict)
                }
        except Exception:
            pass
        return {}

    def _write_json_atomic(self, all_records: Dict[str, Dict[str, Any]]) -> None:
        tmp_path = f"{self._json_file_path}.tmp_{uuid.uuid4().hex}"
        try:
            with open(tmp_path, "w", encoding="utf-8") as f:
                json.dump(all_records, f, indent=2, ensure_ascii=False)
            os.replace(tmp_path, self._json_file_path)
        except Exception:
            if os.path.exists(tmp_path):
                try:
                    os.remove(tmp_path)
                except Exception:
                    pass

    def load_all_users(self) -> Dict[str, Dict[str, Any]]:
        with _STATE_LOCK:
            records = self._load_json_fallback_all()
            conn = None
            try:
                conn = self._connect()
                cur = conn.execute("SELECT owner_email, data_json FROM user_music_experience")
                for email_raw, data_json in cur.fetchall():
                    email = normalize_owner_email(email_raw)
                    if not email:
                        continue
                    try:
                        parsed = json.loads(data_json)
                    except Exception:
                        continue
                    norm = _normalize_user_record(email, parsed)
                    prev = records.get(email)
                    if not prev or norm["updated_at"] >= prev["updated_at"]:
                        records[email] = norm
            except Exception as e:
                print(f"[MUSIC_EXPERIENCE] Aviso leyendo SQLite en load_all_users: {e}")
            finally:
                if conn:
                    try:
                        conn.close()
                    except Exception:
                        pass
            return records

    def get_user_state(self, owner_email: str) -> Dict[str, Any]:
        email = normalize_owner_email(owner_email)
        if not email:
            return default_user_experience("")
        with _STATE_LOCK:
            conn = None
            try:
                conn = self._connect()
                cur = conn.execute(
                    "SELECT data_json FROM user_music_experience WHERE owner_email = ?",
                    (email,),
                )
                row = cur.fetchone()
                if row and row[0]:
                    return _normalize_user_record(email, json.loads(row[0]))
            except Exception as e:
                print(f"[MUSIC_EXPERIENCE] Aviso leyendo SQLite en get_user_state: {e}")
            finally:
                if conn:
                    try:
                        conn.close()
                    except Exception:
                        pass
            fallback = self._load_json_fallback_all()
            if email in fallback:
                return copy.deepcopy(fallback[email])
            return default_user_experience(email)

    def has_any_meaningful_data(self) -> bool:
        records = self.load_all_users()
        return any(is_record_meaningfully_populated(rec) for rec in records.values())

    def save_user_state(self, owner_email: str, state: Dict[str, Any], persist_json: bool = True) -> Dict[str, Any]:
        email = normalize_owner_email(owner_email)
        if not email:
            raise ValueError("owner_email requerido")
        with _STATE_LOCK:
            norm = _normalize_user_record(email, state)
            norm["owner_email"] = email
            norm["version"] = SCHEMA_VERSION
            norm["revision"] = int(norm.get("revision") or 0) + 1
            norm["updated_at"] = time.time()
            conn = None
            try:
                conn = self._connect()
                conn.execute("BEGIN IMMEDIATE")
                conn.execute(
                    "INSERT OR REPLACE INTO user_music_experience (owner_email, data_json, updated_at) VALUES (?, ?, ?)",
                    (email, json.dumps(norm, ensure_ascii=False), norm["updated_at"]),
                )
                conn.execute("COMMIT")
            except Exception:
                if conn:
                    try:
                        conn.execute("ROLLBACK")
                    except Exception:
                        pass
                raise
            finally:
                if conn:
                    try:
                        conn.close()
                    except Exception:
                        pass
            if persist_json:
                all_records = self.load_all_users()
                all_records[email] = norm
                self._write_json_atomic(all_records)
            return norm

    def merge_cloud_snapshot(self, cloud_payload: Any) -> Dict[str, Dict[str, Any]]:
        """Fusiona un snapshot desde Google Drive por sección respetando aislamiento de usuario y resolviendo conflictos sin pérdida."""
        if not isinstance(cloud_payload, dict):
            return self.load_all_users()
        users_map = cloud_payload.get("users") if isinstance(cloud_payload.get("users"), dict) else cloud_payload
        with _STATE_LOCK:
            local_all = self.load_all_users()
            merged = dict(local_all)
            for raw_email, raw_rec in users_map.items():
                email = normalize_owner_email(raw_email)
                if not email or not isinstance(raw_rec, dict):
                    continue
                cloud_norm = _normalize_user_record(email, raw_rec)
                if not is_record_meaningfully_populated(cloud_norm):
                    continue
                local_norm = merged.get(email)
                resolved = merge_user_records(local_norm, cloud_norm, email)
                merged[email] = resolved
                conn = None
                try:
                    conn = self._connect()
                    conn.execute("BEGIN IMMEDIATE")
                    conn.execute(
                        "INSERT OR REPLACE INTO user_music_experience (owner_email, data_json, updated_at) VALUES (?, ?, ?)",
                        (email, json.dumps(resolved, ensure_ascii=False), resolved["updated_at"]),
                    )
                    conn.execute("COMMIT")
                except Exception as e:
                    print(f"[MUSIC_EXPERIENCE] Aviso escribiendo SQLite en merge_cloud_snapshot: {e}")
                    if conn:
                        try:
                            conn.execute("ROLLBACK")
                        except Exception:
                            pass
                finally:
                    if conn:
                        try:
                            conn.close()
                        except Exception:
                            pass
            self._write_json_atomic(merged)
            return merged

    # ---------- OPERACIONES DE DOMINIO (REFERENCIA-ONLY, NO DESTRUCTIVAS) ----------

    def set_favorite(self, owner_email: str, track_id: str, is_favorite: bool) -> Tuple[bool, Dict[str, Any]]:
        """Establece de forma idempotente el estado favorito de una pista (repetir la operación jamás invierte el estado)."""
        tid = str(track_id or "").strip()
        if not tid:
            raise ValueError("track_id inválido")
        desired = bool(is_favorite)
        with _STATE_LOCK:
            st = self.get_user_state(owner_email)
            favs = [x for x in list(st["favorites"]) if x != tid]
            if desired:
                favs.insert(0, tid)
            prev_ts = float(st.get("favorites_updated_at") or 0.0)
            st["favorites"] = favs
            st["favorites_updated_at"] = max(time.time(), prev_ts + 0.0001)
            saved = self.save_user_state(owner_email, st)
            return desired, saved

    def toggle_favorite(self, owner_email: str, track_id: str) -> Tuple[bool, Dict[str, Any]]:
        tid = str(track_id or "").strip()
        if not tid:
            raise ValueError("track_id inválido")
        with _STATE_LOCK:
            st = self.get_user_state(owner_email)
            desired = tid not in st["favorites"]
            return self.set_favorite(owner_email, tid, desired)

    def create_playlist(self, owner_email: str, name: str, track_ids: Optional[Iterable[str]] = None) -> Tuple[Dict[str, Any], Dict[str, Any]]:
        clean_name = _clean_playlist_name(name)
        if not clean_name:
            raise ValueError("El nombre de la lista no puede estar vacío.")
        with _STATE_LOCK:
            st = self.get_user_state(owner_email)
            if len(st["playlists"]) >= MAX_PLAYLISTS_PER_USER:
                raise ValueError("Se alcanzó el límite máximo de listas de reproducción.")
            now_iso = _utc_now_iso()
            pl = {
                "id": f"pl_{uuid.uuid4().hex[:12]}",
                "name": clean_name,
                "track_ids": _dedupe_str_ids(track_ids or [], limit=MAX_TRACKS_PER_PLAYLIST),
                "created_at": now_iso,
                "updated_at": now_iso,
            }
            st["playlists"].insert(0, pl)
            st["playlists_updated_at"] = time.time()
            saved = self.save_user_state(owner_email, st)
            return pl, saved

    def update_playlist(
        self,
        owner_email: str,
        playlist_id: str,
        *,
        name: Optional[str] = None,
        track_ids: Optional[Iterable[str]] = None,
    ) -> Tuple[Dict[str, Any], Dict[str, Any]]:
        pid = str(playlist_id or "").strip()
        with _STATE_LOCK:
            st = self.get_user_state(owner_email)
            target = next((p for p in st["playlists"] if p["id"] == pid), None)
            if not target:
                raise KeyError("Lista de reproducción no encontrada.")
            if name is not None:
                clean_name = _clean_playlist_name(name)
                if not clean_name:
                    raise ValueError("El nombre de la lista no puede estar vacío.")
                target["name"] = clean_name
            if track_ids is not None:
                target["track_ids"] = _dedupe_str_ids(track_ids, limit=MAX_TRACKS_PER_PLAYLIST)
            target["updated_at"] = _utc_now_iso()
            st["playlists_updated_at"] = time.time()
            saved = self.save_user_state(owner_email, st)
            return copy.deepcopy(target), saved

    def add_tracks_to_playlist(self, owner_email: str, playlist_id: str, track_ids: Iterable[str]) -> Tuple[Dict[str, Any], Dict[str, Any]]:
        pid = str(playlist_id or "").strip()
        incoming = _dedupe_str_ids(track_ids or [], limit=MAX_TRACKS_PER_PLAYLIST)
        with _STATE_LOCK:
            st = self.get_user_state(owner_email)
            target = next((p for p in st["playlists"] if p["id"] == pid), None)
            if not target:
                raise KeyError("Lista de reproducción no encontrada.")
            existing = list(target["track_ids"])
            seen = set(existing)
            for tid in incoming:
                if tid not in seen and len(existing) < MAX_TRACKS_PER_PLAYLIST:
                    existing.append(tid)
                    seen.add(tid)
            target["track_ids"] = existing
            target["updated_at"] = _utc_now_iso()
            st["playlists_updated_at"] = time.time()
            saved = self.save_user_state(owner_email, st)
            return copy.deepcopy(target), saved

    def remove_track_from_playlist(self, owner_email: str, playlist_id: str, track_id: str) -> Tuple[Dict[str, Any], Dict[str, Any]]:
        pid = str(playlist_id or "").strip()
        tid = str(track_id or "").strip()
        with _STATE_LOCK:
            st = self.get_user_state(owner_email)
            target = next((p for p in st["playlists"] if p["id"] == pid), None)
            if not target:
                raise KeyError("Lista de reproducción no encontrada.")
            target["track_ids"] = [x for x in target["track_ids"] if x != tid]
            target["updated_at"] = _utc_now_iso()
            st["playlists_updated_at"] = time.time()
            saved = self.save_user_state(owner_email, st)
            return copy.deepcopy(target), saved

    def delete_playlist(self, owner_email: str, playlist_id: str) -> Dict[str, Any]:
        pid = str(playlist_id or "").strip()
        with _STATE_LOCK:
            st = self.get_user_state(owner_email)
            before = len(st["playlists"])
            st["playlists"] = [p for p in st["playlists"] if p["id"] != pid]
            if len(st["playlists"]) == before:
                raise KeyError("Lista de reproducción no encontrada.")
            if st["playback_state"].get("active_playlist_id") == pid:
                st["playback_state"]["active_playlist_id"] = None
            st["playlists_updated_at"] = time.time()
            return self.save_user_state(owner_email, st)

    def record_history(self, owner_email: str, track_id: str, position_sec: float = 0.0) -> Dict[str, Any]:
        tid = str(track_id or "").strip()
        if not tid:
            raise ValueError("track_id inválido")
        now_ts = time.time()
        now_iso = _utc_now_iso()
        pos = round(max(0.0, float(position_sec or 0.0)), 2)
        with _STATE_LOCK:
            st = self.get_user_state(owner_email)
            hist = list(st["history"])
            # Prevenir duplicados generados por simples cambios de estado Play/Pausa
            if hist and hist[0].get("track_id") == tid:
                prev_ts = float(hist[0].get("played_ts") or 0.0)
                if prev_ts > 0 and (now_ts - prev_ts) < HISTORY_DEDUP_WINDOW_SECONDS:
                    hist[0]["position_sec"] = max(pos, float(hist[0].get("position_sec") or 0.0))
                    hist[0]["played_at"] = now_iso
                    hist[0]["played_ts"] = now_ts
                    st["history"] = hist
                    st["history_updated_at"] = now_ts
                    return self.save_user_state(owner_email, st, persist_json=False)
            entry = {
                "track_id": tid,
                "played_at": now_iso,
                "played_ts": now_ts,
                "position_sec": pos,
            }
            hist.insert(0, entry)
            st["history"] = hist[:MAX_HISTORY_ENTRIES]
            st["history_updated_at"] = now_ts
            return self.save_user_state(owner_email, st)

    def clear_history(self, owner_email: str) -> Dict[str, Any]:
        with _STATE_LOCK:
            st = self.get_user_state(owner_email)
            st["history"] = []
            st["history_updated_at"] = time.time()
            return self.save_user_state(owner_email, st)

    def save_playback_state(self, owner_email: str, payload: Dict[str, Any]) -> Dict[str, Any]:
        """Guarda memoria de reproducción en SQLite local con timestamp de sección para respaldo agrupado."""
        if not isinstance(payload, dict):
            raise ValueError("Payload inválido")
        with _STATE_LOCK:
            st = self.get_user_state(owner_email)
            ps = dict(st["playback_state"])
            if "track_id" in payload:
                ps["track_id"] = str(payload.get("track_id") or "").strip() or None
            if "position_sec" in payload:
                try:
                    ps["position_sec"] = round(max(0.0, float(payload.get("position_sec") or 0.0)), 2)
                except Exception:
                    pass
            if "queue_ids" in payload and isinstance(payload.get("queue_ids"), list):
                ps["queue_ids"] = _dedupe_str_ids(payload.get("queue_ids"), limit=MAX_TRACKS_PER_PLAYLIST)
            if "active_playlist_id" in payload:
                ps["active_playlist_id"] = str(payload.get("active_playlist_id") or "").strip() or None
            if "context_type" in payload:
                ct = str(payload.get("context_type") or "library").strip().lower()
                if ct in VALID_CONTEXT_TYPES:
                    ps["context_type"] = ct
            if "shuffle" in payload:
                ps["shuffle"] = bool(payload.get("shuffle"))
            if "repeat_mode" in payload:
                rm = str(payload.get("repeat_mode") or "none").strip().lower()
                if rm in VALID_REPEAT_MODES:
                    ps["repeat_mode"] = rm
            if "volume" in payload:
                try:
                    ps["volume"] = round(max(0.0, min(1.0, float(payload.get("volume")))), 3)
                except Exception:
                    pass
            now_ts = time.time()
            ps["updated_at"] = now_ts
            st["playback_state"] = ps
            st["playback_state_updated_at"] = now_ts
            return self.save_user_state(owner_email, st, persist_json=False)


def build_enriched_experience_response(
    user_state: Dict[str, Any],
    accessible_tracks: List[Dict[str, Any]],
) -> Dict[str, Any]:
    """
    Construye una vista de respuesta segura y enriquecida con metadatos derivados
    (cantidad de canciones, duración total y portada representativa) referenciando
    exclusivamente pistas existentes accesibles al usuario autenticado.
    """
    track_map: Dict[str, Dict[str, Any]] = {}
    for t in accessible_tracks or []:
        if isinstance(t, dict) and t.get("id"):
            track_map[str(t["id"])] = t

    valid_favorites = [tid for tid in (user_state.get("favorites") or []) if tid in track_map]

    enriched_playlists = []
    for pl in (user_state.get("playlists") or []):
        valid_ids = [tid for tid in (pl.get("track_ids") or []) if tid in track_map]
        total_dur = 0.0
        cover_url = ""
        for tid in valid_ids:
            tr = track_map[tid]
            try:
                total_dur += max(0.0, float(tr.get("duration") or 0.0))
            except Exception:
                pass
            if not cover_url and tr.get("image_url"):
                cover_url = str(tr["image_url"])
        enriched_playlists.append({
            "id": pl["id"],
            "name": pl["name"],
            "track_ids": valid_ids,
            "track_count": len(valid_ids),
            "total_duration": round(total_dur, 1),
            "cover_url": cover_url,
            "created_at": pl.get("created_at"),
            "updated_at": pl.get("updated_at"),
        })

    enriched_history = []
    for item in (user_state.get("history") or []):
        tid = str(item.get("track_id") or "")
        if tid not in track_map:
            continue
        enriched_history.append({
            "track_id": tid,
            "played_at": item.get("played_at"),
            "position_sec": item.get("position_sec", 0.0),
        })

    ps = copy.deepcopy(user_state.get("playback_state") or {})
    if ps.get("track_id") and ps["track_id"] not in track_map:
        ps["track_id"] = None
    ps["queue_ids"] = [tid for tid in (ps.get("queue_ids") or []) if tid in track_map]

    return {
        "owner_email": user_state.get("owner_email"),
        "version": int(user_state.get("version") or SCHEMA_VERSION),
        "revision": int(user_state.get("revision") or 0),
        "updated_at": float(user_state.get("updated_at") or 0.0),
        "favorites_updated_at": float(user_state.get("favorites_updated_at") or 0.0),
        "favorites": valid_favorites,
        "playlists": enriched_playlists,
        "history": enriched_history,
        "playback_state": ps,
    }
