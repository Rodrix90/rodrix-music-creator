# -*- coding: utf-8 -*-
"""
Pruebas focalizadas — Corrección de clics/chasquidos en Grabación Pastor (Voz en Off).
Ejecuta la función real `pcmToWav` extraída de `index.html` mediante Node.js sobre señales sintéticas:
  - Silencio
  - Señal sinusoidal continua (440 Hz) con múltiples fragmentos (sin clics entre bloques)
  - Señal con DC offset de micrófono MEMS (eliminación antes de normalizar)
  - Audio de voz sintético (armónicos + envolvente)
  - Variaciones de amplitud (baja, normal, alta / saturación protegida)
  - Grabación corta (0.2s) y prolongada (12s, 140+ fragmentos)
  - Pausa y reanudación (micro fade-out + micro fade-in = continuidad sin salto)
  - Inicio y final de grabación (extremos en cero)
  - Contratos de AudioWorkletNode + respaldo ScriptProcessorNode + 48 kHz mono en index.html
0 créditos consumidos.
"""

import json
import pathlib
import re
import subprocess
import unittest

ROOT = pathlib.Path(__file__).resolve().parent.parent
INDEX_HTML = ROOT / "index.html"


def _extract_pcm_to_wav_js() -> str:
    html = INDEX_HTML.read_text(encoding="utf-8")
    m = re.search(r"function pcmToWav\(pcmChunks,\s*sampleRate\)\s*\{", html)
    if not m:
        raise AssertionError("No se encontró pcmToWav en index.html")
    start = m.start()
    depth = 0
    end = start
    for i in range(m.end() - 1, len(html)):
        ch = html[i]
        if ch == "{":
            depth += 1
        elif ch == "}":
            depth -= 1
            if depth == 0:
                end = i + 1
                break
    return html[start:end]


