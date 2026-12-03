# -*- coding: utf-8 -*-
"""
RODRIX MUSIC CREATOR 2.2.0 — PROMPT STUDIO ENGINE (MOTOR SEMÁNTICO MUSICAL LOCAL)

Generador inteligente local de prompts musicales para:
  1. Prompt Lyrics (generación de consignas profesionales para letras musicales).
  2. Prompt Style (generación de estilos musicales profesionales compatibles con UdioAPI <= 1000 chars).

Principios de arquitectura:
- 100% local, determinístico/variacional y rápido (<5 ms), basado en interpretación de lenguaje
  natural, perfiles musicales, reglas semánticas, detección de contradicciones y variaciones
  contextuales (NO se presenta como un LLM generativo externo).
- 0 llamadas a UdioAPI, 0 créditos consumidos, 0 dependencias ni APIs externas de pago.
- Admite temáticas religiosas y no religiosas, múltiples géneros, décadas, BPM exactos,
  armonías vocales, instrumentación detallada e idiomas (inglés, español y automático).
- Nunca envía credenciales ni datos sensibles a servicios externos ni genera mecanismos de
  evasión de derechos de autor o imitación de artistas comerciales protegidos.
"""

from __future__ import annotations

import re
import unicodedata
from typing import Any, Dict, List, Optional, Set, Tuple

ENGINE_ID = "local_semantic_musical_engine"
ENGINE_LABEL = "Motor Semántico Musical Local (sin consumo de créditos UdioAPI)"
MAX_STYLE_PROMPT_CHARS = 780  # Deja margen amplio bajo el límite 1000 de UdioAPI para Estudio Virtual y Acordes
MAX_LYRICS_PROMPT_CHARS = 3000

# ==============================================================================
# PRESETS RÁPIDOS (PUNTO DE PARTIDA EDITABLE, NUNCA LIMITACIÓN)
# ==============================================================================

LYRICS_PRESETS: List[Dict[str, Any]] = [
    {
        "id": "alabanza_adoracion",
        "label": "Alabanza y adoración",
        "icon": "ph-hands-praying",
        "description": "Una canción que contenga Dios, alabanza y adoración, que hable de alabar a Dios y transmita esperanza y gratitud por su fidelidad.",
        "theme": "Alabanza y adoración",
        "required_words": "Dios, alabanza, adoración",
        "language": "es",
        "emotions": "esperanza, gratitud, reverencia",
        "main_message": "Glorificar a Dios y agradecer su amor, misericordia y fidelidad",
        "perspective": "first_plural",
        "poetic_depth": "deep",
        "rhyme_type": "natural",
        "structure": "worship",
    },
    {
        "id": "amor",
        "label": "Amor",
        "icon": "ph-heart",
        "description": "Una canción romántica y sincera sobre un amor verdadero que permanece firme con el paso de los años.",
        "theme": "Amor",
        "required_words": "amor, siempre, corazón",
        "language": "es",
        "emotions": "ternura, pasión, calidez",
        "main_message": "Celebrar el compromiso genuino y la compañía cotidiana",
        "perspective": "first_person",
        "poetic_depth": "balanced",
        "rhyme_type": "natural",
        "structure": "ballad",
    },
    {
        "id": "esperanza",
        "label": "Esperanza",
        "icon": "ph-sun-horizon",
        "description": "Una canción luminosa que hable de volver a empezar después de una etapa difícil y encontrar un nuevo amanecer.",
        "theme": "Esperanza",
        "required_words": "amanecer, luz, esperanza",
        "language": "es",
        "emotions": "esperanza, alivio, fortaleza",
        "main_message": "Recordar que incluso tras la tormenta llega un nuevo comienzo",
        "perspective": "second_person",
        "poetic_depth": "deep",
        "rhyme_type": "natural",
        "structure": "anthem",
    },
    {
        "id": "gratitud",
        "label": "Gratitud",
        "icon": "ph-sparkle",
        "description": "Una canción agradecida por la vida, la familia, los aprendizajes del camino y cada nuevo día.",
        "theme": "Gratitud",
        "required_words": "gracias, vida, camino",
        "language": "es",
        "emotions": "gratitud, alegría serena, plenitud",
        "main_message": "Reconocer y agradecer las bendiciones simples y profundas de la vida",
        "perspective": "first_person",
        "poetic_depth": "balanced",
        "rhyme_type": "natural",
        "structure": "standard",
    },
    {
        "id": "reflexion",
        "label": "Reflexión",
        "icon": "ph-moon-stars",
        "description": "Una letra introspectiva sobre el valor del tiempo, las decisiones que nos forman y la paz interior.",
        "theme": "Reflexión",
        "required_words": "tiempo, silencio, verdad",
        "language": "es",
        "emotions": "serenidad, introspección, lucidez",
        "main_message": "Invitar a detenerse, mirar hacia adentro y valorar lo esencial",
        "perspective": "first_person",
        "poetic_depth": "metaphorical",
        "rhyme_type": "assonant",
        "structure": "ballad",
    },
    {
        "id": "historia_personal",
        "label": "Historia personal",
        "icon": "ph-book-open",
        "description": "Una canción narrativa que cuente un viaje personal desde la niñez, los recuerdos del hogar y los sueños cumplidos.",
        "theme": "Historia personal",
        "required_words": "hogar, memoria, pasos",
        "language": "es",
        "emotions": "nostalgia luminosa, orgullo, emoción",
        "main_message": "Honrar las raíces propias y el recorrido que nos trajo hasta hoy",
        "perspective": "first_person",
        "poetic_depth": "balanced",
        "rhyme_type": "natural",
        "structure": "storytelling",
    },
    {
        "id": "superacion",
        "label": "Superación",
        "icon": "ph-lightning",
        "description": "Una canción enérgica sobre levantarse ante los obstáculos, creer en uno mismo y seguir adelante sin rendirse.",
        "theme": "Superación",
        "required_words": "fuerza, paso, horizonte",
        "language": "es",
        "emotions": "determinación, coraje, optimismo",
        "main_message": "Transformar las caídas en impulso para alcanzar nuevas metas",
        "perspective": "first_person",
        "poetic_depth": "direct",
        "rhyme_type": "consonant",
        "structure": "anthem",
    },
    {
        "id": "celebracion",
        "label": "Celebración",
        "icon": "ph-confetti",
        "description": "Una canción festiva y contagiosa para celebrar el encuentro, la amistad y la alegría de compartir juntos.",
        "theme": "Celebración",
        "required_words": "alegría, celebrar, juntos",
        "language": "es",
        "emotions": "euforia, alegría, fraternidad",
        "main_message": "Festejar la vida y la unión con un estribillo pegadizo",
        "perspective": "first_plural",
        "poetic_depth": "direct",
        "rhyme_type": "consonant",
        "structure": "standard",
    },
    {
        "id": "libre",
        "label": "Libre",
        "icon": "ph-pencil-simple",
        "description": "",
        "theme": "",
        "required_words": "",
        "language": "auto",
        "emotions": "",
        "main_message": "",
        "perspective": "auto",
        "poetic_depth": "balanced",
        "rhyme_type": "natural",
        "structure": "standard",
    },
]

