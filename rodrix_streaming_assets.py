"""Owner-scoped streaming derivatives and verified local/remote recovery."""
import asyncio
import hashlib
import os
import pathlib
import re
import subprocess
import tempfile
import hifi_audio_engine as hifi
import rodrix_adaptive_persistence as persistence

MAX_BYTES = int(14.5 * 1024 * 1024)
_LOCK = asyncio.Lock()

def valid_hash(value):
    return bool(re.fullmatch(r'[a-f0-9]{64}', str(value or '')))

async def matches(path, digest):
    if not path or not valid_hash(digest) or not os.path.isfile(path):
        return False
    try:
        return await asyncio.to_thread(hifi.compute_file_sha256, path) == digest
    except OSError:
        return False

async def recover_verified(asset, directory, download):
    """Never overwrite existing bytes; only return a verified file."""
    digest = asset.get('sha256')
    if not valid_hash(digest):
        raise ValueError('Missing asset SHA-256')
    if await matches(asset.get('local_path'), digest):
        return asset['local_path']
    if not asset.get('drive_file_id'):
        return ''
    ext = str(asset.get('format') or 'bin')
    if not re.fullmatch(r'[a-z0-9]{1,12}', ext):
        raise ValueError('Invalid format')
    directory = pathlib.Path(directory)
    directory.mkdir(parents=True, exist_ok=True)
    dest = directory / (digest + '.' + ext)
    if await matches(dest, digest):
        return str(dest)
    if dest.exists():
        # Preserve a corrupt/conflicting file; recover into a distinct location.
        dest = directory / (digest + '-' + os.urandom(8).hex() + '.' + ext)
    fd, tmp = tempfile.mkstemp(suffix='.part', dir=directory)
    os.close(fd)
    try:
        if not await download(asset['drive_file_id'], tmp) or not await matches(tmp, digest):
            return ''
        await asyncio.to_thread(hifi.probe_audio_metadata, tmp)
        try:
            os.link(tmp, dest)
        except FileExistsError:
            if not await matches(dest, digest):
                raise ValueError('Conflicting recovery destination')
        return str(dest)
    finally:
        os.unlink(tmp)

async def register_streaming(store, owner, track, source, root, max_bytes=MAX_BYTES):
    tid = str(track.get('id') or '')
    if not owner or track.get('owner_email','').strip().lower() != owner or not tid:
        raise ValueError('Track owner mismatch')
    if not os.path.isfile(source) or os.path.getsize(source) <= max_bytes:
        return None
    async with _LOCK:
        original = await persistence.register_original(store, owner, track, source)
        sha = original['sha256']
        for asset in store.list_audio_assets(owner, tid):
            if (asset['role'] == 'streaming' and asset.get('source_asset_id') == original['asset_id']
                and asset.get('processing_status') == 'ready' and valid_hash(asset.get('sha256'))
                and (asset.get('processing_applied') or {}).get('source_sha256') == sha
                and await matches(asset.get('local_path'), asset['sha256'])):
                return asset
        meta = await asyncio.to_thread(hifi.probe_audio_metadata, source)
        duration = meta['duration_sec']
        if duration <= 0 or meta['channels'] not in (1,2):
            raise ValueError('Unsupported streaming source')
        kbps = min(320, int(max_bytes * 0.90 * 8 / duration / 1000))
        rates = [r for r in (32,40,48,56,64,80,96,112,128,160,192,224,256,320) if r <= kbps]
        if not rates:
            raise ValueError('Streaming size target too small')
        folder = pathlib.Path(root) / hashlib.sha256((owner+'\0'+tid).encode()).hexdigest()
        folder.mkdir(parents=True, exist_ok=True)
        fd, tmp = tempfile.mkstemp(suffix='.mp3', dir=folder)
        os.close(fd)
        try:
            cmd = [hifi.FFMPEG_BIN,'-v','error','-xerror','-threads','1','-y','-i',str(source),'-map','0:a:0','-vn','-c:a','libmp3lame','-b:a',str(rates[-1])+'k','-threads','1',tmp]
            async with hifi.HEAVY_FFMPEG_SEMAPHORE:
                await asyncio.to_thread(subprocess.run, cmd, check=True, stdout=subprocess.DEVNULL, stderr=subprocess.PIPE, timeout=300)
            out = await asyncio.to_thread(hifi.probe_audio_metadata, tmp)
            digest = await asyncio.to_thread(hifi.compute_file_sha256, tmp)
            if (out['codec'] != 'mp3' or out['size_bytes'] > max_bytes or out['size_bytes'] <= 1000
                or abs(out['duration_sec']-duration) > max(.25, duration*.005)
                or out['channels'] != meta['channels'] or not await matches(source, sha)):
                raise ValueError('Streaming validation failed')
            if digest == sha:
                return None
            dest = folder / (digest+'.mp3')
            try:
                os.link(tmp,dest)
            except FileExistsError:
                if not await matches(dest,digest):
                    raise ValueError('Conflicting streaming file')
            aid = 'ast_' + hashlib.sha256((owner+'\0'+tid+'\0'+original['asset_id']+'\0'+digest).encode()).hexdigest()[:32]
            return store.upsert_audio_asset(owner, {**out,'asset_id':aid,'track_id':tid,'role':'streaming','origin':'rodrix_streaming','provenance_category':'compressed_original','provenance_verification_level':'derived_from_original','source_asset_id':original['asset_id'],'processing_applied':{'source_sha256':sha,'streaming':True},'sha256':digest,'local_path':str(dest),'processing_status':'ready','label':'Streaming MP3 (derivado)'})
        finally:
            os.unlink(tmp)
