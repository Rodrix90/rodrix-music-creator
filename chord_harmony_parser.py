"""
RODRIX MUSIC CREATOR 4.0 — Motor Avanzado de Interpretación Armónica de Acordes.

Reconoce dinámicamente cualquier tonalidad, familia de acordes (mayores, menores,
séptimas, novenas, oncenas, trecenas, disminuidos, semidisminuidos, aumentados,
suspendidos, add, alterados con múltiples tensiones, inversiones y bajos slash),
en notación anglosajona y latina, con soporte para acordes encima de la letra,
intercalados entre paréntesis/corchetes, Markdown, secciones musicales e
instrucciones de producción.

Diseñado para producir descripciones armónicas compactas optimizadas para el
campo STYLE FINAL de UdioAPI (<= 1.000 caracteres) preservando la paridad exacta
entre /api/preview_parameters y la generación real.
"""

from __future__ import annotations

import re
from typing import Any, Dict, List, Optional, Tuple

CHROMATIC_SHARP = ["C", "C#", "D", "D#", "E", "F", "F#", "G", "G#", "A", "A#", "B"]
CHROMATIC_FLAT = ["C", "Db", "D", "Eb", "E", "F", "Gb", "G", "Ab", "A", "Bb", "B"]

NOTE_TO_SEMITONE = {
    "C": 0, "B#": 0, "Dbb": 0,
    "C#": 1, "Db": 1,
    "D": 2, "C##": 2, "Ebb": 2,
    "D#": 3, "Eb": 3,
    "E": 4, "Fb": 4, "D##": 4,
    "F": 5, "E#": 5, "Gbb": 5,
    "F#": 6, "Gb": 6,
    "G": 7, "F##": 7, "Abb": 7,
    "G#": 8, "Ab": 8,
    "A": 9, "G##": 9, "Bbb": 9,
    "A#": 10, "Bb": 10,
    "B": 11, "Cb": 11, "A##": 11,
}

# Escalas diatónicas (intervalos en semitonos desde la tónica) y cualidades esperadas
_MAJOR_SCALE_OFFSETS = {0: "maj", 2: "min", 4: "min", 5: "maj", 7: "dom", 9: "min", 11: "dim"}
_MINOR_SCALE_OFFSETS = {0: "min", 2: "dim", 3: "maj", 5: "min", 7: "min", 8: "maj", 10: "maj"}

LATIN_ROOT_MAP = {
    "sol": "G",
    "do": "C",
    "re": "D",
    "mi": "E",
    "fa": "F",
    "la": "A",
    "si": "B",
}

# Ordenados por longitud descendente para evitar que "So" o prefijos parciales colisionen
_LATIN_ROOT_RE = re.compile(r"^(Sol|Do|Re|Mi|Fa|La|Si)(##|bb|[#b])?(.*)$")
_LATIN_ROOT_CI_RE = re.compile(r"^(sol|do|re|mi|fa|la|si)(##|bb|[#b])?(.*)$", re.IGNORECASE)
_ANGLO_ROOT_RE = re.compile(r"^([A-G])(##|bb|[#b])?(.*)$")
_ANGLO_ROOT_CI_RE = re.compile(r"^([A-Ga-g])(##|bb|[#b])?(.*)$")

NOTE_SPANISH_NAMES = {
    "C": "Do Mayor", "C#": "Do# Mayor", "Db": "Re♭ Mayor",
    "D": "Re Mayor", "D#": "Re# Mayor", "Eb": "Mi♭ Mayor",
    "E": "Mi Mayor", "F": "Fa Mayor", "F#": "Fa# Mayor", "Gb": "Sol♭ Mayor",
    "G": "Sol Mayor", "G#": "Sol# Mayor", "Ab": "La♭ Mayor",
    "A": "La Mayor", "A#": "La# Mayor", "Bb": "Si♭ Mayor", "B": "Si Mayor",
    "Cm": "Do menor", "C#m": "Do# menor", "Dbm": "Re♭ menor",
    "Dm": "Re menor", "D#m": "Re# menor", "Ebm": "Mi♭ menor",
    "Em": "Mi menor", "Fm": "Fa menor", "F#m": "Fa# menor", "Gbm": "Sol♭ menor",
    "Gm": "Sol menor", "G#m": "Sol# menor", "Abm": "La♭ menor",
    "Am": "La menor", "A#m": "La# menor", "Bbm": "Si♭ menor", "Bm": "Si menor",
}

# Palabras breves que son notas válidas sin alteración ni extensión y también palabras reales
_AMBIGUOUS_BARE_LATIN = {"do", "re", "mi", "fa", "sol", "la", "si"}
_AMBIGUOUS_BARE_ANGLO = {"A", "Am"}

# Gramática dinámica composicional para el sufijo de un acorde (sin lista cerrada):
# Permite cualquier combinación válida de cualidad + extensión + alteraciones/tensiones encadenadas
# (con o sin paréntesis internos, ej: m7b5, dim7, maj9#11, 7b9#5, 7(#9,b13), 13sus4, 6/9, m(maj7), alt).
_ALT_OR_TENSION_ATOM = (
    r"(?:"
    r"alt"
    r"|sus[24]?"
    r"|add(?:[#b+-]?(?:2|4|6|9|11|13))"
    r"|(?:no|omit)[35]"
    r"|[#b+-](?:5|6|9|11|13)"
    r"|(?:maj|min|M|m)(?:7|9|11|13)?"
    r"|6/9|69"
    r")"
)
_PAREN_MODIFIER = (
    r"\("
    r"(?:"
    r"(?:alt|sus[24]?|add[#b+-]?(?:2|4|6|9|11|13)|(?:no|omit)[35]|maj(?:7|9|11|13)?|M(?:7|9|11|13)?|[#b+-]?(?:2|4|5|6|7|9|11|13))"
    r"(?:[\s,/]+(?:alt|sus[24]?|add[#b+-]?(?:2|4|6|9|11|13)|(?:no|omit)[35]|maj(?:7|9|11|13)?|M(?:7|9|11|13)?|[#b+-]?(?:2|4|5|6|7|9|11|13)))*"
    r")"
    r"\)"
)

_CORE_QUALITY_RE = re.compile(
    r"^(?:"
    # Cualidad base (opcional) — evitar abreviaturas ambiguas como 'ma'/'mi'/'men' que colisionan con palabras reales ('Ama', 'Amen')
    r"(?:maj|ma(?=7|9|11|13)|min|mi(?=7|9|11|13)|dim|dism|dis(?=7)|aug|aum|m7b5|m|M|-|\+|°|ø|o(?=7|$))?"
    # Extensión principal opcional (incluyendo mMaj7, mmaj7, m(maj7), 6/9, 69, 2, 4, 5, 6, 7, 9, 11, 13)
    r"(?:(?:maj|M)(?:7|9|11|13)|6/9|69|13|11|9|7|6|5|4|2)?"
    # Cadena arbitraria de alteraciones, suspensiones, adds, omits y paréntesis de tensiones
    r"(?:" + _ALT_OR_TENSION_ATOM + r"|" + _PAREN_MODIFIER + r")*"
    r")$"
)

# Validación de que el sufijo, si no es vacío, realmente contiene al menos un componente musical coherente
_SUFFIX_VALIDATOR_RE = _CORE_QUALITY_RE

# Símbolos musicales auxiliares permitidos en una línea de acordes (barras, repeticiones, separadores)
_CHORD_LINE_FILLER_RE = re.compile(
    r"^(?:\|+|:?\|\|:?|//+|/|[-–—]+|→|->|=>|•|·|\.{2,}|%|~|x\d+|\d+x|\(x\d+\)|\(\d+x\)|N\.?C\.?|hold|ring|stop|,|;)$",
    re.IGNORECASE,
)

# Líneas de tablatura de guitarra/bajo (ej: e|---0---3---|)
_TAB_LINE_RE = re.compile(
    r"^\s*[eBGDAEebgda][#b]?\s*\|[-0-9hHpPbBrRsS/\\~xXvV^()\s|]+\|?\s*$"
)

# Encabezados de sección (inglés y español, con numeración o calificadores opcionales)
_SECTION_KEYWORDS = (
    r"pre[\s-]*chorus|pre[\s-]*coro|precoro|pre[\s-]*estribillo|"
    r"post[\s-]*chorus|post[\s-]*coro|"
    r"final\s+chorus|coro\s+final|"
    r"guitar\s+solo|piano\s+solo|bass\s+solo|drum\s+solo|sax\s+solo|instrumental\s+solo|"
    r"fade[\s-]*out|fadeout|"
    r"intro(?:ducci[oó]n)?|verse|verso|estrofa|chorus|coro|estribillo|refrain|refr[aá]n|"
    r"bridge|puente|solo|instrumental|interlude|interludio|outro|salida|coda|tag|vamp|ending|final|break|turnaround"
)
_SECTION_LINE_RE = re.compile(
    r"^(?P<bracket>\[)?\s*"
    r"(?P<label>(?:" + _SECTION_KEYWORDS + r")(?:\s*(?:\d+|[IVX]{1,3}|[A-B](?=\b)|final|ac[uú]stic[oa]|suave|instrumental))?)"
    r"\s*(?P<close>\])?\s*(?P<colon>:)?(?P<rest>.*)$",
    re.IGNORECASE,
)