STYLE_PRESETS: List[Dict[str, Any]] = [
    {
        "id": "rock_50s",
        "label": "Rock de los 50",
        "icon": "ph-vinyl-record",
        "description": "Rock de los años 50, 127 BPM, con armonías vocales, voz gospel y sonido analógico",
        "genre": "Rock and Roll",
        "subgenre": "Vintage Rock and Roll",
        "era": "1950s",
        "bpm": 127,
        "vocal_type": "energetic gospel-inspired lead vocals",
        "vocal_format": "lead_and_choir",
        "vocal_harmonies": "rich three-part vocal harmonies",
        "backing_vocals": "soulful backing choir",
        "aesthetic": "analog",
        "output_language": "en",
    },
    {
        "id": "rock_clasico",
        "label": "Rock clásico",
        "icon": "ph-guitar",
        "description": "Rock clásico de los 70, 116 BPM, guitarras eléctricas cálidas a válvulas, órgano Hammond, batería contundente y producción analógica de estudio",
        "genre": "Classic Rock",
        "subgenre": "70s Arena & Blues Rock",
        "era": "1970s",
        "bpm": 116,
        "vocal_type": "expressive rock lead vocals",
        "vocal_format": "male",
        "vocal_harmonies": "anthem chorus harmonies",
        "backing_vocals": "layered backing vocals",
        "aesthetic": "analog",
        "output_language": "en",
    },
    {
        "id": "gospel",
        "label": "Gospel",
        "icon": "ph-sparkle",
        "description": "Gospel vibrante a 96 BPM en 6/8 con coro potente, órgano Hammond B3 con Leslie, piano expresivo y dinámica creciente",
        "genre": "Gospel",
        "subgenre": "Soulful Traditional & Contemporary Gospel",
        "era": "timeless",
        "bpm": 96,
        "time_signature": "6/8",
        "vocal_type": "powerful soulful gospel lead vocals",
        "vocal_format": "lead_and_choir",
        "vocal_harmonies": "rich gospel choir harmonies",
        "backing_vocals": "full dynamic gospel choir",
        "aesthetic": "analog",
        "output_language": "en",
    },
    {
        "id": "worship",
        "label": "Worship",
        "icon": "ph-hands-praying",
        "description": "Adoración contemporánea 72 BPM en 4/4, piano cálido, guitarras ambientales con shimmer reverb, pads envolventes y crescendo congregacional",
        "genre": "Contemporary Worship",
        "subgenre": "Atmospheric Modern Worship",
        "era": "modern",
        "bpm": 72,
        "time_signature": "4/4",
        "vocal_type": "warm heartfelt worship lead vocals",
        "vocal_format": "lead_and_choir",
        "vocal_harmonies": "soaring congregational harmonies",
        "backing_vocals": "worship backing choir",
        "aesthetic": "hybrid",
        "output_language": "en",
    },
    {
        "id": "blues",
        "label": "Blues",
        "icon": "ph-music-notes",
        "description": "Blues eléctrico lento en 12/8 a 66 BPM, guitarra valvular expresiva con bendings limpios, bajo cálido, órgano suave y ambiente íntimo de club",
        "genre": "Blues",
        "subgenre": "Electric Chicago & Slow Blues",
        "era": "1960s",
        "bpm": 66,
        "time_signature": "12/8",
        "vocal_type": "gritty soulful blues vocals",
        "vocal_format": "male",
        "aesthetic": "analog",
        "output_language": "en",
    },
    {
        "id": "jazz",
        "label": "Jazz",
        "icon": "ph-music-notes-simple",
        "description": "Jazz elegante de estudio a 108 BPM, contrabajo acústico walking bass, batería con escobillas, piano acústico con acordes extendidos y metales cálidos",
        "genre": "Jazz",
        "subgenre": "Acoustic Studio & Swing Jazz",
        "era": "1960s",
        "bpm": 108,
        "vocal_type": "smooth velvety jazz vocals",
        "vocal_format": "female",
        "aesthetic": "analog",
        "output_language": "en",
    },
    {
        "id": "soul",
        "label": "Soul",
        "icon": "ph-microphone-stage",
        "description": "Soul clásico cálido de finales de los 60 a 92 BPM, sección de vientos cálida, bajo melódico, piano eléctrico Rhodes y armonías vocales emotivas",
        "genre": "Soul",
        "subgenre": "Vintage Motown & Memphis Soul",
        "era": "1960s",
        "bpm": 92,
        "vocal_type": "deeply expressive soulful lead vocals",
        "vocal_format": "lead_and_choir",
        "vocal_harmonies": "warm three-part soul harmonies",
        "backing_vocals": "soul backing trio",
        "aesthetic": "analog",
        "output_language": "en",
    },
    {
        "id": "balada_acustica",
        "label": "Balada acústica",
        "icon": "ph-guitar",
        "description": "Balada acústica íntima a 70 BPM, guitarra acústica fingerpicking, piano suave, violonchelo cálido y voz cercana sin distorsión",
        "genre": "Acoustic Ballad",
        "subgenre": "Intimate Singer-Songwriter Ballad",
        "era": "modern",
        "bpm": 70,
        "vocal_type": "intimate warm clear lead vocals",
        "vocal_format": "female",
        "aesthetic": "analog",
        "output_language": "en",
    },
    {
        "id": "country",
        "label": "Country",
        "icon": "ph-star",
        "description": "Country melódico a 104 BPM con guitarra acústica brillante, pedal steel, guitarra Telecaster limpia, bajo sólido y armonías cercanas",
        "genre": "Country",
        "subgenre": "Classic & Modern Melodic Country",
        "era": "timeless",
        "bpm": 104,
        "vocal_type": "warm storytelling country vocals",
        "vocal_format": "male",
        "vocal_harmonies": "close vocal harmonies",
        "aesthetic": "analog",
        "output_language": "en",
    },
    {
        "id": "folk",
        "label": "Folk",
        "icon": "ph-leaf",
        "description": "Folk acústico orgánico a 98 BPM con guitarra acústica de cuerdas de acero, mandolina, violín cálido, percusión suave y armonías corales naturales",
        "genre": "Folk",
        "subgenre": "Organic Indie & Traditional Folk",
        "era": "timeless",
        "bpm": 98,
        "vocal_type": "natural earnest folk vocals",
        "vocal_format": "duet",
        "vocal_harmonies": "organic vocal harmonies",
        "aesthetic": "analog",
        "output_language": "en",
    },
    {
        "id": "pop",
        "label": "Pop",
        "icon": "ph-sparkle",
        "description": "Pop contemporáneo luminoso a 118 BPM, estribillo memorable, mezcla moderna nítida, bajo definido, guitarras rítmicas y coros pegadizos",
        "genre": "Pop",
        "subgenre": "Modern Melodic Studio Pop",
        "era": "modern",
        "bpm": 118,
        "vocal_type": "crisp expressive modern pop lead vocals",
        "vocal_format": "female",
        "vocal_harmonies": "polished chorus harmonies",
        "aesthetic": "digital",
        "output_language": "en",
    },
    {
        "id": "orquestal",
        "label": "Orquestal",
        "icon": "ph-music-notes-simple",
        "description": "Arreglo orquestal sinfónico a 78 BPM en 3/4, sección completa de cuerdas, maderas cálidas, cornos franceses, piano de cola y gran amplitud dinámica",
        "genre": "Orchestral",
        "subgenre": "Symphonic Classical Crossover",
        "era": "timeless",
        "bpm": 78,
        "time_signature": "3/4",
        "vocal_type": "expressive lyrical vocals",
        "vocal_format": "choir",
        "aesthetic": "analog",
        "output_language": "en",
    },
    {
        "id": "cinematografico",
        "label": "Cinematográfico",
        "icon": "ph-film-strip",
        "description": "Música cinematográfica épica a 84 BPM, piano resonante, cuerdas en crescendo, metales majestuosos, percusión sinfónica profunda y atmósfera expansiva",
        "genre": "Cinematic",
        "subgenre": "Epic Film Score",
        "era": "modern",
        "bpm": 84,
        "vocal_format": "instrumental",
        "aesthetic": "hybrid",
        "output_language": "en",
    },
    {
        "id": "libre",
        "label": "Libre",
        "icon": "ph-pencil-simple",
        "description": "",
        "genre": "",
        "subgenre": "",
        "era": "",
        "bpm": None,
        "output_language": "en",
    },
]

# ==============================================================================
# UTILIDADES DE NORMALIZACIÓN Y EXTRACCIÓN SEMÁNTICA
# ==============================================================================

def _strip_accents(text: str) -> str:
    return "".join(
        ch for ch in unicodedata.normalize("NFKD", str(text or ""))
        if not unicodedata.combining(ch)
    )


def _clean_space(text: Any) -> str:
    return re.sub(r"\s+", " ", str(text or "")).strip()


def _dedupe_preserve(items: List[str]) -> List[str]:
    out: List[str] = []
    seen: Set[str] = set()
    for raw in items:
        s = _clean_space(raw).strip(" ,.;:")
        if not s:
            continue
        key = _strip_accents(s).lower()
        if key in seen:
            continue
        seen.add(key)
        out.append(s)
    return out


def _detect_text_language(text: str) -> str:
    low = f" {_strip_accents(text).lower()} "
    if not low.strip():
        return "es"
    es_hits = sum(
        1 for w in (
            " una ", " cancion ", " que ", " con ", " para ", " sobre ", " dios ",
            " alabanza ", " adoracion ", " esperanza ", " amor ", " guitarra ",
            " bateria ", " voz ", " anos ", " armonias ", " sonido ", " analogico ",
            " letra ", " estribillo ", " ritmo ", " coro ", " piano ",
        ) if w in low
    )
    en_hits = sum(
        1 for w in (
            " song ", " about ", " with ", " that ", " vocals ", " harmonies ",
            " guitar ", " drums ", " vintage ", " analog ", " chorus ", " verse ",
            " worship ", " praise ", " love ", " hope ", " classic ", " bass ",
        ) if w in low
    )
    pt_hits = sum(
        1 for w in (
            " uma ", " musica ", " louvor ", " adoracao ", " esperanca ",
            " coracao ", " sobre ", " letra ", " com ", " violao ",
        ) if w in low
    )
    if pt_hits > es_hits and pt_hits >= 2:
        return "pt"
    if en_hits > es_hits:
        return "en"
    return "es"


def _extract_required_words_from_text(description: str) -> List[str]:
    """Extrae palabras obligatorias declaradas en lenguaje natural (ej. 'que contenga Dios, alabanza y adoración')."""
    if not description:
        return []
    patterns = [
        r"(?:que\s+contenga(?:n)?|que\s+incluya(?:n)?|con\s+las\s+palabras?|palabras?\s+obligatorias?:?|usando\s+las\s+palabras?)\s+([^.;!\n]+?)(?:,\s*que\s+|\s+que\s+(?:hable|trate|transmita|exprese|cuente|inspire)|$)",
        r"(?:containing|including|must\s+include|with\s+the\s+words?)\s+([^.;!\n]+?)(?:,\s*(?:about|that)\s+|\s+(?:about|that)\s+|$)",
    ]
    extracted: List[str] = []
    for pat in patterns:
        for m in re.finditer(pat, description, flags=re.IGNORECASE):
            chunk = m.group(1).strip(" :\"'«»")
            # Cortar si aparecen cláusulas narrativas
            chunk = re.split(r"\b(?:que\s+hable|que\s+transmita|que\s+exprese|about|that\s+talks?)\b", chunk, maxsplit=1, flags=re.IGNORECASE)[0]
            parts = re.split(r"\s*,\s*|\s+\by\b\s+|\s+\be\b\s+|\s+\band\b\s+", chunk, flags=re.IGNORECASE)
            for p in parts:
                w = p.strip(" .,:;\"'«»()[]")
                if 1 <= len(w) <= 36 and len(w.split()) <= 3:
                    extracted.append(w)
    return _dedupe_preserve(extracted)


def _extract_natural_message(description: str) -> str:
    if not description:
        return ""
    m = re.search(
        r"(?:que\s+hable\s+de|que\s+trate\s+sobre|que\s+cuente|sobre|acerca\s+de|about)\s+([^.;!\n]+)",
        description,
        flags=re.IGNORECASE,
    )
    if m:
        msg = _clean_space(m.group(1)).strip(" ,.;:")
        # Evitar repetir cláusula "que transmita..." al final si ya la extraemos aparte
        msg = re.sub(r"\s+y\s+(?:que\s+)?transmita\s+.*$", "", msg, flags=re.IGNORECASE).strip(" ,")
        if msg:
            return msg
    return ""


