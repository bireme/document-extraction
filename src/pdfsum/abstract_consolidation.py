"""Consolida los candidatos guardados de un documento sin consultar la referencia."""

from __future__ import annotations

import re
import unicodedata
from collections import defaultdict
from collections.abc import Sequence
from dataclasses import dataclass
from itertools import pairwise

CONSOLIDATION_VERSION = 2
STRATEGIES = ("CONS-01", "CONS-02")
_WORD = re.compile(r"[^\W_]+")
_CONTINUOUS_SCRIPT = re.compile(
    r"[\u3041-\u3096\u30a1-\u30fa\u3400-\u4dbf\u4e00-\u9fff\uac00-\ud7a3"
    r"\U00020000-\U000323af]"
)


@dataclass(frozen=True)
class Overlap:
    """Límites mínimos de un solapamiento parcial."""

    min_words: int = 2
    min_alphanumeric: int = 12
    min_continuous_characters: int = 12

    def __post_init__(self):
        if any(
            type(value) is not int or value < 1
            for value in (
                self.min_words,
                self.min_alphanumeric,
                self.min_continuous_characters,
            )
        ):
            raise ValueError("Los mínimos de solapamiento deben ser enteros positivos")


@dataclass(frozen=True)
class Candidate:
    """Texto literal y procedencia física confirmada de un candidato."""

    id: str
    lang: str
    text: str
    pages: tuple[int, ...] = ()


DEFAULT_OVERLAP = Overlap()


def comparison_text(text: str) -> str:
    """Iguala espacios y formas canónicas de Unicode para buscar coincidencias."""
    return " ".join(unicodedata.normalize("NFC", text).split())


def document_order(items: Sequence[Candidate]) -> tuple[list[Candidate], str]:
    """Ordena por páginas si todo el grupo tiene rangos confirmados disjuntos."""
    if len(items) > 1 and all(item.pages for item in items):
        ordered = sorted(items, key=lambda item: min(item.pages))
        if all(max(a.pages) < min(b.pages) for a, b in pairwise(ordered)):
            return ordered, "paginas_fisicas"
    return list(items), "orden_original"


def _word_character(char: str) -> bool:
    return char.isalnum() or unicodedata.category(char) in {"Mn", "Mc", "Me", "Pc"}


def _boundary(text: str, offset: int, *, continuous: bool = True) -> bool:
    if offset in (0, len(text)):
        return True
    left, right = text[offset - 1], text[offset]
    if (
        continuous
        and _CONTINUOUS_SCRIPT.fullmatch(left)
        and _CONTINUOUS_SCRIPT.fullmatch(right)
    ):
        return True
    if _word_character(left) and _word_character(right):
        return False
    joiners = "'’\u002d\u2010\u2011"
    return not (
        (
            _word_character(left)
            and right in joiners
            and offset + 1 < len(text)
            and _word_character(text[offset + 1])
        )
        or (
            left in joiners
            and _word_character(right)
            and offset > 1
            and _word_character(text[offset - 2])
        )
    )


def _contains_fragment(text: str, fragment: str, limits: Overlap) -> bool:
    if not fragment or len(fragment) >= len(text):
        return False
    continuous = (
        len(_CONTINUOUS_SCRIPT.findall(fragment)) >= limits.min_continuous_characters
    )
    start = text.find(fragment)
    while start >= 0:
        end = start + len(fragment)
        if _boundary(text, start, continuous=continuous) and _boundary(
            text, end, continuous=continuous
        ):
            return True
        start = text.find(fragment, start + 1)
    return False


