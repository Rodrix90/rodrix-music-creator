"""Publish only complete, probed downloads; never overwrite an existing original."""
import asyncio
import os
import tempfile
import hifi_audio_engine as hifi

async def commit_download(response, destination):
    fd, temp = tempfile.mkstemp(prefix='.rodrix-', suffix='.part', dir=os.path.dirname(destination))
    try:
        total = 0
        with os.fdopen(fd, 'wb') as out:
            async for chunk in response.aiter_bytes(65536):
                out.write(chunk)
                total += len(chunk)
            out.flush()
            os.fsync(out.fileno())
        headers = getattr(response, 'headers', {})
        declared = headers.get('content-length')
        if declared and not headers.get('content-encoding') and total != int(declared):
            raise ValueError('Incomplete audio download')
        if total <= 1000:
            raise ValueError('Audio download too small')
        meta = await asyncio.to_thread(hifi.probe_audio_metadata, temp)
        if meta['duration_sec'] <= 0 or meta['sample_rate'] <= 0 or meta['channels'] <= 0:
            raise ValueError('Invalid audio stream')
        digest = await asyncio.to_thread(hifi.compute_file_sha256, temp)
        try:
            # Atomic no-overwrite publication on the same filesystem.
            os.link(temp, destination)
        except FileExistsError:
            existing = await asyncio.to_thread(hifi.compute_file_sha256, destination)
            if existing != digest:
                raise ValueError('Existing original differs; preserved without overwrite')
        return meta, digest
    finally:
        if os.path.exists(temp):
            os.unlink(temp)
