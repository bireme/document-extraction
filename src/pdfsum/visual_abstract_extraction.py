"""Resultados y reglas internas de la extracción visual de resúmenes."""

from __future__ import annotations

import json
from collections.abc import Sequence
from dataclasses import dataclass, field
from enum import Enum

from .abstract_language import LanguageEvidence, LanguageMethod
from .abstract_page_selection import AbstractPageCandidate
from .contract import Abstract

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
class VisualAbstract:
    """Resumen original con páginas físicas y estado de cada extremo."""

    abstract: Abstract
    pages: tuple[int, ...]
    start_complete: bool
    end_complete: bool
    declared_lang: str | None = field(default=None, compare=False)
    language_method: LanguageMethod | None = field(default=None, compare=False)
    language_evidence: LanguageEvidence | None = field(default=None, compare=False)


class VisualFailureKind(str, Enum):
    RENDER = "renderizacion"
    COMMUNICATION = "comunicacion"
    INVALID_RESPONSE = "respuesta_invalida"


@dataclass(frozen=True)
class VisualFailure:
    """Fallo de una ventana, o del documento si no tiene páginas asociadas."""

    kind: VisualFailureKind
    pages: tuple[int, ...]
    message: str


@dataclass(frozen=True)
class VisualExtractionResult:
    """Hallazgos y fallos de una ejecución, incluso si solo una parte tuvo éxito."""

    abstracts: tuple[VisualAbstract, ...] = ()
    failures: tuple[VisualFailure, ...] = ()
    successful_groups: int = 0

    @property
    def partial(self) -> bool:
        return self.successful_groups > 0 and bool(self.failures)


class InvalidVisualResponse(ValueError):
    """La respuesta del modelo no cumple el formato de extracción."""


def group_pages(
    candidates: Sequence[int | AbstractPageCandidate], page_count: int, max_size: int
) -> list[tuple[int, ...]]:
    pages = [
        item.page if isinstance(item, AbstractPageCandidate) else item
        for item in candidates
    ]
    for page in pages:
        if type(page) is not int or not 1 <= page <= page_count:
            raise ValueError(f"Página física fuera de rango o inválida: {page!r}")

    groups: list[list[int]] = []
    for page in sorted(set(pages)):
        if not groups or len(groups[-1]) == max_size or page != groups[-1][-1] + 1:
            groups.append([])
        groups[-1].append(page)
    return [tuple(group) for group in groups]


def expand_pages(
    pages: tuple[int, ...],
    findings: tuple[VisualAbstract, ...],
    page_count: int,
    budget: int,
) -> tuple[int, ...]:
    if budget and pages[0] > 1 and any(not item.start_complete for item in findings):
        pages = (pages[0] - 1, *pages)
        budget -= 1
    if (
        budget
        and pages[-1] < page_count
        and any(not item.end_complete for item in findings)
    ):
        pages = (*pages, pages[-1] + 1)
    return pages


def parse_visual_response(
    raw: str, window: tuple[int, ...]
) -> tuple[VisualAbstract, ...]:
    try:
        payload = json.loads(raw)
    except (ValueError, TypeError, RecursionError) as exc:
        raise InvalidVisualResponse("El modelo no devolvió JSON válido") from exc
    if not isinstance(payload, dict) or not isinstance(payload.get("abstracts"), list):
        raise InvalidVisualResponse(
            "Se esperaba una colección de resúmenes en abstracts"
        )

    findings = []
    for index, item in enumerate(payload["abstracts"], start=1):
        if not isinstance(item, dict):
            raise InvalidVisualResponse(f"El resumen {index} debe ser un objeto")
        lang, text, pages = item.get("lang"), item.get("text"), item.get("pages")
        header = item.get("header")
        start, end = item.get("start_complete"), item.get("end_complete")
        if (
            not isinstance(lang, str)
            or not isinstance(text, str)
            or not text.strip()
            or "header" not in item
            or (header is not None and not isinstance(header, str))
            or type(start) is not bool
            or type(end) is not bool
        ):
            raise InvalidVisualResponse(
                f"Campos obligatorios inválidos en el resumen {index}"
            )
        if (
            not isinstance(pages, list)
            or not pages
            or any(type(page) is not int or page not in window for page in pages)
            or pages != sorted(set(pages))
        ):
            raise InvalidVisualResponse(
                f"Páginas de origen inválidas en el resumen {index}"
            )
        code = lang.strip().lower()
        code = _LANG_ALIASES.get(code, code)
        normalized_lang = code if code in _SUPPORTED_LANGS else "und"
        findings.append(
            VisualAbstract(
                Abstract(normalized_lang, header or "", text),
                tuple(pages),
                start,
                end,
                declared_lang=lang,
            )
        )
    return tuple(findings)


def _covers(other: VisualAbstract, fragment: VisualAbstract) -> bool:
    if fragment.start_complete and not other.start_complete:
        return False
    if fragment.end_complete and not other.end_complete:
        return False
    if other.pages == fragment.pages:
        return other.abstract == fragment.abstract
    if not set(fragment.pages) < set(other.pages):
        return False

    original, larger = fragment.abstract, other.abstract
    if original.lang != larger.lang or (
        original.header and original.header != larger.header
    ):
        return False
    if fragment.start_complete and fragment.end_complete:
        return False
    if fragment.start_complete:
        return other.pages[0] == fragment.pages[0] and larger.text.startswith(
            original.text
        )
    if fragment.end_complete:
        return other.pages[-1] == fragment.pages[-1] and larger.text.endswith(
            original.text
        )
    return original.text in larger.text


def deduplicate_visual_abstracts(
    findings: Sequence[VisualAbstract],
) -> tuple[VisualAbstract, ...]:
    unique: list[VisualAbstract] = []
    for item in findings:
        if item not in unique:
            unique.append(item)

    # Evalúa primero las lecturas más amplias para no conservar lecturas intermedias.
    preferred: list[int] = []
    for index in sorted(
        range(len(unique)),
        key=lambda i: (
            len(unique[i].pages),
            unique[i].start_complete + unique[i].end_complete,
        ),
        reverse=True,
    ):
        if sum(_covers(unique[i], unique[index]) for i in preferred) != 1:
            preferred.append(index)
    return tuple(
        unique[i] for i in sorted(preferred, key=lambda i: (unique[i].pages[0], i))
    )
