# -*- coding: utf-8 -*-
"""
RODRIX MUSIC STUDIO 3.0.0 — ROUTER REST INTEGRAL
Conecta:
  - Music Studio Dashboard (`/api/studio/dashboard`)
  - Rodrix Hi-Fi (`/api/hifi/*`)
  - Rodrix Album Studio (`/api/albums/*`)
  - Mi Discografía y Perfiles Artísticos (`/api/discography/*`, `/api/artists/*`)

Reglas de seguridad y arquitectura:
  - Autenticación obligatoria (`Depends(get_current_user)`) y aislamiento estricto por propietario.
  - Protección contra path traversal, SSRF, tamaños excesivos, archivos corruptos y duplicados.
  - Streaming HTTP Range (`206`) y descargas chunked compatibles con Render 512 MB y Android Media3.
  - Sincronización coalescida no bloqueante con Google Drive sin sobrescribir snapshots más recientes.
"""

from __future__ import annotations

import asyncio
import datetime
import json
import os
import re
import shutil
import tempfile
import uuid
from typing import Any, Callable, Dict, List, Optional, Tuple

import psutil
from fastapi import APIRouter, BackgroundTasks, Body, Depends, File, Form, HTTPException, Query, Request, UploadFile
from fastapi.responses import FileResponse, JSONResponse, StreamingResponse
from starlette.background import BackgroundTask

import album_export_engine as alb_exp
import hifi_audio_engine as hifi
import intelligent_production_engine as iprod
import multi_engine_registry as mengine
import studio_store
import rodrix_adaptive_persistence as adaptive_persistence

MAX_AUDIO_UPLOAD_BYTES = 85 * 1024 * 1024  # 85 MB seguro en Render


def _extract_email(current_user: Any) -> str:
    if isinstance(current_user, dict):
        return str(current_user.get("email") or "").strip().lower()
    return str(current_user or "").strip().lower()


def _safe_id(raw: str, max_len: int = 64) -> str:
    s = str(raw or "").strip()
    if not s or len(s) > max_len or ".." in s or "/" in s or "\\" in s:
        raise HTTPException(status_code=400, detail="Identificador inválido.")
    return s


def _user_slug(email: str) -> str:
    return alb_exp.sanitize_filename(email.replace("@", "_at_"), "usuario", 48)


async def backup_audio_asset_to_drive(store, owner_email, asset, subfolder, gdrive_get_token_fn, gdrive_folder_id, schedule_studio_drive_sync_fn):
    if os.environ.get("RODRIX_DISABLE_GDRIVE_NETWORK"):
        return
    lp = str(asset.get("local_path") or "")
    if not lp or not os.path.exists(lp) or asset.get("drive_file_id"):
        return
    try:
        token = await gdrive_get_token_fn()
        if not token or not gdrive_folder_id:
            return
        folder_parts = ["Usuarios", _user_slug(owner_email), "Canciones", str(asset["track_id"]), subfolder]
        target_folder_id = await alb_exp.gdrive_ensure_folder_path(gdrive_folder_id, folder_parts, token)
        ext = asset.get("format") or "wav"
        mime = {"wav": "audio/wav", "flac": "audio/flac", "mp3": "audio/mpeg"}.get(ext, "application/octet-stream")
        res = await alb_exp.gdrive_resumable_upload_file(
            lp,
            f"{asset['asset_id']}.{ext}",
            mime,
            target_folder_id,
            token,
        )
        if res and res.get("file_id"):
            store.upsert_audio_asset(
                owner_email,
                {
                    "asset_id": asset["asset_id"],
                    "track_id": asset["track_id"],
                    "drive_file_id": res["file_id"],
                    "drive_folder_path": "/".join(folder_parts),
                },
            )
            schedule_studio_drive_sync_fn(False, "asset_drive_backup")
    except Exception as e:
        print(f"[STUDIO DRIVE] Aviso respaldando activo {asset.get('asset_id')}: {e}")