# Instrucciones de producción (fade out, dinámicas, solos, repeticiones, etc.)
_FADE_CUE_RE = re.compile(
    r"^(?:(?P<sec1>\d+)\s*-?\s*(?:sec(?:ond)?s?|seg(?:undo)?s?)\s+fade\s*(?P<dir1>out|in)"
    r"|fade\s*(?P<dir2>out|in)(?:\s*(?:over|en|for)?\s*(?P<sec2>\d+)\s*-?\s*(?:sec(?:ond)?s?|seg(?:undo)?s?))?"
    r"|(?P<mod>slow|gradual|soft|long|quick|suave|lento)\s+fade\s*(?P<dir3>out|in)"
    r"|desvanecer(?:\s+en\s+(?P<sec3>\d+)\s*(?:seg(?:undo)?s?|s))?)$",
    re.IGNORECASE,
)

_PRODUCTION_CUE_RE = re.compile(
    r"^(?:"
    r"\d+\s*-?\s*(?:sec(?:ond)?s?|seg(?:undo)?s?)\s+fade\s*(?:out|in)"
    r"|fade\s*(?:out|in)(?:\s+(?:over|en|for)?\s*\d+\s*-?\s*(?:sec(?:ond)?s?|seg(?:undo)?s?))?"
    r"|(?:slow|gradual|soft|long|quick|suave|lento)\s+fade\s*(?:out|in)"
    r"|desvanecer(?:\s+en\s+\d+\s*(?:seg(?:undo)?s?|s))?"
    r"|ritardando|rit\.?|rallentando|rall\.?|accelerando|crescendo|decrescendo|diminuendo"
    r"|a\s*cappella|acapella"
    r"|(?:instrumental|guitar|piano|bass|drum|synth|organ|strings?)\s+(?:break|solo|intro|outro|interlude|fill|swell)"
    r"|(?:solo\s+(?:de\s+)?(?:guitarra|piano|bajo|bater[ií]a|voz|teclado))"
    r"|(?:soft|gentle|quiet|loud|heavy|intimate|whispered|spoken|susurrado|suave|fuerte)(?:\s+(?:piano|guitar|vocals?|voice|ending|dynamics?|build))?"
    r"|(?:build[\s-]*up|big\s+finish|final\s+(?:suave|potente|en\s+calma)|corte\s+seco|hard\s+stop|full\s+stop|stop|pause|pausa|silencio)"
    r"|(?:full\s+band\s+enters?|drums?\s+enter|band\s+drops?\s+out|entra\s+(?:banda|bater[ií]a|coro)|baja\s+intensidad|sube\s+intensidad|sin\s+bater[ií]a)"
    r"|(?:repeat(?:\s+\d*x|\s+x?\d+)?|repetir(?:\s+x?\d+)?|x\d+|\d+x|bis)"
    r")$",
    re.IGNORECASE,
)


def _normalize_unicode_music(text: str) -> str:
    if not text:
        return ""
    return (
        text.replace("♯", "#")
        .replace("♭", "b")
        .replace("𝄪", "##")
        .replace("𝄫", "bb")
        .replace("−", "-")
        .replace("–", "-")
        .replace("—", "-")
        .replace("Δ", "maj")
        .replace("△", "maj")
        .replace("＋", "+")
        .replace("º", "°")
        .replace("Ø", "ø")
    )


def _strip_markdown_inline(text: str, preserve_width: bool = False) -> str:
    """Elimina envoltorios Markdown (**negrita**, *cursiva*, __sub__, `code`, ~~tachado~~)."""
    if not text:
        return ""
    if preserve_width:
        # Sustituye marcadores Markdown por espacios del mismo largo para no desplazar columnas
        s = re.sub(r"(\*\*|__|~~|`)", lambda m: " " * len(m.group(0)), text)
        # * o _ que envuelven palabras/acordes (no dentro de identificadores)
        s = re.sub(r"(?<!\w)[*_](?=\S)|(?<=\S)[*_](?!\w)", " ", s)
        return s
    s = re.sub(r"(\*\*|__|~~|`)", "", text)
    s = re.sub(r"(?<!\w)[*_](?=\S)|(?<=\S)[*_](?!\w)", "", s)
    return s


def _strip_markdown_line_prefix(line: str, preserve_width: bool = False) -> str:
    """Limpia prefijos Markdown de línea (# encabezados, > citas) sin alterar acordes."""
    m = re.match(r"^(\s*(?:>+\s*|#{1,6}\s+))", line)
    if not m:
        return line
    prefix = m.group(1)
    rest = line[len(prefix):]
    if preserve_width:
        return (" " * len(prefix)) + rest
    return rest


def _parse_bass_note(raw_bass: str, allow_lowercase: bool = False) -> Optional[str]:
    b = _normalize_unicode_music(raw_bass or "").strip()
    if not b:
        return None
    m_lat = _LATIN_ROOT_CI_RE.match(b) if allow_lowercase else _LATIN_ROOT_RE.match(b)
    if m_lat and not m_lat.group(3):
        base = LATIN_ROOT_MAP[m_lat.group(1).lower()]
        acc = m_lat.group(2) or ""
        return base + acc
    # También soportar Latin todo mayúsculas: FA#, SOL, SI, MIB
    m_lat_up = re.match(r"^(SOL|DO|RE|MI|FA|LA|SI)(##|bb|[#b])?$", b)
    if m_lat_up:
        return LATIN_ROOT_MAP[m_lat_up.group(1).lower()] + (m_lat_up.group(2) or "")
    m_ang = _ANGLO_ROOT_CI_RE.match(b) if allow_lowercase else _ANGLO_ROOT_RE.match(b)
    if m_ang and not m_ang.group(3):
        return m_ang.group(1).upper() + (m_ang.group(2) or "")
    return None


def _split_top_level_slash(token: str) -> Tuple[str, Optional[str]]:
    """
    Separa el bajo alternativo (/F#, /B, /Fa#) del cuerpo del acorde sin romper '6/9'
    ni barras internas dentro de paréntesis como 'G7(#9/b13)'.
    """
    depth = 0
    slash_idx = -1
    for idx, ch in enumerate(token):
        if ch == "(":
            depth += 1
        elif ch == ")":
            depth = max(0, depth - 1)
        elif ch == "/" and depth == 0:
            # Ignorar 6/9 (la barra está precedida por '6' y seguida por '9')
            if idx > 0 and token[idx - 1] == "6" and idx + 1 < len(token) and token[idx + 1] == "9":
                continue
            slash_idx = idx
    if slash_idx == -1:
        return token, None
    return token[:slash_idx], token[slash_idx + 1:]


def _normalize_quality_suffix(raw_suffix: str, is_latin: bool) -> str:
    """Normaliza símbolos Unicode/españoles del sufijo SIN simplificar ni perder tensiones."""
    s = raw_suffix
    if not s:
        return ""
    # Normalizar notaciones equivalentes preservando exactamente la identidad armónica:
    # ø / ø7 -> m7b5 ; °7 -> dim7 ; ° -> dim ; dism/dis -> dim ; aum -> aug ; may -> maj ; men -> m
    s = re.sub(r"^ø7?$", "m7b5", s)
    s = s.replace("ø7", "m7b5").replace("ø", "m7b5")
    s = s.replace("°", "dim")
    s = re.sub(r"^dism", "dim", s, flags=re.IGNORECASE)
    s = re.sub(r"^dis(?=7)", "dim", s, flags=re.IGNORECASE)
    s = re.sub(r"^aum", "aug", s, flags=re.IGNORECASE)
    s = re.sub(r"^ma(?=7|9|11|13)", "maj", s)
    s = re.sub(r"^mi(?=7|9|11|13)", "m", s)
    # En notación latina o anglosajona: M7 / M9 / M11 / M13 -> maj7 / maj9 / ... ; M solo -> "" (tríada mayor)
    if s == "M":
        return ""
    s = re.sub(r"^M(7|9|11|13)", r"maj\1", s)
    # Normalizar min -> m solo si venía en notación mixta? Mejor conservar o estandarizar:
    # Mantener sufijos estándar (maj7, m7, dim7, sus4, add9, 7b9#5, m7b5, 6/9, etc.) sin simplificar.
    s = re.sub(r"^min(?=\d|$|\(|[#b+-])", "m", s)
    # Notación jazz con guión inicial para menor: C-7 -> Cm7, B-7b5 -> Bm7b5, A- -> Am
    if s.startswith("-"):
        s = "m" + s[1:]
    # o7 -> dim7 (ej: F#o7 -> F#dim7)
    if s == "o7":
        s = "dim7"
    elif s == "o" and not is_latin:
        s = "dim"
    return s