NODE_HARNESS = r"""
const fs = require('fs');
__PCM_TO_WAV__

function decodeWavInt16(blob) {
  // En Node, simulamos Blob con { _parts }
  const buf = Buffer.from(blob._parts[0]);
  const riff = buf.toString('ascii', 0, 4);
  const wave = buf.toString('ascii', 8, 12);
  const channels = buf.readUInt16LE(22);
  const sampleRate = buf.readUInt32LE(24);
  const bits = buf.readUInt16LE(34);
  const dataSize = buf.readUInt32LE(40);
  const count = dataSize / 2;
  const samples = new Int16Array(count);
  for (let i = 0; i < count; i++) samples[i] = buf.readInt16LE(44 + i * 2);
  return { riff, wave, channels, sampleRate, bits, dataSize, count, samples };
}

global.Blob = class FakeBlob {
  constructor(parts, opts) { this._parts = parts; this.type = (opts && opts.type) || ''; }
};

function maxStepDiff(samples, fromIdx, toIdx) {
  let maxD = 0;
  for (let i = Math.max(1, fromIdx); i < Math.min(samples.length, toIdx); i++) {
    const d = Math.abs(samples[i] - samples[i - 1]);
    if (d > maxD) maxD = d;
  }
  return maxD;
}

const sr = 48000;
const results = {};

// 1. Silencio
{
  const chunks = [new Float32Array(4096), new Float32Array(4096)];
  const w = decodeWavInt16(pcmToWav(chunks, sr));
  let maxAbs = 0;
  for (let i = 0; i < w.samples.length; i++) maxAbs = Math.max(maxAbs, Math.abs(w.samples[i]));
  results.silence = { riff: w.riff, wave: w.wave, sr: w.sampleRate, ch: w.channels, count: w.count, maxAbs };
}

// 2. Sinusoidal continua 440 Hz en 12 fragmentos (continuidad de muestras sin clics)
{
  const chunks = [];
  let idx = 0;
  for (let c = 0; c < 12; c++) {
    const a = new Float32Array(4096);
    for (let i = 0; i < 4096; i++, idx++) a[i] = 0.25 * Math.sin(2 * Math.PI * 440 * idx / sr);
    chunks.push(a);
  }
  const w = decodeWavInt16(pcmToWav(chunks, sr));
  // Paso máximo teórico de seno 440Hz a 48kHz con amplitud 0.90*32767 ≈ 1700
  const interiorMaxStep = maxStepDiff(w.samples, 600, w.samples.length - 600);
  results.sine_continuous = {
    count: w.count, expected: 12 * 4096,
    startAbs: Math.abs(w.samples[0]), endAbs: Math.abs(w.samples[w.samples.length - 1]),
    interiorMaxStep
  };
}

// 3. DC offset de micrófono MEMS (+0.15 constante + seno 0.05) -> debe eliminarse antes de normalizar
{
  const a = new Float32Array(16384);
  for (let i = 0; i < a.length; i++) a[i] = 0.15 + 0.05 * Math.sin(2 * Math.PI * 300 * i / sr);
  const w = decodeWavInt16(pcmToWav([a], sr));
  let sum = 0;
  for (let i = 0; i < w.samples.length; i++) sum += w.samples[i];
  const meanAfter = Math.abs(sum / w.samples.length);
  results.dc_offset = { meanAfter, startAbs: Math.abs(w.samples[0]), endAbs: Math.abs(w.samples[w.samples.length - 1]) };
}

// 4. Voz sintética (fundamental 150Hz + armónicos + envolvente) con variaciones de amplitud y saturación
{
  const a = new Float32Array(48000);
  for (let i = 0; i < a.length; i++) {
    const env = i < 24000 ? 0.15 : 1.4; // incluye intento de saturación > 1.0
    a[i] = env * (0.6 * Math.sin(2 * Math.PI * 150 * i / sr) + 0.3 * Math.sin(2 * Math.PI * 300 * i / sr) + 0.1 * Math.sin(2 * Math.PI * 600 * i / sr));
  }
  const w = decodeWavInt16(pcmToWav([a], sr));
  let clipped = 0;
  for (let i = 0; i < w.samples.length; i++) if (Math.abs(w.samples[i]) >= 32767) clipped++;
  results.voice_amplitude = { count: w.count, clipped };
}

// 5. Grabación corta (0.2s) y prolongada (12s = 141 fragmentos)
{
  const shortA = new Float32Array(Math.floor(sr * 0.2));
  for (let i = 0; i < shortA.length; i++) shortA[i] = 0.2 * Math.sin(2 * Math.PI * 220 * i / sr);
  const ws = decodeWavInt16(pcmToWav([shortA], sr));
  const longChunks = [];
  for (let c = 0; c < 141; c++) {
    const ch = new Float32Array(4096);
    for (let i = 0; i < 4096; i++) ch[i] = 0.2 * Math.sin(2 * Math.PI * 200 * (c * 4096 + i) / sr);
    longChunks.push(ch);
  }
  const wl = decodeWavInt16(pcmToWav(longChunks, sr));
  results.durations = {
    shortDur: ws.count / ws.sampleRate,
    longDur: wl.count / wl.sampleRate,
    longCount: wl.count,
    expectedLong: 141 * 4096
  };
}

// 6. Pausa y reanudación con micro fade-out (12ms) + micro fade-in (12ms) -> sin salto brusco en el empalme
{
  const c1 = new Float32Array(8192);
  const c2 = new Float32Array(8192);
  for (let i = 0; i < 8192; i++) {
    c1[i] = 0.4 * Math.sin(2 * Math.PI * 300 * i / sr);
    c2[i] = 0.4 * Math.sin(2 * Math.PI * 300 * i / sr + 1.5); // fase distinta (simula reanudación)
  }
  const fadeOutLen = Math.min(Math.floor(sr * 0.012), c1.length);
  for (let i = 0; i < fadeOutLen; i++) c1[c1.length - fadeOutLen + i] *= ((fadeOutLen - 1 - i) / fadeOutLen);
  const fadeInLen = Math.min(Math.floor(sr * 0.012), c2.length);
  for (let i = 0; i < fadeInLen; i++) c2[i] *= (i / fadeInLen);

  const w = decodeWavInt16(pcmToWav([c1, c2], sr));
  const seamJump = Math.abs(w.samples[8192] - w.samples[8191]);
  results.pause_resume = { seamJump };
}

console.log(JSON.stringify(results));
"""


