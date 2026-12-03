"""Identificación local del idioma de cada resumen visual."""

from __future__ import annotations

import re
from collections.abc import Iterable
from dataclasses import dataclass
from typing import Literal
from unicodedata import normalize

from .abstract_page_selection import abstract_header_language
from .classify import _STOP

LanguageMethod = Literal[
    "lexico",
    "lexico_encabezado",
    "lexico_encabezado_pagina",
    "lexico_encabezado_vlm",
    "indeterminado",
]
LANGUAGE_METHOD_VERSION = 2

_LANG_ALIASES = {
    "por": "pt",
    "spa": "es",
    "eng": "en",
    "fra": "fr",
    "fre": "fr",
    "ita": "it",
    "deu": "de",
    "ger": "de",
}
_SUPPORTED_LANGS = frozenset(_LANG_ALIASES.values())


@dataclass(frozen=True)
class LanguageEvidence:
    """Indicios léxicos y de encabezado disponibles para la decisión."""

    lexical_scores: dict[str, int]
    margin: int
    recognized_word_ratio: float
    header_language: str | None
    page_languages: list[str]


@dataclass(frozen=True)
class LanguageIdentification:
    """Idioma final, método y evidencia de un resumen."""

    lang: str
    method: LanguageMethod
    evidence: LanguageEvidence


_WORDS = {
    **_STOP,
    "de": frozenset(
        [
            "der",
            "die",
            "das",
            "den",
            "dem",
            "des",
            "ein",
            "eine",
            "einer",
            "einem",
            "einen",
            "eines",
            "und",
            "oder",
            "ist",
            "sind",
            "war",
            "waren",
            "wird",
            "wurden",
            "werden",
            "sich",
            "nicht",
            "mit",
            "auf",
            "aus",
            "für",
            "von",
            "durch",
            "bei",
            "nach",
            "über",
            "zwischen",
            "zum",
            "zur",
            "im",
            "dass",
            "diese",
            "dieser",
            "dabei",
            "sowie",
            "auch",
            "noch",
            "unter",
            "beim",
            "untersucht",
            "ergebnisse",
            "studie",
        ]
    ),
}


def normalize_visual_language(declared_lang: str | None) -> str:
    """Normaliza el código del VLM para compararlo con los idiomas admitidos."""
    code = (declared_lang or "").strip().lower()
    code = _LANG_ALIASES.get(code, code)
    return code if code in _SUPPORTED_LANGS else "und"


def identify_abstract_language(
    text: str,
    *,
    header: str = "",
    page_languages: Iterable[str] = (),
    declared_lang: str | None = None,
) -> tuple[str, LanguageMethod]:
    """Devuelve el idioma y el método de identificación."""
    result = analyze_abstract_language(
        text, header=header, page_languages=page_languages, declared_lang=declared_lang
    )
    return result.lang, result.method


def analyze_abstract_language(
    text: str,
    *,
    header: str = "",
    page_languages: Iterable[str] = (),
    declared_lang: str | None = None,
) -> LanguageIdentification:
    """Devuelve la decisión y los indicios, incluso si el idioma queda en und."""
    tokens = re.findall(r"[^\W\d_]+", normalize("NFC", text).lower())
    words = set(tokens)
    scores = {lang: len(words & markers) for lang, markers in _WORDS.items()}
    ranked = sorted(((hits, lang) for lang, hits in scores.items()), reverse=True)
    hits, lang = ranked[0]
    margin = hits - ranked[1][0]
    occurrences = sum(word in _WORDS[lang] for word in tokens)
    header_lang = abstract_header_language(header)
    page_langs = sorted(set(page_languages))
    page_header_matches = header_lang is None and page_langs == [lang]
    evidence = LanguageEvidence(
        scores,
        margin,
        occurrences / len(tokens) if tokens else 0.0,
        header_lang,
        page_langs,
    )
    if hits >= 2 and occurrences * 10 >= len(tokens) and margin >= 1:
        if hits >= 3 and margin >= 2:
            return LanguageIdentification(lang, "lexico", evidence)
        if header_lang == lang:
            return LanguageIdentification(lang, "lexico_encabezado", evidence)
        if page_header_matches:
            return LanguageIdentification(lang, "lexico_encabezado_pagina", evidence)
    if (
        hits >= 3
        and margin >= 2
        and occurrences * 20 >= len(tokens)
        and normalize_visual_language(declared_lang) == lang
        and (header_lang == lang or page_header_matches)
    ):
        return LanguageIdentification(lang, "lexico_encabezado_vlm", evidence)
    return LanguageIdentification("und", "indeterminado", evidence)