def parse_chord_token(token: str, allow_lowercase_latin: bool = False) -> Optional[Dict[str, Any]]:
    """
    Analiza dinámicamente un token y determina si corresponde a un acorde válido.
    Devuelve metadatos completos y el símbolo canónico preservando todas las
    extensiones, alteraciones, tensiones e inversiones.
    """
    if not token:
        return None
    cleaned = _strip_markdown_inline(token.strip())
    # Retirar signos de puntuación externos sin tocar paréntesis internos de alteraciones como G7(b9,#5)
    cleaned = re.sub(r"^[\[\]{},;:|•·]+", "", cleaned)
    cleaned = re.sub(r"[\[\]{},;:|•·\.]+$", "", cleaned)
    # Si todo el token está envuelto en un par de paréntesis externos, quitar solo ese par balanceado
    while cleaned.startswith("(") and cleaned.endswith(")"):
        depth = 0
        wraps_all = True
        for i, ch in enumerate(cleaned):
            if ch == "(":
                depth += 1
            elif ch == ")":
                depth -= 1
                if depth == 0 and i < len(cleaned) - 1:
                    wraps_all = False
                    break
        if wraps_all and depth == 0:
            cleaned = cleaned[1:-1].strip()
        else:
            break

    cleaned = _normalize_unicode_music(cleaned).strip()
    if not cleaned or len(cleaned) > 28:
        return None

    # Verificar paréntesis balanceados internos
    depth = 0
    for ch in cleaned:
        if ch == "(":
            depth += 1
        elif ch == ")":
            depth -= 1
            if depth < 0:
                return None
    if depth != 0:
        return None

    body, raw_bass = _split_top_level_slash(cleaned)
    if not body:
        return None

    bass_note: Optional[str] = None
    if raw_bass is not None:
        bass_note = _parse_bass_note(raw_bass, allow_lowercase=allow_lowercase_latin)
        if not bass_note:
            return None

    # 1) Intentar raíz latina (Sol, Do, Re, Mi, Fa, La, Si — capitalizada o TODO MAYÚSCULAS; minúscula solo con sufijo explícito o allow_lowercase_latin)
    root: Optional[str] = None
    suffix_raw: str = ""
    is_latin = False
    was_lowercase_bare = False

    m_lat_cap = _LATIN_ROOT_RE.match(body)
    m_lat_up = re.match(r"^(SOL|DO|RE|MI|FA|LA|SI)(##|bb|[#b])?(.*)$", body)
    m_lat_ci = _LATIN_ROOT_CI_RE.match(body)

    if m_lat_cap:
        is_latin = True
        root = LATIN_ROOT_MAP[m_lat_cap.group(1).lower()] + (m_lat_cap.group(2) or "")
        suffix_raw = m_lat_cap.group(3) or ""
    elif m_lat_up:
        is_latin = True
        root = LATIN_ROOT_MAP[m_lat_up.group(1).lower()] + (m_lat_up.group(2) or "")
        suffix_raw = m_lat_up.group(3) or ""
    elif m_lat_ci:
        # Minúscula latina (ej: solm7, domaj7, fa#dim7, sib7): solo válida si tiene accidental/sufijo/bajo o allow_lowercase_latin
        lat_acc = m_lat_ci.group(2) or ""
        lat_rest = m_lat_ci.group(3) or ""
        if lat_acc or lat_rest or bass_note or allow_lowercase_latin:
            is_latin = True
            root = LATIN_ROOT_MAP[m_lat_ci.group(1).lower()] + lat_acc
            suffix_raw = lat_rest
            if not lat_acc and not lat_rest and not bass_note:
                was_lowercase_bare = True

    # Evitar falso positivo "Solo" -> Sol + o (dim)
    if is_latin and suffix_raw.lower() == "o":
        return None

    # 2) Si no coincidió con raíz latina válida (o el sufijo latino no valida), intentar raíz anglosajona
    def _validate_suffix(suf: str, latin_flag: bool) -> Optional[str]:
        if suf == "":
            return ""
        # Evitar falsos positivos como "Cama", "Dime", "Fama", "Gama", "Baja"
        if not _SUFFIX_VALIDATOR_RE.match(suf):
            return None
        norm_suf = _normalize_quality_suffix(suf, latin_flag)
        return norm_suf

    norm_suffix: Optional[str] = None
    if root is not None:
        norm_suffix = _validate_suffix(suffix_raw, True)
        if norm_suffix is None:
            # Podría ser una palabra/acorde anglosajón que empieza por D/F/A/E/B (ej: Dm7 empieza con D, no Do)
            root = None
            is_latin = False

    if root is None:
        m_ang = _ANGLO_ROOT_RE.match(body)
        if m_ang:
            cand_root = m_ang.group(1) + (m_ang.group(2) or "")
            cand_suf = m_ang.group(3) or ""
            cand_norm = _validate_suffix(cand_suf, False)
            if cand_norm is not None:
                root = cand_root
                suffix_raw = cand_suf
                norm_suffix = cand_norm
        else:
            # Raíz anglosajona en minúscula solo si tiene sufijo inequívoco (ej: cmaj7, f#dim7, g7b9#5)
            m_ang_low = _ANGLO_ROOT_CI_RE.match(body)
            if m_ang_low:
                acc = m_ang_low.group(2) or ""
                suf = m_ang_low.group(3) or ""
                has_unmistakable = bool(
                    acc
                    or bass_note
                    or re.search(r"(?:maj|dim|aug|sus|add|alt|\d|[#b+°ø])", suf, re.IGNORECASE)
                )
                if has_unmistakable:
                    cand_norm = _validate_suffix(suf, False)
                    if cand_norm is not None:
                        root = m_ang_low.group(1).upper() + acc
                        suffix_raw = suf
                        norm_suffix = cand_norm

    if root is None or norm_suffix is None:
        return None

    # Rechazar palabras ambiguas en minúscula sueltas
    if was_lowercase_bare and not allow_lowercase_latin:
        return None

    canonical = f"{root}{norm_suffix}" + (f"/{bass_note}" if bass_note else "")

    is_minor = bool(re.match(r"^m(?!aj)", norm_suffix)) and not norm_suffix.startswith("m7b5")
    is_dim_or_halfdim = bool(re.search(r"dim|m7b5|b5", norm_suffix, re.IGNORECASE))
    is_aug = bool(re.search(r"aug|\+", norm_suffix, re.IGNORECASE))
    has_extension = bool(re.search(r"(?:maj|sus|add|6|7|9|11|13|2|4|dim7)", norm_suffix, re.IGNORECASE))
    has_alteration = bool(re.search(r"(?:[#b+-](?:5|9|11|13)|alt|dim|aug|\+)", norm_suffix, re.IGNORECASE))
    has_slash = bass_note is not None

    is_ambiguous_bare = (
        not has_slash
        and not has_extension
        and not has_alteration
        and not (len(root) > 1)  # sin sostenido ni bemol
        and (
            (is_latin and body.lower() in _AMBIGUOUS_BARE_LATIN)
            or (not is_latin and body in _AMBIGUOUS_BARE_ANGLO)
        )
    )

    quality_class = "maj"
    if is_dim_or_halfdim:
        quality_class = "dim"
    elif is_minor:
        quality_class = "min"
    elif re.match(r"^(?:7|9|11|13)", norm_suffix) and not norm_suffix.startswith("maj"):
        quality_class = "dom"

    return {
        "raw": token,
        "canonical": canonical,
        "root": root,
        "suffix": norm_suffix,
        "slash": bass_note,
        "is_latin": is_latin,
        "quality_class": quality_class,
        "is_minor": is_minor,
        "is_dim_or_halfdim": is_dim_or_halfdim,
        "is_aug": is_aug,
        "has_extension": has_extension,
        "has_alteration": has_alteration,
        "has_slash": has_slash,
        "is_ambiguous_bare": is_ambiguous_bare,
    }


def is_chord_token(token: str, allow_lowercase_latin: bool = False) -> bool:
    return parse_chord_token(token, allow_lowercase_latin=allow_lowercase_latin) is not None


def normalize_chord_token(token: str) -> str:
    parsed = parse_chord_token(token, allow_lowercase_latin=True)
    return parsed["canonical"] if parsed else (token or "").strip()


def _shift_note_semitones(note: str, semitones: int) -> str:
    n = _normalize_unicode_music(note)
    use_flat = "b" in n
    idx = NOTE_TO_SEMITONE.get(n)
    if idx is None:
        return note
    new_idx = (idx + semitones) % 12
    return CHROMATIC_FLAT[new_idx] if use_flat else CHROMATIC_SHARP[new_idx]