def _extract_natural_emotions(description: str) -> List[str]:
    low = _strip_accents(description).lower()
    emotion_map = [
        ("esperanza", "esperanza", "hope"),
        ("gratitud", "gratitud", "gratitude"),
        ("agradec", "gratitud", "gratitude"),
        ("alegria", "alegría", "joy"),
        ("gozo", "gozo", "joy"),
        ("paz", "paz", "peace"),
        ("amor", "amor", "love"),
        ("ternura", "ternura", "tenderness"),
        ("pasion", "pasión", "passion"),
        ("nostalgia", "nostalgia", "nostalgia"),
        ("fuerza", "fortaleza", "strength"),
        ("coraje", "coraje", "courage"),
        ("valentia", "valentía", "courage"),
        ("reverencia", "reverencia", "reverence"),
        ("emotiv", "emoción genuina", "heartfelt emotion"),
        ("melancol", "melancolía", "melancholy"),
        ("fe", "fe", "faith"),
        ("libertad", "libertad", "freedom"),
        ("celebr", "celebración", "celebration"),
        ("consuelo", "consuelo", "comfort"),
        ("esperanzador", "esperanza", "hope"),
    ]
    found: List[str] = []
    for needle, es_lbl, _ in emotion_map:
        if re.search(rf"\b{re.escape(needle)}", low):
            found.append(es_lbl)
    return _dedupe_preserve(found)


def _format_list_es(items: List[str]) -> str:
    clean = _dedupe_preserve(items)
    if not clean:
        return ""
    if len(clean) == 1:
        return clean[0]
    if len(clean) == 2:
        conj = "e" if _strip_accents(clean[1]).lower().startswith("i") else "y"
        return f"{clean[0]} {conj} {clean[1]}"
    conj = "e" if _strip_accents(clean[-1]).lower().startswith("i") else "y"
    return f"{', '.join(clean[:-1])} {conj} {clean[-1]}"


def _format_list_en(items: List[str]) -> str:
    clean = _dedupe_preserve(items)
    if not clean:
        return ""
    if len(clean) == 1:
        return clean[0]
    if len(clean) == 2:
        return f"{clean[0]} and {clean[1]}"
    return f"{', '.join(clean[:-1])}, and {clean[-1]}"


# ==============================================================================
# 1. GENERADOR INTELIGENTE DE PROMPT LYRICS
# ==============================================================================

def _infer_lyrics_theme_profile(description: str, explicit_theme: str) -> Dict[str, Any]:
    combined = _strip_accents(f"{explicit_theme} {description}").lower()
    if any(k in combined for k in ("dios", "alabanza", "adoracion", "jesus", "cristo", "senor", "fe", "iglesia", "worship", "praise", "himno", "gospel", "bendicion", "misericordia", "gracia", "espiritu santo")):
        return {
            "category": "worship",
            "es_genre_desc": "canción cristiana original de alabanza y adoración",
            "en_genre_desc": "original Christian praise and worship song",
            "es_default_focus": "glorificar a Dios y expresar gratitud por su amor, misericordia y fidelidad",
            "en_default_focus": "glorifying God and expressing gratitude for His love, mercy, and faithfulness",
            "es_chorus_feel": "que invite a la adoración congregacional",
            "en_chorus_feel": "that invites heartfelt congregational worship",
            "default_structure": "worship",
        }
    if any(k in combined for k in ("amor", "enamor", "romance", "romantic", "pareja", "corazon", "beso", "love", "heart")):
        return {
            "category": "love",
            "es_genre_desc": "canción original de temática romántica y emotiva",
            "en_genre_desc": "original heartfelt love song",
            "es_default_focus": "celebrar un vínculo sincero, cercano y duradero",
            "en_default_focus": "celebrating a sincere, lasting romantic bond",
            "es_chorus_feel": "cálido, sincero y fácil de recordar",
            "en_chorus_feel": "warm, sincere, and instantly memorable",
            "default_structure": "ballad",
        }
    if any(k in combined for k in ("superacion", "levantar", "obstaculo", "lucha", "vencer", "metas", "rendirse", "overcom", "strength", "rise")):
        return {
            "category": "overcoming",
            "es_genre_desc": "canción original de superación y fortaleza personal",
            "en_genre_desc": "original empowering song of resilience and personal growth",
            "es_default_focus": "transformar la adversidad en coraje y avanzar con determinación",
            "en_default_focus": "turning adversity into courage and moving forward with determination",
            "es_chorus_feel": "poderoso e inspirador que impulse a seguir adelante",
            "en_chorus_feel": "uplifting and anthemic, inspiring perseverance",
            "default_structure": "anthem",
        }
    if any(k in combined for k in ("historia", "recuerdo", "recordar", "infancia", "hogar", "viaje", "camino", "abuelo", "familia", "story", "memory", "childhood")):
        return {
            "category": "storytelling",
            "es_genre_desc": "canción narrativa original con historia personal",
            "en_genre_desc": "original narrative storytelling song",
            "es_default_focus": "relatar con autenticidad recuerdos, vivencias y aprendizajes que dejan huella",
            "en_default_focus": "telling an authentic personal journey filled with vivid memories and meaning",
            "es_chorus_feel": "emotivo que sintetice el corazón del relato",
            "en_chorus_feel": "emotional and resonant, capturing the heart of the story",
            "default_structure": "storytelling",
        }
    if any(k in combined for k in ("celebr", "fiesta", "amigos", "amistad", "brind", "alegria", "juntos", "party", "celebration")):
        return {
            "category": "celebration",
            "es_genre_desc": "canción original festiva y de celebración",
            "en_genre_desc": "original joyful celebration song",
            "es_default_focus": "festejar la vida, la amistad y el valor de los momentos compartidos",
            "en_default_focus": "celebrating life, togetherness, and shared joy",
            "es_chorus_feel": "contagioso, luminoso y coreable",
            "en_chorus_feel": "infectious, uplifting, and sing-along ready",
            "default_structure": "standard",
        }
    if any(k in combined for k in ("reflexion", "tiempo", "silencio", "pensar", "interior", "vida", "sentido", "reflect", "introspect")):
        return {
            "category": "reflection",
            "es_genre_desc": "canción original reflexiva e introspectiva",
            "en_genre_desc": "original reflective and introspective song",
            "es_default_focus": "invitar a la contemplación, la claridad interior y el valor de lo esencial",
            "en_default_focus": "inviting contemplation, inner peace, and perspective on what matters most",
            "es_chorus_feel": "sereno y profundo que permanezca en la memoria",
            "en_chorus_feel": "thoughtful and lingering in the listener's mind",
            "default_structure": "ballad",
        }
    if any(k in combined for k in ("gratitud", "gracias", "agradec", "thank", "grateful")):
        return {
            "category": "gratitude",
            "es_genre_desc": "canción original de gratitud y reconocimiento",
            "en_genre_desc": "original song of heartfelt gratitude",
            "es_default_focus": "expresar agradecimiento sincero por la vida, las personas queridas y cada nuevo día",
            "en_default_focus": "expressing sincere thankfulness for life, loved ones, and every new day",
            "es_chorus_feel": "luminoso y cercano que celebre el agradecimiento",
            "en_chorus_feel": "bright and heartfelt, celebrating thankfulness",
            "default_structure": "standard",
        }
    if any(k in combined for k in ("esperanza", "amanecer", "futuro", "nuevo comienzo", "luz", "hope", "dawn", "tomorrow")):
        return {
            "category": "hope",
            "es_genre_desc": "canción original de esperanza y renovación",
            "en_genre_desc": "original song of hope and renewal",
            "es_default_focus": "transmitir aliento, fe en el mañana y la certeza de un nuevo amanecer",
            "en_default_focus": "bringing comfort, renewed optimism, and the promise of a brighter tomorrow",
            "es_chorus_feel": "luminoso, emotivo y esperanzador",
            "en_chorus_feel": "radiant, uplifting, and filled with hope",
            "default_structure": "anthem",
        }
    # Tema libre / general
    clean_theme = _clean_space(explicit_theme)
    return {
        "category": "general",
        "es_genre_desc": f"canción original sobre {clean_theme}" if clean_theme else "canción original",
        "en_genre_desc": f"original song about {clean_theme}" if clean_theme else "original song",
        "es_default_focus": _clean_space(description) or "desarrollar una narrativa auténtica, cercana y musicalmente expresiva",
        "en_default_focus": _clean_space(description) or "developing an authentic, emotionally resonant musical narrative",
        "es_chorus_feel": "memorable, expresivo y con fuerte identidad melódica",
        "en_chorus_feel": "memorable, expressive, and melodically compelling",
        "default_structure": "standard",
    }