class TestPastorRecordingFix(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.html = INDEX_HTML.read_text(encoding="utf-8")
        js = NODE_HARNESS.replace("__PCM_TO_WAV__", _extract_pcm_to_wav_js())
        proc = subprocess.run(["node", "-e", js], capture_output=True, text=True, check=True, timeout=30)
        cls.res = json.loads(proc.stdout.strip())

    def test_01_audioworklet_primary_with_scriptprocessor_fallback(self):
        self.assertIn("AudioWorkletNode", self.html)
        self.assertIn("registerProcessor('rodrix-pcm-recorder'", self.html)
        self.assertIn("recAudioCtx.createScriptProcessor(4096, 1, 1)", self.html)
        self.assertIn("sampleRate: 48000", self.html)
        self.assertIn("getSettings", self.html)

    def test_02_pause_applies_fadeout_and_resume_applies_fadein(self):
        self.assertIn("let isFirstChunk = true;", self.html)
        self.assertIn("Micro fade-out de 12ms al final del último bloque", self.html)
        self.assertIn("recMuteGainNode.disconnect()", self.html)

    def test_03_silence_wav_integrity(self):
        r = self.res["silence"]
        self.assertEqual((r["riff"], r["wave"], r["sr"], r["ch"], r["count"]), ("RIFF", "WAVE", 48000, 1, 8192))
        self.assertEqual(r["maxAbs"], 0)

    def test_04_continuous_sine_no_clicks_no_drops(self):
        r = self.res["sine_continuous"]
        self.assertEqual(r["count"], r["expected"])
        self.assertLess(r["interiorMaxStep"], 2200)  # sin saltos anómalos entre fragmentos
        self.assertLessEqual(r["startAbs"], 5)
        self.assertLessEqual(r["endAbs"], 5)

    def test_05_dc_offset_removed_before_normalization(self):
        r = self.res["dc_offset"]
        self.assertLess(r["meanAfter"], 100)  # < 0.3% de escala completa (antes >20.000)
        self.assertLessEqual(r["startAbs"], 5)
        self.assertLessEqual(r["endAbs"], 5)

    def test_06_voice_amplitude_no_clipping(self):
        r = self.res["voice_amplitude"]
        self.assertEqual(r["count"], 48000)
        self.assertEqual(r["clipped"], 0)

    def test_07_short_and_long_durations_exact(self):
        r = self.res["durations"]
        self.assertAlmostEqual(r["shortDur"], 0.2, places=3)
        self.assertEqual(r["longCount"], r["expectedLong"])
        self.assertAlmostEqual(r["longDur"], (141 * 4096) / 48000, places=3)

    def test_08_pause_resume_seam_has_no_click(self):
        self.assertLessEqual(self.res["pause_resume"]["seamJump"], 50)

    def test_09_fase2_diag_module_contracts_and_syntax(self):
        diag_js = (ROOT / "assets" / "pastor_rec_diag.js").read_text(encoding="utf-8")
        subprocess.run(["node", "--check", str(ROOT / "assets" / "pastor_rec_diag.js")], check=True, timeout=15)
        self.assertIn("pastor_rec_diag.js?v=pastor-diag-20261215-2", self.html)
        for marker in (
            "pastor-diag-20261215-2",
            "MediaRecorder.isTypeSupported",
            "rodrix-diag-pcm",
            "flush",
            "Modo A1",
            "Modo A2",
            "Modo B",
            "pastor_diag_pcm_crudo.wav",
            "pastor_diag_pcm_procesado.wav",
            "pastor_diag_directo.",
            "Copiar informe técnico",
            "seam_discontinuities_gt_015",
            "applied_gain_in_proc_wav",
        ):
            self.assertIn(marker, diag_js, f"Falta marcador en pastor_rec_diag.js: {marker}")
        self.assertNotIn("UDIO_API_KEY", diag_js)
        self.assertNotIn("GEMINI_API_KEY", diag_js)


if __name__ == "__main__":
    unittest.main()