def transpose_single_chord(token: str, semitones: int) -> str:
    parsed = parse_chord_token(token, allow_lowercase_latin=True)
    if not parsed:
        return token
    new_root = _shift_note_semitones(parsed["root"], semitones)
    new_slash = f"/{_shift_note_semitones(parsed['slash'], semitones)}" if parsed["slash"] else ""
    return f"{new_root}{parsed['suffix']}{new_slash}"


def _split_chord_sequence_str(seq: str) -> List[str]:
    """
    Divide una secuencia de acordes como:
      'Cmaj7 - Am7 - Dm7 - G7'
      'Cmaj7-Am7-Dm7-G7'
      'Em7 | A7 | Dmaj7 | D/F#'
      'Cmaj7, Bm7(b5), E7(b9,#5), Am9'
    sin romper paréntesis internos ni acordes con guión menor (C-7) ni slash (D/F#).
    """
    s = _normalize_unicode_music(_strip_markdown_inline(seq or "")).strip()
    if not s:
        return []

    tokens: List[str] = []
    buf: List[str] = []
    depth = 0
    i = 0
    n = len(s)

    while i < n:
        ch = s[i]
        if ch == "(":
            depth += 1
            buf.append(ch)
            i += 1
            continue
        if ch == ")":
            depth = max(0, depth - 1)
            buf.append(ch)
            i += 1
            continue
        if depth == 0:
            # Separadores explícitos fuera de paréntesis: espacio, coma, ;, |, →, ->, =>, •, ·
            if ch in " \t,|;•·→":
                if buf:
                    tokens.append("".join(buf))
                    buf = []
                i += 1
                continue
            if s[i:i + 2] in ("->", "=>"):
                if buf:
                    tokens.append("".join(buf))
                    buf = []
                i += 2
                continue
            # Barra con espacios alrededor ' / ' como separador de acordes (NO 'D/F#' ni '6/9')
            if ch == "/" and (i > 0 and s[i - 1].isspace()) and (i + 1 < n and s[i + 1].isspace()):
                if buf:
                    tokens.append("".join(buf))
                    buf = []
                i += 1
                continue
            # Guión usado como separador entre acordes sin espacios: 'Cmaj7-Am7' o 'Do-Sol'
            # NO dividir cuando el guión pertenece a un acorde menor ('C-7') o alteración ('G7-9')
            if ch == "-" and buf:
                rest = s[i + 1:]
                if re.match(r"^(?:[A-G]|(?:Sol|Do|Re|Mi|Fa|La|Si)\b|(?:Sol|Do|Re|Mi|Fa|La|Si)(?:[#b]|maj|min|dim|aug|sus|add|m|\d|/))", rest):
                    tokens.append("".join(buf))
                    buf = []
                    i += 1
                    continue
        buf.append(ch)
        i += 1

    if buf:
        tokens.append("".join(buf))

    return [t for t in tokens if t and not _CHORD_LINE_FILLER_RE.match(t)]


def _normalize_production_cue(text: str) -> Optional[str]:
    cleaned = _strip_markdown_inline(text or "").strip(" ()[]{}:;.,")
    if not cleaned:
        return None
    m_fade = _FADE_CUE_RE.match(cleaned)
    if m_fade:
        sec = m_fade.group("sec1") or m_fade.group("sec2") or m_fade.group("sec3")
        direction = (m_fade.group("dir1") or m_fade.group("dir2") or m_fade.group("dir3") or "out").lower()
        mod = (m_fade.group("mod") or "").lower()
        if sec:
            return f"{sec}-second fade {direction}"
        if mod in ("slow", "lento", "gradual"):
            return f"gradual fade {direction}"
        if mod in ("soft", "suave"):
            return f"soft fade {direction}"
        return f"fade {direction}"
    if _PRODUCTION_CUE_RE.match(cleaned):
        # Ignorar marcas meramente repetitivas como x2 / 2x en el STYLE FINAL
        if re.match(r"^(?:x\d+|\d+x|repeat(?:\s+x?\d+)?|repetir(?:\s+x?\d+)?|bis)$", cleaned, re.IGNORECASE):
            return ""
        return re.sub(r"\s+", " ", cleaned).strip()
    return None


def _normalize_section_label(raw_label: str) -> Tuple[str, str]:
    """Normaliza la etiqueta de sección preservando numeración (ej: 'Verse 1', 'Chorus', 'Fade Out')."""
    s = re.sub(r"\s+", " ", (raw_label or "").strip())
    low = s.lower()

    # Extraer sufijo numérico o calificador (ej: '1', '2', 'Final')
    m_num = re.search(r"\s+(\d+|[IVX]{1,3}|[A-B]|final|ac[uú]stic[oa]|suave|instrumental)$", s, re.IGNORECASE)
    suffix = ""
    base_part = low
    if m_num:
        raw_suf = m_num.group(1)
        base_part = low[:m_num.start()].strip()
        if raw_suf.lower() == "final":
            suffix = " Final"
        else:
            suffix = f" {raw_suf.upper() if len(raw_suf) <= 3 and not raw_suf.isdigit() else raw_suf}"

    if "fade" in low:
        return ("Fade Out", "Fade Out")
    if "pre" in base_part and ("coro" in base_part or "chorus" in base_part or "estribillo" in base_part):
        return (f"Pre-Chorus{suffix}", "Pre-Chorus")
    if "post" in base_part and ("coro" in base_part or "chorus" in base_part):
        return (f"Post-Chorus{suffix}", "Post-Chorus")
    if "intro" in base_part:
        return (f"Intro{suffix}", "Intro")
    if "coro" in base_part or "chorus" in base_part or "estribillo" in base_part or "refrain" in base_part:
        if "final" in base_part and not suffix:
            return ("Final Chorus", "Chorus")
        return (f"Chorus{suffix}", "Chorus")
    if "puente" in base_part or "bridge" in base_part:
        return (f"Bridge{suffix}", "Bridge")
    if "solo" in base_part:
        if "guitar" in base_part:
            return (f"Guitar Solo{suffix}", "Solo")
        if "piano" in base_part:
            return (f"Piano Solo{suffix}", "Solo")
        return (f"Solo{suffix}", "Solo")
    if "interlud" in base_part:
        return (f"Interlude{suffix}", "Interlude")
    if "instrumental" in base_part or "break" in base_part or "turnaround" in base_part:
        return (f"Instrumental{suffix}", "Instrumental")
    if "outro" in base_part or "salida" in base_part or "ending" in base_part or base_part == "final":
        return (f"Outro{suffix}", "Outro")
    if "coda" in base_part:
        return (f"Coda{suffix}", "Coda")
    if "tag" in base_part or "vamp" in base_part or "refrán" in base_part or "refran" in base_part:
        return (f"Tag{suffix}", "Tag")
    return (f"Verse{suffix}", "Verse")


def _find_top_level_delimited_groups(line: str) -> List[Dict[str, Any]]:
    """
    Encuentra grupos balanceados de nivel superior `(...)` y `[...]` en una línea,
    soportando paréntesis anidados en acordes complejos como `(Cmaj7 - Bm7(b5) - G7(b9,#5))`.
    """
    groups: List[Dict[str, Any]] = []
    i = 0
    n = len(line)
    while i < n:
        ch = line[i]
        if ch in "([":
            close_ch = ")" if ch == "(" else "]"
            depth = 1
            j = i + 1
            while j < n and depth > 0:
                c = line[j]
                if c == ch:
                    depth += 1
                elif c == close_ch:
                    depth -= 1
                j += 1
            if depth == 0:
                groups.append({
                    "start": i,
                    "end": j,
                    "open": ch,
                    "close": close_ch,
                    "inner": line[i + 1:j - 1],
                    "full": line[i:j],
                })
                i = j
                continue
        i += 1
    return groups


def _extract_chords_from_group(inner: str, allow_lowercase_latin: bool = False) -> Optional[List[Dict[str, Any]]]:
    """Devuelve la lista de acordes parseados si TODO el contenido del grupo corresponde a acordes válidos."""
    tokens = _split_chord_sequence_str(inner)
    if not tokens:
        return None
    parsed_list: List[Dict[str, Any]] = []
    for tok in tokens:
        p = parse_chord_token(tok, allow_lowercase_latin=allow_lowercase_latin)
        if not p:
            return None
        parsed_list.append(p)
    # Protección anti-falsos positivos para 1 solo token ambiguo entre paréntesis como '(La)' o '(Si)' o '(A)'
    if len(parsed_list) == 1 and parsed_list[0]["is_ambiguous_bare"] and not allow_lowercase_latin:
        # En corchetes [A] o [Am] sí suele ser acorde ChordPro; en paréntesis (A) / (Si) / (La) suele ser texto
        return None
    return parsed_list