def generate_lyrics_prompt(payload: Dict[str, Any]) -> Dict[str, Any]:
    """
    Genera un prompt profesional y editable para crear letras musicales a partir de una
    descripción libre y parámetros opcionales. 0 créditos UdioAPI.
    """
    description = _clean_space(payload.get("description"))
    theme = _clean_space(payload.get("theme"))
    raw_req_words = _clean_space(payload.get("required_words"))
    lang_req = _clean_space(payload.get("language") or "auto").lower()
    emotions_raw = _clean_space(payload.get("emotions"))
    main_message = _clean_space(payload.get("main_message"))
    perspective = _clean_space(payload.get("perspective") or "auto").lower()
    poetic_depth = _clean_space(payload.get("poetic_depth") or "balanced").lower()
    rhyme_type = _clean_space(payload.get("rhyme_type") or "natural").lower()
    structure = _clean_space(payload.get("structure") or "")
    additional = _clean_space(payload.get("additional_instructions"))
    try:
        variation = max(0, int(payload.get("variation") or 0))
    except Exception:
        variation = 0

    if not any([description, theme, raw_req_words, main_message, emotions_raw, additional]):
        raise ValueError("Describe brevemente la letra que deseas crear o elige un preset rápido.")

    # Idioma objetivo
    if lang_req in ("es", "espanol", "español", "spanish"):
        song_lang = "es"
    elif lang_req in ("en", "ingles", "inglés", "english"):
        song_lang = "en"
    elif lang_req in ("pt", "portugues", "portugués", "portuguese"):
        song_lang = "pt"
    else:
        song_lang = _detect_text_language(f"{description} {theme} {main_message} {raw_req_words}")

    # Palabras obligatorias (combinando campo explícito + detección natural en descripción)
    req_words_list: List[str] = []
    if raw_req_words:
        req_words_list.extend(re.split(r"\s*[,;\n]+\s*", raw_req_words))
    req_words_list.extend(_extract_required_words_from_text(description))
    req_words = _dedupe_preserve(req_words_list)

    profile = _infer_lyrics_theme_profile(description, theme)

    # Emociones
    emotions_list: List[str] = []
    if emotions_raw:
        emotions_list.extend(re.split(r"\s*[,;]+\s*", emotions_raw))
    else:
        emotions_list.extend(_extract_natural_emotions(description))
    emotions = _dedupe_preserve(emotions_list)

    # Mensaje principal
    effective_message = main_message
    if not effective_message and description:
        nat_msg = _extract_natural_message(description)
        if nat_msg and len(nat_msg) >= 6:
            if profile["category"] == "worship" and "alabar" in _strip_accents(nat_msg).lower():
                effective_message = profile["es_default_focus"] if song_lang != "en" else profile["en_default_focus"]
            else:
                effective_message = nat_msg
    if not effective_message:
        effective_message = profile["en_default_focus"] if song_lang == "en" else profile["es_default_focus"]

    # Mapas de estructura
    struct_key = structure.lower() if structure else profile["default_structure"]
    struct_map_es = {
        "standard": [
            "introducción, primer verso, preestribillo, estribillo, segundo verso, puente emocional y estribillo final",
            "introducción breve, verso 1, preestribillo creciente, estribillo central, verso 2, puente contrastante y gran cierre",
        ],
        "worship": [
            "introducción, verso, preestribillo, estribillo, segundo verso, puente de adoración y estribillo final",
            "introducción reverente, verso 1, estribillo congregacional, verso 2, puente espontáneo de adoración y estribillo final en crescendo",
        ],
        "ballad": [
            "introducción íntima, primer verso, estribillo emotivo, segundo verso, puente confesional y cierre suave",
            "introducción melódica, verso 1, preestribillo contenido, estribillo abierto, verso 2, puente poético y outro sereno",
        ],
        "anthem": [
            "introducción firme, primer verso, preestribillo ascendente, estribillo épico, segundo verso, puente inspirador y doble estribillo final",
            "verso de apertura, preestribillo con impulso, estribillo memorable, segundo verso, puente climático y cierre triunfal",
        ],
        "storytelling": [
            "introducción narrativa, primer verso de contexto, estribillo eje, segundo verso de desarrollo, puente de revelación y estribillo conclusivo",
            "verso 1 presentando la escena, estribillo temático, verso 2 avanzando la historia, puente emotivo y desenlace final",
        ],
    }
    struct_map_en = {
        "standard": [
            "intro, verse 1, pre-chorus, chorus, verse 2, emotional bridge, and final chorus",
            "brief intro, opening verse, rising pre-chorus, central hook chorus, second verse, contrasting bridge, and closing chorus",
        ],
        "worship": [
            "intro, verse 1, pre-chorus, chorus, verse 2, worship bridge, and final chorus",
            "reverent intro, verse 1, congregational chorus, verse 2, soaring worship bridge, and triumphant final chorus",
        ],
        "ballad": [
            "intimate intro, verse 1, heartfelt chorus, verse 2, expressive bridge, and gentle outro",
            "soft opening verse, reflective pre-chorus, soaring chorus, second verse, poetic bridge, and tender ending",
        ],
        "anthem": [
            "driving intro, verse 1, building pre-chorus, anthemic chorus, verse 2, soaring bridge, and final double chorus",
            "opening verse, rising pre-chorus, memorable anthem chorus, second verse, climactic bridge, and inspiring outro",
        ],
        "storytelling": [
            "narrative intro, scene-setting verse 1, thematic chorus, developing verse 2, turning-point bridge, and concluding chorus",
            "storytelling verse 1, resonant chorus, progression verse 2, reflective bridge, and resolving outro",
        ],
    }

    if song_lang == "en":
        lang_name_en = "English"
        openers = [
            f"Create an {profile['en_genre_desc']} in {lang_name_en}",
            f"Write an {profile['en_genre_desc']} in {lang_name_en}",
            f"Compose an {profile['en_genre_desc']} in {lang_name_en}",
        ]
        sentences: List[str] = []
        s1 = f"{openers[variation % len(openers)]}, centered on {effective_message}."
        sentences.append(s1)

        if req_words:
            sentences.append(f"Naturally weave in the words {_format_list_en(req_words)}.")

        depth_map_en = {
            "direct": "clear, direct, and authentic language",
            "balanced": "vivid, heartfelt, and accessible poetic language",
            "deep": "deep, evocative, and emotionally rich language",
            "metaphorical": "richly metaphorical, sensory, and lyrical imagery",
        }
        lang_tone = depth_map_en.get(poetic_depth, depth_map_en["balanced"])
        if emotions:
            emo_txt = _format_list_en(emotions)
            sentences.append(
                f"Use {lang_tone} that conveys {emo_txt}, with expressive verses and a memorable chorus {profile['en_chorus_feel']}."
            )
        else:
            sentences.append(
                f"Use {lang_tone}, with poetic verses and a memorable chorus {profile['en_chorus_feel']}."
            )

        persp_map_en = {
            "first_person": "Write from an intimate first-person perspective ('I').",
            "first_plural": "Write from a shared communal perspective ('we').",
            "second_person": "Speak directly to the listener or addressee ('you').",
            "third_person": "Tell the story from an evocative third-person perspective.",
            "dialogue": "Develop the lyrics as an expressive dialogue between two voices.",
        }
        if perspective in persp_map_en:
            sentences.append(persp_map_en[perspective])

        if struct_key in struct_map_en:
            chosen_struct = struct_map_en[struct_key][variation % len(struct_map_en[struct_key])]
        elif structure:
            chosen_struct = structure
        else:
            chosen_struct = struct_map_en["standard"][variation % 2]
        sentences.append(f"Develop a clear song structure with {chosen_struct}.")

        rhyme_map_en = {
            "natural": "Maintain narrative coherence, natural unforced rhymes, and smooth musical phrasing.",
            "consonant": "Maintain narrative coherence, crisp consonant rhymes, and rhythmic singability.",
            "assonant": "Maintain narrative coherence, subtle assonant rhymes, and organic melodic flow.",
            "abab": "Use balanced ABAB rhyme schemes while keeping phrasing natural and singable.",
            "free": "Prioritize evocative free-verse imagery, emotional cadence, and natural vocal phrasing.",
        }
        sentences.append(rhyme_map_en.get(rhyme_type, rhyme_map_en["natural"]))

        if additional:
            sentences.append(f"Additional creative guidance: {additional.rstrip('.')}.")

        prompt_text = " ".join(sentences)
    else:
        lang_display = "portugués" if song_lang == "pt" else "español"
        openers_es = [
            f"Crear una {profile['es_genre_desc']} en {lang_display}",
            f"Componer una {profile['es_genre_desc']} en {lang_display}",
            f"Escribir una {profile['es_genre_desc']} en {lang_display}",
        ]
        sentences_es: List[str] = []
        # Evitar doble preposición si effective_message ya empieza con infinitivo o frase
        if effective_message.lower().startswith(("sobre ", "acerca ", "centrada ")):
            s1 = f"{openers_es[variation % len(openers_es)]}, {effective_message}."
        else:
            s1 = f"{openers_es[variation % len(openers_es)]}, centrada en {effective_message}."
        sentences_es.append(s1)

        if req_words:
            req_variants = [
                f"Incorporar naturalmente las palabras {_format_list_es(req_words)}.",
                f"Integrar de forma orgánica y musical las palabras {_format_list_es(req_words)}.",
            ]
            sentences_es.append(req_variants[variation % len(req_variants)])

        depth_map_es = {
            "direct": "un lenguaje claro, cercano y auténtico",
            "balanced": "un lenguaje emotivo, poético y accesible",
            "deep": "un lenguaje profundo, emotivo y lleno de significado",
            "metaphorical": "imágenes poéticas ricas en metáforas y sensibilidad lírica",
        }
        tone_es = depth_map_es.get(poetic_depth, depth_map_es["balanced"])
        if emotions:
            emo_txt_es = _format_list_es(emotions)
            sentences_es.append(
                f"Utilizar {tone_es} que transmita {emo_txt_es}, con versos poéticos y un estribillo memorable {profile['es_chorus_feel']}."
            )
        else:
            sentences_es.append(
                f"Utilizar {tone_es}, con versos poéticos y un estribillo memorable {profile['es_chorus_feel']}."
            )

        persp_map_es = {
            "first_person": "Adoptar una perspectiva íntima en primera persona (yo).",
            "first_plural": "Adoptar una voz comunitaria en primera persona del plural (nosotros).",
            "second_person": "Dirigirse de forma cercana en segunda persona (tú).",
            "third_person": "Narrar la historia con sensibilidad en tercera persona.",
            "dialogue": "Construir la letra como un diálogo expresivo y emotivo.",
        }
        if perspective in persp_map_es:
            sentences_es.append(persp_map_es[perspective])

        if struct_key in struct_map_es:
            chosen_struct = struct_map_es[struct_key][variation % len(struct_map_es[struct_key])]
        elif structure:
            chosen_struct = structure
        else:
            chosen_struct = struct_map_es["standard"][variation % 2]
        sentences_es.append(f"Desarrollar una estructura de {chosen_struct}.")

        rhyme_map_es = {
            "natural": "Mantener coherencia narrativa, naturalidad en las rimas y fluidez musical.",
            "consonant": "Mantener coherencia narrativa, rimas consonantes musicales y cadencia fluida.",
            "assonant": "Mantener coherencia narrativa, rimas asonantes sutiles y musicalidad orgánica.",
            "abab": "Emplear esquema de rima alternada ABAB conservando frescura y fluidez al cantar.",
            "free": "Priorizar el verso libre expresivo, la cadencia rítmica y la naturalidad vocal.",
        }
        sentences_es.append(rhyme_map_es.get(rhyme_type, rhyme_map_es["natural"]))

        if additional:
            sentences_es.append(f"Indicaciones adicionales: {additional.rstrip('.')}.")

        prompt_text = " ".join(sentences_es)

    if len(prompt_text) > MAX_LYRICS_PROMPT_CHARS:
        prompt_text = prompt_text[:MAX_LYRICS_PROMPT_CHARS].rsplit(" ", 1)[0].rstrip(",;:") + "."

    return {
        "prompt": prompt_text,
        "char_count": len(prompt_text),
        "max_chars": 5000,
        "language": song_lang,
        "detected_theme": theme or profile["category"],
        "required_words": req_words,
        "variation": variation,
        "engine": ENGINE_ID,
        "engine_label": ENGINE_LABEL,
    }


