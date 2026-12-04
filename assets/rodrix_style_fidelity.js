/* RODRIX_STYLE_LITERAL_V1 */
(function () {
  'use strict';
  const get = id => document.getElementById(id);
  function refresh(init) {
    const select = get('rodrixStyleFidelity');
    if (!select) return;
    const mode = select.value || 'strict';
    const strict = mode === 'strict';
    const pair = strict ? [100, 0] : mode === 'balanced' ? [75, 25] : [50, 70];
    for (const [id, label, value] of [['styleInfluence','siVal',pair[0]],['weirdness','wVal',pair[1]]]) {
      const input = get(id), output = get(label);
      if (input) { input.disabled = strict; input.value = String(value); }
      if (output) output.textContent = value + '%';
    }
    const note = get('rodrixStyleFidelityNote');
    if (note) note.textContent = strict ? 'Estricto: solo STYLE y exclusiones escritas. Los presets, Estudio Virtual, género vocal y directivas de producción no se agregan al texto. Suno: adherencia 1.0 / desviación 0.0; MiniMax: solo texto. Letra automática no admite exclusiones separadas. El audio puede variar.' : 'Modo asistido: conserva los controles de arreglo y el procesamiento existente. Puedes ajustar los pesos de Suno. No garantiza el resultado sonoro.';
    if (!init && typeof window.scheduleStyleFinalPreview === 'function') window.scheduleStyleFinalPreview(true);
  }
  function bind() {
    const select = get('rodrixStyleFidelity');
    if (!select) return;
    select.value = 'strict';
    select.addEventListener('change', () => refresh(false));
    refresh(true);
  }
  if (document.readyState === 'loading') document.addEventListener('DOMContentLoaded', bind, {once:true}); else bind();
})();