def _classify_chord_only_line(raw_line: str) -> Optional[List[Dict[str, Any]]]:
    """
    Analiza si una línea completa es una línea de acordes (encima de la letra o instrumental).
    Devuelve la lista de acordes con sus posiciones de columna (`col`) o `None` si es letra.
    """
    no_prefix = _strip_markdown_line_prefix(raw_line, preserve_width=True)
    aligned = _strip_markdown_inline(no_prefix, preserve_width=True)
    if not aligned.strip():
        return None

    # Extraer tokens preservando su columna exacta en la línea
    raw_spans: List[Tuple[int, str]] = []
    for m in re.finditer(r"\S+", aligned):
        raw_spans.append((m.start(), m.group(0)))

    if not raw_spans:
        return None

    # Si un token es una cadena unida por guiones tipo 'Cmaj7-Am7-Dm7-G7', expandir conservando columnas
    expanded_spans: List[Tuple[int, str]] = []
    for col, tok in raw_spans:
        if _CHORD_LINE_FILLER_RE.match(tok):
            continue
        sub_toks = _split_chord_sequence_str(tok)
        if len(sub_toks) > 1:
            cursor = col
            for st in sub_toks:
                pos = tok.find(st, max(0, cursor - col))
                expanded_spans.append((col + (pos if pos >= 0 else 0), st))
                cursor = col + (pos if pos >= 0 else 0) + len(st)
        elif len(sub_toks) == 1:
            expanded_spans.append((col, sub_toks[0]))

    if not expanded_spans:
        return None

    parsed_chords: List[Dict[str, Any]] = []
    non_chords: List[str] = []
    for col, tok in expanded_spans:
        p = parse_chord_token(tok, allow_lowercase_latin=False)
        if p:
            p_copy = dict(p)
            p_copy["col"] = col
            parsed_chords.append(p_copy)
        else:
            non_chords.append(tok)

    if not parsed_chords:
        return None

    total = len(expanded_spans)
    ratio = len(parsed_chords) / total

    # Exigir alta pureza de acordes para nunca confundir versos reales con acordes
    if non_chords:
        # Permitir pequeños símbolos musicales o anotaciones cortas solo si >= 75% son acordes y hay >= 2 acordes
        if not (len(parsed_chords) >= 2 and ratio >= 0.75 and all(len(nc) <= 5 for nc in non_chords)):
            return None

    # Protección para líneas de 1 sola palabra ambigua ('A', 'Am', 'La', 'Si', 'Mi', 'Sol', 'Do', 'Re', 'Fa')
    if len(parsed_chords) == 1 and parsed_chords[0]["is_ambiguous_bare"]:
        # Marcar como tentativo para que el llamador verifique si el documento realmente tiene contexto armónico
        parsed_chords[0]["_tentative_single_ambiguous"] = True

    return parsed_chords


def _map_column_to_lyric_word(lyric_line: str, col: int) -> str:
    """Asocia la columna de un acorde encima de la letra con la palabra correspondiente debajo."""
    if not lyric_line:
        return ""
    words = [(m.start(), m.end(), m.group(0)) for m in re.finditer(r"\S+", lyric_line)]
    if not words:
        return ""
    for start, end, w in words:
        if start <= col <= end:
            return w
    # Si la columna cae entre palabras o después de la última, elegir la palabra más cercana a la derecha o la última
    for start, end, w in words:
        if start >= col:
            return w
    return words[-1][2]


def detect_musical_key(parsed_chords: List[Dict[str, Any]]) -> Tuple[str, str]:
    """
    Infiera la tonalidad más probable usando puntuación diatónica (escala mayor y menor
    natural/armónica) + peso de tónica inicial/final + cadencias V -> I.
    """
    if not parsed_chords:
        return ("", "")

    chords_with_semi: List[Tuple[int, str, str]] = []
    for p in parsed_chords:
        semi = NOTE_TO_SEMITONE.get(p["root"])
        if semi is not None:
            chords_with_semi.append((semi, p["quality_class"], p["root"]))

    if not chords_with_semi:
        return ("", "")

    has_flats = any("b" in c[2] for c in chords_with_semi)
    first_semi, first_q, first_root = chords_with_semi[0]
    last_semi, last_q, _ = chords_with_semi[-1]

    best_score = -1e9
    best_semi = first_semi
    best_mode = "Minor" if first_q == "min" else "Major"

    for tonic in range(12):
        # Evaluar Mayor y menor
        for mode_name, scale_map in (("Major", _MAJOR_SCALE_OFFSETS), ("Minor", _MINOR_SCALE_OFFSETS)):
            score = 0.0
            for idx, (semi, qclass, _) in enumerate(chords_with_semi):
                rel = (semi - tonic) % 12
                expected = scale_map.get(rel)
                if expected is not None:
                    score += 2.0
                    if (
                        expected == qclass
                        or (expected == "dom" and qclass in ("maj", "dom"))
                        or (mode_name == "Minor" and rel == 7 and qclass in ("dom", "maj"))  # V7 armónico en menor
                        or (mode_name == "Major" and rel == 0 and qclass == "maj")
                    ):
                        score += 1.5
                else:
                    # Dominantes secundarios comunes (ej: V/ii, V/V, V/vi) penalizan menos que acordes ajenos
                    if qclass == "dom" and rel in (2, 4, 9, 11):
                        score += 0.25
                    else:
                        score -= 1.0

                # Cadencia V -> I
                if idx > 0:
                    prev_semi, prev_q, _ = chords_with_semi[idx - 1]
                    if (prev_semi - tonic) % 12 == 7 and rel == 0:
                        if (mode_name == "Major" and qclass == "maj") or (mode_name == "Minor" and qclass == "min"):
                            score += 2.5

            # Peso fuerte de tónica en primer y último acorde
            if first_semi == tonic:
                if (mode_name == "Major" and first_q in ("maj", "dom")) or (mode_name == "Minor" and first_q == "min"):
                    score += 3.5
                else:
                    score += 0.5
            if last_semi == tonic:
                if (mode_name == "Major" and last_q in ("maj", "dom")) or (mode_name == "Minor" and last_q == "min"):
                    score += 2.5

            if score > best_score:
                best_score = score
                best_semi = tonic
                best_mode = mode_name

    # Elegir ortografía (# o b) coherente con la raíz original o armadura estándar
    if best_semi == first_semi and first_root in NOTE_SPANISH_NAMES:
        tonic_name = first_root
    else:
        # Usar bemoles para tonalidades naturalmente con bemoles (F, Bb, Eb, Ab, Db; Dm, Gm, Cm, Fm, Bbm)
        flat_major_tonics = {1, 3, 5, 8, 10}
        flat_minor_tonics = {0, 2, 3, 5, 7, 10}
        prefer_flat = has_flats or (
            (best_mode == "Major" and best_semi in flat_major_tonics)
            or (best_mode == "Minor" and best_semi in flat_minor_tonics)
        )
        tonic_name = CHROMATIC_FLAT[best_semi] if prefer_flat else CHROMATIC_SHARP[best_semi]

    key_full = f"{tonic_name} {best_mode}"
    es_lookup = f"{tonic_name}m" if best_mode == "Minor" else tonic_name
    spanish_key = NOTE_SPANISH_NAMES.get(es_lookup, key_full)
    return (key_full, spanish_key)


def _format_phrase_chords(chords: List[str]) -> str:
    """Une los acordes de una frase con '-' evitando duplicación consecutiva idéntica dentro de la frase."""
    out: List[str] = []
    for c in chords:
        if not out or out[-1] != c:
            out.append(c)
    return "-".join(out)


def _merge_identical_sections(section_entries: List[Dict[str, Any]]) -> List[Dict[str, Any]]:
    """
    Evita duplicaciones innecesarias en STYLE FINAL cuando existen secciones repetidas
    con progresiones idénticas (ej: 3 repeticiones de Chorus -> 1 entrada 'Chorus';
    Verse 1 y Verse 2 idénticos -> 'Verse 1/2').
    """
    merged: List[Dict[str, Any]] = []
    by_signature: Dict[str, int] = {}

    for sec in section_entries:
        raw_phrases: List[str] = []
        for ph in sec.get("phrases", []):
            ps = _format_phrase_chords(ph.get("chords", []))
            if ps:
                raw_phrases.append(ps)
        if not raw_phrases:
            continue

        # Comprimir frases consecutivas idénticas preservando su conteo exacto con (xN)
        phrase_strs: List[str] = []
        idx_p = 0
        while idx_p < len(raw_phrases):
            cur = raw_phrases[idx_p]
            cnt = 1
            while idx_p + cnt < len(raw_phrases) and raw_phrases[idx_p + cnt] == cur:
                cnt += 1
            phrase_strs.append(f"{cur} (x{cnt})" if cnt > 1 else cur)
            idx_p += cnt

        sig = "; ".join(phrase_strs)
        base_type = sec.get("baseType") or sec.get("name") or "General"
        full_name = sec.get("name") or base_type

        if sig in by_signature:
            existing = merged[by_signature[sig]]
            if full_name not in existing["labels"]:
                existing["labels"].append(full_name)
                existing["base_types"].append(base_type)
        else:
            by_signature[sig] = len(merged)
            merged.append({
                "labels": [full_name],
                "base_types": [base_type],
                "progression": sig,
                "phrases": phrase_strs,
            })

    # Formatear etiqueta compacta combinada preservando TODAS las secciones sin alterar estructura
    for item in merged:
        labels = item["labels"]
        if len(labels) == 1:
            item["display_label"] = labels[0]
        else:
            same_base = len(set(item["base_types"])) == 1
            nums = []
            if same_base:
                base = item["base_types"][0]
                for lb in labels:
                    m = re.search(r"\s+(\d+)$", lb)
                    if m:
                        nums.append(m.group(1))
                if len(nums) == len(labels):
                    # Usar '&' en lugar de '/' para evitar falsos positivos de compás (ej: '1/2' o '3/4')
                    item["display_label"] = f"{base} {'&'.join(nums)}"
                    continue
                if all(lb == base for lb in labels):
                    item["display_label"] = base
                    continue
            item["display_label"] = "/".join(labels)

    return merged