# ==============================================================================
# 2. GENERADOR INTELIGENTE DE PROMPT STYLE (COMPATIBLE UDIOAPI <= 1000 CHARS)
# ==============================================================================

_STYLE_GENRE_PROFILES: List[Tuple[Tuple[str, ...], Dict[str, Any]]] = [
    (
        ("rock de los 50", "rock 50", "50s rock", "rock and roll", "rock & roll", "rockabilly", "anos 50", "años 50", "1950"),
        {
            "genre_en": "1950s vintage rock and roll",
            "genre_es": "rock and roll vintage de los años 50",
            "era_default": "1950s",
            "guitar_en": "warm tube-amplified electric guitars",
            "guitar_es": "guitarras eléctricas cálidas a válvulas",
            "bass_en": "walking bass",
            "bass_es": "bajo caminante (walking bass)",
            "drums_en": "vintage acoustic drums",
            "drums_es": "batería acústica vintage",
            "piano_en": "rhythmic piano",
            "piano_es": "piano rítmico",
            "extra_en": ["handclaps"],
            "extra_es": ["palmas rítmicas"],
            "chord_en": "blues-inspired chord progressions",
            "chord_es": "progresiones armónicas inspiradas en el blues",
            "dynamics_en": "natural dynamics, energetic performance, memorable chorus",
            "dynamics_es": "dinámica natural, interpretación enérgica, estribillo memorable",
            "mix_en": "authentic analog recording character, organic instrumentation, warm vintage studio mix, clear lead vocals",
            "mix_es": "carácter auténtico de grabación analógica, instrumentación orgánica, mezcla cálida de estudio vintage, voz principal clara",
        },
    ),
    (
        ("rock clasico", "classic rock", "70s rock", "anos 70", "años 70", "arena rock", "hard rock"),
        {
            "genre_en": "classic rock",
            "genre_es": "rock clásico",
            "era_default": "1970s",
            "guitar_en": "warm overdrive tube electric guitars with expressive leads",
            "guitar_es": "guitarras eléctricas valvulares con overdrive cálido y solos expresivos",
            "bass_en": "punchy electric bass",
            "bass_es": "bajo eléctrico sólido y definido",
            "drums_en": "live room acoustic rock drums",
            "drums_es": "batería acústica de rock con ambiente real de sala",
            "organ_en": "warm Hammond organ",
            "organ_es": "órgano Hammond cálido",
            "chord_en": "anthemic rock chord progressions",
            "chord_es": "progresiones armónicas de rock clásico",
            "dynamics_en": "dynamic build, commanding chorus, soaring guitar phrasing",
            "dynamics_es": "construcción dinámica, estribillo potente, fraseo expresivo de guitarra",
            "mix_en": "authentic analog studio production, wide stereo balance, clear lead vocals",
            "mix_es": "producción analógica auténtica de estudio, balance estéreo amplio, voz principal nítida",
        },
    ),
    (
        ("gospel",),
        {
            "genre_en": "soulful gospel",
            "genre_es": "gospel con alma",
            "guitar_en": "clean warm electric guitar comping",
            "guitar_es": "guitarra eléctrica limpia y cálida de acompañamiento",
            "bass_en": "deep melodic electric bass",
            "bass_es": "bajo eléctrico profundo y melódico",
            "drums_en": "expressive pocket acoustic drums",
            "drums_es": "batería acústica expresiva con sólido groove",
            "piano_en": "expressive gospel acoustic piano",
            "piano_es": "piano acústico gospel expresivo",
            "organ_en": "Hammond B3 organ with rotary Leslie speaker",
            "organ_es": "órgano Hammond B3 con cabina giratoria Leslie",
            "chord_en": "rich gospel extended chord progressions",
            "chord_es": "progresiones armónicas gospel con acordes extendidos",
            "dynamics_en": "passionate emotional dynamics, uplifting chorus, call-and-response energy",
            "dynamics_es": "dinámica emotiva en crescendo, estribillo poderoso, energía responsorial",
            "mix_en": "warm live studio acoustics, lush vocal presence, organic instrumentation",
            "mix_es": "acústica cálida de estudio en vivo, gran presencia vocal, instrumentación orgánica",
        },
    ),
    (
        ("worship", "adoracion", "alabanza", "cristian", "himno", "hymn"),
        {
            "genre_en": "contemporary worship",
            "genre_es": "adoración contemporánea",
            "guitar_en": "ambient electric guitars with subtle shimmer reverb",
            "guitar_es": "guitarras eléctricas ambientales con reverb shimmer sutil",
            "bass_en": "warm foundational electric bass",
            "bass_es": "bajo eléctrico cálido y sólido",
            "drums_en": "dynamic acoustic worship drums with swelling cymbals",
            "drums_es": "batería acústica dinámica con platillos crecientes",
            "piano_en": "warm grand piano with gentle atmospheric pads",
            "piano_es": "piano de cola cálido con pads atmosféricos suaves",
            "chord_en": "uplifting diatonic worship chord progressions",
            "chord_es": "progresiones armónicas envolventes de adoración",
            "dynamics_en": "intimate verses building into a soaring congregational chorus",
            "dynamics_es": "versos íntimos que crecen hacia un estribillo congregacional emotivo",
            "mix_en": "clean modern studio mix, spacious depth, clear heartfelt lead vocals",
            "mix_es": "mezcla moderna limpia de estudio, profundidad espacial, voz principal clara y cercana",
        },
    ),
    (
        ("blues",),
        {
            "genre_en": "electric blues",
            "genre_es": "blues eléctrico",
            "guitar_en": "expressive tube-driven blues electric guitar with nuanced bends",
            "guitar_es": "guitarra eléctrica blues valvular con fraseo expresivo",
            "bass_en": "warm round electric bass",
            "bass_es": "bajo eléctrico cálido y redondo",
            "drums_en": "laid-back shuffle acoustic drums",
            "drums_es": "batería acústica con cadencia shuffle relajada",
            "piano_en": "smoky blues piano",
            "piano_es": "piano blues cálido",
            "chord_en": "classic twelve-bar blues chord progressions",
            "chord_es": "progresiones armónicas clásicas de blues",
            "dynamics_en": "expressive phrasing, breathing space, soulful dynamics",
            "dynamics_es": "fraseo expresivo, aire natural entre frases, dinámica profunda",
            "mix_en": "warm vintage studio mix, authentic analog depth, clear expressive vocals",
            "mix_es": "mezcla cálida vintage de estudio, profundidad analógica auténtica, voz expresiva al frente",
        },
    ),
    (
        ("jazz", "swing", "bossa"),
        {
            "genre_en": "acoustic studio jazz",
            "genre_es": "jazz acústico de estudio",
            "bass_en": "woody upright walking bass",
            "bass_es": "contrabajo acústico con línea walking bass",
            "drums_en": "subtle brushed acoustic jazz drums",
            "drums_es": "batería acústica de jazz con escobillas",
            "piano_en": "warm acoustic grand piano with rich jazz voicings",
            "piano_es": "piano de cola acústico con acordes extendidos de jazz",
            "extra_en": ["warm brass accents"],
            "extra_es": ["metales cálidos sutiles"],
            "chord_en": "sophisticated ii-V-I extended jazz harmonies",
            "chord_es": "armonías sofisticadas de jazz ii-V-I con tensiones",
            "dynamics_en": "refined interplay, natural room dynamics, relaxed swing feel",
            "dynamics_es": "interacción refinada entre músicos, dinámica natural de sala, swing elegante",
            "mix_en": "warm analog studio capture, natural stereo imaging, intimate vocal clarity",
            "mix_es": "captura analógica cálida de estudio, imagen estéreo natural, claridad vocal íntima",
        },
    ),
    (
        ("soul", "motown", "r&b", "rnb"),
        {
            "genre_en": "classic warm soul",
            "genre_es": "soul clásico cálido",
            "guitar_en": "clean rhythmic soul electric guitar",
            "guitar_es": "guitarra eléctrica limpia rítmica de soul",
            "bass_en": "melodic vintage electric bass groove",
            "bass_es": "bajo eléctrico vintage melódico",
            "drums_en": "tight warm pocket acoustic drums",
            "drums_es": "batería acústica cálida y precisa",
            "piano_en": "warm Rhodes electric piano",
            "piano_es": "piano eléctrico Rhodes cálido",
            "extra_en": ["warm brass horn section"],
            "extra_es": ["sección cálida de metales"],
            "chord_en": "lush soulful seventh chord progressions",
            "chord_es": "progresiones armónicas de soul con acordes de séptima",
            "dynamics_en": "emotional phrasing, deep groove, soaring chorus lift",
            "dynamics_es": "fraseo emotivo, groove profundo, estribillo luminoso",
            "mix_en": "vintage analog console warmth, balanced studio mix, rich upfront vocals",
            "mix_es": "calidez de consola analógica vintage, mezcla balanceada de estudio, voz principal rica al frente",
        },
    ),
    (
        ("balada acustica", "acoustic ballad", "acustico", "acústico", "unplugged"),
        {
            "genre_en": "intimate acoustic ballad",
            "genre_es": "balada acústica íntima",
            "guitar_en": "warm fingerpicked steel-string acoustic guitar",
            "guitar_es": "guitarra acústica cálida en arpegio fingerpicking",
            "piano_en": "soft expressive acoustic piano",
            "piano_es": "piano acústico suave y expresivo",
            "extra_en": ["subtle warm cello"],
            "extra_es": ["violonchelo cálido sutil"],
            "chord_en": "emotional melodic chord progressions",
            "chord_es": "progresiones armónicas melódicas y emotivas",
            "dynamics_en": "delicate dynamics, intimate atmosphere, heartfelt chorus",
            "dynamics_es": "dinámica delicada, atmósfera íntima, estribillo conmovedor",
            "mix_en": "natural acoustic studio mix, crisp woody detail, close clear lead vocals",
            "mix_es": "mezcla acústica natural de estudio, detalle orgánico de madera, voz cercana y cristalina",
        },
    ),
    (
        ("country", "americana"),
        {
            "genre_en": "melodic country",
            "genre_es": "country melódico",
            "guitar_en": "bright acoustic guitar and clean twangy electric guitar",
            "guitar_es": "guitarra acústica brillante y guitarra eléctrica limpia estilo country",
            "bass_en": "steady warm electric bass",
            "bass_es": "bajo eléctrico cálido y constante",
            "drums_en": "crisp organic country acoustic drums",
            "drums_es": "batería acústica orgánica de country",
            "extra_en": ["subtle pedal steel guitar"],
            "extra_es": ["guitarra pedal steel sutil"],
            "chord_en": "classic storytelling country progressions",
            "chord_es": "progresiones armónicas clásicas de country",
            "dynamics_en": "natural phrasing, warm storytelling feel, singable chorus",
            "dynamics_es": "fraseo natural, carácter narrativo cálido, estribillo cantable",
            "mix_en": "clean Nashville-inspired studio mix, warm organic balance, clear lead vocals",
            "mix_es": "mezcla limpia de estudio estilo Nashville, balance orgánico cálido, voz principal clara",
        },
    ),
    (
        ("folk", "indie folk"),
        {
            "genre_en": "organic acoustic folk",
            "genre_es": "folk acústico orgánico",
            "guitar_en": "organic acoustic steel-string guitar",
            "guitar_es": "guitarra acústica orgánica de cuerdas de acero",
            "bass_en": "warm acoustic upright bass",
            "bass_es": "contrabajo acústico cálido",
            "drums_en": "light organic percussion",
            "drums_es": "percusión acústica ligera",
            "extra_en": ["gentle violin and mandolin"],
            "extra_es": ["violín cálido y mandolina"],
            "chord_en": "earthy modal folk chord progressions",
            "chord_es": "progresiones armónicas cálidas de folk",
            "dynamics_en": "natural acoustic ebb and flow, warm communal chorus",
            "dynamics_es": "dinámica acústica natural, estribillo cálido y cercano",
            "mix_en": "intimate wooden room acoustics, natural studio mix, authentic unadorned vocals",
            "mix_es": "acústica íntima de sala de madera, mezcla natural de estudio, voces auténticas",
        },
    ),
    (
        ("pop", "synthpop", "electropop"),
        {
            "genre_en": "modern melodic pop",
            "genre_es": "pop melódico moderno",
            "guitar_en": "crisp rhythmic clean electric guitar",
            "guitar_es": "guitarra eléctrica limpia y rítmica",
            "bass_en": "tight defined bass",
            "bass_es": "bajo firme y definido",
            "drums_en": "punchy crisp modern pop drums",
            "drums_es": "batería pop moderna con pegada nítida",
            "piano_en": "bright studio piano and subtle synth textures",
            "piano_es": "piano de estudio brillante y texturas sutiles",
            "chord_en": "catchy modern pop chord progressions",
            "chord_es": "progresiones armónicas pop modernas y memorables",
            "dynamics_en": "clean dynamic contrast, infectious hook chorus, upbeat momentum",
            "dynamics_es": "contraste dinámico limpio, estribillo pegadizo, impulso luminoso",
            "mix_en": "polished studio mix, wide stereo field, crisp upfront lead vocals",
            "mix_es": "mezcla de estudio pulida, imagen estéreo amplia, voz principal nítida al frente",
        },
    ),
    (
        ("orquestal", "orchestral", "sinfonic", "sinfónic", "vals", "waltz", "clasic", "clásic"),
        {
            "genre_en": "symphonic orchestral",
            "genre_es": "arreglo orquestal sinfónico",
            "piano_en": "concert grand piano",
            "piano_es": "piano de cola de concierto",
            "extra_en": ["lush full string section", "warm woodwinds", "majestic French horns", "orchestral timpani"],
            "extra_es": ["sección completa de cuerdas", "maderas cálidas", "cornos franceses majestuosos", "timbales sinfónicos"],
            "chord_en": "rich classical orchestral harmonic progressions",
            "chord_es": "progresiones armónicas sinfónicas ricas",
            "dynamics_en": "sweeping symphonic crescendos, expressive rubato, grand emotional climax",
            "dynamics_es": "crescendos sinfónicos amplios, fraseo expresivo, clímax emotivo majestuoso",
            "mix_en": "concert hall acoustics, wide natural depth, refined symphonic studio mix",
            "mix_es": "acústica de sala de conciertos, profundidad espacial natural, mezcla sinfónica refinada",
        },
    ),
    (
        ("cinematograf", "cinematic", "pelicula", "banda sonora", "soundtrack", "epico", "épico"),
        {
            "genre_en": "epic cinematic score",
            "genre_es": "música cinematográfica épica",
            "piano_en": "resonant cinematic grand piano",
            "piano_es": "piano de cola resonante cinematográfico",
            "extra_en": ["soaring orchestral strings", "noble brass swells", "deep cinematic percussion"],
            "extra_es": ["cuerdas orquestales en crescendo", "metales majestuosos", "percusión cinematográfica profunda"],
            "chord_en": "dramatic cinematic chord progressions",
            "chord_es": "progresiones armónicas cinematográficas dramáticas",
            "dynamics_en": "atmospheric opening rising to a breathtaking climax",
            "dynamics_es": "apertura atmosférica en ascenso hacia un clímax imponente",
            "mix_en": "expansive widescreen studio mix, deep low-end clarity, rich orchestral detail",
            "mix_es": "mezcla panorámica expansiva de estudio, graves profundos definidos, gran detalle orquestal",
        },
    ),
    (
        ("rock",),
        {
            "genre_en": "energetic studio rock",
            "genre_es": "rock de estudio enérgico",
            "guitar_en": "warm driven electric guitars",
            "guitar_es": "guitarras eléctricas con saturación cálida",
            "bass_en": "driving electric bass",
            "bass_es": "bajo eléctrico contundente",
            "drums_en": "punchy live acoustic drums",
            "drums_es": "batería acústica potente",
            "chord_en": "driving rock chord progressions",
            "chord_es": "progresiones armónicas sólidas de rock",
            "dynamics_en": "strong rhythmic energy, memorable chorus, natural dynamics",
            "dynamics_es": "gran energía rítmica, estribillo memorable, dinámica natural",
            "mix_en": "balanced studio rock mix, organic instrumentation, clear lead vocals",
            "mix_es": "mezcla balanceada de rock de estudio, instrumentación orgánica, voz principal clara",
        },
    ),
]


