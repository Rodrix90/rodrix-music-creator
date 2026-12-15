/* ==========================================================================
   RODRIX MUSIC STUDIO — Diagnóstico de Grabación Pastor (Fase 2)
   Compara en paralelo sobre el mismo MediaStream:
     - Modo A1: PCM crudo -> WAV sin procesamiento ni ganancia (gain = 1.0)
     - Modo A2: Motor actual (AudioWorklet / ScriptProcessor + DC + normalización)
     - Modo B : Captura directa MediaRecorder (sin AudioWorklet, sin DSP, sin WAV)
   Permite alternar echoCancellation/noiseSuppression/autoGainControl, descargar
   los 3 archivos y copiar un informe técnico sanitizado (sin credenciales).
   ========================================================================== */
(function () {
  'use strict';

  const CODE_VERSION = 'pastor-diag-20261215-2';
  const MIME_CANDIDATES = [
    'audio/webm;codecs=opus',
    'audio/mp4',
    'audio/ogg;codecs=opus',
    'audio/webm',
  ];

  let active = false;
  let stream = null;
  let audioCtx = null;
  let sourceNode = null;
  let workletNode = null;
  let scriptNode = null;
  let muteNode = null;
  let mediaRecorder = null;
  let workletLoaded = false;

  let pcmChunks = [];
  let mrChunks = [];
  let mrMime = '';
  let mrStopPromise = null;
  let startedAtMs = 0;
  let engineUsed = 'ninguno';
  let fallbackReason = '';
  let seqExpected = 0;
  let seqOutOfOrder = 0;
  let lastSampleVal = null;
  let seamDiscontinuities = 0;
  let maxSeamJump = 0;
  let lastReport = null;
  let objectUrls = [];

  const $ = (id) => document.getElementById(id);

  function revokeUrls() {
    objectUrls.forEach((u) => { try { URL.revokeObjectURL(u); } catch (_) {} });
    objectUrls = [];
  }

  function detectSupportedMime() {
    if (typeof MediaRecorder === 'undefined' || typeof MediaRecorder.isTypeSupported !== 'function') return '';
    for (const m of MIME_CANDIDATES) {
      try { if (MediaRecorder.isTypeSupported(m)) return m; } catch (_) {}
    }
    return '';
  }

  function extForMime(mime) {
    const low = String(mime || '').toLowerCase();
    if (low.includes('mp4') || low.includes('m4a')) return 'm4a';
    if (low.includes('ogg')) return 'ogg';
    return 'webm';
  }

  function encodeWav16(samples, sampleRate) {
    const dataSize = samples.length * 2;
    const buf = new ArrayBuffer(44 + dataSize);
    const v = new DataView(buf);
    const ws = (off, s) => { for (let i = 0; i < s.length; i++) v.setUint8(off + i, s.charCodeAt(i)); };
    ws(0, 'RIFF');
    v.setUint32(4, 36 + dataSize, true);
    ws(8, 'WAVE');
    ws(12, 'fmt ');
    v.setUint32(16, 16, true);
    v.setUint16(20, 1, true);
    v.setUint16(22, 1, true);
    v.setUint32(24, sampleRate, true);
    v.setUint32(28, sampleRate * 2, true);
    v.setUint16(32, 2, true);
    v.setUint16(34, 16, true);
    ws(36, 'data');
    v.setUint32(40, dataSize, true);
    let pos = 44;
    for (let i = 0; i < samples.length; i++, pos += 2) {
      const s = Math.max(-1, Math.min(1, samples[i]));
      v.setInt16(pos, s < 0 ? s * 0x8000 : s * 0x7FFF, true);
    }
    return new Blob([buf], { type: 'audio/wav' });
  }

  function buildPcmVariants(chunks, sampleRate) {
    const total = chunks.reduce((a, c) => a + c.length, 0);
    const raw = new Float32Array(total);
    let off = 0;
    for (const c of chunks) { raw.set(c, off); off += c.length; }

    let rawMaxPeak = 0;
    let sum = 0;
    for (let i = 0; i < total; i++) {
      const a = Math.abs(raw[i]);
      if (a > rawMaxPeak) rawMaxPeak = a;
      sum += raw[i];
    }
    const dcOffset = total > 0 ? sum / total : 0;

    // Variante A1: PCM crudo -> WAV sin procesamiento ni amplificación
    const rawWav = encodeWav16(raw, sampleRate);

    // Variante A2: copia con DC removal + normalización actual
    const proc = new Float32Array(raw);
    if (Math.abs(dcOffset) > 1e-6) {
      for (let i = 0; i < total; i++) proc[i] -= dcOffset;
    }
    let peakAfterDc = 0;
    for (let i = 0; i < total; i++) {
      const a = Math.abs(proc[i]);
      if (a > peakAfterDc) peakAfterDc = a;
    }
    let appliedGain = 1.0;
    if (peakAfterDc > 0.005) {
      appliedGain = Math.min(0.90 / peakAfterDc, 15.0);
      for (let i = 0; i < total; i++) {
        proc[i] = Math.max(-0.99, Math.min(0.99, proc[i] * appliedGain));
      }
    }
    const edgeIn = Math.min(Math.floor(sampleRate * 0.005), total);
    for (let i = 0; i < edgeIn; i++) proc[i] *= (i / edgeIn);
    const edgeOut = Math.min(Math.floor(sampleRate * 0.010), total);
    for (let i = 0; i < edgeOut; i++) proc[total - edgeOut + i] *= ((edgeOut - 1 - i) / edgeOut);

    const procWav = encodeWav16(proc, sampleRate);
    return { total, rawMaxPeak, dcOffset, appliedGain, rawWav, procWav };
  }

  function pushDiagChunk(chunk, seq) {
    if (!active || !chunk || !chunk.length) return;
    if (typeof seq === 'number') {
      if (seq !== seqExpected) seqOutOfOrder++;
      seqExpected = seq + 1;
    }
    if (lastSampleVal !== null) {
      const jump = Math.abs(chunk[0] - lastSampleVal);
      if (jump > maxSeamJump) maxSeamJump = jump;
      if (jump > 0.15) seamDiscontinuities++;
    }
    lastSampleVal = chunk[chunk.length - 1];
    pcmChunks.push(chunk);
  }

  function setStatus(msg) {
    const el = $('recDiagStatus');
    if (el) el.textContent = msg;
  }

  async function startDiagRecording() {
    if (active) return;
    revokeUrls();
    pcmChunks = [];
    mrChunks = [];
    mrMime = '';
    engineUsed = 'ninguno';
    fallbackReason = '';
    seqExpected = 0;
    seqOutOfOrder = 0;
    lastSampleVal = null;
    seamDiscontinuities = 0;
    maxSeamJump = 0;

    const procOn = Boolean($('recDiagMicProc') && $('recDiagMicProc').checked);
    const constraints = {
      audio: {
        echoCancellation: procOn,
        noiseSuppression: procOn,
        autoGainControl: procOn,
        channelCount: 1,
        sampleRate: { ideal: 48000 },
      },
    };

    try {
      setStatus('Solicitando micrófono...');
      try {
        stream = await navigator.mediaDevices.getUserMedia(constraints);
      } catch (e1) {
        fallbackReason = 'getUserMedia constraints rechazadas: ' + (e1.name || e1.message);
        stream = await navigator.mediaDevices.getUserMedia({ audio: true });
      }

      const Ctor = window.AudioContext || window.webkitAudioContext;
      if (!audioCtx) {
        try { audioCtx = new Ctor({ sampleRate: 48000 }); } catch (_) { audioCtx = new Ctor(); }
        workletLoaded = false;
      }
      if (audioCtx.state === 'suspended') await audioCtx.resume();

      sourceNode = audioCtx.createMediaStreamSource(stream);
      muteNode = audioCtx.createGain();
      muteNode.gain.value = 0.0;

      // Modo A: AudioWorkletNode con respaldo ScriptProcessorNode
      let usedWorklet = false;
      if (audioCtx.audioWorklet && typeof AudioWorkletNode === 'function') {
        try {
          if (!workletLoaded) {
            const src = `
              class RodrixDiagPcm extends AudioWorkletProcessor {
                constructor() {
                  super();
                  this._buf = new Float32Array(4096);
                  this._off = 0;
                  this._seq = 0;
                  this.port.onmessage = (ev) => {
                    if (ev.data === 'flush' && this._off > 0) {
                      const tail = this._buf.slice(0, this._off);
                      this.port.postMessage({ seq: this._seq++, pcm: tail }, [tail.buffer]);
                      this._off = 0;
                    }
                  };
                }
                process(inputs, outputs) {
                  const inp = inputs[0] && inputs[0][0];
                  if (outputs[0]) { for (let c = 0; c < outputs[0].length; c++) outputs[0][c].fill(0); }
                  if (inp && inp.length) {
                    let i = 0;
                    while (i < inp.length) {
                      const take = Math.min(inp.length - i, this._buf.length - this._off);
                      this._buf.set(inp.subarray(i, i + take), this._off);
                      this._off += take;
                      i += take;
                      if (this._off >= this._buf.length) {
                        const out = this._buf;
                        this.port.postMessage({ seq: this._seq++, pcm: out }, [out.buffer]);
                        this._buf = new Float32Array(4096);
                        this._off = 0;
                      }
                    }
                  }
                  return true;
                }
              }
              registerProcessor('rodrix-diag-pcm', RodrixDiagPcm);
            `;
            const url = URL.createObjectURL(new Blob([src], { type: 'application/javascript' }));
            try { await audioCtx.audioWorklet.addModule(url); workletLoaded = true; } finally { URL.revokeObjectURL(url); }
          }
          workletNode = new AudioWorkletNode(audioCtx, 'rodrix-diag-pcm', { numberOfInputs: 1, numberOfOutputs: 1, outputChannelCount: [1] });
          workletNode.port.onmessage = (ev) => {
            if (ev.data && ev.data.pcm instanceof Float32Array) pushDiagChunk(ev.data.pcm, ev.data.seq);
          };
          sourceNode.connect(workletNode);
          workletNode.connect(muteNode);
          muteNode.connect(audioCtx.destination);
          engineUsed = 'AudioWorkletNode';
          usedWorklet = true;
        } catch (wErr) {
          fallbackReason = (fallbackReason ? fallbackReason + ' | ' : '') + 'AudioWorklet falló: ' + (wErr.name || wErr.message);
        }
      } else {
        fallbackReason = (fallbackReason ? fallbackReason + ' | ' : '') + 'AudioWorklet API ausente en este navegador/WebView';
      }

      if (!usedWorklet) {
        engineUsed = 'ScriptProcessorNode';
        scriptNode = audioCtx.createScriptProcessor(4096, 1, 1);
        sourceNode.connect(scriptNode);
        scriptNode.connect(muteNode);
        muteNode.connect(audioCtx.destination);
        scriptNode.onaudioprocess = (e) => {
          for (let ch = 0; ch < e.outputBuffer.numberOfChannels; ch++) e.outputBuffer.getChannelData(ch).fill(0);
          pushDiagChunk(new Float32Array(e.inputBuffer.getChannelData(0)), seqExpected);
        };
      }

      // Modo B: MediaRecorder directo sobre el mismo MediaStream
      let mrErrMsg = '';
      if (typeof MediaRecorder !== 'undefined') {
        try {
          mrMime = detectSupportedMime();
          mediaRecorder = mrMime ? new MediaRecorder(stream, { mimeType: mrMime }) : new MediaRecorder(stream);
          mrMime = mediaRecorder.mimeType || mrMime || 'audio/webm';
          mrStopPromise = new Promise((resolve) => {
            mediaRecorder.ondataavailable = (ev) => { if (ev.data && ev.data.size > 0) mrChunks.push(ev.data); };
            mediaRecorder.onstop = () => resolve();
          });
          mediaRecorder.start(250);
        } catch (mrErr) {
          mrErrMsg = 'MediaRecorder error: ' + (mrErr.name || mrErr.message);
          mediaRecorder = null;
          mrStopPromise = null;
        }
      } else {
        mrErrMsg = 'MediaRecorder no soportado en este WebView';
      }

      active = true;
      startedAtMs = performance.now();
      if ($('recDiagStartBtn')) $('recDiagStartBtn').disabled = true;
      if ($('recDiagStopBtn')) $('recDiagStopBtn').disabled = false;
      setStatus(`Grabando diagnóstico (${engineUsed} + ${mediaRecorder ? 'MediaRecorder ' + mrMime : mrErrMsg})... Hablá 5-10 segundos y tocá Detener.`);
    } catch (err) {
      setStatus('Error al iniciar diagnóstico: ' + (err.name || err.message));
      cleanupNodes();
    }
  }

  function cleanupNodes() {
    if (workletNode) { try { workletNode.port.onmessage = null; workletNode.disconnect(); } catch (_) {} workletNode = null; }
    if (scriptNode) { scriptNode.onaudioprocess = null; try { scriptNode.disconnect(); } catch (_) {} scriptNode = null; }
    if (muteNode) { try { muteNode.disconnect(); } catch (_) {} muteNode = null; }
    if (sourceNode) { try { sourceNode.disconnect(); } catch (_) {} sourceNode = null; }
    if (stream) { try { stream.getTracks().forEach((t) => t.stop()); } catch (_) {} stream = null; }
  }

  async function stopDiagRecording() {
    if (!active) return;
    const elapsedSec = Math.max(0.01, (performance.now() - startedAtMs) / 1000);

    // Vaciar último buffer parcial del AudioWorklet antes de desconectar
    if (workletNode) {
      try { workletNode.port.postMessage('flush'); } catch (_) {}
      await new Promise((r) => setTimeout(r, 80));
    }
    active = false;

    const track = stream && stream.getAudioTracks()[0];
    const settings = track && typeof track.getSettings === 'function' ? track.getSettings() : {};
    const trackState = track ? track.readyState : 'none';
    const ctxState = audioCtx ? audioCtx.state : 'none';
    const sr = audioCtx ? audioCtx.sampleRate : 48000;

    if (mediaRecorder && mediaRecorder.state !== 'inactive') {
      try { mediaRecorder.stop(); } catch (_) {}
      if (mrStopPromise) await Promise.race([mrStopPromise, new Promise((r) => setTimeout(r, 1500))]);
    }
    cleanupNodes();

    const pcmRes = buildPcmVariants(pcmChunks, sr);
    const directBlob = mrChunks.length ? new Blob(mrChunks, { type: mrMime || 'audio/webm' }) : null;

    const urlRaw = URL.createObjectURL(pcmRes.rawWav);
    const urlProc = URL.createObjectURL(pcmRes.procWav);
    objectUrls.push(urlRaw, urlProc);
    let urlDirect = '';
    if (directBlob) {
      urlDirect = URL.createObjectURL(directBlob);
      objectUrls.push(urlDirect);
    }

    const expectedSamples = Math.round(elapsedSec * sr);
    const dropPct = expectedSamples > 0 ? Number((((expectedSamples - pcmRes.total) / expectedSamples) * 100).toFixed(2)) : 0;

    lastReport = {
      code_version: CODE_VERSION,
      timestamp_iso: new Date().toISOString(),
      user_agent: navigator.userAgent,
      in_android_webview: Boolean(window.AndroidMediaBridge && typeof window.AndroidMediaBridge.isAvailable === 'function' && window.AndroidMediaBridge.isAvailable()),
      capture_engine: engineUsed,
      fallback_reason: fallbackReason || 'ninguno',
      audio_context_state: ctxState,
      audio_context_sample_rate_hz: sr,
      track_state: trackState,
      mic_processing_requested: Boolean($('recDiagMicProc') && $('recDiagMicProc').checked),
      mic_settings_negotiated: {
        sampleRate: settings.sampleRate ?? null,
        channelCount: settings.channelCount ?? null,
        latency: settings.latency ?? null,
        echoCancellation: settings.echoCancellation ?? null,
        noiseSuppression: settings.noiseSuppression ?? null,
        autoGainControl: settings.autoGainControl ?? null,
      },
      pcm_blocks: pcmChunks.length,
      pcm_samples: pcmRes.total,
      expected_samples_from_clock: expectedSamples,
      sample_diff_pct: dropPct,
      seq_out_of_order: seqOutOfOrder,
      seam_discontinuities_gt_015: seamDiscontinuities,
      max_seam_jump: Number(maxSeamJump.toFixed(4)),
      raw_max_peak: Number(pcmRes.rawMaxPeak.toFixed(4)),
      dc_offset: Number(pcmRes.dcOffset.toFixed(6)),
      applied_gain_in_proc_wav: Number(pcmRes.appliedGain.toFixed(2)),
      duration_pcm_sec: Number((pcmRes.total / sr).toFixed(3)),
      duration_clock_sec: Number(elapsedSec.toFixed(3)),
      direct_mediarecorder_mime: directBlob ? mrMime : 'no disponible',
      direct_mediarecorder_chunks: mrChunks.length,
      sizes_bytes: {
        pcm_raw_wav: pcmRes.rawWav.size,
        pcm_proc_wav: pcmRes.procWav.size,
        direct_mediarecorder: directBlob ? directBlob.size : 0,
      },
    };

    const setAudio = (id, url, dlId, fname) => {
      const a = $(id);
      if (a) { a.src = url || ''; a.style.display = url ? 'block' : 'none'; }
      const d = $(dlId);
      if (d) { d.href = url || '#'; d.download = fname; d.style.display = url ? 'inline-flex' : 'none'; }
    };
    setAudio('recDiagAudioRaw', urlRaw, 'recDiagDlRaw', 'pastor_diag_pcm_crudo.wav');
    setAudio('recDiagAudioProc', urlProc, 'recDiagDlProc', 'pastor_diag_pcm_procesado.wav');
    setAudio('recDiagAudioDirect', urlDirect, 'recDiagDlDirect', 'pastor_diag_directo.' + extForMime(mrMime));

    const out = $('recDiagSummary');
    if (out) {
      out.textContent = JSON.stringify(lastReport, null, 2);
      out.style.display = 'block';
    }
    if ($('recDiagPlayers')) $('recDiagPlayers').style.display = 'flex';
    if ($('recDiagCopyBtn')) $('recDiagCopyBtn').disabled = false;
    if ($('recDiagStartBtn')) $('recDiagStartBtn').disabled = false;
    if ($('recDiagStopBtn')) $('recDiagStopBtn').disabled = true;
    setStatus(`Listo (${lastReport.duration_pcm_sec}s · ${engineUsed} · ${lastReport.pcm_blocks} bloques · discontinuidades: ${seamDiscontinuities}). Compará los 3 audios abajo.`);
  }

  async function copyReport() {
    if (!lastReport) return;
    const text = JSON.stringify(lastReport, null, 2);
    try {
      await navigator.clipboard.writeText(text);
      setStatus('Informe técnico copiado al portapapeles.');
    } catch (_) {
      const ta = document.createElement('textarea');
      ta.value = text;
      document.body.appendChild(ta);
      ta.select();
      document.execCommand('copy');
      document.body.removeChild(ta);
      setStatus('Informe técnico copiado.');
    }
  }

  function mountPanel() {
    const host = $('voRecordPanel');
    if (!host || $('recDiagPanel')) return;
    const panel = document.createElement('details');
    panel.id = 'recDiagPanel';
    panel.style.cssText = 'margin-top:8px;background:#121212;border:1px solid #38383D;border-radius:10px;padding:10px 12px;color:#fff;font-size:12px;';
    panel.innerHTML = `
      <summary style="cursor:pointer;font-weight:700;display:flex;align-items:center;justify-content:space-between;gap:8px;list-style:none">
        <span><i class="ph ph-stethoscope" style="color:#00FFFF"></i> Diagnóstico de grabación (Comparar PCM vs MediaRecorder)</span>
        <span style="font-family:'JetBrains Mono',monospace;font-size:10.5px;color:#00FFFF">${CODE_VERSION}</span>
      </summary>
      <div style="margin-top:10px;display:flex;flex-direction:column;gap:10px">
        <label style="display:flex;align-items:center;gap:8px;color:#D4D4D8;cursor:pointer">
          <input type="checkbox" id="recDiagMicProc">
          <span>Activar procesamiento automático del micrófono (echoCancellation / noiseSuppression / autoGainControl)</span>
        </label>
        <div style="display:flex;gap:8px;flex-wrap:wrap">
          <button type="button" id="recDiagStartBtn" class="btn-sec" style="border-color:#00FFFF;color:#00FFFF"><i class="ph ph-record"></i> Grabar diagnóstico</button>
          <button type="button" id="recDiagStopBtn" class="btn-sec" disabled><i class="ph ph-stop"></i> Detener y comparar</button>
          <button type="button" id="recDiagCopyBtn" class="btn-sec" disabled><i class="ph ph-copy"></i> Copiar informe técnico</button>
        </div>
        <div id="recDiagStatus" style="font-family:'JetBrains Mono',monospace;font-size:11px;color:#A1A1AA">Listo. Graba 5-10s para comparar PCM crudo, WAV procesado y MediaRecorder directo.</div>
        <div id="recDiagPlayers" style="display:none;flex-direction:column;gap:10px;border-top:1px solid #27272A;padding-top:10px">
          <div>
            <div style="display:flex;justify-content:space-between;align-items:center;margin-bottom:4px">
              <strong>Modo A1 — PCM crudo (WAV sin ganancia ni filtros)</strong>
              <a id="recDiagDlRaw" class="btn-sec" style="padding:3px 8px;font-size:11px;text-decoration:none" href="#">Descargar WAV crudo</a>
            </div>
            <audio id="recDiagAudioRaw" controls style="width:100%;height:34px"></audio>
          </div>
          <div>
            <div style="display:flex;justify-content:space-between;align-items:center;margin-bottom:4px">
              <strong>Modo A2 — Motor actual (WAV con DC removal + normalización)</strong>
              <a id="recDiagDlProc" class="btn-sec" style="padding:3px 8px;font-size:11px;text-decoration:none" href="#">Descargar WAV procesado</a>
            </div>
            <audio id="recDiagAudioProc" controls style="width:100%;height:34px"></audio>
          </div>
          <div>
            <div style="display:flex;justify-content:space-between;align-items:center;margin-bottom:4px">
              <strong>Modo B — Captura directa MediaRecorder (sin AudioWorklet, sin DSP)</strong>
              <a id="recDiagDlDirect" class="btn-sec" style="padding:3px 8px;font-size:11px;text-decoration:none" href="#">Descargar directo</a>
            </div>
            <audio id="recDiagAudioDirect" controls style="width:100%;height:34px"></audio>
          </div>
        </div>
        <pre id="recDiagSummary" style="display:none;max-height:220px;overflow:auto;background:#000;border:1px solid #27272A;border-radius:8px;padding:8px;font-family:'JetBrains Mono',monospace;font-size:10.5px;color:#E4E4E7;margin:0;white-space:pre-wrap"></pre>
      </div>
    `;
    host.appendChild(panel);
    $('recDiagStartBtn').addEventListener('click', startDiagRecording);
    $('recDiagStopBtn').addEventListener('click', stopDiagRecording);
    $('recDiagCopyBtn').addEventListener('click', copyReport);
  }

  if (document.readyState === 'loading') document.addEventListener('DOMContentLoaded', mountPanel);
  else mountPanel();

  window.RodrixPastorRecDiag = {
    version: CODE_VERSION,
    startDiagRecording,
    stopDiagRecording,
    copyReport,
    detectSupportedMime,
    buildPcmVariants,
    getLastReport: () => lastReport,
  };
})();