def build_compact_harmony_style(
    analysis: Dict[str, Any],
    max_budget: Optional[int] = None,
) -> Dict[str, Any]:
    """
    Construye una descripción armónica compacta optimizada para UdioAPI.
    Devuelve:
      - `clauses`: lista de cláusulas atómicas (sin comas internas que fracturen progresiones
        al pasar por `build_prioritized_style`), en orden de prioridad.
      - `description`: texto unificado listo para inyectar en STYLE FINAL.
    Nunca simplifica acordes complejos ni inventa duraciones.
    """
    merged_sections = analysis.get("mergedSections") or []
    section_entries = analysis.get("sectionEntries") or []
    production_cues = [c for c in (analysis.get("productionCues") or []) if c]
    has_ext = bool(analysis.get("hasExtensions"))
    has_alt = bool(analysis.get("hasAlterations"))
    has_slash = bool(analysis.get("hasSlashBass"))

    if not merged_sections and not production_cues:
        return {"clauses": [], "description": ""}

    clauses: List[str] = []

    if merged_sections:
        single_general = (
            len(merged_sections) == 1
            and merged_sections[0]["display_label"].lower() == "general"
        )
        if single_general:
            clauses.append(f"Follow chord progression: {merged_sections[0]['progression']}")
        else:
            for idx, sec in enumerate(merged_sections):
                prefix = "Follow section-specific chord progressions: " if idx == 0 else ""
                clauses.append(f"{prefix}{sec['display_label']}: {sec['progression']}")

        # Si hubo deduplicación de secciones repetidas, preservar explícitamente la estructura/orden original en STYLE FINAL
        sec_names = [s.get("name") for s in section_entries if s.get("name")]
        chord_sec_count = sum(1 for s in section_entries if s.get("phrases"))
        if len(sec_names) > len(merged_sections) and chord_sec_count > len(merged_sections):
            clauses.append(f"Form: {'->'.join(sec_names)}")

    for cue in production_cues:
        cue_clean = cue.rstrip(".")
        if cue_clean.lower() not in {c.lower() for c in clauses}:
            clauses.append(cue_clean)

    if merged_sections:
        # Cláusula de fidelidad armónica sin comas internas (permanece atómica en el pipeline)
        nuances: List[str] = []
        if has_ext:
            nuances.append("extensions")
        if has_alt:
            nuances.append("alterations")
        if has_slash:
            nuances.append("slash bass notes")

        if nuances:
            nuance_str = " / ".join(nuances)
            clauses.append(f"Preserve chord {nuance_str} and harmonic transitions")
        else:
            clauses.append("Follow harmonic chord transitions")

    # Compactación opcional si se especifica un presupuesto estricto
    if max_budget is not None and max_budget > 0:
        clauses = _fit_harmony_clauses_to_budget(clauses, max_budget)

    description = ", ".join(clauses).strip()
    return {"clauses": clauses, "description": description}


def _fit_harmony_clauses_to_budget(clauses: List[str], max_budget: int) -> List[str]:
    """Ajusta cláusulas armónicas a un presupuesto sin cortar jamás un acorde por la mitad."""
    joined = ", ".join(clauses)
    if len(joined) <= max_budget:
        return clauses

    # Paso 1: acortar encabezados verbosos conservando 100% de los acordes
    compact: List[str] = []
    for cl in clauses:
        c = cl.replace("Follow section-specific chord progressions: ", "Chords: ")
        c = c.replace("Follow chord progression: ", "Chords: ")
        c = re.sub(
            r"^Preserve chord .* and harmonic transitions$",
            "Keep exact voicings & bass inversions",
            c,
        )
        compact.append(c)

    if len(", ".join(compact)) <= max_budget:
        return compact

    # Paso 2: empaquetar progresiones completas por sección/frase en orden sin truncar acordes
    fitted: List[str] = []
    curr = 0
    for cl in compact:
        sep = 2 if fitted else 0
        if curr + sep + len(cl) <= max_budget:
            fitted.append(cl)
            curr += sep + len(cl)
        elif ";" in cl:
            # Conservar tantas frases completas dentro de la sección como quepan
            head_parts = cl.split(";")
            partial = head_parts[0].strip()
            if curr + sep + len(partial) <= max_budget:
                for p in head_parts[1:]:
                    cand = f"{partial}; {p.strip()}"
                    if curr + sep + len(cand) <= max_budget:
                        partial = cand
                    else:
                        break
                fitted.append(partial)
                curr += sep + len(partial)
    return fitted


def style_already_has_harmony(style_text: str, harmony_clauses: Optional[List[str]] = None) -> bool:
    """Detecta si el texto de estilo o harmony_clauses ya contiene instrucciones de progresión armónica."""
    low = (style_text or "").lower()
    if any(k in low for k in (
        "chord progression",
        "section-specific chord",
        "follow chord progression",
        "follow section-specific chord",
    )):
        return True
    for hc in (harmony_clauses or []):
        hcl = str(hc or "").lower()
        if any(k in hcl for k in (
            "chord progression",
            "section-specific chord",
            "follow chord progression",
            "follow section-specific chord",
        )):
            return True
    return False