def _extract_style_exclusions(text: str) -> Set[str]:
    """Detecta negaciones explícitas para evitar contradicciones (ej. 'sin batería', 'no vocals', 'solo piano')."""
    low = _strip_accents(text).lower()
    exclusions: Set[str] = set()

    if any(k in low for k in ("solo piano", "piano solo", "solo guitarra", "solo guitar")):
        exclusions.add("solo_arrangement")
    if any(k in low for k in ("sin voz", "sin voces", "no vocal", "no voice", "instrumental", "solo piano", "piano solo", "solo guitarra", "solo guitar")):
        exclusions.add("vocals")
    if any(k in low for k in ("sin bateria", "sin percusion", "no drums", "no percussion", "solo piano", "piano solo", "solo guitarra", "solo guitar")):
        exclusions.add("drums")
    if any(k in low for k in ("sin bajo", "no bass", "solo piano", "piano solo", "solo guitarra", "solo guitar")):
        exclusions.add("bass")
    if any(k in low for k in ("sin guitarra electrica", "no electric guitar", "acustico puro", "100% acustico", "pure acoustic", "solo piano", "piano solo")):
        exclusions.add("electric_guitar")
    if any(k in low for k in ("sin guitarra", "no guitar", "solo piano", "piano solo")):
        exclusions.add("guitar")
    if any(k in low for k in ("sin piano", "no piano", "solo guitarra", "solo guitar")):
        exclusions.add("piano")
    if any(k in low for k in ("sin organo", "no organ", "solo piano", "piano solo", "solo guitarra")):
        exclusions.add("organ")
    if any(k in low for k in ("sin coro", "sin coros", "no choir", "no backing vocals")):
        exclusions.add("choir")
    if any(k in low for k in ("sin sinte", "sin sintetizador", "no synth", "cero synth", "zero synth", "organico puro")):
        exclusions.add("synth")
    if any(k in low for k in ("sin distorsion", "no distortion", "clean only")):
        exclusions.add("distortion")
    if any(k in low for k in ("digital moderno", "modern digital", "crisp digital", "estetica digital", "sonido digital")):
        exclusions.add("analog")
    if any(k in low for k in ("analogico", "analog", "vintage", "cinta analogica", "tape")):
        exclusions.add("digital")
    return exclusions


