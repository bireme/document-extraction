"""Selección determinista de páginas candidatas a resúmenes de origen."""

from __future__ import annotations

import re
from collections.abc import Sequence
from dataclasses import dataclass
from typing import Literal
from unicodedata import combining, normalize

from .abstracts import _HEADERS, suspicious_candidate

SelectionReason = Literal["pagina_inicial", "encabezado", "continuacion"]


@dataclass(frozen=True)
class AbstractPageCandidate:
    """Número de página desde 1 y motivos de selección."""

    page: int
    reasons: tuple[SelectionReason, ...]


def _without_accents(text: str) -> str:
    return "".join(char for char in normalize("NFD", text) if not combining(char))


_HEADER = (
    r"(?:" + "|".join(re.escape(_without_accents(h)) for h, _ in _HEADERS) + r")\b"
)
_SEPARATOR = r"[:–—]|-(?=\s|$)"
_LINE_HEADER_RE = re.compile(
    rf"^{_HEADER}(?:$|\s*(?:{_SEPARATOR}|\.(?=\s|$)))", re.IGNORECASE
)
_JOINED_LINE_HEADER_RE = re.compile(rf"^({_HEADER})\s+([^\W\d_].*)", re.IGNORECASE)
_STRUCTURED_START_RE = re.compile(
    r"(?:objetivos?|objectives?|introducao|introduccion|introduction|"
    r"metodologia|methodology|metodos?|methods?|antecedentes|background)\s*:",
    re.IGNORECASE,
)
_INLINE_HEADER_RE = re.compile(rf"(?<=\s){_HEADER}\s*(?:{_SEPARATOR})", re.IGNORECASE)


def _has_header(text: str) -> bool:
    for line in _without_accents(text).splitlines():
        line = line.strip()
        if _LINE_HEADER_RE.match(line):
            return True
        joined = _JOINED_LINE_HEADER_RE.match(line)
        if joined:
            header, following = joined.groups()
            # Una mayúscula inicial ayuda a distinguir el comienzo de una oración.
            if (header.isupper() and following[0].isupper()) or (
                _STRUCTURED_START_RE.match(following)
            ):
                return True
        for match in _INLINE_HEADER_RE.finditer(line):
            # Una cita puede contener un título con dos puntos y datos de la revista.
            if not suspicious_candidate(line[match.start() :]):
                return True
    return False


def select_abstract_pages(
    page_texts: Sequence[str | None],
    *,
    initial_pages: int = 3,
    include_continuations: bool = True,
) -> list[AbstractPageCandidate]:
    """Selecciona páginas en orden documental usando el texto ya disponible.

    Cada posición representa una página del PDF, desde la primera. Conserva
    las posiciones sin texto con None o una cadena vacía. Con initial_pages=0
    se selecciona solo por encabezado y, si está habilitada, continuación.
    """
    if type(initial_pages) is not int or initial_pages < 0:
        raise ValueError("initial_pages debe ser un entero no negativo")
    if type(include_continuations) is not bool:
        raise ValueError("include_continuations debe ser un booleano")

    candidates: list[AbstractPageCandidate] = []
    previous_has_header = False
    for page, text in enumerate(page_texts, start=1):
        has_header = text is not None and _has_header(text)
        reasons: list[SelectionReason] = []
        if page <= initial_pages:
            reasons.append("pagina_inicial")
        if has_header:
            reasons.append("encabezado")
        if include_continuations and previous_has_header:
            reasons.append("continuacion")
        if reasons:
            candidates.append(AbstractPageCandidate(page, tuple(reasons)))
        previous_has_header = has_header
    return candidates