def parse_song_chords_and_lyrics(raw_text: str) -> Dict[str, Any]:
    """
    Parser armónico integral para el «Asistente de Acordes, Tablatura & Cancionero».
    Soporta:
      - Acordes encima de la letra con asociación de columna/palabra.
      - Acordes intercalados en paréntesis `(Cmaj7 - Am7 - Dm7 - G7) Letra...` o corchetes `[Cmaj7]`.
      - Acordes complejos (extensiones, alteraciones, inversiones, notación anglosajona y latina).
      - Texto pegado con formato Markdown (`**`, `*`, `__`, `` ` ``, `#`, `>`).
      - Secciones musicales numeradas (`Verse 1`, `Chorus`, `Bridge`, `Fade Out`, etc.).
      - Instrucciones de producción (`(5 second fade out)`, `(ritardando)`, etc.) separadas de letra y acordes.
    """
    empty_res: Dict[str, Any] = {
        "hasChords": False,
        "cleanLyrics": "",
        "progressionText": "",
        "detectedKey": "",
        "spanishKey": "",
        "sections": {},
        "sectionEntries": [],
        "mergedSections": [],
        "bassInversions": [],
        "slashChords": [],
        "productionCues": [],
        "hasExtensions": False,
        "hasAlterations": False,
        "hasSlashBass": False,
        "styleClauses": [],
        "styleDescription": "",
        "totalChords": 0,
    }
    if not raw_text or not raw_text.strip():
        return empty_res

    raw_lines = raw_text.replace("\r\n", "\n").replace("\r", "\n").split("\n")

    # Pre-escaneo rápido: determinar si el documento contiene al menos un acorde inequívoco
    # (sirve para resolver con 100% precisión líneas de 1 sola palabra ambigua como 'Am' o 'Sol').
    has_unambiguous_chord_context = False
    for ln in raw_lines:
        if _TAB_LINE_RE.match(ln):
            continue
        cls = _classify_chord_only_line(ln)
        if cls and (len(cls) >= 2 or not cls[0].get("_tentative_single_ambiguous")):
            has_unambiguous_chord_context = True
            break
        for g in _find_top_level_delimited_groups(_strip_markdown_inline(_strip_markdown_line_prefix(ln))):
            ext = _extract_chords_from_group(g["inner"], allow_lowercase_latin=(g["open"] == "["))
            if ext and (len(ext) >= 2 or not ext[0]["is_ambiguous_bare"]):
                has_unambiguous_chord_context = True
                break
        if has_unambiguous_chord_context:
            break

    section_entries: List[Dict[str, Any]] = []
    sections_flat: Dict[str, List[str]] = {}
    current_sec_obj: Optional[Dict[str, Any]] = None

    def _ensure_section(name: str = "General", base_type: str = "General", force_new: bool = False) -> Dict[str, Any]:
        nonlocal current_sec_obj
        if force_new or current_sec_obj is None or current_sec_obj["name"] != name:
            current_sec_obj = {"name": name, "baseType": base_type, "phrases": []}
            section_entries.append(current_sec_obj)
            if name not in sections_flat:
                sections_flat[name] = []
        return current_sec_obj

    clean_lyrics_lines: List[str] = []
    all_parsed_chords: List[Dict[str, Any]] = []
    bass_notes_ordered: List[str] = []
    slash_chords_ordered: List[str] = []
    production_cues_ordered: List[str] = []
    unrecognized_tokens: List[str] = []

    def _register_chords(chords: List[Dict[str, Any]], sec_obj: Dict[str, Any], lyric: str, placements: List[Dict[str, Any]]):
        canon_list = [c["canonical"] for c in chords]
        sec_obj["phrases"].append({
            "chords": canon_list,
            "lyric": lyric,
            "placements": placements,
        })
        sections_flat.setdefault(sec_obj["name"], []).extend(canon_list)
        for c in chords:
            all_parsed_chords.append(c)
            if c["slash"]:
                if c["slash"] not in bass_notes_ordered:
                    bass_notes_ordered.append(c["slash"])
                if c["canonical"] not in slash_chords_ordered:
                    slash_chords_ordered.append(c["canonical"])

    def _add_cue(cue: Optional[str]):
        if cue and cue.lower() not in {x.lower() for x in production_cues_ordered}:
            production_cues_ordered.append(cue)

    def _inspect_unrecognized_in_mixed_group(inner: str, allow_lc: bool):
        toks = _split_chord_sequence_str(inner)
        if len(toks) < 2:
            return
        good = [t for t in toks if parse_chord_token(t, allow_lowercase_latin=allow_lc)]
        bad = [t for t in toks if not parse_chord_token(t, allow_lowercase_latin=allow_lc)]
        if good and bad and len(good) >= len(bad):
            for b in bad:
                if b not in unrecognized_tokens:
                    unrecognized_tokens.append(b)

    pending_chord_line: Optional[List[Dict[str, Any]]] = None

    def _flush_pending_chord_line(lyric_text: str = ""):
        nonlocal pending_chord_line
        if not pending_chord_line:
            return
        sec_obj = current_sec_obj if current_sec_obj is not None else _ensure_section("General", "General")
        placements = [
            {
                "chord": c["canonical"],
                "col": c.get("col", 0),
                "word": _map_column_to_lyric_word(lyric_text, c.get("col", 0)) if lyric_text else "",
            }
            for c in pending_chord_line
        ]
        _register_chords(pending_chord_line, sec_obj, lyric_text, placements)
        pending_chord_line = None

    def _process_content_line(raw_line_in: str, stripped_md_in: str, from_section_tail: bool = False):
        nonlocal pending_chord_line
        if not stripped_md_in:
            return

        # A) Línea o resto que es puramente una instrucción de producción (ej: `(5 second fade out)`, `ritardando`)
        pure_cue = _normalize_production_cue(stripped_md_in)
        if pure_cue is not None:
            _flush_pending_chord_line("")
            _add_cue(pure_cue)
            return

        # B) Línea exclusiva de acordes (encima de la letra o instrumental / tras etiqueta de sección)
        chord_line_parsed = _classify_chord_only_line(raw_line_in)
        if chord_line_parsed is not None:
            if (
                len(chord_line_parsed) == 1
                and chord_line_parsed[0].get("_tentative_single_ambiguous")
                and not has_unambiguous_chord_context
            ):
                chord_line_parsed = None

        if chord_line_parsed is not None:
            _flush_pending_chord_line("")
            if from_section_tail:
                sec_obj = current_sec_obj if current_sec_obj is not None else _ensure_section("General", "General")
                _register_chords(
                    chord_line_parsed,
                    sec_obj,
                    "",
                    [{"chord": c["canonical"], "col": c.get("col", 0), "word": ""} for c in chord_line_parsed],
                )
            else:
                pending_chord_line = chord_line_parsed
            return

        # C) Línea de letra (con acordes intercalados en `(...)` / `[...]`, párrafos multifrase o cues)
        groups = _find_top_level_delimited_groups(stripped_md_in)
        chord_groups: List[Dict[str, Any]] = []
        cue_groups: List[Dict[str, Any]] = []

        for g in groups:
            allow_lc = (g["open"] == "[")
            chords_in_g = _extract_chords_from_group(g["inner"], allow_lowercase_latin=allow_lc)
            if chords_in_g:
                chord_groups.append({"group": g, "chords": chords_in_g})
                continue
            cue = _normalize_production_cue(g["inner"])
            if cue is not None:
                cue_groups.append({"group": g, "cue": cue})
                continue
            _inspect_unrecognized_in_mixed_group(g["inner"], allow_lc)

        # Caso 4A: Múltiples grupos de progresión multifrase en el mismo renglón
        # Ej: *(Cmaj7 - Am7 - Dm7 - G7)* Frase 1 *(Em7 - A7 - Dmaj7 - D/F#)* Frase 2 ...
        is_multi_phrase_paragraph = (
            len(chord_groups) >= 2
            and any(len(cg["chords"]) >= 2 for cg in chord_groups)
        )

        if is_multi_phrase_paragraph:
            _flush_pending_chord_line("")
            sec_obj = current_sec_obj if current_sec_obj is not None else _ensure_section("General", "General")
            first_start = chord_groups[0]["group"]["start"]
            leading_txt = stripped_md_in[:first_start].strip()
            if leading_txt:
                clean_lyrics_lines.append(leading_txt)

            for idx_cg, cg in enumerate(chord_groups):
                seg_start = cg["group"]["end"]
                seg_end = chord_groups[idx_cg + 1]["group"]["start"] if idx_cg + 1 < len(chord_groups) else len(stripped_md_in)
                seg_raw = stripped_md_in[seg_start:seg_end]
                # Remover cues dentro del segmento sin tocar ad-libs vocales
                seg_cues = [q for q in cue_groups if q["group"]["start"] >= seg_start and q["group"]["end"] <= seg_end]
                if seg_cues:
                    s_parts: List[str] = []
                    prev_p = seg_start
                    for q in seg_cues:
                        s_parts.append(stripped_md_in[prev_p:q["group"]["start"]])
                        _add_cue(q["cue"])
                        prev_p = q["group"]["end"]
                    s_parts.append(stripped_md_in[prev_p:seg_end])
                    seg_clean = "".join(s_parts)
                else:
                    seg_clean = seg_raw
                seg_clean = re.sub(r"\s{2,}", " ", seg_clean).strip()
                seg_clean = re.sub(r"^[-–—:|•·]+\s*", "", seg_clean).strip()

                anchor_word = _map_column_to_lyric_word(seg_clean, 0) if seg_clean else ""
                placements = [
                    {"chord": c["canonical"], "col": 0, "word": anchor_word}
                    for c in cg["chords"]
                ]
                _register_chords(cg["chords"], sec_obj, seg_clean, placements)
                if seg_clean:
                    clean_lyrics_lines.append(seg_clean)
            return

        # Caso 4B: Una sola frase (0 o 1 grupo de progresión, o acordes unitarios ChordPro [Gmaj7] ... [D/F#] ...)
        inline_chords: List[Dict[str, Any]] = []
        inline_placements: List[Dict[str, Any]] = []
        remove_spans: List[Tuple[int, int]] = []

        for cg in chord_groups:
            g = cg["group"]
            remove_spans.append((g["start"], g["end"]))
            for c in cg["chords"]:
                inline_chords.append(c)
                inline_placements.append({"chord": c["canonical"], "raw_offset": g["start"]})
        for q in cue_groups:
            g = q["group"]
            remove_spans.append((g["start"], g["end"]))
            _add_cue(q["cue"])
        remove_spans.sort(key=lambda x: x[0])

        if remove_spans:
            parts: List[str] = []
            prev_end = 0
            for st, en in remove_spans:
                parts.append(stripped_md_in[prev_end:st])
                prev_end = en
            parts.append(stripped_md_in[prev_end:])
            clean_lyric = re.sub(r"\s{2,}", " ", "".join(parts)).strip()
            clean_lyric = re.sub(r"^[-–—:|•·]+\s*", "", clean_lyric).strip()
        else:
            clean_lyric = stripped_md_in

        if pending_chord_line:
            _flush_pending_chord_line(clean_lyric)

        if inline_chords:
            sec_obj = current_sec_obj if current_sec_obj is not None else _ensure_section("General", "General")
            mapped_placements: List[Dict[str, Any]] = []
            for pl in inline_placements:
                removed_before = sum(en - st for st, en in remove_spans if en <= pl["raw_offset"])
                approx_col = max(0, pl["raw_offset"] - removed_before)
                mapped_placements.append({
                    "chord": pl["chord"],
                    "col": approx_col,
                    "word": _map_column_to_lyric_word(clean_lyric, approx_col) if clean_lyric else "",
                })
            _register_chords(inline_chords, sec_obj, clean_lyric, mapped_placements)

        if clean_lyric:
            clean_lyrics_lines.append(clean_lyric)

    for raw_line in raw_lines:
        if _TAB_LINE_RE.match(raw_line):
            continue

        stripped_md_line = _strip_markdown_inline(_strip_markdown_line_prefix(raw_line)).strip()
        if not stripped_md_line:
            _flush_pending_chord_line("")
            clean_lyrics_lines.append("")
            continue

        # 1) Detectar encabezados de sección (ej: [Verse 1], **[Chorus]**, ### Bridge:, [Fade Out], [Intro] D G A)
        m_sec = _SECTION_LINE_RE.match(stripped_md_line)
        is_valid_section_header = False
        if m_sec:
            has_delim = bool(m_sec.group("bracket") or m_sec.group("close") or m_sec.group("colon"))
            rest_txt = (m_sec.group("rest") or "").strip()
            if has_delim or not rest_txt:
                is_valid_section_header = True
            else:
                rest_chords = _extract_chords_from_group(rest_txt, allow_lowercase_latin=False)
                if rest_chords:
                    is_valid_section_header = True

        if is_valid_section_header and m_sec:
            _flush_pending_chord_line("")
            sec_label, base_type = _normalize_section_label(m_sec.group("label"))
            _ensure_section(sec_label, base_type, force_new=True)
            clean_lyrics_lines.append(f"[{sec_label}]")

            rest_txt = (m_sec.group("rest") or "").strip()
            if rest_txt:
                _process_content_line(rest_txt, rest_txt, from_section_tail=True)
            continue

        _process_content_line(raw_line, stripped_md_line, from_section_tail=False)

    _flush_pending_chord_line("")

    # Si hubo sección [Fade Out] sin cue explícito, registrar fade out suave solo si había acordes
    if all_parsed_chords and any(s["baseType"] == "Fade Out" for s in section_entries):
        if not any("fade" in c.lower() for c in production_cues_ordered):
            _add_cue("fade out")

    has_chords = len(all_parsed_chords) > 0
    detected_key, spanish_key = detect_musical_key(all_parsed_chords) if has_chords else ("", "")

    merged_sections = _merge_identical_sections(section_entries) if has_chords else []
    prog_summary_parts = [f"{s['display_label']}: {s['progression']}" for s in merged_sections]
    progression_text = " | ".join(prog_summary_parts)

    has_extensions = any(c["has_extension"] for c in all_parsed_chords)
    has_alterations = any(c["has_alteration"] for c in all_parsed_chords)
    has_slash_bass = any(c["has_slash"] for c in all_parsed_chords)
    phrase_count = sum(len(s.get("phrases") or []) for s in section_entries)

    clean_lyrics_final = re.sub(r"\n{3,}", "\n\n", "\n".join(clean_lyrics_lines)).strip()

    analysis: Dict[str, Any] = {
        "hasChords": has_chords,
        "cleanLyrics": clean_lyrics_final,
        "progressionText": progression_text,
        "detectedKey": detected_key,
        "spanishKey": spanish_key,
        "sections": sections_flat,
        "sectionEntries": section_entries,
        "sectionOrder": [s["name"] for s in section_entries],
        "mergedSections": merged_sections,
        "bassInversions": bass_notes_ordered,
        "slashChords": slash_chords_ordered,
        "productionCues": production_cues_ordered,
        "hasExtensions": has_extensions,
        "hasAlterations": has_alterations,
        "hasSlashBass": has_slash_bass,
        "totalChords": len(all_parsed_chords),
        "phraseCount": phrase_count,
        "unrecognizedTokens": unrecognized_tokens,
    }

    style_built = build_compact_harmony_style(analysis)
    analysis["styleClauses"] = style_built["clauses"]
    analysis["styleDescription"] = style_built["description"]
    return analysis