def _extract_bpm_from_text(text: str) -> Optional[int]:
    if not text:
        return None
    for pat in (
        r"\b(\d{2,3})\s*bpm\b",
        r"\bbpm\s*[:=]?\s*(\d{2,3})\b",
        r"\btempo\s*(?:de\s*)?(\d{2,3})\b",
    ):
        m = re.search(pat, text, flags=re.IGNORECASE)
        if m:
            val = int(m.group(1))
            if 40 <= val <= 220:
                return val
    return None


def _extract_era_from_text(text: str) -> str:
    low = _strip_accents(text).lower()
    era_patterns = [
        (r"\b(?:1950s?|anos?\s*50|decada\s+del?\s*50|50s|cincuenta)\b", "1950s"),
        (r"\b(?:1960s?|anos?\s*60|decada\s+del?\s*60|60s|sesenta)\b", "1960s"),
        (r"\b(?:1970s?|anos?\s*70|decada\s+del?\s*70|70s|setenta)\b", "1970s"),
        (r"\b(?:1980s?|anos?\s*80|decada\s+del?\s*80|80s|ochenta)\b", "1980s"),
        (r"\b(?:1990s?|anos?\s*90|decada\s+del?\s*90|90s|noventa)\b", "1990s"),
        (r"\b(?:2000s?|anos?\s*2000)\b", "2000s"),
        (r"\b(?:moderno|modern|contemporaneo|contemporary|actual)\b", "modern"),
    ]
    for pat, val in era_patterns:
        if re.search(pat, low):
            return val
    return ""


def _extract_time_sig_from_text(text: str) -> str:
    m = re.search(r"\b(4/4|3/4|6/8|12/8|5/4|7/8|9/8|11/8|7/4|2/4)\b", text or "")
    return m.group(1) if m else ""


def _extract_key_from_text(text: str) -> str:
    m = re.search(
        r"\b(?:en\s+tonalidad\s+de|tonalidad|key\s+of|key)\s*[:=]?\s*([A-G](?:#|b)?\s*(?:major|minor|mayor|menor|m)?)\b",
        text or "",
        flags=re.IGNORECASE,
    )
    if m:
        return _clean_space(m.group(1))
    return ""


