"""Shared, owner-scoped registration for manual and automatic adaptive mastering."""
import asyncio
import os
import hifi_audio_engine as hifi


def _metadata(path):
    meta = hifi.probe_audio_metadata(path)
    if meta['duration_sec'] <= 0 or meta['sample_rate'] <= 0 or meta['channels'] <= 0:
        raise ValueError('Audio metadata invalid')
    return {**meta, 'sha256': hifi.compute_file_sha256(path), 'local_path': path}


async def register_original(store, owner, track, path):
    tid = str(track.get('id') or '')
    if not owner or not tid:
        raise ValueError('Owner and track required')
    meta = await asyncio.to_thread(_metadata, path)
    assets = store.list_audio_assets(owner, tid)
    originals = [a for a in assets if a['role'] == 'original' and a.get('sha256')]
    if originals and not any(a['sha256'] == meta['sha256'] for a in originals):
        raise ValueError('Original hash differs from registered original')
    for asset in originals:
        if asset['sha256'] == meta['sha256']:
            # The immutable path in storage may be stale after a restart. Use only
            # the newly verified path for this run; do not overwrite the identity.
            return {**asset, **meta}
    prov, level = hifi.classify_provenance(meta['codec'], meta['format'], origin='library')
    return store.upsert_audio_asset(owner, {
        **meta, 'track_id': tid, 'role': 'original', 'origin': 'library_udio' if track.get('model') else 'library',
        'provenance_category': prov, 'provenance_verification_level': level,
        'drive_file_id': str(track.get('gdrive_id') or ''), 'processing_status': 'ready',
        'is_immutable': True, 'label': 'Original (' + meta['format'].upper() + ')',
    })


async def persist_adaptive_result(store, owner, track, original, result, profile_id, profile_name, directives=''):
    tid = str(track.get('id') or '')
    if not owner or not tid:
        raise ValueError('Owner and track required')
    registered = store.get_audio_asset(owner, original['asset_id'])
    if not registered or registered['track_id'] != tid or registered['role'] != 'original':
        raise ValueError('Original asset not authorized for this track')
    original_sha = await asyncio.to_thread(hifi.compute_file_sha256, original['local_path'])
    if not registered.get('sha256') or original_sha != registered['sha256']:
        raise ValueError('Original integrity check failed')
    optimized = None
    decision = result.get('decision') or 'keep_original'
    if decision == 'optimized':
        path = result.get('output_path')
        if not path or os.path.realpath(path) == os.path.realpath(original['local_path']):
            raise ValueError('Invalid optimized output path')
        if not (result.get('validation') or {}).get('passed'):
            raise ValueError('Optimized output did not pass validation')
        meta = await asyncio.to_thread(_metadata, path)
        if meta['sha256'] != result.get('output_sha256'):
            raise ValueError('Optimized output integrity check failed')
        if meta['sha256'] == original_sha:
            raise ValueError('Optimized output identical to original')
        # Reuse only an identical master of this owner, track, source and profile.
        optimized = next((a for a in store.list_audio_assets(owner, tid)
            if a['role'] == 'master' and a.get('sha256') == meta['sha256']
            and a.get('source_asset_id') == original['asset_id']
            and (a.get('processing_applied') or {}).get('production_profile') == profile_id
            and (a.get('processing_applied') or {}).get('algorithm_version') == result.get('algorithm_version')), None)
        if optimized:
            optimized = store.upsert_audio_asset(owner, {**meta, 'asset_id': optimized['asset_id'], 'track_id': tid})
        else:
            optimized = store.upsert_audio_asset(owner, {
                **meta, 'track_id': tid, 'role': 'master', 'origin': 'rodrix_adaptive_mastering',
                'provenance_category': 'professional_master', 'provenance_verification_level': 'processed_by_rodrix_adaptive',
                'processing_status': 'ready', 'source_asset_id': original['asset_id'],
                'processing_applied': {'adaptive': True, 'algorithm_version': result.get('algorithm_version'),
                    'production_profile': profile_id, 'corrections': (result.get('plan') or {}).get('corrections') or []},
                'label': 'Adaptativo · ' + profile_name,
            })
    for asset, key in ((original, 'before_analysis'), (optimized, 'after_analysis')):
        base = (result.get(key) or {}).get('base')
        if asset and base:
            store.save_audio_analysis(owner, asset['asset_id'], tid, base)
    previous = store.get_latest_adaptive_run(owner, tid) or {}
    preference = previous.get('user_preferred_version') or 'recommended'
    if preference == 'optimized' and not optimized:
        preference = 'recommended'
    saved = store.save_adaptive_run(owner, {
        'track_id': tid, 'original_asset_id': original['asset_id'],
        'optimized_asset_id': optimized['asset_id'] if optimized else '',
        'production_profile': profile_id, 'directives_sent': directives,
        'engine_requested': track.get('engine_requested') or '', 'engine_reported': track.get('engine_reported') or '',
        'algorithm_version': result.get('algorithm_version'), 'decision': decision,
        'recommended_version': 'optimized' if optimized else 'original', 'user_preferred_version': preference,
        'status_message': result.get('status_message') or '', 'before_analysis': result.get('before_analysis') or {},
        'after_analysis': result.get('after_analysis') or {}, 'corrections': (result.get('plan') or {}).get('corrections') or [],
        'validation': result.get('validation') or {}, 'output_sha256': optimized['sha256'] if optimized else '',
    })
    return saved, optimized