def extract_and_clean_lyrics_harmony(raw_lyrics: str) -> Dict[str, Any]:
    """
    Limpieza defensiva unificada para el campo `lyrics` en backend (usada de forma idéntica
    por `/api/preview_parameters` y `run_transform_task` para garantizar paridad exacta).
    - Si la letra NO contiene acordes, devuelve `raw_lyrics` intacto y `harmony_clauses = []`.
    - Si contiene acordes (encima de palabras, entre paréntesis/corchetes, Markdown o latinos),
      devuelve `clean_lyrics` sin acordes y `harmony_clauses` compactas para STYLE FINAL.
    """
    if not raw_lyrics or not raw_lyrics.strip():
        return {
            "has_chords": False,
            "clean_lyrics": raw_lyrics or "",
            "harmony_clauses": [],
            "analysis": None,
        }
    parsed = parse_song_chords_and_lyrics(raw_lyrics)
    if not parsed["hasChords"]:
        return {
            "has_chords": False,
            "clean_lyrics": raw_lyrics,
            "harmony_clauses": [],
            "analysis": parsed,
        }
    return {
        "has_chords": True,
        "clean_lyrics": parsed["cleanLyrics"],
        "harmony_clauses": parsed["styleClauses"],
        "analysis": parsed,
    }


def transpose_song_text(text: str, semitones: int) -> str:
    """
    Transpone todos los acordes en un texto musical (encima de la letra, entre paréntesis,
    corchetes, tras etiquetas de sección o con formato Markdown) preservando intactas la letra,
    las extensiones, alteraciones e instrucciones de producción.
    """
    if not text or not semitones:
        return text

    def _transpose_sequence_preserving_delims(seq: str) -> str:
        # Reemplaza cada token de acorde dentro de una secuencia preservando espacios/guiones/barras/Markdown
        parts = re.split(r"(\s+|[,;|•·→]|->|=>|\*\*|__|~~|`)", seq)
        out_parts: List[str] = []
        for part in parts:
            if not part or re.match(r"^(?:\s+|[,;|•·→]|->|=>|\*\*|__|~~|`)$", part):
                out_parts.append(part)
                continue
            # Soportar cadenas compactas separadas por guión como Cmaj7-Am7-Dm7-G7
            sub_toks = _split_chord_sequence_str(part)
            if len(sub_toks) > 1 and all(is_chord_token(st, allow_lowercase_latin=True) for st in sub_toks):
                out_parts.append("-".join(transpose_single_chord(st, semitones) for st in sub_toks))
            elif is_chord_token(part, allow_lowercase_latin=False):
                out_parts.append(transpose_single_chord(part, semitones))
            else:
                out_parts.append(part)
        return "".join(out_parts)

    out_lines: List[str] = []
    for line in text.split("\n"):
        if _TAB_LINE_RE.match(line):
            out_lines.append(line)
            continue

        stripped_md = _strip_markdown_inline(_strip_markdown_line_prefix(line)).strip()

        # 1) Encabezado de sección con acordes o grupos inline al final
        m_sec = _SECTION_LINE_RE.match(stripped_md)
        if m_sec and (m_sec.group("bracket") or m_sec.group("close") or m_sec.group("colon")):
            close_pos = line.find("]") if m_sec.group("close") else line.find(":")
            if close_pos != -1 and close_pos + 1 < len(line):
                head = line[:close_pos + 1]
                tail = line[close_pos + 1:]
                tail_groups = _find_top_level_delimited_groups(tail)
                if tail_groups:
                    rebuilt_t: List[str] = []
                    prev_t = 0
                    for g in tail_groups:
                        gc = _extract_chords_from_group(g["inner"], allow_lowercase_latin=(g["open"] == "["))
                        rebuilt_t.append(tail[prev_t:g["start"]])
                        if gc:
                            rebuilt_t.append(g["open"] + _transpose_sequence_preserving_delims(g["inner"]) + g["close"])
                        else:
                            rebuilt_t.append(g["full"])
                        prev_t = g["end"]
                    rebuilt_t.append(tail[prev_t:])
                    out_lines.append(head + "".join(rebuilt_t))
                    continue
                if _classify_chord_only_line(tail) is not None:
                    out_lines.append(head + _transpose_sequence_preserving_delims(tail))
                    continue
            out_lines.append(line)
            continue

        # 2) Línea exclusiva de acordes
        if _classify_chord_only_line(line) is not None:
            out_lines.append(_transpose_sequence_preserving_delims(line))
            continue

        # 3) Grupos intercalados (...) o [...] en una línea de letra
        groups = _find_top_level_delimited_groups(line)
        if groups:
            rebuilt: List[str] = []
            prev = 0
            changed = False
            for g in groups:
                gc = _extract_chords_from_group(g["inner"], allow_lowercase_latin=(g["open"] == "["))
                rebuilt.append(line[prev:g["start"]])
                if gc:
                    rebuilt.append(g["open"] + _transpose_sequence_preserving_delims(g["inner"]) + g["close"])
                    changed = True
                else:
                    rebuilt.append(g["full"])
                prev = g["end"]
            rebuilt.append(line[prev:])
            if changed:
                out_lines.append("".join(rebuilt))
                continue

        out_lines.append(line)

    return "\n".join(out_lines)
