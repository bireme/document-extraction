"""Selección determinista de páginas candidatas a resúmenes de origen."""

from __future__ import annotations

import re
from collections.abc import Sequence
from dataclasses import dataclass
from typing import Literal
from unicodedata import combining, normalize

from .abstracts import _HEADERS, suspicious_candidate

SelectionReason = Literal[
    "pagina_inicial", "pagina_final", "encabezado", "continuacion"
]


@dataclass(frozen=True)
class AbstractHeader:
    """Encabezado tal como aparece en la página y su idioma asociado."""

    text: str
    lang: str


@dataclass(frozen=True)
class AbstractPageCandidate:
    """Número de página desde 1, motivos e indicios lingüísticos."""

    page: int
    reasons: tuple[SelectionReason, ...]
    headers: tuple[AbstractHeader, ...] = ()


def _without_accents(text: str) -> str:
    return "".join(char for char in normalize("NFD", text) if not combining(char))


_HEADER_LANG = {_without_accents(header): lang for header, lang in _HEADERS}
_HEADER = r"(" + "|".join(map(re.escape, _HEADER_LANG)) + r")\b"
_SEPARATOR = r"[:–—]|-(?=\s|$)"
_LINE_HEADER_RE = re.compile(
    rf"^{_HEADER}(?:$|\s*(?:{_SEPARATOR}|\.(?=\s|$)))", re.IGNORECASE
)
_JOINED_LINE_HEADER_RE = re.compile(rf"^{_HEADER}\s+([^\W\d_].*)", re.IGNORECASE)
_STRUCTURED_START_RE = re.compile(
    r"(?:objetivos?|objectives?|introducao|introduccion|introduction|"
    r"metodologia|methodology|metodos?|methods?|antecedentes|background)\s*:",
    re.IGNORECASE,
)
_INLINE_HEADER_RE = re.compile(rf"(?<=\s){_HEADER}\s*(?:{_SEPARATOR})", re.IGNORECASE)


def abstract_header_language(header: str) -> str | None:
    """Busca el idioma de un encabezado aislado, incluso con separador final."""
    key = _without_accents(header).strip().rstrip(":–—-.").rstrip().upper()
    return _HEADER_LANG.get(key)


def _line_matches(line: str) -> list[re.Match[str]]:
    matches = []
    if direct := _LINE_HEADER_RE.match(line):
        matches.append(direct)
    elif joined := _JOINED_LINE_HEADER_RE.match(line):
        header, following = joined.groups()
        # Una mayúscula inicial ayuda a distinguir el comienzo de una oración.
        if (header.isupper() and following[0].isupper()) or (
            _STRUCTURED_START_RE.match(following)
        ):
            matches.append(joined)
    for match in _INLINE_HEADER_RE.finditer(line):
        # Una cita puede contener un título con dos puntos y datos de la revista.
        if not suspicious_candidate(line[match.start() :]):
            matches.append(match)
    return matches


def _find_headers(text: str) -> tuple[AbstractHeader, ...]:
    headers = []
    for original in text.splitlines():
        unaccented = _without_accents(original)
        line = unaccented.strip()
        matches = _line_matches(line)
        if not matches:
            continue
        if unaccented == original:
            offsets = range(len(original) + 1)
        else:
            # Traduce las posiciones a la línea original, conservando los acentos.
            offsets = [
                index
                for index, char in enumerate(original)
                for _ in _without_accents(char)
            ]
            offsets.append(len(original))
        offset = len(unaccented) - len(unaccented.lstrip())
        for match in matches:
            start, end = match.span(1)
            headers.append(
                AbstractHeader(
                    original[offsets[start + offset] : offsets[end + offset]],
                    _HEADER_LANG[match[1].upper()],
                )
            )
    return tuple(headers)


def select_abstract_pages(
    page_texts: Sequence[str | None],
    *,
    initial_pages: int = 3,
    include_continuations: bool = True,
    adaptive: bool = False,
) -> list[AbstractPageCandidate]:
    """Selecciona páginas en orden documental usando el texto ya disponible.

    Cada posición representa una página del PDF, desde la primera. Conserva
    las posiciones sin texto con None o una cadena vacía. Con initial_pages=0
    se selecciona solo por encabezado y, si está habilitada, continuación.
    En modo adaptativo se priorizan los encabezados y sus continuaciones.
    Si no hay encabezados, initial_pages indica cuántas páginas tomar de
    cada extremo del documento.
    """
    if type(initial_pages) is not int or initial_pages < 0:
        raise ValueError("initial_pages debe ser un entero no negativo")
    if type(include_continuations) is not bool:
        raise ValueError("include_continuations debe ser un booleano")

    if type(adaptive) is not bool:
        raise ValueError("adaptive debe ser un booleano")

    candidates: list[AbstractPageCandidate] = []
    previous_has_header = False
    for page, text in enumerate(page_texts, start=1):
        headers = _find_headers(text) if text is not None else ()
        reasons: list[SelectionReason] = []
        if not adaptive and page <= initial_pages:
            reasons.append("pagina_inicial")
        if headers:
            reasons.append("encabezado")
        if include_continuations and previous_has_header:
            reasons.append("continuacion")
        if reasons:
            candidates.append(AbstractPageCandidate(page, tuple(reasons), headers))
        previous_has_header = bool(headers)

    if adaptive and not candidates:
        page_count = len(page_texts)
        first_pages = range(1, min(initial_pages, page_count) + 1)
        last_pages = range(max(1, page_count - initial_pages + 1), page_count + 1)
        for page in sorted(set(first_pages).union(last_pages)):
            reasons = []
            if page in first_pages:
                reasons.append("pagina_inicial")
            if page in last_pages:
                reasons.append("pagina_final")
            candidates.append(AbstractPageCandidate(page, tuple(reasons)))

    return candidates