def create_studio_router(
    *,
    store: studio_store.StudioStore,
    get_current_user_dep: Callable,
    load_library_fn: Callable[[], List[Dict[str, Any]]],
    user_has_drive_permission_fn: Callable[[str, str], bool],
    get_or_download_audio_file_fn: Callable,
    gdrive_get_token_fn: Callable,
    gdrive_folder_id: str,
    admin_email: str,
    tracks_dir: str,
    udio_api_key_getter: Callable[[], str],
    schedule_studio_drive_sync_fn: Callable[[bool, str], None],
    music_experience_store: Any = None,
    tasks_ref: Optional[Dict[str, Any]] = None,
    launch_engine_task_fn: Optional[Callable[..., Any]] = None,
) -> APIRouter:
    router = APIRouter(tags=["Rodrix Music Studio 3.0"])

    # ------------------------------------------------------------------
    # HELPERS DE AUTORIZACIÓN Y RESOLUCIÓN DE PISTAS
    # ------------------------------------------------------------------
    def _is_admin(email: str) -> bool:
        return email.strip().lower() == str(admin_email or "").strip().lower()

    def _get_authorized_library(email: str) -> List[Dict[str, Any]]:
        lib = load_library_fn() or []
        if _is_admin(email) or user_has_drive_permission_fn(email, "read"):
            return lib
        return [
            t for t in lib
            if str(t.get("owner_email") or "").strip().lower() == email
        ]

    def _find_authorized_track(email: str, track_id: str, require_download: bool = False) -> Dict[str, Any]:
        tid = _safe_id(track_id)
        lib = load_library_fn() or []
        track = next((t for t in lib if str(t.get("id")) == tid), None)
        if not track:
            raise HTTPException(status_code=404, detail="Canción no encontrada en la biblioteca.")
        owner = str(track.get("owner_email") or "").strip().lower()
        perm = "download" if require_download else "read"
        if not _is_admin(email) and owner != email and not user_has_drive_permission_fn(email, perm):
            raise HTTPException(status_code=403, detail="Acceso denegado a esta canción.")
        return track

    async def _ensure_local_track_audio(email: str, track: Dict[str, Any]) -> str:
        tid = str(track["id"])
        local_mp3 = os.path.join(tracks_dir, f"{tid}.mp3")
        if os.path.exists(local_mp3) and os.path.getsize(local_mp3) > 512:
            return local_mp3
        local_wav = os.path.join(tracks_dir, f"{tid}.wav")
        if os.path.exists(local_wav) and os.path.getsize(local_wav) > 512:
            return local_wav
        try:
            path = await get_or_download_audio_file_fn(tid, track, "")
            if path and os.path.exists(path) and os.path.getsize(path) > 512:
                return path
        except Exception:
            pass
        return ""

    async def _ensure_asset_local_path(owner_email: str, asset: Dict[str, Any]) -> str:
        # New verified assets must never serve bytes with a different digest.
        if asset.get("sha256"):
            import rodrix_streaming_assets as streaming
            if await streaming.matches(asset.get("local_path"), asset["sha256"]):
                return asset["local_path"]
            async def download_verified(fid, partial):
                if os.environ.get("RODRIX_DISABLE_GDRIVE_NETWORK"):
                    return False
                token = await gdrive_get_token_fn()
                return bool(token and await alb_exp.gdrive_stream_download_to_file(fid, partial, token))
            try:
                import hashlib
                directory = os.path.join(hifi.STUDIO_ASSETS_DIR, "recovered", hashlib.sha256(owner_email.encode()).hexdigest())
                recovered = await streaming.recover_verified(asset, directory, download_verified)
                if recovered:
                    store.upsert_audio_asset(owner_email, {"asset_id": asset["asset_id"], "track_id": asset["track_id"], "local_path": recovered})
                    return recovered
                if asset.get("role") == "original":
                    tr = _find_authorized_track(owner_email, asset["track_id"])
                    candidate = await _ensure_local_track_audio(owner_email, tr)
                    if await streaming.matches(candidate, asset["sha256"]):
                        return candidate
            except Exception:
                pass
            return ""
        lp = str(asset.get("local_path") or "")
        if lp and os.path.exists(lp) and os.path.getsize(lp) > 64:
            return lp
        # Si existe en Google Drive, hidratarlo por streaming chunked a disco
        fid = str(asset.get("drive_file_id") or "")
        if fid and not os.environ.get("RODRIX_DISABLE_GDRIVE_NETWORK"):
            token = await gdrive_get_token_fn()
            if token:
                ext = asset.get("format") or "mp3"
                dest = os.path.join(hifi.STUDIO_ASSETS_DIR, _user_slug(owner_email), asset["track_id"], f"{asset['asset_id']}.{ext}")
                os.makedirs(os.path.dirname(dest), exist_ok=True)
                partial = dest + "." + uuid.uuid4().hex + ".part"
                try:
                    ok = await alb_exp.gdrive_stream_download_to_file(fid, partial, token)
                    if ok and os.path.isfile(partial):
                        if asset.get("sha256") and await asyncio.to_thread(hifi.compute_file_sha256, partial) != asset["sha256"]:
                            raise ValueError("El audio recuperado no coincide con su SHA-256")
                        await asyncio.to_thread(hifi.probe_audio_metadata, partial)
                        if os.path.exists(dest):
                            if await asyncio.to_thread(hifi.compute_file_sha256, dest) != await asyncio.to_thread(hifi.compute_file_sha256, partial):
                                raise ValueError("Se preservó un archivo local diferente al respaldo")
                        else:
                            try:
                                os.link(partial, dest)
                            except FileExistsError:
                                if await asyncio.to_thread(hifi.compute_file_sha256, dest) != await asyncio.to_thread(hifi.compute_file_sha256, partial):
                                    raise ValueError("Se preservó un archivo local diferente al respaldo")
                        store.upsert_audio_asset(owner_email, {"asset_id": asset["asset_id"], "track_id": asset["track_id"], "local_path": dest})
                        return dest
                finally:
                    if os.path.exists(partial):
                        os.remove(partial)
        # Fallback: archivo principal de la pista si es el activo original
        if asset.get("role") == "original":
            try:
                tr = _find_authorized_track(owner_email, asset["track_id"])
                return await _ensure_local_track_audio(owner_email, tr)
            except Exception:
                return ""
        return ""

    async def _backup_asset_to_drive_async(owner_email: str, asset: Dict[str, Any], subfolder: str) -> None:
        await backup_audio_asset_to_drive(store, owner_email, asset, subfolder, gdrive_get_token_fn, gdrive_folder_id, schedule_studio_drive_sync_fn)

    async def _backup_cover_to_drive_async(owner_email: str, album_id: str, local_path: str, filename: str, field_name: str = "cover_drive_id") -> None:
        if os.environ.get("RODRIX_DISABLE_GDRIVE_NETWORK") or not local_path or not os.path.exists(local_path):
            return
        try:
            token = await gdrive_get_token_fn()
            if not token or not gdrive_folder_id:
                return
            folder_parts = ["Usuarios", _user_slug(owner_email), "Portadas"]
            fid_folder = await alb_exp.gdrive_ensure_folder_path(gdrive_folder_id, folder_parts, token)
            res = await alb_exp.gdrive_resumable_upload_file(local_path, filename, "image/jpeg", fid_folder, token)
            if res and res.get("file_id"):
                store.update_album(owner_email, album_id, {field_name: res["file_id"]})
                schedule_studio_drive_sync_fn(False, "cover_drive_backup")
        except Exception as e:
            print(f"[STUDIO DRIVE] Aviso respaldando portada {filename}: {e}")

    async def _ensure_original_asset_registered(owner_email: str, track: Dict[str, Any]) -> Optional[Dict[str, Any]]:
        tid = str(track["id"])
        existing = store.list_audio_assets(owner_email, tid)
        orig = next((a for a in existing if a["role"] == "original" and a.get("sha256")), None) or next((a for a in existing if a["role"] == "original"), None)
        if orig:
            return orig
        local_path = await _ensure_local_track_audio(owner_email, track)
        if not local_path:
            # Registrar metadato mínimo indicando pendiente de hidratación si el audio solo está en Drive
            return store.upsert_audio_asset(
                owner_email,
                {
                    "track_id": tid,
                    "role": "original",
                    "origin": "library_udio" if track.get("model") else "library",
                    "provenance_category": "compressed_original",
                    "provenance_verification_level": "library_metadata_pending_probe",
                    "format": "mp3",
                    "codec": "mp3",
                    "duration_sec": float(track.get("duration") or 0.0),
                    "drive_file_id": str(track.get("gdrive_id") or ""),
                    "local_path": "",
                    "processing_status": "remote_only",
                    "is_immutable": True,
                    "label": "Original de biblioteca",
                },
            )
        meta = await asyncio.to_thread(hifi.probe_audio_metadata, local_path)
        sha = await asyncio.to_thread(hifi.compute_file_sha256, local_path)
        prov_cat, prov_lvl = hifi.classify_provenance(meta["codec"], meta["format"], origin="library")
        asset = store.upsert_audio_asset(
            owner_email,
            {
                "track_id": tid,
                "role": "original",
                "origin": "library_udio" if track.get("model") else "library",
                "provenance_category": prov_cat,
                "provenance_verification_level": prov_lvl,
                "format": meta["format"],
                "codec": meta["codec"],
                "sample_rate": meta["sample_rate"],
                "bit_depth": meta["bit_depth"],
                "bitrate": meta["bitrate"],
                "channels": meta["channels"],
                "duration_sec": meta["duration_sec"],
                "size_bytes": meta["size_bytes"],
                "sha256": sha,
                "drive_file_id": str(track.get("gdrive_id") or ""),
                "local_path": local_path,
                "processing_status": "ready",
                "is_immutable": True,
                "label": f"Original ({meta['format'].upper()})",
            },
        )
        return asset

    def _enrich_album_view(owner_email: str, album: Dict[str, Any]) -> Dict[str, Any]:
        lib_map = {str(t.get("id")): t for t in _get_authorized_library(owner_email)}
        assets_all = store.list_audio_assets(owner_email)
        assets_by_id = {a["asset_id"]: a for a in assets_all}
        assets_by_track: Dict[str, List[Dict[str, Any]]] = {}
        for a in assets_all:
            assets_by_track.setdefault(a["track_id"], []).append(a)

        enriched_tracks = []
        total_dur = 0.0
        qualities_seen = set()
        for at in album.get("tracks") or []:
            tid = at["track_id"]
            lib_tr = mengine.enrich_track_engine_metadata(lib_map.get(tid) or {})
            t_assets = assets_by_track.get(tid, [])
            sel_asset = assets_by_id.get(at.get("selected_asset_id") or "")
            mas_asset = assets_by_id.get(at.get("master_asset_id") or "")
            active_asset = mas_asset or sel_asset or (t_assets[0] if t_assets else None)
            an = store.get_audio_analysis(owner_email, active_asset["asset_id"]) if active_asset else store.get_latest_track_analysis(owner_email, tid)
            dur = float((active_asset or {}).get("duration_sec") or lib_tr.get("duration") or 0.0)
            total_dur += dur
            q_label = (active_asset or {}).get("provenance_label") or "Original comprimido"
            qualities_seen.add(q_label)
            enriched_tracks.append({
                **at,
                "title": lib_tr.get("title") or f"Pista {tid}",
                "image_url": lib_tr.get("image_url") or "",
                "lyrics": lib_tr.get("lyrics") or "",
                "engine_id": lib_tr.get("engine_id") or "",
                "engine_requested": lib_tr.get("engine_requested") or "",
                "engine_reported": lib_tr.get("engine_reported") or "",
                "provider_name": lib_tr.get("provider_name") or "",
                "model": lib_tr.get("model") or "",
                "duration_sec": round(dur, 2),
                "available": bool(lib_tr or active_asset),
                "audio_url": (f"/api/hifi/assets/{active_asset['asset_id']}/stream" if active_asset else lib_tr.get("audio_url") or f"/api/audio_file/{tid}"),
                "version_label": (active_asset or {}).get("label") or ("Master" if mas_asset else "Original"),
                "quality_label": q_label,
                "format": (active_asset or {}).get("format") or "mp3",
                "sample_rate": (active_asset or {}).get("sample_rate") or 0,
                "bit_depth": (active_asset or {}).get("bit_depth"),
                "integrated_lufs": (an or {}).get("integrated_lufs"),
                "true_peak_dbtp": (an or {}).get("true_peak_dbtp"),
                "dynamic_range_db": (an or {}).get("dynamic_range_db"),
                "mastering_status": "mastered" if mas_asset else ("pending" if at.get("status") == "pending" else "original"),
                "available_assets": [
                    {
                        "asset_id": a["asset_id"],
                        "role": a["role"],
                        "label": a["label"] or a["role"],
                        "format": a["format"],
                        "provenance_label": a["provenance_label"],
                    }
                    for a in t_assets
                ],
            })

        out = dict(album)
        out["tracks"] = enriched_tracks
        out["track_count"] = len(enriched_tracks)
        out["total_duration_sec"] = round(total_dur, 2)
        out["quality_summary"] = ", ".join(sorted(qualities_seen)) if qualities_seen else "Sin pistas"
        return out

    # ------------------------------------------------------------------
    # 1. DASHBOARD PRINCIPAL — RODRIX MUSIC STUDIO
    # ------------------------------------------------------------------
    @router.get("/api/studio/dashboard")
    async def studio_dashboard(current_user: Any = Depends(get_current_user_dep)):
        email = _extract_email(current_user)
        lib = _get_authorized_library(email)
        assets = store.list_audio_assets(email)
        albums = store.list_albums(email)
        editions = store.list_discography_editions(email, include_archived=True)
        mjobs = store.list_mastering_jobs(email, limit=15)
        ejobs = store.list_export_jobs(email, limit=10)
        artists = store.list_artists(email)

        hifi_count = sum(1 for a in assets if a["provenance_category"] in ("verified_lossless_original", "provider_wav", "user_audio") and a["format"] in ("wav", "flac"))
        masters_count = sum(1 for a in assets if a["role"] == "master" or a["provenance_category"] == "professional_master")
        active_jobs = [j for j in mjobs if j["status"] in ("queued", "running")] + [e for e in ejobs if e["status"] in ("queued", "running")]
        published_editions = [e for e in editions if e["status"] == "published"]
        in_prod_albums = [a for a in albums if a["status"] in ("draft", "in_production", "mastering", "ready_to_publish")]
        total_storage_bytes = sum(int(a.get("size_bytes") or 0) for a in assets)

        fav_count = 0
        if music_experience_store is not None:
            try:
                mx_st = music_experience_store.get_state(email)
                fav_count = len(mx_st.get("favorites") or [])
            except Exception:
                fav_count = 0

        proc = psutil.Process(os.getpid())
        rss_mb = round(proc.memory_info().rss / (1024 * 1024), 1)

        return JSONResponse(
            content={
                "product": "RODRIX MUSIC STUDIO",
                "subtitle": "Create · Produce · Master · Listen",
                "version": "3.2.0",
                "stats": {
                    "total_tracks": len(lib),
                    "favorites_count": fav_count,
                    "albums_in_production": len(in_prod_albums),
                    "total_albums": len(albums),
                    "published_productions": len(published_editions),
                    "total_editions": len(editions),
                    "artist_profiles": len(artists),
                    "hifi_assets": hifi_count,
                    "masters_available": masters_count,
                    "total_audio_assets": len(assets),
                    "active_jobs_count": len(active_jobs),
                    "storage_bytes_tracked": total_storage_bytes,
                },
                "latest_tracks": [
                    {
                        "id": t.get("id"),
                        "title": t.get("title") or "Sin título",
                        "duration": t.get("duration") or 0,
                        "image_url": t.get("image_url") or "",
                        "created_at": t.get("created_at") or "",
                        "audio_url": t.get("audio_url") or f"/api/audio_file/{t.get('id')}",
                    }
                    for t in lib[:6]
                ],
                "latest_albums": [
                    {
                        "album_id": a["album_id"],
                        "title": a["title"],
                        "primary_artist": a["primary_artist"],
                        "release_type": a["release_type"],
                        "status": a["status"],
                        "track_count": len(a.get("tracks") or []),
                        "cover_url": a["cover_url"],
                        "updated_at": a["updated_at"],
                    }
                    for a in albums[:6]
                ],
                "latest_productions": [
                    {
                        "edition_id": e["edition_id"],
                        "title": e["title"],
                        "primary_artist": e["primary_artist"],
                        "edition_label": e["edition_label"],
                        "release_type": e["release_type"],
                        "year": e["year"],
                        "track_count": e["track_count"],
                        "cover_url": e["cover_url"],
                        "published_at": e["published_at"],
                    }
                    for e in published_editions[:6]
                ],
                "active_jobs": active_jobs[:10],
                "runtime_telemetry": {"process_rss_mb": rss_mb},
            },
            headers={"Cache-Control": "no-store"},
        )

    # ------------------------------------------------------------------
    # 2. RODRIX HI-FI — INSPECCIÓN, ANÁLISIS, UPLOAD, WAV PROVEEDOR, MASTERIZACIÓN, STREAMING & EXPORTACIÓN
    # ------------------------------------------------------------------
    @router.get("/api/hifi/tracks/{track_id}")
    async def hifi_inspect_track(track_id: str, current_user: Any = Depends(get_current_user_dep)):
        email = _extract_email(current_user)
        track = _find_authorized_track(email, track_id)
        orig = await _ensure_original_asset_registered(email, track)
        assets = store.list_audio_assets(email, track["id"])

        analyses_by_asset: Dict[str, Any] = {}
        for a in assets:
            an = store.get_audio_analysis(email, a["asset_id"])
            if an:
                an_out = dict(an)
                if an_out.get("spectrogram_path") and os.path.exists(an_out["spectrogram_path"]):
                    an_out["spectrogram_url"] = f"/api/hifi/assets/{a['asset_id']}/spectrogram"
                else:
                    an_out["spectrogram_url"] = ""
                an_out.pop("spectrogram_path", None)
                analyses_by_asset[a["asset_id"]] = an_out

        # Compensación A/B entre original y el último master disponible
        orig_an = analyses_by_asset.get(orig["asset_id"]) if orig else None
        latest_master = next((a for a in reversed(assets) if a["role"] == "master"), None)
        master_an = analyses_by_asset.get(latest_master["asset_id"]) if latest_master else None
        ab_comp = hifi.compute_ab_gain_compensation(
            (orig_an or {}).get("integrated_lufs"),
            (master_an or {}).get("integrated_lufs"),
        )

        wav_elig = hifi.check_track_wav_eligibility(track, bool(udio_api_key_getter()))
        has_provider_wav = any(a["provenance_category"] in ("provider_wav", "verified_lossless_original") for a in assets)
        enr_track = mengine.enrich_track_engine_metadata(track)
        latest_adaptive = store.get_latest_adaptive_run(email, track["id"])

        return JSONResponse(
            content={
                "track": {
                    "id": track["id"],
                    "title": track.get("title") or "Sin título",
                    "artist": track.get("artist") or track.get("owner_email") or "Rodrix Studio",
                    "duration": track.get("duration") or (orig["duration_sec"] if orig else 0),
                    "image_url": track.get("image_url") or "",
                    "audio_url": track.get("audio_url") or f"/api/audio_file/{track['id']}",
                    "gdrive_backed": bool(track.get("gdrive_id")),
                    "persistence_status": track.get("persistence_status") or "UNKNOWN",
                    "engine_id": enr_track.get("engine_id") or "",
                    "engine_requested": enr_track.get("engine_requested") or "",
                    "engine_reported": enr_track.get("engine_reported") or "",
                    "provider_id": enr_track.get("provider_id") or "",
                    "provider_name": enr_track.get("provider_name") or "",
                    "model": enr_track.get("model") or "",
                    "model_version": enr_track.get("model_version") or "",
                    "original_format": enr_track.get("original_format") or "mp3",
                    "credits_consumed": enr_track.get("credits_consumed"),
                    "generated_at": enr_track.get("generated_at") or enr_track.get("created_at") or "",
                    "style": enr_track.get("style") or "",
                    "production_profile": track.get("production_profile") or (latest_adaptive or {}).get("production_profile") or "standard",
                },
                "adaptive_run": latest_adaptive,
                "production_profiles": iprod.list_production_profiles(),
                "assets": [
                    {
                        **a,
                        "stream_url": f"/api/hifi/assets/{a['asset_id']}/stream",
                        "analysis": analyses_by_asset.get(a["asset_id"]),
                    }
                    for a in assets
                ],
                "original_asset_id": orig["asset_id"] if orig else "",
                "latest_master_asset_id": latest_master["asset_id"] if latest_master else "",
                "ab_loudness_compensation": ab_comp,
                "provider_wav_status": {
                    **wav_elig,
                    "already_obtained": has_provider_wav,
                },
                "mastering_profiles": store.list_mastering_presets(email),
            },
            headers={"Cache-Control": "no-store"},
        )

    @router.post("/api/hifi/tracks/{track_id}/analyze")
    async def hifi_analyze_track(
        track_id: str,
        payload: Dict[str, Any] = Body(default={}),
        current_user: Any = Depends(get_current_user_dep),
    ):
        email = _extract_email(current_user)
        track = _find_authorized_track(email, track_id)
        asset_id = str((payload or {}).get("asset_id") or "").strip()
        force = bool((payload or {}).get("force", False))

        if asset_id:
            asset = store.get_audio_asset(email, _safe_id(asset_id))
            if not asset or asset["track_id"] != str(track["id"]):
                raise HTTPException(status_code=404, detail="Activo de audio no encontrado.")
        else:
            asset = await _ensure_original_asset_registered(email, track)
        if not asset:
            raise HTTPException(status_code=404, detail="No se encontró un archivo de audio analizable.")

        if not force:
            cached = store.get_audio_analysis(email, asset["asset_id"])
            if cached:
                out = dict(cached)
                out["spectrogram_url"] = f"/api/hifi/assets/{asset['asset_id']}/spectrogram" if out.get("spectrogram_path") and os.path.exists(out["spectrogram_path"]) else ""
                out.pop("spectrogram_path", None)
                return {"cached": True, "asset": asset, "analysis": out}

        local_path = await _ensure_asset_local_path(email, asset)
        if not local_path or not os.path.exists(local_path):
            raise HTTPException(status_code=404, detail="Archivo de audio no disponible en disco ni en Google Drive.")

        try:
            metrics = await hifi.analyze_audio_file(
                local_path,
                asset_id=asset["asset_id"],
                provenance_category=asset["provenance_category"],
                generate_spectrogram=True,
            )
        except ValueError as ve:
            raise HTTPException(status_code=422, detail=str(ve))
        except Exception as e:
            raise HTTPException(status_code=500, detail=f"Error analizando audio: {e}")

        # Actualizar metadatos técnicos del activo (sin tocar inmutabilidad del archivo)
        updated_asset = store.upsert_audio_asset(
            email,
            {
                "asset_id": asset["asset_id"],
                "track_id": asset["track_id"],
                "codec": metrics["codec"],
                "sample_rate": metrics["sample_rate"],
                "bit_depth": metrics["bit_depth"],
                "bitrate": metrics["bitrate"],
                "channels": metrics["channels"],
                "duration_sec": metrics["duration_sec"],
                "size_bytes": metrics["size_bytes"],
                "sha256": metrics["sha256"],
                "processing_status": "analyzed",
            },
        )
        saved = store.save_audio_analysis(email, asset["asset_id"], asset["track_id"], metrics)
        schedule_studio_drive_sync_fn(False, "audio_analysis")
        out = dict(saved)
        out["spectrogram_url"] = f"/api/hifi/assets/{asset['asset_id']}/spectrogram" if out.get("spectrogram_path") and os.path.exists(out["spectrogram_path"]) else ""
        out.pop("spectrogram_path", None)
        return {"cached": False, "asset": updated_asset, "analysis": out}

    @router.post("/api/hifi/tracks/{track_id}/import-audio")
    async def hifi_import_user_audio(
        track_id: str,
        background_tasks: BackgroundTasks,
        file: UploadFile = File(...),
        label: str = Form("Audio original de usuario"),
        current_user: Any = Depends(get_current_user_dep),
    ):
        email = _extract_email(current_user)
        track = _find_authorized_track(email, track_id)
        orig_name = os.path.basename(file.filename or "upload.wav")
        ext = os.path.splitext(orig_name)[1].lower().lstrip(".")
        if ext not in ("wav", "flac", "mp3", "m4a", "aac", "ogg"):
            raise HTTPException(status_code=400, detail="Formato no soportado. Permitidos: WAV, FLAC, MP3, M4A, AAC, OGG.")

        dest_dir = os.path.join(hifi.STUDIO_ASSETS_DIR, _user_slug(email), str(track["id"]))
        os.makedirs(dest_dir, exist_ok=True)
        tmp_path = os.path.join(dest_dir, f"tmp_{uuid.uuid4().hex[:12]}.{ext}")
        total = 0
        try:
            with open(tmp_path, "wb") as out_f:
                while True:
                    chunk = await file.read(65536)
                    if not chunk:
                        break
                    total += len(chunk)
                    if total > MAX_AUDIO_UPLOAD_BYTES:
                        raise HTTPException(status_code=413, detail="Archivo demasiado grande (máximo 85 MB).")
                    out_f.write(chunk)

            meta = await asyncio.to_thread(hifi.probe_audio_metadata, tmp_path)
            sha = await asyncio.to_thread(hifi.compute_file_sha256, tmp_path)

            # Evitar duplicación física por hash dentro del mismo propietario
            dup = store.find_asset_by_sha256(email, sha)
            if dup and dup["track_id"] == str(track["id"]):
                os.remove(tmp_path)
                return {"deduplicated": True, "asset": dup}

            final_path = os.path.join(dest_dir, f"usr_{sha[:16]}.{ext}")
            os.replace(tmp_path, final_path)
            prov_cat, prov_lvl = hifi.classify_provenance(meta["codec"], ext, origin="user_upload")
            asset = store.upsert_audio_asset(
                email,
                {
                    "track_id": str(track["id"]),
                    "role": "user_upload",
                    "origin": "user_upload",
                    "provenance_category": prov_cat,
                    "provenance_verification_level": prov_lvl,
                    "format": ext,
                    "codec": meta["codec"],
                    "sample_rate": meta["sample_rate"],
                    "bit_depth": meta["bit_depth"],
                    "bitrate": meta["bitrate"],
                    "channels": meta["channels"],
                    "duration_sec": meta["duration_sec"],
                    "size_bytes": meta["size_bytes"],
                    "sha256": sha,
                    "local_path": final_path,
                    "processing_status": "ready",
                    "is_immutable": True,
                    "label": str(label or f"Audio de usuario ({ext.upper()})")[:80],
                },
            )
            background_tasks.add_task(_backup_asset_to_drive_async, email, asset, "Original")
            schedule_studio_drive_sync_fn(False, "user_audio_import")
            return {"deduplicated": False, "asset": asset}
        except HTTPException:
            if os.path.exists(tmp_path):
                os.remove(tmp_path)
            raise
        except Exception as e:
            if os.path.exists(tmp_path):
                os.remove(tmp_path)
            raise HTTPException(status_code=422, detail=f"Archivo de audio inválido o corrupto: {e}")

    @router.post("/api/hifi/tracks/{track_id}/request-provider-wav")
    async def hifi_request_provider_wav(
        track_id: str,
        background_tasks: BackgroundTasks,
        payload: Dict[str, Any] = Body(default={}),
        current_user: Any = Depends(get_current_user_dep),
    ):
        email = _extract_email(current_user)
        track = _find_authorized_track(email, track_id)
        confirm = bool((payload or {}).get("confirm_credit_spend", False))
        api_key = udio_api_key_getter()
        elig = hifi.check_track_wav_eligibility(track, bool(api_key))
        if not elig["eligible"]:
            raise HTTPException(
                status_code=400,
                detail="No es posible solicitar WAV al proveedor para esta canción: " + " ".join(elig["blocking_reasons"]),
            )
        if not confirm:
            raise HTTPException(
                status_code=402,
                detail="Esta operación consume créditos en tu cuenta UdioAPI. Confirmá explícitamente (`confirm_credit_spend: true`) para continuar.",
            )
        dest_dir = os.path.join(hifi.STUDIO_ASSETS_DIR, _user_slug(email), str(track["id"]))
        dest_wav = os.path.join(dest_dir, f"provider_wav_{uuid.uuid4().hex[:10]}.wav")
        try:
            res = await hifi.request_udio_provider_wav(
                provider_task_id=str(track.get("provider_work_id") or track.get("work_id")),
                provider_audio_id=str(track.get("provider_audio_id") or track.get("audio_id")),
                api_key=api_key,
                dest_wav_path=dest_wav,
                confirm_credit_spend=True,
            )
        except PermissionError as pe:
            raise HTTPException(status_code=403, detail=str(pe))
        except Exception as e:
            raise HTTPException(status_code=502, detail=str(e))

        meta = res["meta"]
        asset = store.upsert_audio_asset(
            email,
            {
                "track_id": str(track["id"]),
                "role": "provider_wav",
                "origin": "udio_wav_api",
                "provenance_category": res["provenance_category"],
                "provenance_verification_level": res["provenance_verification_level"],
                "format": "wav",
                "codec": meta["codec"],
                "sample_rate": meta["sample_rate"],
                "bit_depth": meta["bit_depth"],
                "bitrate": meta["bitrate"],
                "channels": meta["channels"],
                "duration_sec": meta["duration_sec"],
                "size_bytes": meta["size_bytes"],
                "sha256": res["sha256"],
                "local_path": res["local_path"],
                "processing_status": "ready",
                "is_immutable": True,
                "label": f"WAV UdioAPI ({meta['sample_rate']} Hz / {meta['bit_depth'] or 16}-bit)",
                "processing_applied": {"wav_task_id": res["wav_task_id"]},
            },
        )
        background_tasks.add_task(_backup_asset_to_drive_async, email, asset, "HiFi")
        schedule_studio_drive_sync_fn(True, "provider_wav_obtained")
        return {"ok": True, "asset": asset}

    @router.get("/api/hifi/assets/{asset_id}/stream")
    async def hifi_stream_asset(asset_id: str, request: Request, current_user: Any = Depends(get_current_user_dep)):
        email = _extract_email(current_user)
        asset = store.get_audio_asset(email, _safe_id(asset_id))
        if not asset:
            raise HTTPException(status_code=404, detail="Activo de audio no encontrado o sin permisos.")
        local_path = await _ensure_asset_local_path(email, asset)
        if not local_path or not os.path.exists(local_path):
            raise HTTPException(status_code=404, detail="Archivo físico no disponible.")

        file_size = os.path.getsize(local_path)
        mime = {"wav": "audio/wav", "flac": "audio/flac", "mp3": "audio/mpeg", "m4a": "audio/mp4", "ogg": "audio/ogg"}.get(
            asset["format"], "application/octet-stream"
        )
        range_header = request.headers.get("range")
        if range_header and range_header.startswith("bytes="):
            try:
                spec = range_header.replace("bytes=", "").strip().split(",")[0]
                start_s, end_s = spec.split("-", 1)
                start = int(start_s) if start_s else 0
                end = int(end_s) if end_s else file_size - 1
                start = max(0, min(start, file_size - 1))
                end = max(start, min(end, file_size - 1))
            except Exception:
                raise HTTPException(status_code=416, detail="Rango HTTP inválido.")
            length = end - start + 1

            def _iter_range():
                with open(local_path, "rb") as f:
                    f.seek(start)
                    rem = length
                    while rem > 0:
                        chunk = f.read(min(65536, rem))
                        if not chunk:
                            break
                        rem -= len(chunk)
                        yield chunk

            return StreamingResponse(
                _iter_range(),
                status_code=206,
                media_type=mime,
                headers={
                    "Content-Range": f"bytes {start}-{end}/{file_size}",
                    "Accept-Ranges": "bytes",
                    "Content-Length": str(length),
                    "Cache-Control": "private, max-age=300",
                },
            )

        return FileResponse(local_path, media_type=mime, headers={"Accept-Ranges": "bytes", "Cache-Control": "private, max-age=300"})

    @router.get("/api/hifi/assets/{asset_id}/spectrogram")
    async def hifi_asset_spectrogram(asset_id: str, current_user: Any = Depends(get_current_user_dep)):
        email = _extract_email(current_user)
        an = store.get_audio_analysis(email, _safe_id(asset_id))
        if not an or not an.get("spectrogram_path") or not os.path.exists(an["spectrogram_path"]):
            raise HTTPException(status_code=404, detail="Espectrograma no generado aún.")
        return FileResponse(an["spectrogram_path"], media_type="image/png", headers={"Cache-Control": "private, max-age=600"})

    @router.get("/api/hifi/assets/{asset_id}/download")
    async def hifi_download_asset(
        asset_id: str,
        format: str = Query("original"),
        sample_rate: Optional[int] = Query(None),
        bit_depth: Optional[int] = Query(None),
        current_user: Any = Depends(get_current_user_dep),
    ):
        email = _extract_email(current_user)
        asset = store.get_audio_asset(email, _safe_id(asset_id))
        if not asset:
            raise HTTPException(status_code=404, detail="Activo de audio no encontrado o sin permisos.")
        track = _find_authorized_track(email, asset["track_id"], require_download=True)
        local_path = await _ensure_asset_local_path(email, asset)
        if not local_path or not os.path.exists(local_path):
            raise HTTPException(status_code=404, detail="Archivo de audio no disponible.")

        req_fmt = str(format or "original").lower().strip()
        if req_fmt == "master_wav":
            req_fmt = "wav"
        elif req_fmt == "master_flac":
            req_fmt = "flac"
        if req_fmt not in ("original", "mp3", "wav", "flac"):
            raise HTTPException(status_code=400, detail="Formato de descarga no soportado.")

        safe_title = alb_exp.sanitize_filename(track.get("title") or asset["track_id"], "Rodrix_Track", 70)
        suffix = f"_{asset['role']}" if asset["role"] != "original" else ""
        tmp_out = os.path.join(alb_exp.EXPORTS_DIR, f"dl_{uuid.uuid4().hex[:12]}.{asset['format'] if req_fmt == 'original' else req_fmt}")
        try:
            exp = await hifi.export_audio_format(
                local_path,
                tmp_out,
                target_format=req_fmt,
                source_provenance=asset["provenance_category"],
                target_sample_rate=sample_rate,
                target_bit_depth=bit_depth,
            )
        except Exception as e:
            if os.path.exists(tmp_out):
                try:
                    os.remove(tmp_out)
                except Exception:
                    pass
            raise HTTPException(status_code=500, detail=f"Error preparando exportación: {e}")

        mime = {"wav": "audio/wav", "flac": "audio/flac", "mp3": "audio/mpeg"}.get(exp["format"], "application/octet-stream")
        clean_disc = alb_exp.sanitize_filename(exp["disclosure"], "converted", 180)
        return FileResponse(
            path=tmp_out,
            filename=f"{safe_title}{suffix}.{exp['format']}",
            media_type=mime,
            headers={
                "X-Rodrix-Audio-Provenance": exp["provenance_category"],
                "X-Rodrix-Audio-Conversion": "true" if exp["is_conversion"] else "false",
                "X-Rodrix-Audio-Disclosure": clean_disc,
            },
            background=BackgroundTask(lambda p: os.path.exists(p) and os.remove(p), tmp_out),
        )

    @router.get("/api/hifi/mastering/profiles")
    async def hifi_list_mastering_profiles(current_user: Any = Depends(get_current_user_dep)):
        email = _extract_email(current_user)
        return {"profiles": store.list_mastering_presets(email)}

    @router.post("/api/hifi/mastering/presets")
    async def hifi_create_mastering_preset(payload: Dict[str, Any] = Body(...), current_user: Any = Depends(get_current_user_dep)):
        email = _extract_email(current_user)
        try:
            preset = store.save_mastering_preset(
                email,
                name=str(payload.get("name") or ""),
                description=str(payload.get("description") or ""),
                params=hifi.merge_mastering_params("custom", payload.get("params") or {}),
            )
            schedule_studio_drive_sync_fn(False, "mastering_preset")
            return {"ok": True, "preset": preset}
        except ValueError as ve:
            raise HTTPException(status_code=400, detail=str(ve))

    async def _run_single_mastering_job(email: str, job_id: str, track: Dict[str, Any], src_asset: Dict[str, Any], req_params: Dict[str, Any]) -> Dict[str, Any]:
        store.update_mastering_job(job_id, email, status="running", progress_pct=15, current_track_id=str(track["id"]), current_track_title=str(track.get("title") or ""))
        try:
            job_check = store.get_mastering_job(email, job_id)
            if job_check and job_check.get("cancel_requested"):
                store.update_mastering_job(job_id, email, status="cancelled", error_msg="Cancelado por el usuario.")
                return store.get_mastering_job(email, job_id)

            src_path = await _ensure_asset_local_path(email, src_asset)
            if not src_path or not os.path.exists(src_path):
                raise FileNotFoundError("Archivo origen no disponible para masterizar.")

            profile_id = str(req_params.get("profile_id") or "master_natural")
            out_fmt = str(req_params.get("output_format") or "wav").lower()
            if out_fmt not in ("wav", "flac", "mp3"):
                out_fmt = "wav"
            target_sr = req_params.get("sample_rate")
            target_bits = req_params.get("bit_depth")
            overrides = req_params.get("params") if isinstance(req_params.get("params"), dict) else {}

            dest_dir = os.path.join(hifi.STUDIO_ASSETS_DIR, _user_slug(email), str(track["id"]), "masters")
            os.makedirs(dest_dir, exist_ok=True)
            out_path = os.path.join(dest_dir, f"master_{profile_id}_{uuid.uuid4().hex[:10]}.{out_fmt}")

            store.update_mastering_job(job_id, email, progress_pct=40)
            res = await hifi.render_mastered_audio(
                source_path=src_path,
                output_path=out_path,
                profile_id=profile_id,
                overrides=overrides,
                output_format=out_fmt,
                target_sample_rate=target_sr,
                target_bit_depth=target_bits,
            )

            store.update_mastering_job(job_id, email, progress_pct=75)
            prof_name = (studio_store.BUILTIN_MASTERING_BY_ID.get(profile_id) or {}).get("name") or profile_id
            master_asset = store.upsert_audio_asset(
                email,
                {
                    "track_id": str(track["id"]),
                    "role": "master",
                    "origin": "rodrix_mastering",
                    "provenance_category": "professional_master",
                    "provenance_verification_level": "processed_by_rodrix_mastering",
                    "format": res["format"],
                    "codec": res["meta"]["codec"],
                    "sample_rate": res["meta"]["sample_rate"],
                    "bit_depth": res["meta"]["bit_depth"],
                    "bitrate": res["meta"]["bitrate"],
                    "channels": res["meta"]["channels"],
                    "duration_sec": res["meta"]["duration_sec"],
                    "size_bytes": res["meta"]["size_bytes"],
                    "sha256": res["sha256"],
                    "local_path": res["output_path"],
                    "processing_status": "ready",
                    "source_asset_id": src_asset["asset_id"],
                    "processing_applied": {
                        "profile_id": profile_id,
                        "params": res["params_applied"],
                        "two_pass_loudnorm": res["two_pass_loudnorm"],
                        "dithering_applied": res["dithering_applied"],
                    },
                    "is_immutable": False,
                    "label": f"Master • {prof_name} ({res['format'].upper()})",
                },
            )
            # Analizar el master generado para entregar comparación A/B exacta con compensación de volumen
            an_metrics = await hifi.analyze_audio_file(
                res["output_path"],
                asset_id=master_asset["asset_id"],
                provenance_category="professional_master",
                generate_spectrogram=True,
            )
            store.save_audio_analysis(email, master_asset["asset_id"], str(track["id"]), an_metrics)
            await _backup_asset_to_drive_async(email, master_asset, "Masters")

            store.update_mastering_job(
                job_id,
                email,
                status="completed",
                progress_pct=100,
                completed_items=1,
                result={"master_asset_id": master_asset["asset_id"], "format": res["format"], "integrated_lufs": an_metrics.get("integrated_lufs"), "true_peak_dbtp": an_metrics.get("true_peak_dbtp")},
            )
            schedule_studio_drive_sync_fn(False, "track_mastered")
            return store.get_mastering_job(email, job_id)
        except Exception as e:
            store.update_mastering_job(job_id, email, status="failed", error_msg=str(e)[:400])
            return store.get_mastering_job(email, job_id)

    @router.post("/api/hifi/tracks/{track_id}/master")
    async def hifi_master_track(
        track_id: str,
        payload: Dict[str, Any] = Body(default={}),
        current_user: Any = Depends(get_current_user_dep),
    ):
        email = _extract_email(current_user)
        track = _find_authorized_track(email, track_id)
        src_asset_id = str((payload or {}).get("source_asset_id") or "").strip()
        if src_asset_id:
            src_asset = store.get_audio_asset(email, _safe_id(src_asset_id))
            if not src_asset or src_asset["track_id"] != str(track["id"]):
                raise HTTPException(status_code=404, detail="Activo origen no encontrado.")
        else:
            src_asset = await _ensure_original_asset_registered(email, track)
        if not src_asset:
            raise HTTPException(status_code=404, detail="No hay archivo de audio disponible para masterizar.")

        profile_id = str((payload or {}).get("profile_id") or "master_natural")
        wait_sync = bool((payload or {}).get("wait", False))
        job = store.create_mastering_job(
            email,
            scope="track",
            target_id=str(track["id"]),
            profile_id=profile_id,
            params=payload or {},
            items=[{"track_id": str(track["id"]), "title": track.get("title") or "", "source_asset_id": src_asset["asset_id"], "status": "queued"}],
        )
        if wait_sync:
            final_job = await _run_single_mastering_job(email, job["job_id"], track, src_asset, payload or {})
            return {"ok": final_job["status"] == "completed", "job": final_job}
        asyncio.create_task(_run_single_mastering_job(email, job["job_id"], track, src_asset, payload or {}))
        return {"ok": True, "job": job}

    @router.get("/api/hifi/mastering/jobs")
    async def hifi_list_mastering_jobs(current_user: Any = Depends(get_current_user_dep)):
        email = _extract_email(current_user)
        return {"jobs": store.list_mastering_jobs(email)}

    @router.get("/api/hifi/mastering/jobs/{job_id}")
    async def hifi_get_mastering_job(job_id: str, current_user: Any = Depends(get_current_user_dep)):
        email = _extract_email(current_user)
        job = store.get_mastering_job(email, _safe_id(job_id))
        if not job:
            raise HTTPException(status_code=404, detail="Trabajo de masterización no encontrado.")
        return {"job": job}

    @router.post("/api/hifi/mastering/jobs/{job_id}/cancel")
    async def hifi_cancel_mastering_job(job_id: str, current_user: Any = Depends(get_current_user_dep)):
        email = _extract_email(current_user)
        job = store.get_mastering_job(email, _safe_id(job_id))
        if not job:
            raise HTTPException(status_code=404, detail="Trabajo no encontrado.")
        if job["status"] in ("completed", "failed", "cancelled"):
            return {"ok": True, "job": job}
        upd = store.update_mastering_job(job["job_id"], email, cancel_requested=True, status="cancelled", error_msg="Cancelado por el usuario.")
        return {"ok": True, "job": upd}

    # ------------------------------------------------------------------
    # 3. RODRIX ALBUM STUDIO — PROYECTOS, PISTAS, PORTADAS, MASTER DE ÁLBUM & EXPORTACIÓN ZIP
    # ------------------------------------------------------------------
    @router.get("/api/albums")
    async def list_albums(current_user: Any = Depends(get_current_user_dep)):
        email = _extract_email(current_user)
        albums = store.list_albums(email)
        return {"albums": [_enrich_album_view(email, a) for a in albums]}

    @router.post("/api/albums")
    async def create_album(payload: Dict[str, Any] = Body(...), current_user: Any = Depends(get_current_user_dep)):
        email = _extract_email(current_user)
        try:
            alb = store.create_album(email, payload)
            track_ids = payload.get("track_ids")
            if isinstance(track_ids, list) and track_ids:
                valid_items = []
                for tid in track_ids:
                    try:
                        tr = _find_authorized_track(email, str(tid))
                        valid_items.append({"track_id": str(tr["id"])})
                    except HTTPException:
                        continue
                if valid_items:
                    alb = store.add_tracks_to_album(email, alb["album_id"], valid_items)
            schedule_studio_drive_sync_fn(False, "album_created")
            return {"ok": True, "album": _enrich_album_view(email, alb)}
        except ValueError as ve:
            raise HTTPException(status_code=400, detail=str(ve))

    @router.get("/api/albums/cover-templates")
    async def list_cover_templates(current_user: Any = Depends(get_current_user_dep)):
        return {
            "templates": [
                {"id": tid, **cfg}
                for tid, cfg in alb_exp.COVER_TEMPLATES.items()
            ]
        }

    @router.get("/api/albums/exports/{export_id}")
    async def get_export_job(export_id: str, current_user: Any = Depends(get_current_user_dep)):
        email = _extract_email(current_user)
        job = store.get_export_job(email, _safe_id(export_id))
        if not job:
            raise HTTPException(status_code=404, detail="Trabajo de exportación no encontrado.")
        safe_job = {k: v for k, v in job.items() if k != "output_path"}
        safe_job["download_url"] = f"/api/albums/exports/{job['export_id']}/download" if job["status"] == "completed" else ""
        return {"job": safe_job}

    @router.get("/api/albums/exports/{export_id}/download")
    async def download_export_zip(export_id: str, current_user: Any = Depends(get_current_user_dep)):
        email = _extract_email(current_user)
        job = store.get_export_job(email, _safe_id(export_id))
        if not job:
            raise HTTPException(status_code=404, detail="Exportación no encontrada o sin permisos.")
        if job["status"] != "completed" or not job.get("output_path") or not os.path.exists(job["output_path"]):
            raise HTTPException(status_code=404, detail="El paquete ZIP ya no está disponible; generá una nueva exportación.")
        return FileResponse(
            path=job["output_path"],
            filename=job.get("output_filename") or "Rodrix_Album.zip",
            media_type="application/zip",
        )

    @router.get("/api/albums/{album_id}")
    async def get_album(album_id: str, current_user: Any = Depends(get_current_user_dep)):
        email = _extract_email(current_user)
        alb = store.get_album(email, _safe_id(album_id))
        if not alb:
            raise HTTPException(status_code=404, detail="Proyecto de álbum no encontrado.")
        return {"album": _enrich_album_view(email, alb)}

    @router.put("/api/albums/{album_id}")
    async def update_album(album_id: str, payload: Dict[str, Any] = Body(...), current_user: Any = Depends(get_current_user_dep)):
        email = _extract_email(current_user)
        try:
            alb = store.update_album(email, _safe_id(album_id), payload)
            schedule_studio_drive_sync_fn(False, "album_updated")
            return {"ok": True, "album": _enrich_album_view(email, alb)}
        except KeyError:
            raise HTTPException(status_code=404, detail="Proyecto de álbum no encontrado.")
        except ValueError as ve:
            raise HTTPException(status_code=400, detail=str(ve))

    @router.delete("/api/albums/{album_id}")
    async def delete_album(album_id: str, current_user: Any = Depends(get_current_user_dep)):
        email = _extract_email(current_user)
        ok = store.delete_album(email, _safe_id(album_id))
        if not ok:
            raise HTTPException(status_code=404, detail="Proyecto de álbum no encontrado.")
        schedule_studio_drive_sync_fn(False, "album_deleted")
        return {"ok": True, "deleted": True}

    @router.post("/api/albums/{album_id}/duplicate")
    async def duplicate_album(album_id: str, payload: Dict[str, Any] = Body(default={}), current_user: Any = Depends(get_current_user_dep)):
        email = _extract_email(current_user)
        try:
            dup = store.duplicate_album(email, _safe_id(album_id), new_title=(payload or {}).get("title"))
            schedule_studio_drive_sync_fn(False, "album_duplicated")
            return {"ok": True, "album": _enrich_album_view(email, dup)}
        except KeyError:
            raise HTTPException(status_code=404, detail="Álbum origen no encontrado.")

    @router.post("/api/albums/{album_id}/tracks")
    async def add_album_tracks(album_id: str, payload: Dict[str, Any] = Body(...), current_user: Any = Depends(get_current_user_dep)):
        email = _extract_email(current_user)
        raw_items = payload.get("tracks") or ([{"track_id": tid} for tid in payload.get("track_ids") or []])
        if not isinstance(raw_items, list) or not raw_items:
            raise HTTPException(status_code=400, detail="Debés enviar al menos una canción para agregar al álbum.")
        authorized_items = []
        for it in raw_items:
            tid = str(it.get("track_id") if isinstance(it, dict) else it).strip()
            tr = _find_authorized_track(email, tid)
            orig = await _ensure_original_asset_registered(email, tr)
            authorized_items.append({
                **(it if isinstance(it, dict) else {}),
                "track_id": str(tr["id"]),
                "selected_asset_id": (it.get("selected_asset_id") if isinstance(it, dict) else "") or (orig["asset_id"] if orig else ""),
            })
        try:
            alb = store.add_tracks_to_album(email, _safe_id(album_id), authorized_items)
            schedule_studio_drive_sync_fn(False, "album_tracks_added")
            return {"ok": True, "album": _enrich_album_view(email, alb)}
        except KeyError:
            raise HTTPException(status_code=404, detail="Proyecto de álbum no encontrado.")

    @router.put("/api/albums/{album_id}/tracks/reorder")
    async def reorder_album_tracks(album_id: str, payload: Dict[str, Any] = Body(...), current_user: Any = Depends(get_current_user_dep)):
        email = _extract_email(current_user)
        order = payload.get("ordered_album_track_ids") or []
        if not isinstance(order, list) or not order:
            raise HTTPException(status_code=400, detail="ordered_album_track_ids requerido.")
        try:
            alb = store.reorder_album_tracks(email, _safe_id(album_id), [str(x) for x in order])
            schedule_studio_drive_sync_fn(False, "album_tracks_reordered")
            return {"ok": True, "album": _enrich_album_view(email, alb)}
        except KeyError:
            raise HTTPException(status_code=404, detail="Álbum o pistas no encontrados.")

    @router.put("/api/albums/{album_id}/tracks/{album_track_id}")
    async def update_album_track(
        album_id: str,
        album_track_id: str,
        payload: Dict[str, Any] = Body(...),
        current_user: Any = Depends(get_current_user_dep),
    ):
        email = _extract_email(current_user)
        try:
            alb = store.update_album_track(email, _safe_id(album_id), _safe_id(album_track_id), payload)
            schedule_studio_drive_sync_fn(False, "album_track_updated")
            return {"ok": True, "album": _enrich_album_view(email, alb)}
        except KeyError:
            raise HTTPException(status_code=404, detail="Pista no encontrada en el álbum.")

    @router.delete("/api/albums/{album_id}/tracks/{album_track_id}")
    async def remove_album_track(album_id: str, album_track_id: str, current_user: Any = Depends(get_current_user_dep)):
        email = _extract_email(current_user)
        try:
            alb = store.remove_track_from_album(email, _safe_id(album_id), _safe_id(album_track_id))
            schedule_studio_drive_sync_fn(False, "album_track_removed")
            return {"ok": True, "album": _enrich_album_view(email, alb)}
        except KeyError:
            raise HTTPException(status_code=404, detail="Referencia de pista no encontrada.")

    @router.post("/api/albums/{album_id}/cover/template")
    async def generate_album_template_cover(
        album_id: str,
        background_tasks: BackgroundTasks,
        payload: Dict[str, Any] = Body(default={}),
        current_user: Any = Depends(get_current_user_dep),
    ):
        email = _extract_email(current_user)
        alb = store.get_album(email, _safe_id(album_id))
        if not alb:
            raise HTTPException(status_code=404, detail="Álbum no encontrado.")
        kind = "back" if str((payload or {}).get("kind") or "front").lower() == "back" else "front"
        res = await asyncio.to_thread(
            alb_exp.render_template_cover,
            _user_slug(email),
            alb["album_id"],
            str((payload or {}).get("title") or alb["title"]),
            str((payload or {}).get("artist") or alb["primary_artist"]),
            template_id=str((payload or {}).get("template_id") or "studio_dark"),
            target_size=int((payload or {}).get("size") or 1600),
            bg1=(payload or {}).get("bg1"),
            bg2=(payload or {}).get("bg2"),
            accent_color=(payload or {}).get("accent_color"),
            text_color=(payload or {}).get("text_color"),
            font_style=str((payload or {}).get("font_style") or "sans"),
            text_position=str((payload or {}).get("text_position") or "bottom"),
            text_scale=float((payload or {}).get("text_scale") or 1.0),
            subtitle=str((payload or {}).get("subtitle") or (str(alb["year"]) if alb.get("year") else "")),
            kind=kind,
        )
        cover_url = f"/api/studio/covers/{res['filename']}"
        update_data = (
            {"back_cover_url": cover_url}
            if kind == "back"
            else {
                "cover_url": cover_url,
                "cover_meta": {
                    "filename": res["filename"],
                    "thumb_url": f"/api/studio/covers/{res['thumb_filename']}",
                    "native_width": res["native_width"],
                    "native_height": res["native_height"],
                    "output_width": res["output_width"],
                    "output_height": res["output_height"],
                    "is_upscaled": False,
                    "source_type": res["source_type"],
                },
            }
        )
        updated = store.update_album(email, alb["album_id"], update_data)
        background_tasks.add_task(
            _backup_cover_to_drive_async,
            email,
            alb["album_id"],
            res["file_path"],
            res["filename"],
            "back_cover_drive_id" if kind == "back" else "cover_drive_id",
        )
        schedule_studio_drive_sync_fn(False, "album_cover_template")
        return {"ok": True, "cover_url": cover_url, "cover_meta": res, "album": _enrich_album_view(email, updated)}

    @router.post("/api/albums/{album_id}/cover/upload")
    async def upload_album_cover(
        album_id: str,
        background_tasks: BackgroundTasks,
        file: UploadFile = File(...),
        size: int = Form(1600),
        overlay_title: str = Form(""),
        overlay_artist: str = Form(""),
        text_color: str = Form("#F8FAFC"),
        accent_color: str = Form("#818CF8"),
        font_style: str = Form("sans"),
        text_position: str = Form("bottom"),
        text_scale: float = Form(1.0),
        crop_x: float = Form(0.5),
        crop_y: float = Form(0.5),
        kind: str = Form("front"),
        current_user: Any = Depends(get_current_user_dep),
    ):
        email = _extract_email(current_user)
        alb = store.get_album(email, _safe_id(album_id))
        if not alb:
            raise HTTPException(status_code=404, detail="Álbum no encontrado.")
        img_bytes = await file.read(alb_exp.MAX_COVER_UPLOAD_BYTES + 1)
        if len(img_bytes) > alb_exp.MAX_COVER_UPLOAD_BYTES:
            raise HTTPException(status_code=413, detail="La imagen supera el límite máximo de 15 MB.")
        try:
            res = await asyncio.to_thread(
                alb_exp.process_uploaded_cover,
                img_bytes,
                alb["album_id"],
                target_size=size,
                overlay_title=overlay_title,
                overlay_artist=overlay_artist,
                text_color=text_color,
                accent_color=accent_color,
                font_style=font_style,
                text_position=text_position,
                text_scale=text_scale,
                crop_x=crop_x,
                crop_y=crop_y,
                kind="back" if kind == "back" else "front",
            )
        except ValueError as ve:
            raise HTTPException(status_code=400, detail=str(ve))

        cover_url = f"/api/studio/covers/{res['filename']}"
        update_data = (
            {"back_cover_url": cover_url}
            if kind == "back"
            else {
                "cover_url": cover_url,
                "cover_meta": {
                    "filename": res["filename"],
                    "thumb_url": f"/api/studio/covers/{res['thumb_filename']}",
                    "native_width": res["native_width"],
                    "native_height": res["native_height"],
                    "output_width": res["output_width"],
                    "output_height": res["output_height"],
                    "is_upscaled": res["is_upscaled"],
                    "resolution_disclosure": res["resolution_disclosure"],
                    "source_type": "user_upload",
                },
            }
        )
        updated = store.update_album(email, alb["album_id"], update_data)
        background_tasks.add_task(
            _backup_cover_to_drive_async,
            email,
            alb["album_id"],
            res["file_path"],
            res["filename"],
            "back_cover_drive_id" if kind == "back" else "cover_drive_id",
        )
        schedule_studio_drive_sync_fn(False, "album_cover_upload")
        return {"ok": True, "cover_url": cover_url, "cover_meta": res, "album": _enrich_album_view(email, updated)}

    @router.get("/api/studio/covers/{filename}")
    async def serve_studio_cover(filename: str, current_user: Any = Depends(get_current_user_dep)):
        # Validación estricta contra path traversal
        clean_name = os.path.basename(str(filename or ""))
        if not clean_name or clean_name != filename or not re.match(r"^[A-Za-z0-9_\-]+\.(?:jpg|jpeg|png|webp)$", clean_name, re.IGNORECASE):
            raise HTTPException(status_code=400, detail="Nombre de portada inválido.")
        path = os.path.join(alb_exp.COVERS_DIR, clean_name)
        if not os.path.exists(path):
            raise HTTPException(status_code=404, detail="Portada no encontrada.")
        return FileResponse(path, media_type="image/jpeg", headers={"Cache-Control": "private, max-age=3600"})

    @router.post("/api/albums/{album_id}/analyze")
    async def analyze_album_loudness(album_id: str, current_user: Any = Depends(get_current_user_dep)):
        email = _extract_email(current_user)
        alb = store.get_album(email, _safe_id(album_id))
        if not alb:
            raise HTTPException(status_code=404, detail="Álbum no encontrado.")
        rows = []
        lufs_vals = []
        dr_vals = []
        for at in alb.get("tracks") or []:
            tr = _find_authorized_track(email, at["track_id"])
            asset = None
            if at.get("master_asset_id"):
                asset = store.get_audio_asset(email, at["master_asset_id"])
            if not asset and at.get("selected_asset_id"):
                asset = store.get_audio_asset(email, at["selected_asset_id"])
            if not asset:
                asset = await _ensure_original_asset_registered(email, tr)
            an = store.get_audio_analysis(email, asset["asset_id"]) if asset else None
            if asset and not an:
                lp = await _ensure_asset_local_path(email, asset)
                if lp and os.path.exists(lp):
                    metrics = await hifi.analyze_audio_file(lp, asset["asset_id"], asset["provenance_category"], generate_spectrogram=False)
                    an = store.save_audio_analysis(email, asset["asset_id"], str(tr["id"]), metrics)
            lufs = (an or {}).get("integrated_lufs")
            if lufs is not None:
                lufs_vals.append(float(lufs))
            dr = (an or {}).get("dynamic_range_db")
            if dr is not None:
                dr_vals.append(float(dr))
            rows.append({
                "album_track_id": at["album_track_id"],
                "track_number": at["track_number"],
                "track_id": at["track_id"],
                "title": tr.get("title") or at["track_id"],
                "format": (an or asset or {}).get("format") or "mp3",
                "sample_rate": (an or asset or {}).get("sample_rate") or 0,
                "channels": (an or asset or {}).get("channels") or 2,
                "integrated_lufs": lufs,
                "true_peak_dbtp": (an or {}).get("true_peak_dbtp"),
                "lra": (an or {}).get("lra"),
                "dynamic_range_db": dr,
                "stereo_balance_db": (an or {}).get("stereo_balance_db"),
                "gain_offset_db": at.get("gain_offset_db", 0.0),
                "provenance_label": (asset or {}).get("provenance_label") or "Original comprimido",
            })

        avg_lufs = round(sum(lufs_vals) / len(lufs_vals), 2) if lufs_vals else None
        lufs_spread = round(max(lufs_vals) - min(lufs_vals), 2) if len(lufs_vals) >= 2 else 0.0
        for r in rows:
            r["delta_from_album_avg_lufs"] = round(r["integrated_lufs"] - avg_lufs, 2) if (avg_lufs is not None and r["integrated_lufs"] is not None) else None

        schedule_studio_drive_sync_fn(False, "album_analyzed")
        return {
            "album_id": alb["album_id"],
            "summary": {
                "tracks_analyzed": len(lufs_vals),
                "total_tracks": len(rows),
                "average_lufs": avg_lufs,
                "lufs_spread_db": lufs_spread,
                "average_dynamic_range_db": round(sum(dr_vals) / len(dr_vals), 2) if dr_vals else None,
                "coherence_rating": "Excelente" if lufs_spread <= 1.5 else ("Buena" if lufs_spread <= 3.0 else "Requiere nivelación de volumen"),
            },
            "tracks": rows,
        }

    async def _run_album_mastering_job(email: str, job_id: str, album_id: str, payload: Dict[str, Any]) -> Dict[str, Any]:
        alb = store.get_album(email, album_id)
        if not alb:
            store.update_mastering_job(job_id, email, status="failed", error_msg="Álbum no encontrado.")
            return store.get_mastering_job(email, job_id)
        store.update_album(email, album_id, {"status": "mastering"})
        store.update_mastering_job(job_id, email, status="running", progress_pct=5)

        global_profile = str(payload.get("profile_id") or "streaming_balanced")
        global_overrides = payload.get("params") if isinstance(payload.get("params"), dict) else {}
        selected_ids = set(str(x) for x in (payload.get("album_track_ids") or []))
        out_fmt = str(payload.get("output_format") or "wav").lower()
        if out_fmt not in ("wav", "flac", "mp3"):
            out_fmt = "wav"
        preserve_dynamics = bool(payload.get("preserve_original_dynamics", False))
        if preserve_dynamics:
            global_overrides = {**global_overrides, "comp_ratio": 1.2}

        tracks = [t for t in (alb.get("tracks") or []) if not selected_ids or t["album_track_id"] in selected_ids]
        total = max(1, len(tracks))
        item_states = []
        completed = 0
        errors = []

        for idx, at in enumerate(tracks, start=1):
            cur_job = store.get_mastering_job(email, job_id)
            if cur_job and cur_job.get("cancel_requested"):
                store.update_mastering_job(job_id, email, status="cancelled", items=item_states, error_msg="Masterización de álbum cancelada por el usuario.")
                return store.get_mastering_job(email, job_id)

            try:
                tr = _find_authorized_track(email, at["track_id"])
                store.update_mastering_job(
                    job_id, email,
                    current_track_id=str(tr["id"]),
                    current_track_title=str(tr.get("title") or ""),
                    progress_pct=min(95, int(((idx - 1) / total) * 90) + 5),
                )
                src_asset = store.get_audio_asset(email, at["selected_asset_id"]) if at.get("selected_asset_id") else None
                if not src_asset:
                    src_asset = await _ensure_original_asset_registered(email, tr)
                src_path = await _ensure_asset_local_path(email, src_asset) if src_asset else ""
                if not src_path or not os.path.exists(src_path):
                    raise FileNotFoundError("Archivo de audio origen no disponible.")

                prof = at.get("mastering_profile_override") or global_profile
                ov = {**global_overrides, **(at.get("mastering_params_override") or {})}
                if abs(float(at.get("gain_offset_db") or 0.0)) >= 0.05:
                    ov["gain_db"] = float(ov.get("gain_db") or 0.0) + float(at["gain_offset_db"])

                dest_dir = os.path.join(hifi.STUDIO_ASSETS_DIR, _user_slug(email), str(tr["id"]), "masters")
                os.makedirs(dest_dir, exist_ok=True)
                out_path = os.path.join(dest_dir, f"alb_{album_id[:8]}_{idx:02d}_{uuid.uuid4().hex[:8]}.{out_fmt}")

                res = await hifi.render_mastered_audio(
                    source_path=src_path,
                    output_path=out_path,
                    profile_id=prof,
                    overrides=ov,
                    output_format=out_fmt,
                )
                master_asset = store.upsert_audio_asset(
                    email,
                    {
                        "track_id": str(tr["id"]),
                        "role": "master",
                        "origin": "rodrix_album_mastering",
                        "provenance_category": "professional_master",
                        "provenance_verification_level": "processed_by_rodrix_mastering",
                        "format": res["format"],
                        "codec": res["meta"]["codec"],
                        "sample_rate": res["meta"]["sample_rate"],
                        "bit_depth": res["meta"]["bit_depth"],
                        "bitrate": res["meta"]["bitrate"],
                        "channels": res["meta"]["channels"],
                        "duration_sec": res["meta"]["duration_sec"],
                        "size_bytes": res["meta"]["size_bytes"],
                        "sha256": res["sha256"],
                        "local_path": res["output_path"],
                        "processing_status": "ready",
                        "source_asset_id": src_asset["asset_id"],
                        "processing_applied": {"album_id": album_id, "profile_id": prof, "params": res["params_applied"]},
                        "label": f"Master Álbum ({alb['title'][:24]} • {res['format'].upper()})",
                    },
                )
                an_m = await hifi.analyze_audio_file(res["output_path"], master_asset["asset_id"], "professional_master", generate_spectrogram=False)
                store.save_audio_analysis(email, master_asset["asset_id"], str(tr["id"]), an_m)
                store.update_album_track(email, album_id, at["album_track_id"], {"master_asset_id": master_asset["asset_id"], "status": "mastered"})
                await _backup_asset_to_drive_async(email, master_asset, "Masters")
                completed += 1
                item_states.append({"album_track_id": at["album_track_id"], "track_id": at["track_id"], "status": "completed", "master_asset_id": master_asset["asset_id"], "integrated_lufs": an_m.get("integrated_lufs")})
            except Exception as e:
                errors.append(f"Pista {idx}: {e}")
                item_states.append({"album_track_id": at["album_track_id"], "track_id": at["track_id"], "status": "failed", "error": str(e)[:200]})
            store.update_mastering_job(job_id, email, completed_items=completed, items=item_states, progress_pct=min(98, int((idx / total) * 95)))

        final_status = "completed" if completed == len(tracks) else ("completed_with_warnings" if completed > 0 else "failed")
        if completed > 0:
            store.update_album(email, album_id, {"status": "ready_to_publish"})
        store.update_mastering_job(
            job_id,
            email,
            status=final_status,
            progress_pct=100,
            completed_items=completed,
            items=item_states,
            result={"completed": completed, "total": len(tracks), "errors": errors},
            error_msg="; ".join(errors[:3]) if errors else "",
        )
        schedule_studio_drive_sync_fn(False, "album_mastered")
        return store.get_mastering_job(email, job_id)

    @router.post("/api/albums/{album_id}/master")
    async def master_album(
        album_id: str,
        payload: Dict[str, Any] = Body(default={}),
        current_user: Any = Depends(get_current_user_dep),
    ):
        email = _extract_email(current_user)
        alb = store.get_album(email, _safe_id(album_id))
        if not alb:
            raise HTTPException(status_code=404, detail="Álbum no encontrado.")
        if not alb.get("tracks"):
            raise HTTPException(status_code=400, detail="Agregá al menos una canción al álbum antes de masterizar.")
        wait_sync = bool((payload or {}).get("wait", False))
        job = store.create_mastering_job(
            email,
            scope="album",
            target_id=alb["album_id"],
            profile_id=str((payload or {}).get("profile_id") or "streaming_balanced"),
            params=payload or {},
            items=[{"album_track_id": t["album_track_id"], "track_id": t["track_id"], "status": "queued"} for t in alb["tracks"]],
        )
        if wait_sync:
            final_job = await _run_album_mastering_job(email, job["job_id"], alb["album_id"], payload or {})
            return {"ok": final_job["status"] in ("completed", "completed_with_warnings"), "job": final_job}
        asyncio.create_task(_run_album_mastering_job(email, job["job_id"], alb["album_id"], payload or {}))
        return {"ok": True, "job": job}

    async def _resolve_tracks_for_export(email: str, album_meta: Dict[str, Any], track_entries: List[Dict[str, Any]], use_masters: bool = True) -> List[Dict[str, Any]]:
        lib_map = {str(t.get("id")): t for t in _get_authorized_library(email)}
        resolved = []
        for idx, entry in enumerate(track_entries, start=1):
            tid = str(entry["track_id"])
            lib_tr = lib_map.get(tid) or {}
            asset = None
            if use_masters and entry.get("master_asset_id"):
                asset = store.get_audio_asset(email, entry["master_asset_id"])
            if not asset and entry.get("selected_asset_id"):
                asset = store.get_audio_asset(email, entry["selected_asset_id"])
            if not asset and lib_tr:
                asset = await _ensure_original_asset_registered(email, lib_tr)
            lp = await _ensure_asset_local_path(email, asset) if asset else ""
            an = store.get_audio_analysis(email, asset["asset_id"]) if asset else None
            an_clean = {k: v for k, v in (an or {}).items() if k not in ("waveform_peaks", "spectrum_bins", "spectrogram_path")}
            resolved.append({
                "track_number": int(entry.get("track_number") or idx),
                "title": entry.get("title") or lib_tr.get("title") or f"Track {idx}",
                "duration_sec": float(entry.get("duration_sec") or (asset or {}).get("duration_sec") or lib_tr.get("duration") or 0.0),
                "lyrics": entry.get("lyrics") or lib_tr.get("lyrics") or "",
                "local_audio_path": lp,
                "audio_format": (asset or {}).get("format") or "mp3",
                "provenance_category": (asset or {}).get("provenance_category") or "compressed_original",
                "analysis": an_clean,
            })
        return resolved

    async def _run_export_job(email: str, export_id: str, album_meta: Dict[str, Any], track_entries: List[Dict[str, Any]], options: Dict[str, Any]) -> Dict[str, Any]:
        store.update_export_job(export_id, email, status="running", progress_pct=5)
        try:
            use_masters = str(options.get("source_version") or "masters_or_original") != "originals_only"
            resolved = await _resolve_tracks_for_export(email, album_meta, track_entries, use_masters=use_masters)
            meta_copy = dict(album_meta)
            # Resolver rutas locales de portadas si existen
            for url_key, lp_key in (("cover_url", "cover_local_path"), ("back_cover_url", "back_cover_local_path")):
                u = str(meta_copy.get(url_key) or "")
                if u.startswith("/api/studio/covers/"):
                    fname = os.path.basename(u)
                    cand = os.path.join(alb_exp.COVERS_DIR, fname)
                    if os.path.exists(cand):
                        meta_copy[lp_key] = cand

            def _prog(pct: int):
                store.update_export_job(export_id, email, progress_pct=pct)

            res = await alb_exp.build_album_zip_package(meta_copy, resolved, options, progress_cb=_prog)
            store.update_export_job(
                export_id,
                email,
                status="completed",
                progress_pct=100,
                output_path=res["zip_path"],
                output_filename=res["zip_filename"],
                output_size_bytes=res["size_bytes"],
                warnings=res["warnings"],
            )
            return store.get_export_job(email, export_id)
        except Exception as e:
            store.update_export_job(export_id, email, status="failed", error_msg=str(e)[:400])
            return store.get_export_job(email, export_id)

    @router.post("/api/albums/{album_id}/export")
    async def export_album_zip(
        album_id: str,
        payload: Dict[str, Any] = Body(default={}),
        current_user: Any = Depends(get_current_user_dep),
    ):
        email = _extract_email(current_user)
        alb = store.get_album(email, _safe_id(album_id))
        if not alb:
            raise HTTPException(status_code=404, detail="Álbum no encontrado.")
        if not alb.get("tracks"):
            raise HTTPException(status_code=400, detail="El álbum no tiene pistas para exportar.")
        opts = dict(payload or {})
        fmt_mode = str(opts.get("format_mode") or "original").lower()
        wait_sync = bool(opts.get("wait", False))
        job = store.create_export_job(email, alb["album_id"], "", fmt_mode, opts)
        if wait_sync:
            final_job = await _run_export_job(email, job["export_id"], alb, alb["tracks"], opts)
            safe_job = {k: v for k, v in final_job.items() if k != "output_path"}
            safe_job["download_url"] = f"/api/albums/exports/{final_job['export_id']}/download" if final_job["status"] == "completed" else ""
            return {"ok": final_job["status"] == "completed", "job": safe_job}
        asyncio.create_task(_run_export_job(email, job["export_id"], alb, alb["tracks"], opts))
        return {"ok": True, "job": {k: v for k, v in job.items() if k != "output_path"}}

    @router.post("/api/albums/{album_id}/publish")
    async def publish_album_to_discography(
        album_id: str,
        payload: Dict[str, Any] = Body(default={}),
        current_user: Any = Depends(get_current_user_dep),
    ):
        email = _extract_email(current_user)
        alb = store.get_album(email, _safe_id(album_id))
        if not alb:
            raise HTTPException(status_code=404, detail="Álbum no encontrado.")
        if not alb.get("tracks"):
            raise HTTPException(status_code=400, detail="Agregá al menos una canción antes de publicar en Mi Discografía.")
        enriched = _enrich_album_view(email, alb)
        artist_prof = store.get_artist(email, alb["artist_profile_id"]) if alb.get("artist_profile_id") else None
        # Construir snapshot INMUTABLE del estado exacto al momento de publicar
        snapshot = {
            "album_id": alb["album_id"],
            "title": enriched["title"],
            "primary_artist": enriched["primary_artist"] or (artist_prof["artist_name"] if artist_prof else ""),
            "featured_artists": enriched["featured_artists"],
            "artist_profile": artist_prof,
            "release_type": enriched["release_type"],
            "genre": enriched["genre"],
            "subgenre": enriched["subgenre"],
            "year": enriched["year"],
            "release_date": enriched["release_date"],
            "language": enriched["language"],
            "description": enriched["description"],
            "artistic_concept": enriched["artistic_concept"],
            "producer": enriched["producer"],
            "composer": enriched["composer"],
            "lyricist": enriched["lyricist"],
            "record_label": enriched["record_label"],
            "rights_credits": enriched["rights_credits"],
            "cover_url": enriched["cover_url"],
            "cover_meta": enriched["cover_meta"],
            "back_cover_url": enriched["back_cover_url"],
            "isrc": enriched["isrc"],
            "upc": enriched["upc"],
            "playback_prefs": enriched["playback_prefs"],
            "total_duration_sec": enriched["total_duration_sec"],
            "quality_summary": enriched["quality_summary"],
            "tracks": [
                {
                    "track_number": t["track_number"],
                    "track_id": t["track_id"],
                    "title": t["title"],
                    "duration_sec": t["duration_sec"],
                    "selected_asset_id": t.get("selected_asset_id") or "",
                    "master_asset_id": t.get("master_asset_id") or "",
                    "audio_url": t["audio_url"],
                    "image_url": t["image_url"],
                    "lyrics": t["lyrics"],
                    "version_label": t["version_label"],
                    "quality_label": t["quality_label"],
                    "format": t["format"],
                    "sample_rate": t["sample_rate"],
                    "bit_depth": t["bit_depth"],
                    "integrated_lufs": t["integrated_lufs"],
                    "true_peak_dbtp": t["true_peak_dbtp"],
                }
                for t in enriched["tracks"]
            ],
        }
        edition = store.publish_album_edition(
            owner_email=email,
            album_id=alb["album_id"],
            snapshot=snapshot,
            edition_type=str((payload or {}).get("edition_type") or "original"),
            edition_label=str((payload or {}).get("edition_label") or ""),
            parent_edition_id=str((payload or {}).get("parent_edition_id") or ""),
        )
        schedule_studio_drive_sync_fn(True, "discography_published")
        return {"ok": True, "edition": edition}

    # ------------------------------------------------------------------
    # 4. PERFILES ARTÍSTICOS Y MI DISCOGRAFÍA
    # ------------------------------------------------------------------
    @router.get("/api/artists")
    async def list_artists(current_user: Any = Depends(get_current_user_dep)):
        email = _extract_email(current_user)
        return {"artists": store.list_artists(email)}

    @router.post("/api/artists")
    async def create_artist(payload: Dict[str, Any] = Body(...), current_user: Any = Depends(get_current_user_dep)):
        email = _extract_email(current_user)
        try:
            art = store.create_or_update_artist(email, payload)
            schedule_studio_drive_sync_fn(False, "artist_created")
            return {"ok": True, "artist": art}
        except ValueError as ve:
            raise HTTPException(status_code=400, detail=str(ve))

    @router.put("/api/artists/{artist_id}")
    async def update_artist(artist_id: str, payload: Dict[str, Any] = Body(...), current_user: Any = Depends(get_current_user_dep)):
        email = _extract_email(current_user)
        try:
            art = store.create_or_update_artist(email, payload, artist_id=_safe_id(artist_id))
            schedule_studio_drive_sync_fn(False, "artist_updated")
            return {"ok": True, "artist": art}
        except KeyError:
            raise HTTPException(status_code=404, detail="Perfil artístico no encontrado.")
        except ValueError as ve:
            raise HTTPException(status_code=400, detail=str(ve))

    @router.delete("/api/artists/{artist_id}")
    async def delete_artist(artist_id: str, current_user: Any = Depends(get_current_user_dep)):
        email = _extract_email(current_user)
        if not store.delete_artist(email, _safe_id(artist_id)):
            raise HTTPException(status_code=404, detail="Perfil artístico no encontrado.")
        schedule_studio_drive_sync_fn(False, "artist_deleted")
        return {"ok": True}

    @router.post("/api/artists/{artist_id}/media")
    async def upload_artist_media(
        artist_id: str,
        kind: str = Form("photo"),
        file: UploadFile = File(...),
        current_user: Any = Depends(get_current_user_dep),
    ):
        email = _extract_email(current_user)
        art = store.get_artist(email, _safe_id(artist_id))
        if not art:
            raise HTTPException(status_code=404, detail="Perfil artístico no encontrado.")
        img_bytes = await file.read(alb_exp.MAX_COVER_UPLOAD_BYTES + 1)
        try:
            res = await asyncio.to_thread(
                alb_exp.process_uploaded_cover,
                img_bytes,
                f"artist_{art['artist_id']}",
                target_size=800,
                kind="logo" if kind == "logo" else "photo",
            )
        except ValueError as ve:
            raise HTTPException(status_code=400, detail=str(ve))
        url = f"/api/studio/covers/{res['filename']}"
        upd_payload = dict(art)
        if kind == "logo":
            upd_payload["logo_url"] = url
        else:
            upd_payload["photo_url"] = url
        updated = store.create_or_update_artist(email, upd_payload, artist_id=art["artist_id"])
        schedule_studio_drive_sync_fn(False, "artist_media")
        return {"ok": True, "url": url, "artist": updated}

    @router.get("/api/discography/stats")
    async def discography_stats(current_user: Any = Depends(get_current_user_dep)):
        email = _extract_email(current_user)
        lib = _get_authorized_library(email)
        assets = store.list_audio_assets(email)
        editions = store.list_discography_editions(email, include_archived=True)

        albums_n = sum(1 for e in editions if e["release_type"] == "album")
        singles_n = sum(1 for e in editions if e["release_type"] == "single")
        eps_n = sum(1 for e in editions if e["release_type"] == "ep")
        total_dur = sum(float(e.get("total_duration_sec") or 0.0) for e in editions)
        masters_n = sum(1 for a in assets if a["role"] == "master" or a["provenance_category"] == "professional_master")
        wav_n = sum(1 for a in assets if a["format"] == "wav")
        compressed_n = sum(1 for a in assets if a["provenance_category"] == "compressed_original")
        verified_lossless_n = sum(1 for a in assets if a["provenance_category"] == "verified_lossless_original")
        provider_wav_n = sum(1 for a in assets if a["provenance_category"] == "provider_wav")
        total_bytes = sum(int(a.get("size_bytes") or 0) for a in assets)

        return {
            "stats": {
                "songs_count": len(lib),
                "albums_count": albums_n,
                "singles_count": singles_n,
                "eps_count": eps_n,
                "total_editions": len(editions),
                "total_discography_duration_sec": round(total_dur, 2),
                "masters_count": masters_n,
                "wav_files_count": wav_n,
                "provider_wav_count": provider_wav_n,
                "compressed_originals_count": compressed_n,
                "verified_lossless_count": verified_lossless_n,
                "tracked_storage_bytes": total_bytes,
            },
            "recent_productions": [
                {
                    "edition_id": e["edition_id"],
                    "title": e["title"],
                    "primary_artist": e["primary_artist"],
                    "edition_label": e["edition_label"],
                    "release_type": e["release_type"],
                    "year": e["year"],
                    "cover_url": e["cover_url"],
                    "published_at": e["published_at"],
                }
                for e in editions[:6]
            ],
        }

    @router.get("/api/discography")
    async def list_discography(
        release_type: str = Query("all"),
        artist: str = Query(""),
        year: Optional[int] = Query(None),
        genre: str = Query(""),
        status: str = Query("all"),
        q: str = Query(""),
        sort: str = Query("newest"),
        current_user: Any = Depends(get_current_user_dep),
    ):
        email = _extract_email(current_user)
        items = store.list_discography_editions(email, include_archived=(status != "published"))

        rt = str(release_type or "all").strip().lower()
        if rt and rt != "all":
            items = [x for x in items if str(x.get("release_type") or "").lower() == rt]
        if status in ("published", "archived"):
            items = [x for x in items if x.get("status") == status]
        if artist.strip():
            a_low = artist.strip().lower()
            items = [x for x in items if a_low in str(x.get("primary_artist") or "").lower()]
        if year is not None:
            items = [x for x in items if x.get("year") == year]
        if genre.strip():
            g_low = genre.strip().lower()
            items = [x for x in items if g_low in str(x.get("genre") or "").lower()]
        if q.strip():
            q_low = q.strip().lower()
            items = [
                x for x in items
                if q_low in str(x.get("title") or "").lower()
                or q_low in str(x.get("primary_artist") or "").lower()
                or q_low in str(x.get("genre") or "").lower()
                or q_low in str(x.get("edition_label") or "").lower()
            ]

        if sort == "oldest":
            items.sort(key=lambda x: x.get("published_at") or "")
        elif sort == "alpha":
            items.sort(key=lambda x: str(x.get("title") or "").lower())
        elif sort == "release_date":
            items.sort(key=lambda x: (x.get("release_date") or str(x.get("year") or "")), reverse=True)
        elif sort == "duration":
            items.sort(key=lambda x: float(x.get("total_duration_sec") or 0.0), reverse=True)
        elif sort == "tracks":
            items.sort(key=lambda x: int(x.get("track_count") or 0), reverse=True)
        else:
            items.sort(key=lambda x: x.get("published_at") or "", reverse=True)

        return {"editions": items, "total": len(items)}

    @router.get("/api/discography/{edition_id}")
    async def get_discography_edition(edition_id: str, current_user: Any = Depends(get_current_user_dep)):
        email = _extract_email(current_user)
        ed = store.get_discography_edition(email, _safe_id(edition_id))
        if not ed:
            raise HTTPException(status_code=404, detail="Producción no encontrada en Mi Discografía.")
        all_eds = store.list_discography_editions(email, include_archived=True)
        siblings = [
            {
                "edition_id": x["edition_id"],
                "edition_type": x["edition_type"],
                "edition_label": x["edition_label"],
                "version_number": x["version_number"],
                "status": x["status"],
                "published_at": x["published_at"],
            }
            for x in all_eds
            if x["release_id"] == ed["release_id"]
        ]
        siblings.sort(key=lambda x: x["version_number"])
        return {"edition": ed, "related_editions": siblings}

    @router.put("/api/discography/{edition_id}/status")
    async def set_discography_edition_status(edition_id: str, payload: Dict[str, Any] = Body(...), current_user: Any = Depends(get_current_user_dep)):
        email = _extract_email(current_user)
        st = str(payload.get("status") or "published").lower()
        if st not in ("published", "archived"):
            raise HTTPException(status_code=400, detail="Estado inválido (use 'published' o 'archived').")
        upd = store.set_edition_status(email, _safe_id(edition_id), st)
        if not upd:
            raise HTTPException(status_code=404, detail="Edición no encontrada.")
        schedule_studio_drive_sync_fn(False, "edition_status")
        return {"ok": True, "edition": upd}

    @router.delete("/api/discography/{edition_id}")
    async def delete_discography_edition(edition_id: str, current_user: Any = Depends(get_current_user_dep)):
        email = _extract_email(current_user)
        if not store.delete_discography_edition(email, _safe_id(edition_id)):
            raise HTTPException(status_code=404, detail="Publicación no encontrada.")
        schedule_studio_drive_sync_fn(False, "edition_deleted")
        return {"ok": True, "deleted": True, "original_tracks_preserved": True}

    @router.post("/api/discography/{edition_id}/open-in-studio")
    async def open_edition_in_album_studio(
        edition_id: str,
        payload: Dict[str, Any] = Body(default={}),
        current_user: Any = Depends(get_current_user_dep),
    ):
        """
        Abre la producción en Album Studio para editar o preparar una nueva edición
        SIN alterar jamás la edición publicada inmutable.
        """
        email = _extract_email(current_user)
        ed = store.get_discography_edition(email, _safe_id(edition_id))
        if not ed:
            raise HTTPException(status_code=404, detail="Edición no encontrada.")
        create_new_copy = bool((payload or {}).get("as_new_edition", False))
        existing_alb = store.get_album(email, ed["album_id"])
        if existing_alb and not create_new_copy:
            return {"ok": True, "album": _enrich_album_view(email, existing_alb), "parent_edition_id": ed["edition_id"]}

        snap = ed.get("snapshot") or {}
        new_title = str((payload or {}).get("title") or f"{ed['title']} ({(payload or {}).get('edition_label') or 'Nueva Edición'})")[:160]
        created = store.create_album(
            email,
            {
                "artist_profile_id": ed.get("artist_profile_id") or "",
                "release_type": snap.get("release_type") or ed["release_type"],
                "title": new_title,
                "primary_artist": snap.get("primary_artist") or ed["primary_artist"],
                "featured_artists": snap.get("featured_artists") or "",
                "genre": snap.get("genre") or ed["genre"],
                "subgenre": snap.get("subgenre") or "",
                "year": snap.get("year") or ed["year"],
                "release_date": snap.get("release_date") or ed["release_date"],
                "language": snap.get("language") or "es",
                "description": snap.get("description") or "",
                "artistic_concept": snap.get("artistic_concept") or "",
                "producer": snap.get("producer") or "",
                "composer": snap.get("composer") or "",
                "lyricist": snap.get("lyricist") or "",
                "record_label": snap.get("record_label") or "",
                "rights_credits": snap.get("rights_credits") or "",
                "cover_url": snap.get("cover_url") or ed["cover_url"],
                "cover_meta": snap.get("cover_meta") or {},
                "back_cover_url": snap.get("back_cover_url") or "",
                "status": "draft",
            },
        )
        snap_tracks = snap.get("tracks") or []
        if snap_tracks:
            store.add_tracks_to_album(
                email,
                created["album_id"],
                [
                    {
                        "track_id": t["track_id"],
                        "selected_asset_id": t.get("selected_asset_id") or "",
                        "master_asset_id": t.get("master_asset_id") or "",
                    }
                    for t in snap_tracks
                ],
            )
        schedule_studio_drive_sync_fn(False, "edition_opened_in_studio")
        return {"ok": True, "album": _enrich_album_view(email, store.get_album(email, created["album_id"])), "parent_edition_id": ed["edition_id"]}

    @router.post("/api/discography/{edition_id}/export")
    async def export_discography_edition_zip(
        edition_id: str,
        payload: Dict[str, Any] = Body(default={}),
        current_user: Any = Depends(get_current_user_dep),
    ):
        email = _extract_email(current_user)
        ed = store.get_discography_edition(email, _safe_id(edition_id))
        if not ed:
            raise HTTPException(status_code=404, detail="Edición no encontrada.")
        snap = ed.get("snapshot") or {}
        snap_tracks = snap.get("tracks") or []
        if not snap_tracks:
            raise HTTPException(status_code=400, detail="La edición no contiene pistas exportables.")
        opts = dict(payload or {})
        fmt_mode = str(opts.get("format_mode") or "original").lower()
        wait_sync = bool(opts.get("wait", False))
        job = store.create_export_job(email, ed["album_id"], ed["edition_id"], fmt_mode, opts)
        if wait_sync:
            final_job = await _run_export_job(email, job["export_id"], snap, snap_tracks, opts)
            safe_job = {k: v for k, v in final_job.items() if k != "output_path"}
            safe_job["download_url"] = f"/api/albums/exports/{final_job['export_id']}/download" if final_job["status"] == "completed" else ""
            return {"ok": final_job["status"] == "completed", "job": safe_job}
        asyncio.create_task(_run_export_job(email, job["export_id"], snap, snap_tracks, opts))
        return {"ok": True, "job": {k: v for k, v in job.items() if k != "output_path"}}

    # =========================================================================
    # 5. RODRIX MULTI-ENGINE — CATÁLOGO, SALDO, COSTOS Y COMPARADOR DE MOTORES
    # =========================================================================

    def _enrich_comparison_view(email: str, comp: Dict[str, Any]) -> Dict[str, Any]:
        if not comp:
            return comp
        out = dict(comp)
        accessible = {str(t.get("id")): t for t in _get_authorized_library(email) if isinstance(t, dict) and t.get("id")}
        enriched_entries = []
        changed = False
        for entry in (out.get("entries") or []):
            if not isinstance(entry, dict):
                continue
            e = dict(entry)
            tid = str(e.get("track_id") or "").strip()
            task_id = str(e.get("task_id") or "").strip()
            # Sincronizar automáticamente estado desde TASKS en memoria si existe
            if task_id and tasks_ref is not None and task_id in tasks_ref:
                tk = tasks_ref[task_id]
                tk_st = str(tk.get("status") or "").upper()
                if tk_st == "COMPLETED" and tk.get("tracks"):
                    t0 = tk["tracks"][0]
                    if not tid and t0.get("id"):
                        tid = str(t0["id"])
                        e["track_id"] = tid
                        changed = True
                    if tk.get("generation_time_sec") is not None and not e.get("generation_time_sec"):
                        e["generation_time_sec"] = tk.get("generation_time_sec")
                        changed = True
                    if e.get("status") != "completed":
                        e["status"] = "completed"
                        changed = True
                elif tk_st in ("ERROR", "FAILED", "CANCELLED"):
                    e["status"] = "failed"
                    e["error"] = str(tk.get("detail") or "Error en generación")
                    changed = True

            # Adjuntar métricas técnicas reales desde biblioteca + Rodrix Hi-Fi
            tech: Dict[str, Any] = {}
            if tid and tid in accessible:
                trk = mengine.enrich_track_engine_metadata(accessible[tid])
                e["track_title"] = trk.get("title") or e.get("track_title") or ""
                e["audio_url"] = trk.get("audio_url") or ""
                e["generation_time_sec"] = e.get("generation_time_sec") or trk.get("generation_time_sec")
                e["model_reported"] = trk.get("engine_reported") or trk.get("model") or ""
                e["credits_consumed"] = trk.get("credits_consumed")
                assets = store.list_audio_assets(email, tid)
                orig = next((a for a in assets if a.get("is_immutable_original")), assets[0] if assets else None)
                an = store.get_audio_analysis(email, orig["asset_id"]) if orig else store.get_latest_track_analysis(email, tid)
                tech = {
                    "duration_sec": (orig or {}).get("duration_sec") or trk.get("duration") or 0,
                    "format": (orig or {}).get("format") or trk.get("original_format") or "mp3",
                    "codec": (orig or {}).get("codec") or "",
                    "sample_rate": (orig or {}).get("sample_rate") or 0,
                    "bitrate_kbps": round(float((orig or {}).get("bitrate_kbps") or 0), 1) if (orig or {}).get("bitrate_kbps") else 0,
                    "lufs": (an or {}).get("integrated_lufs"),
                    "true_peak_dbtp": (an or {}).get("true_peak_dbtp"),
                    "lra": (an or {}).get("lra"),
                    "provenance_category": (orig or {}).get("provenance_category") or trk.get("audio_quality") or "compressed_original",
                    "provenance_label": studio_store.PROVENANCE_LABELS_ES.get(
                        (orig or {}).get("provenance_category") or trk.get("audio_quality") or "compressed_original",
                        "Original comprimido",
                    ),
                    "has_analysis": bool(an),
                }
                e["technical"] = tech
            enriched_entries.append(e)
        if changed:
            store.update_engine_comparison(email, out["comparison_id"], entries=enriched_entries)
        out["entries"] = enriched_entries
        return out

    @router.get("/api/engines/catalog")
    async def api_engines_catalog(current_user: Any = Depends(get_current_user_dep)):
        _ = _extract_email(current_user)
        return JSONResponse(
            content={
                "ok": True,
                "default_engine_id": mengine.DEFAULT_ENGINE_ID,
                "engines": [e for e in mengine.list_all_engines_public() if e.get("engine_id") in ('udio_suno_v6', 'udio_suno_v6_mini', 'udio_suno_v6_wild', 'udio_minimax_music') and e.get("provider_id") == "udioapi_pro"],
                "status_labels": mengine.STATUS_LABELS_ES,
                "rating_criteria": [
                    {"key": k, "label": lbl} for k, lbl in mengine.SUBJECTIVE_RATING_CRITERIA
                ],
            },
            headers={"Cache-Control": "no-store, no-cache, must-revalidate"},
        )

    @router.get("/api/engines/balance")
    async def api_engines_balance(
        refresh: bool = Query(False),
        current_user: Any = Depends(get_current_user_dep),
    ):
        _ = _extract_email(current_user)
        balances = await mengine.query_provider_balances(force_refresh=refresh)
        return JSONResponse(
            content={"ok": True, "balances": {k: v for k, v in balances.items() if k == "udioapi_pro"}},
            headers={"Cache-Control": "no-store, no-cache, must-revalidate"},
        )

    @router.post("/api/engines/estimate")
    async def api_engines_estimate(
        payload: Dict[str, Any] = Body(...),
        current_user: Any = Depends(get_current_user_dep),
    ):
        _ = _extract_email(current_user)
        engine_ids = payload.get("engine_ids") or []
        if isinstance(engine_ids, str):
            engine_ids = [engine_ids]
        if not engine_ids:
            engine_ids = [mengine.DEFAULT_ENGINE_ID]
        for raw in engine_ids:
            eid = mengine.resolve_engine_id(str(raw))
            if mengine is None or eid not in ('udio_suno_v6', 'udio_suno_v6_mini', 'udio_suno_v6_wild', 'udio_minimax_music') or mengine.get_engine_spec(eid).get("provider_id") != "udioapi_pro":
                raise HTTPException(status_code=400, detail="Motor no autorizado: solo UdioAPI Pro v2.")
        dur_min = float(payload.get("duration_minutes") or 3.0)
        include_wav = bool(payload.get("include_wav", False))
        est = mengine.estimate_generation_cost(engine_ids, duration_minutes=dur_min, include_wav=include_wav)

        # Evaluar compatibilidad de parámetros si se adjuntaron
        compat_checks = {}
        for eid in engine_ids:
            reid = mengine.resolve_engine_id(eid)
            ok_req, errs, warns = mengine.validate_generation_request(
                reid,
                is_instrumental=bool(payload.get("is_instrumental", False)),
                is_auto_lyrics=bool(payload.get("is_auto_lyrics", False)),
                lyrics=str(payload.get("lyrics") or ""),
                style=str(payload.get("style") or ""),
                has_audio_reference=bool(payload.get("has_audio_reference", False)),
                target_duration_sec=int(payload.get("target_duration_sec") or 0) or None,
            )
            compat_checks[reid] = {"ok": ok_req, "errors": errs, "warnings": warns}

        return JSONResponse(
            content={"ok": True, "estimate": est, "compatibility_checks": compat_checks},
            headers={"Cache-Control": "no-store, no-cache, must-revalidate"},
        )

    @router.get("/api/engines/comparisons")
    async def api_list_engine_comparisons(current_user: Any = Depends(get_current_user_dep)):
        email = _extract_email(current_user)
        items = [
            _enrich_comparison_view(email, c)
            for c in store.list_engine_comparisons(email, limit=30)
        ]
        return {"ok": True, "comparisons": items}

    @router.post("/api/engines/comparisons")
    async def api_create_engine_comparison(
        background_tasks: BackgroundTasks,
        payload: Dict[str, Any] = Body(...),
        current_user: Any = Depends(get_current_user_dep),
    ):
        email = _extract_email(current_user)
        raw_eids = payload.get("engine_ids") or []
        if not isinstance(raw_eids, list) or len(raw_eids) < 2:
            raise HTTPException(status_code=400, detail="Seleccioná al menos 2 motores musicales para crear una comparación.")
        clean_eids: List[str] = []
        for raw in raw_eids:
            eid = mengine.resolve_engine_id(str(raw))
            if mengine is None or eid not in ('udio_suno_v6', 'udio_suno_v6_mini', 'udio_suno_v6_wild', 'udio_minimax_music') or mengine.get_engine_spec(eid).get("provider_id") != "udioapi_pro":
                raise HTTPException(status_code=400, detail="Motor no autorizado: solo UdioAPI Pro v2.")
            if eid not in clean_eids:
                clean_eids.append(eid)
        if len(clean_eids) < 2:
            raise HTTPException(status_code=400, detail="Debes elegir al menos 2 motores distintos para comparar.")

        title = str(payload.get("title") or "Comparación Multi-Engine").strip()[:100]
        style = str(payload.get("style") or "").strip()
        lyrics = str(payload.get("lyrics") or "").strip()
        is_instr = bool(payload.get("is_instrumental", False))
        launch_tasks = bool(payload.get("launch_tasks", False))
        confirm_cost = bool(payload.get("confirm_total_cost", False))

        est = mengine.estimate_generation_cost(clean_eids, duration_minutes=float(payload.get("duration_minutes") or 3.0))

        # Si se solicita lanzar generaciones reales, exigir confirmación explícita y disponibilidad real de TODOS los motores
        if launch_tasks:
            if not confirm_cost:
                raise HTTPException(
                    status_code=400,
                    detail="Confirmación explícita requerida (`confirm_total_cost: true`) antes de iniciar generaciones en múltiples motores.",
                )
            for eid in clean_eids:
                ok_req, errs, _ = mengine.validate_generation_request(
                    eid,
                    is_instrumental=is_instr,
                    is_auto_lyrics=False,
                    lyrics=lyrics,
                    style=style,
                    has_audio_reference=False,
                )
                if not ok_req:
                    raise HTTPException(status_code=400, detail=errs[0])

        entries: List[Dict[str, Any]] = []
        linked_map = payload.get("linked_tracks") if isinstance(payload.get("linked_tracks"), dict) else {}

        for eid in clean_eids:
            spec = mengine.get_engine_spec(eid)
            tid = str(linked_map.get(eid) or "").strip()
            task_id = ""
            st = "linked" if tid else ("running" if launch_tasks else "draft")
            if launch_tasks and callable(launch_engine_task_fn):
                res_task = launch_engine_task_fn(
                    background_tasks=background_tasks,
                    owner_email=email,
                    engine_id=eid,
                    title=f"{title} [{spec['commercial_name']}]"[:100],
                    style=style,
                    lyrics=lyrics,
                    is_instrumental=is_instr,
                    vocal_gender=str(payload.get("vocal_gender") or "random"),
                    exclude_styles=str(payload.get("exclude_styles") or ""),
                )
                task_id = str(res_task.get("task_id") or "")
            entries.append({
                "engine_id": eid,
                "commercial_name": spec["commercial_name"],
                "version": spec["version"],
                "provider_name": spec["provider_name"],
                "model_id": spec["model_id"],
                "credits_estimated": (spec.get("pricing") or {}).get("credits_per_request"),
                "usd_min": (spec.get("pricing") or {}).get("usd_per_request_min"),
                "usd_max": (spec.get("pricing") or {}).get("usd_per_request_max"),
                "task_id": task_id,
                "track_id": tid,
                "status": st,
                "generation_time_sec": None,
            })

        comp = store.create_engine_comparison(
            email,
            title=title,
            prompt_style=style,
            prompt_lyrics=lyrics,
            is_instrumental=is_instr,
            engine_ids=clean_eids,
            entries=entries,
            estimated_cost=est,
            status="running" if launch_tasks else "ready",
        )
        schedule_studio_drive_sync_fn(False, "comparison_created")
        return {"ok": True, "comparison": _enrich_comparison_view(email, comp)}

    @router.get("/api/engines/comparisons/{comparison_id}")
    async def api_get_engine_comparison(comparison_id: str, current_user: Any = Depends(get_current_user_dep)):
        email = _extract_email(current_user)
        comp = store.get_engine_comparison(email, _safe_id(comparison_id))
        if not comp:
            raise HTTPException(status_code=404, detail="Comparación no encontrada.")
        return {"ok": True, "comparison": _enrich_comparison_view(email, comp)}

    @router.post("/api/engines/comparisons/{comparison_id}/link-track")
    async def api_link_comparison_track(
        comparison_id: str,
        payload: Dict[str, Any] = Body(...),
        current_user: Any = Depends(get_current_user_dep),
    ):
        email = _extract_email(current_user)
        comp = store.get_engine_comparison(email, _safe_id(comparison_id))
        if not comp:
            raise HTTPException(status_code=404, detail="Comparación no encontrada.")
        eid = mengine.resolve_engine_id(str(payload.get("engine_id") or ""))
        tid = _safe_id(str(payload.get("track_id") or ""))
        _find_authorized_track(email, tid)
        entries = list(comp.get("entries") or [])
        found = False
        for e in entries:
            if e.get("engine_id") == eid:
                e["track_id"] = tid
                e["status"] = "completed"
                if payload.get("generation_time_sec") is not None:
                    e["generation_time_sec"] = float(payload["generation_time_sec"])
                found = True
                break
        if not found:
            spec = mengine.get_engine_spec(eid)
            entries.append({
                "engine_id": eid,
                "commercial_name": spec["commercial_name"],
                "version": spec["version"],
                "provider_name": spec["provider_name"],
                "model_id": spec["model_id"],
                "track_id": tid,
                "status": "completed",
                "generation_time_sec": payload.get("generation_time_sec"),
            })
        updated = store.update_engine_comparison(email, comp["comparison_id"], entries=entries, status="ready")
        schedule_studio_drive_sync_fn(False, "comparison_track_linked")
        return {"ok": True, "comparison": _enrich_comparison_view(email, updated)}

    @router.post("/api/engines/comparisons/{comparison_id}/ratings")
    async def api_save_engine_rating(
        comparison_id: str,
        payload: Dict[str, Any] = Body(...),
        current_user: Any = Depends(get_current_user_dep),
    ):
        email = _extract_email(current_user)
        cid = _safe_id(comparison_id)
        eid = mengine.resolve_engine_id(str(payload.get("engine_id") or ""))
        tid = str(payload.get("track_id") or "").strip()
        scores = payload.get("scores") if isinstance(payload.get("scores"), dict) else {}
        notes = str(payload.get("notes") or "")
        try:
            rating = store.save_engine_rating(
                email,
                comparison_id=cid,
                engine_id=eid,
                track_id=tid,
                scores=scores,
                notes=notes,
            )
        except ValueError as ve:
            raise HTTPException(status_code=404, detail=str(ve))
        schedule_studio_drive_sync_fn(False, "comparison_rating_saved")
        return {"ok": True, "rating": rating, "comparison": _enrich_comparison_view(email, store.get_engine_comparison(email, cid))}

    @router.delete("/api/engines/comparisons/{comparison_id}")
    async def api_delete_engine_comparison(comparison_id: str, current_user: Any = Depends(get_current_user_dep)):
        email = _extract_email(current_user)
        ok = store.delete_engine_comparison(email, _safe_id(comparison_id))
        if not ok:
            raise HTTPException(status_code=404, detail="Comparación no encontrada.")
        schedule_studio_drive_sync_fn(False, "comparison_deleted")
        return {"ok": True}

    # =========================================================================
    # 6. RODRIX INTELLIGENT HI-FI PRODUCTION & ADAPTIVE MASTERING (v3.2.0)
    # =========================================================================

    @router.get("/api/production/profiles")
    async def api_production_profiles(current_user: Any = Depends(get_current_user_dep)):
        email = _extract_email(current_user)
        prefs = store.get_production_preferences(email)
        return JSONResponse(
            content={
                "ok": True,
                "default_profile": iprod.DEFAULT_PRODUCTION_PROFILE,
                "profiles": iprod.list_production_profiles(),
                "preferences": prefs,
                "algorithm_version": iprod.ADAPTIVE_ALGORITHM_VERSION,
            },
            headers={"Cache-Control": "no-store, no-cache, must-revalidate"},
        )

    @router.put("/api/production/preferences")
    async def api_save_production_preferences(
        payload: Dict[str, Any] = Body(...),
        current_user: Any = Depends(get_current_user_dep),
    ):
        email = _extract_email(current_user)
        prefs = store.save_production_preferences(email, payload or {})
        schedule_studio_drive_sync_fn(False, "production_prefs_updated")
        return JSONResponse(
            content={"ok": True, "preferences": prefs},
            headers={"Cache-Control": "no-store, no-cache, must-revalidate"},
        )

    @router.post("/api/production/preview-directives")
    async def api_preview_production_directives(
        payload: Dict[str, Any] = Body(...),
        current_user: Any = Depends(get_current_user_dep),
    ):
        _ = _extract_email(current_user)
        res = iprod.build_production_directives_for_style(
            profile_id=str(payload.get("profile_id") or iprod.DEFAULT_PRODUCTION_PROFILE),
            style_text=str(payload.get("style") or ""),
            is_instrumental=bool(payload.get("is_instrumental", False)),
            engine_id=str(payload.get("engine_id") or "udio_suno_v6"),
            available_char_budget=int(payload.get("available_char_budget") or 240),
        )
        return {"ok": True, "directives": res}

    @router.post("/api/hifi/tracks/{track_id}/optimize")
    async def api_hifi_optimize_existing_track(
        track_id: str,
        payload: Dict[str, Any] = Body(default={}),
        current_user: Any = Depends(get_current_user_dep),
    ):
        """
        Analiza y aplica optimización sonora adaptativa sobre cualquier canción existente
        sin volver a generarla y sin consumir créditos musicales (0 créditos UdioAPI).
        Siempre parte del original inmutable (nunca encadena masters acumulativos).
        """
        email = _extract_email(current_user)
        tid = _safe_id(track_id)
        track = _find_authorized_track(email, tid)
        profile_id = str((payload or {}).get("profile_id") or iprod.DEFAULT_PRODUCTION_PROFILE).strip().lower()
        force_bypass = bool((payload or {}).get("force_bypass", False))
        out_fmt = str((payload or {}).get("output_format") or "wav").strip().lower()

        existing_original = await _ensure_original_asset_registered(email, track)
        local_path = await _ensure_asset_local_path(email, existing_original) if existing_original else ""
        if not local_path:
            raise HTTPException(status_code=404, detail="Archivo de audio original no disponible localmente para análisis.")
        orig_asset = await adaptive_persistence.register_original(store, email, track, local_path)

        genre_family = iprod.detect_genre_family(str(track.get("style") or track.get("title") or ""))
        out_dir = os.path.join("studio_assets", _user_slug(email), "adaptive", tid)
        result = await iprod.run_adaptive_mastering(
            orig_asset["local_path"],
            out_dir,
            profile_id=profile_id,
            genre_family=genre_family,
            output_format=out_fmt,
            force_bypass=force_bypass,
        )

        enr_track = mengine.enrich_track_engine_metadata(track)
        saved_run, optimized_asset = await adaptive_persistence.persist_adaptive_result(
            store, email, enr_track, orig_asset, result, profile_id,
            iprod.get_production_profile(profile_id)["name"], str(track.get("production_directives") or ""),
        )
        if optimized_asset:
            await _backup_asset_to_drive_async(email, optimized_asset, "Masters")
            optimized_asset = store.get_audio_asset(email, optimized_asset["asset_id"])
        schedule_studio_drive_sync_fn(False, "adaptive_optimize_completed")
        return {
            "ok": True,
            "run": saved_run,
            "optimized_asset": optimized_asset,
            "original_asset_id": orig_asset["asset_id"],
        }

    @router.get("/api/hifi/tracks/{track_id}/adaptive-status")
    async def api_hifi_adaptive_status(track_id: str, current_user: Any = Depends(get_current_user_dep)):
        email = _extract_email(current_user)
        tid = _safe_id(track_id)
        _find_authorized_track(email, tid)
        run = store.get_latest_adaptive_run(email, tid)
        return {"ok": True, "run": run}

    @router.put("/api/hifi/tracks/{track_id}/preferred-version")
    async def api_hifi_set_preferred_version(
        track_id: str,
        payload: Dict[str, Any] = Body(...),
        current_user: Any = Depends(get_current_user_dep),
    ):
        email = _extract_email(current_user)
        tid = _safe_id(track_id)
        _find_authorized_track(email, tid)
        pref = str((payload or {}).get("preference") or "recommended").strip().lower()
        try:
            run = store.set_track_preferred_version(email, tid, pref)
        except ValueError as ve:
            raise HTTPException(status_code=400, detail=str(ve))
        schedule_studio_drive_sync_fn(False, "preferred_version_updated")
        return {"ok": True, "run": run}

    return router