def generate_style_prompt(payload: Dict[str, Any]) -> Dict[str, Any]:
    """
    Genera un prompt profesional de estilo musical compatible con UdioAPI (<= 780 chars
    para convivir con Estudio Virtual y Asistente de Acordes dentro del límite de 1000 chars).
    0 créditos UdioAPI.
    """
    description = _clean_space(payload.get("description"))
    genre = _clean_space(payload.get("genre"))
    subgenre = _clean_space(payload.get("subgenre"))
    era = _clean_space(payload.get("era"))
    raw_bpm = payload.get("bpm")
    vocal_type = _clean_space(payload.get("vocal_type"))
    vocal_format = _clean_space(payload.get("vocal_format")).lower()
    vocal_harmonies = _clean_space(payload.get("vocal_harmonies"))
    backing_vocals = _clean_space(payload.get("backing_vocals"))
    guitar = _clean_space(payload.get("guitar"))
    bass = _clean_space(payload.get("bass"))
    drums = _clean_space(payload.get("drums"))
    piano = _clean_space(payload.get("piano"))
    organ = _clean_space(payload.get("organ"))
    extra_instruments = _clean_space(payload.get("extra_instruments"))
    time_signature = _clean_space(payload.get("time_signature"))
    musical_key = _clean_space(payload.get("musical_key"))
    chord_progression = _clean_space(payload.get("chord_progression"))
    dynamics = _clean_space(payload.get("dynamics"))
    atmosphere = _clean_space(payload.get("atmosphere"))
    production_type = _clean_space(payload.get("production_type"))
    sound_quality = _clean_space(payload.get("sound_quality"))
    aesthetic = _clean_space(payload.get("aesthetic")).lower()
    mix_characteristics = _clean_space(payload.get("mix_characteristics"))
    structure = _clean_space(payload.get("structure"))
    additional = _clean_space(payload.get("additional_instructions"))
    out_lang_req = _clean_space(payload.get("output_language") or "en").lower()
    try:
        variation = max(0, int(payload.get("variation") or 0))
    except Exception:
        variation = 0

    has_any = any([
        description, genre, subgenre, era, raw_bpm, vocal_type, vocal_format,
        guitar, bass, drums, piano, organ, extra_instruments, additional,
    ])
    if not has_any:
        raise ValueError("Describe el estilo musical deseado o selecciona un preset rápido.")

    # Idioma de salida (predeterminado: inglés para UdioAPI)
    if out_lang_req in ("es", "espanol", "español", "spanish"):
        out_lang = "es"
    elif out_lang_req in ("en", "ingles", "inglés", "english"):
        out_lang = "en"
    else:
        detected = _detect_text_language(description or genre)
        out_lang = "es" if detected == "es" else "en"

    combined_raw = f"{genre} {subgenre} {description} {additional}"
    combined_low = _strip_accents(combined_raw).lower()
    exclusions = _extract_style_exclusions(combined_raw)
    if vocal_format == "instrumental":
        exclusions.add("vocals")
    if aesthetic == "digital":
        exclusions.add("analog")
    elif aesthetic == "analog":
        exclusions.add("digital")

    # Identificar perfil musical base
    matched_profile: Dict[str, Any] = {}
    for keywords, prof in _STYLE_GENRE_PROFILES:
        if any(kw in combined_low for kw in keywords):
            matched_profile = prof
            break

    # BPM exacto (campo explícito > texto libre)
    bpm_val: Optional[int] = None
    if raw_bpm not in (None, "", 0, "0"):
        try:
            b = int(float(raw_bpm))
            if 40 <= b <= 220:
                bpm_val = b
        except Exception:
            pass
    if bpm_val is None:
        bpm_val = _extract_bpm_from_text(combined_raw)

    # Era / década
    eff_era = era or _extract_era_from_text(combined_raw) or matched_profile.get("era_default", "")
    eff_meter = time_signature or _extract_time_sig_from_text(combined_raw)
    eff_key = musical_key or _extract_key_from_text(combined_raw)

    parts: List[str] = []
    is_en = (out_lang == "en")

    # 1. Género + Subgénero + Década
    if subgenre or genre:
        base_g = subgenre or genre
        if genre and subgenre and genre.lower() not in subgenre.lower():
            base_g = f"{genre} ({subgenre})"
        if eff_era and eff_era.lower() not in ("timeless", "modern") and eff_era.lower() not in base_g.lower():
            parts.append(f"{eff_era} vintage {base_g}" if (is_en and eff_era.startswith(("195", "196", "197"))) else f"{eff_era} {base_g}")
        elif matched_profile:
            parts.append(matched_profile["genre_en"] if is_en else matched_profile["genre_es"])
        else:
            parts.append(base_g)
    elif matched_profile:
        g_txt = matched_profile["genre_en"] if is_en else matched_profile["genre_es"]
        era_digits = re.sub(r"\D", "", eff_era)[-2:] if eff_era else ""
        has_era_already = (eff_era.lower() in g_txt.lower()) or (bool(era_digits) and era_digits in g_txt)
        if eff_era and eff_era.lower() not in ("timeless", "modern") and not has_era_already:
            g_txt = f"{eff_era} {g_txt}"
        parts.append(g_txt)
    else:
        parts.append(description[:140])

    # 2. BPM exacto, Compás y Tonalidad
    if bpm_val:
        parts.append(f"exactly {bpm_val} BPM" if is_en else f"exactamente {bpm_val} BPM")
    if eff_meter:
        parts.append(f"{eff_meter} time signature" if is_en else f"compás {eff_meter}")
    if eff_key:
        parts.append(f"key of {eff_key}" if is_en else f"tonalidad {eff_key}")

    # 3. Voz, formato vocal, armonías y coros (respetando exclusiones)
    if "vocals" in exclusions:
        parts.append("100% instrumental, no vocals" if is_en else "100% instrumental, sin voces")
    else:
        has_gospel_voice = ("voz gospel" in combined_low or "gospel vocal" in combined_low or "gospel" in vocal_type.lower())
        has_harmonies_req = any(k in combined_low for k in ("armonia", "harmony", "harmonies")) or bool(vocal_harmonies)
        has_choir_req = any(k in combined_low for k in ("coro", "choir", "coral", "gospel")) or bool(backing_vocals) or vocal_format in ("choir", "lead_and_choir")

        # Voz principal
        fmt_map_en = {
            "male": "male lead vocals",
            "female": "female lead vocals",
            "duet": "expressive male and female duet vocals",
            "choir": "full ensemble choral vocals",
            "lead_and_choir": "expressive lead vocals",
        }
        fmt_map_es = {
            "male": "voz principal masculina",
            "female": "voz principal femenina",
            "duet": "dúo vocal expresivo masculino y femenino",
            "choir": "voces corales de ensamble completo",
            "lead_and_choir": "voz principal expresiva",
        }
        if vocal_type:
            v_str = vocal_type
            if vocal_format in ("male", "female") and vocal_format not in v_str.lower():
                v_str = f"{vocal_format} {v_str}" if is_en else f"{v_str} ({'masculina' if vocal_format == 'male' else 'femenina'})"
            parts.append(v_str)
        elif has_gospel_voice:
            gospel_v_en = [
                "energetic gospel-inspired lead vocals",
                "soulful gospel-infused lead vocals",
                "passionate gospel-rooted lead vocals",
            ]
            gospel_v_es = [
                "voz principal enérgica de inspiración gospel",
                "voz principal con alma y matiz gospel",
                "voz principal apasionada con raíz gospel",
            ]
            parts.append((gospel_v_en if is_en else gospel_v_es)[variation % 3])
        elif vocal_format in fmt_map_en:
            parts.append((fmt_map_en if is_en else fmt_map_es)[vocal_format])
        else:
            parts.append("expressive clear lead vocals" if is_en else "voz principal clara y expresiva")

        if has_harmonies_req and "choir" not in exclusions:
            if vocal_harmonies:
                parts.append(vocal_harmonies)
            else:
                h_en = ["rich three-part vocal harmonies", "tight lush multi-part vocal harmonies", "warm layered vocal harmonies"]
                h_es = ["ricas armonías vocales a tres voces", "armonías vocales cálidas y ajustadas", "armonías vocales en capas ricas"]
                parts.append((h_en if is_en else h_es)[variation % 3])

        if has_choir_req and "choir" not in exclusions:
            if backing_vocals:
                parts.append(backing_vocals)
            else:
                c_en = ["soulful backing choir", "warm expressive backing choir", "dynamic gospel backing choir"]
                c_es = ["coro de acompañamiento con alma", "coro cálido y expresivo de respaldo", "coro gospel dinámico de acompañamiento"]
                parts.append((c_en if is_en else c_es)[variation % 3])

    # 4. Instrumentación (explícita + contextual del perfil, filtrando exclusiones)
    inst_parts: List[str] = []

    if "guitar" not in exclusions:
        if guitar:
            inst_parts.append(guitar)
        elif matched_profile.get("guitar_en"):
            g_cand = matched_profile["guitar_en"] if is_en else matched_profile["guitar_es"]
            if "electric_guitar" in exclusions and ("electric" in g_cand.lower() or "eléctrica" in g_cand.lower()):
                inst_parts.append("warm acoustic guitar" if is_en else "guitarra acústica cálida")
            elif "distortion" in exclusions and ("overdrive" in g_cand.lower() or "driven" in g_cand.lower()):
                inst_parts.append("clean warm electric guitar" if is_en else "guitarra eléctrica limpia y cálida")
            else:
                inst_parts.append(g_cand)

    if "bass" not in exclusions:
        if bass:
            inst_parts.append(bass)
        elif matched_profile.get("bass_en"):
            inst_parts.append(matched_profile["bass_en"] if is_en else matched_profile["bass_es"])

    if "drums" not in exclusions:
        if drums:
            inst_parts.append(drums)
        elif matched_profile.get("drums_en"):
            inst_parts.append(matched_profile["drums_en"] if is_en else matched_profile["drums_es"])

    if "piano" not in exclusions:
        if piano:
            inst_parts.append(piano)
        elif matched_profile.get("piano_en"):
            p_cand = matched_profile["piano_en"] if is_en else matched_profile["piano_es"]
            if "synth" in exclusions:
                p_cand = re.sub(r"\s*(?:and|with|con|y)\s+[^,]*(?:synth|pad)[^,]*", "", p_cand, flags=re.IGNORECASE).strip()
            if p_cand:
                inst_parts.append(p_cand)

    if "organ" not in exclusions:
        if organ:
            inst_parts.append(organ)
        elif matched_profile.get("organ_en"):
            inst_parts.append(matched_profile["organ_en"] if is_en else matched_profile["organ_es"])

    if extra_instruments:
        inst_parts.append(extra_instruments)
    elif matched_profile.get("extra_en") and "solo_arrangement" not in exclusions:
        extras = matched_profile["extra_en"] if is_en else matched_profile["extra_es"]
        for ex in extras:
            if "drums" in exclusions and any(k in ex.lower() for k in ("percuss", "percus", "timpani", "timbal", "handclap", "palmas")):
                continue
            inst_parts.append(ex)

    # Detección de instrumentos nombrados en la descripción libre si no están ya presentes
    free_inst_checks = [
        (("saxofon", "saxofón", "saxophone", "sax "), "warm expressive saxophone", "saxofón cálido expresivo"),
        (("violin", "violín"), "expressive violin", "violín expresivo"),
        (("chelo", "cello", "violonchelo"), "warm cello", "violonchelo cálido"),
        (("trompeta", "trumpet"), "warm brass trumpet", "trompeta cálida"),
        (("armonica", "armónica", "harmonica"), "blues harmonica", "armónica expresiva"),
        (("banjo",), "acoustic banjo", "banjo acústico"),
        (("mandolina", "mandolin"), "acoustic mandolin", "mandolina acústica"),
        (("rhodes",), "warm Fender Rhodes electric piano", "piano eléctrico Fender Rhodes cálido"),
        (("hammond",), "Hammond B3 organ with Leslie", "órgano Hammond B3 con Leslie"),
    ]
    inst_blob_low = _strip_accents(" ".join(inst_parts)).lower()
    for needles, en_i, es_i in free_inst_checks:
        if any(n in combined_low for n in needles) and not any(n.strip() in inst_blob_low for n in needles):
            inst_parts.append(en_i if is_en else es_i)

    parts.extend(inst_parts)

    # 5. Progresión armónica, dinámica, ambiente y estructura
    if chord_progression:
        parts.append(chord_progression)
    elif matched_profile.get("chord_en"):
        parts.append(matched_profile["chord_en"] if is_en else matched_profile["chord_es"])

    if dynamics:
        parts.append(dynamics)
    elif matched_profile.get("dynamics_en"):
        dyn_variants_en = [
            matched_profile["dynamics_en"],
            "expressive natural dynamics, cohesive band groove, memorable chorus",
            "authentic live energy, well-shaped dynamics, compelling chorus hook",
        ]
        dyn_variants_es = [
            matched_profile["dynamics_es"],
            "dinámica natural expresiva, banda cohesionada, estribillo memorable",
            "energía auténtica en vivo, dinámica cuidada, estribillo con gancho",
        ]
        parts.append((dyn_variants_en if is_en else dyn_variants_es)[variation % 3])

    if atmosphere:
        parts.append(atmosphere)

    if structure:
        parts.append(structure)

    # 6. Producción, estética analógica/digital, calidad y mezcla (sin contradicciones)
    is_analog_req = (
        aesthetic == "analog"
        or ("analog" in combined_low or "vintage" in combined_low or "cinta" in combined_low or "valvul" in combined_low)
    ) and ("analog" not in exclusions)
    is_digital_req = (aesthetic == "digital" or "analog" in exclusions) and ("digital" not in exclusions)

    if production_type:
        parts.append(production_type)
    elif is_analog_req:
        ana_en = [
            "authentic analog recording character",
            "warm vintage analog tape recording character",
            "classic all-analog studio production character",
        ]
        ana_es = [
            "carácter auténtico de grabación analógica",
            "calidez analógica de grabación vintage en cinta",
            "producción clásica de estudio 100% analógica",
        ]
        parts.append((ana_en if is_en else ana_es)[variation % 3])
    elif is_digital_req:
        parts.append("clean modern high-definition digital studio production" if is_en else "producción digital moderna limpia de alta definición")

    if sound_quality:
        parts.append(sound_quality)

    if mix_characteristics:
        parts.append(mix_characteristics)
    elif matched_profile.get("mix_en"):
        mix_cand = matched_profile["mix_en"] if is_en else matched_profile["mix_es"]
        if is_digital_req:
            mix_cand = re.sub(r"\b(?:analog|analógic[oa]s?|vintage)\b", "modern", mix_cand, flags=re.IGNORECASE)
        if "vocals" in exclusions:
            mix_cand = re.sub(r",?\s*(?:close|clear|rich|intimate|expressive|upfront|heartfelt|warm|natural|authentic|\s)*(?:lead\s+)?vocals?", "", mix_cand, flags=re.IGNORECASE)
            mix_cand = re.sub(r",?\s*voz\s+(?:principal\s+)?[^,]*", "", mix_cand, flags=re.IGNORECASE)
            mix_cand = re.sub(r",?\s*voces\s+[^,]*", "", mix_cand, flags=re.IGNORECASE)
        parts.append(mix_cand)
    else:
        if "vocals" in exclusions:
            parts.append("organic instrumentation, balanced studio mix" if is_en else "instrumentación orgánica, mezcla balanceada de estudio")
        else:
            parts.append("organic instrumentation, warm balanced studio mix, clear lead vocals" if is_en else "instrumentación orgánica, mezcla balanceada cálida de estudio, voz principal clara")

    if additional:
        parts.append(additional)

    # Limpieza, deduplicación por frase y ajuste estricto bajo MAX_STYLE_PROMPT_CHARS (<= 780)
    flat_tokens: List[str] = []
    for p in parts:
        for seg in re.split(r"\s*,\s*", str(p or "")):
            s = _clean_space(seg).strip(" ,.;:")
            if s:
                flat_tokens.append(s)
    deduped = _dedupe_preserve(flat_tokens)

    # Construir texto final respetando el techo compatible con UdioAPI
    selected: List[str] = []
    cur_len = 0
    for tok in deduped:
        add_len = len(tok) + (2 if selected else 0)
        if cur_len + add_len + 1 > MAX_STYLE_PROMPT_CHARS:
            break
        selected.append(tok)
        cur_len += add_len

    prompt_text = ", ".join(selected).rstrip(" ,;:") + "."

    return {
        "prompt": prompt_text,
        "char_count": len(prompt_text),
        "max_chars": 1000,
        "recommended_max_chars": MAX_STYLE_PROMPT_CHARS,
        "output_language": out_lang,
        "detected_bpm": bpm_val,
        "detected_era": eff_era,
        "detected_meter": eff_meter,
        "detected_key": eff_key,
        "exclusions_applied": sorted(exclusions),
        "variation": variation,
        "engine": ENGINE_ID,
        "engine_label": ENGINE_LABEL,
    }


def get_prompt_studio_presets() -> Dict[str, Any]:
    return {
        "engine": ENGINE_ID,
        "engine_label": ENGINE_LABEL,
        "lyrics_presets": LYRICS_PRESETS,
        "style_presets": STYLE_PRESETS,
        "limits": {
            "style_udio_max_chars": 1000,
            "style_recommended_max_chars": MAX_STYLE_PROMPT_CHARS,
            "lyrics_max_chars": 5000,
        },
    }