def _overlap(left: str, right: str, limits: Overlap) -> int:
    """Devuelve la longitud del mayor sufijo que coincide con un prefijo fiable."""
    # El separador de la búsqueda se representa con None para que nunca coincida.
    sequence = [*right, None, *left[-len(right) :]]
    lengths = [0] * len(sequence)
    for i in range(1, len(sequence)):
        size = lengths[i - 1]
        while size and sequence[size] != sequence[i]:
            size = lengths[size - 1]
        lengths[i] = size + (sequence[size] == sequence[i])
    size = lengths[-1]
    while size:
        shared = right[:size]
        if (
            _boundary(left, len(left) - size)
            and _boundary(right, size)
            and (
                (
                    len(_WORD.findall(shared)) >= limits.min_words
                    and sum(char.isalnum() for char in shared)
                    >= limits.min_alphanumeric
                )
                or len(_CONTINUOUS_SCRIPT.findall(shared))
                >= limits.min_continuous_characters
            )
        ):
            return size
        size = lengths[size - 1]
    return 0


def _literal_end(text: str, length: int) -> int | None:
    """Ubica en el original el final del prefijo normalizado."""
    for token in re.finditer(r"\S+", text):
        width = len(unicodedata.normalize("NFC", token.group()))
        if length <= width:
            if length == width:
                return token.end()
            return next(
                (
                    i
                    for i in range(token.end(), token.start(), -1)
                    if unicodedata.normalize("NFC", text[token.start() : i])
                    == unicodedata.normalize("NFC", token.group())[:length]
                ),
                None,
            )
        length -= width + 1
    return len(text)


def _union(items: list[Candidate], limits: Overlap) -> tuple[str, list[dict]]:
    keys = {item.id: comparison_text(item.text) for item in items}
    retained: list[Candidate] = []
    seen = {}
    events = []
    for item in items:
        key = keys[item.id]
        duplicate = seen.get(key)
        if duplicate is not None:
            events.append({"tipo": "duplicado", "id": item.id, "en": duplicate})
            continue
        seen[key] = item.id
        container = next(
            (
                other
                for other in items
                if _contains_fragment(keys[other.id], key, limits)
            ),
            None,
        )
        if container is not None:
            events.append(
                {"tipo": "fragmento_contenido", "id": item.id, "en": container.id}
            )
            continue
        retained.append(item)

    text = retained[0].text
    previous = [retained[0].id]
    for item in retained[1:]:
        current = comparison_text(text)
        key = keys[item.id]
        if key and (key == current or _contains_fragment(current, key, limits)):
            events.append(
                {"tipo": "fragmento_contenido", "id": item.id, "en": list(previous)}
            )
            continue
        size = _overlap(current, key, limits)
        event = {"id": item.id, "despues_de": list(previous)}
        end = _literal_end(item.text, size) if size else None
        if end is not None:
            events.append(
                {
                    **event,
                    "tipo": "solapamiento",
                    "texto_retirado": item.text[:end],
                    "longitud_normalizada": size,
                }
            )
            text += item.text[end:]
        else:
            events.append({**event, "tipo": "concatenacion"})
            text += "\n\n" + item.text
        previous.append(item.id)
    return text, events


def consolidate(
    candidates: Sequence[Candidate], strategy: str, limits: Overlap = DEFAULT_OVERLAP
) -> dict[str, dict]:
    """Devuelve un texto por idioma, con IDs, orden y decisiones de la unión."""
    if strategy not in STRATEGIES:
        raise ValueError(f"Estrategia de consolidación desconocida {strategy}")
    if len({item.id for item in candidates}) != len(candidates):
        raise ValueError("Hay identificadores de candidatos repetidos")
    groups = defaultdict(list)
    for item in candidates:
        groups[item.lang].append(item)
    result = {}
    for lang, group in groups.items():
        if strategy == "CONS-01":
            ordered, order = group, "orden_original"
            text = ordered[0].text
            events = [
                {"tipo": "omitido_por_estrategia", "id": item.id}
                for item in ordered[1:]
            ]
        else:
            ordered, order = document_order(group)
            text, events = _union(ordered, limits)
        result[lang] = {
            "idioma": lang,
            "estrategia": strategy,
            "orden": order,
            "candidatos": [item.id for item in ordered],
            "paginas_por_candidato": {item.id: list(item.pages) for item in ordered},
            "decisiones": events,
            "texto": text,
        }
    return result
