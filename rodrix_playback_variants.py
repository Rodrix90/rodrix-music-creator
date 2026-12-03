"""Read-only playback selection for authenticated library responses."""
import os
import re
from urllib.parse import quote

MODES = {"auto", "original", "best_hifi", "streaming"}

def playback_variants(store, owner, track, mode):
    tid = str(track.get("id") or "")
    if not tid:
        return None
    original = str(track.get("audio_url") or "/api/audio_file/" + quote(tid, safe=""))
    result = {"mode": mode if mode in MODES else "auto", "original": original,
              "auto": original, "best_hifi": original, "streaming": original}
    assets = store.list_audio_assets(owner, tid)
    def available(asset, role):
        return (asset.get("owner_email") == owner and str(asset.get("track_id")) == tid
                and asset.get("role") == role and asset.get("processing_status") == "ready"
                and bool(re.fullmatch(r"[a-fA-F0-9]{64}", str(asset.get("sha256") or "")))
                and bool(asset.get("drive_file_id") or os.path.isfile(str(asset.get("local_path") or ""))))
    def url(asset):
        return "/api/hifi/assets/" + quote(str(asset["asset_id"]), safe="") + "/stream"
    originals = {x["asset_id"]: x for x in assets if x.get("owner_email") == owner and str(x.get("track_id")) == tid and x.get("role") == "original" and re.fullmatch(r"[a-fA-F0-9]{64}", str(x.get("sha256") or ""))}
    run = store.get_latest_adaptive_run(owner, tid) or {}
    source = run.get("original_asset_id")
    master = next((x for x in assets if x.get("asset_id") == run.get("optimized_asset_id") and available(x, "master") and x.get("source_asset_id") == source and source in originals and (x.get("processing_applied") or {}).get("adaptive") is True and x.get("sha256") == run.get("output_sha256")), None)
    if master and run.get("decision") == "optimized" and (run.get("validation") or {}).get("passed") is True:
        result["best_hifi"] = url(master)
        pref = run.get("user_preferred_version") or "recommended"
        if pref == "optimized" or (pref == "recommended" and run.get("recommended_version") == "optimized"):
            result["auto"] = url(master)
    stream = next((x for x in reversed(assets) if available(x, "streaming") and x.get("source_asset_id") in originals), None)
    if stream:
        result["streaming"] = url(stream)
    return result
