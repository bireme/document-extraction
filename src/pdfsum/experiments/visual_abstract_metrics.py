"""Métricas del Office Script para los textos de la evaluación experimental."""

from typing import NamedTuple

_JS_WHITESPACE = (
    "\t\n\v\f\r \u00a0\u1680\u2000\u2001\u2002\u2003\u2004\u2005"
    "\u2006\u2007\u2008\u2009\u200a\u2028\u2029\u202f\u205f\u3000\ufeff"
)
T1 = 0.90
T2 = 0.05


class Metrics(NamedTuple):
    """Métricas en proporciones, con ausencia representada por None."""

    similaridad: float | None
    exceso_metadado: float | None
    exceso_extraido: float | None


def utf16(text: str) -> tuple[int, ...]:
    """Recorta los extremos como JavaScript y devuelve las unidades UTF-16."""
    data = text.strip(_JS_WHITESPACE).encode("utf-16-le", errors="surrogatepass")
    return tuple(low | high << 8 for low, high in zip(data[::2], data[1::2]))


def measure_units(reference: tuple[int, ...], extracted: tuple[int, ...]) -> Metrics:
    """Calcula Levenshtein y LCS con vectores de bits por fila."""
    ref_size, out_size = len(reference), len(extracted)
    if not ref_size:
        return Metrics(0.0, None, 1.0) if out_size else Metrics(None, None, None)
    if not out_size:
        return Metrics(0.0, 1.0, None)
    if reference == extracted:
        return Metrics(1.0, 0.0, 0.0)

    short, long = (
        (reference, extracted) if ref_size <= out_size else (extracted, reference)
    )
    masks: dict[int, int] = {}
    for index, unit in enumerate(short):
        masks[unit] = masks.get(unit, 0) | (1 << index)

    # Myers representa las diferencias verticales de Levenshtein con dos vectores.
    last = 1 << (len(short) - 1)
    mask = (last << 1) - 1
    positive, negative = mask, 0
    distance = len(short)
    lcs_row = 0
    for unit in long:
        equal = masks.get(unit, 0)
        vertical = equal | negative
        horizontal = (((equal & positive) + positive) ^ positive) | equal
        plus = negative | ~(horizontal | positive)
        minus = positive & horizontal
        distance += bool(plus & last) - bool(minus & last)
        plus = (plus << 1) | 1
        minus <<= 1
        positive = (minus | ~(vertical | plus)) & mask
        negative = plus & vertical

        # Los bits de la fila LCS marcan dónde aumenta la longitud.
        matches = equal | lcs_row
        lcs_row = matches & ~(matches - ((lcs_row << 1) | 1))

    lcs = lcs_row.bit_count()
    return Metrics(
        1 - distance / max(ref_size, out_size),
        (ref_size - lcs) / ref_size,
        (out_size - lcs) / out_size,
    )


def measure(reference: str, extracted: str) -> Metrics:
    """Compara textos completos con la única normalización del Office Script."""
    return measure_units(utf16(reference), utf16(extracted))


def classify(metrics: Metrics) -> str:
    """Aplica en orden los casos vacíos y los umbrales estrictos del Excel."""
    similarity, missing, extra = metrics
    if similarity is None:
        return ""
    if missing is None:
        return "FP"
    if extra is None:
        return "FN"
    if similarity < T1:
        if missing < T2 and extra > T2:
            return "Sujeira"
        if missing > T2 and extra < T2:
            return "Cortado"
        if missing > T2 and extra > T2:
            return "Tx_MM"
    return "TP"
