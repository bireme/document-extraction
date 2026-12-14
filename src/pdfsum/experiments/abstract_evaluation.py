"""Asocia, clasifica y contabiliza resúmenes guardados y sus referencias."""

from __future__ import annotations

from collections import Counter, defaultdict
from itertools import groupby
from time import perf_counter

from ..abstract_consolidation import (
    STRATEGIES,
    Overlap,
    comparison_text,
    consolidate,
    document_order,
)
from .abstract_evaluation_inputs import Extraction, Original
from .visual_abstract_metrics import (
    T1,
    Metrics,
    classify,
    measure,
    measure_units,
    utf16,
)

METHODOLOGY = "multilingue-v2.1"
MATCH_MINIMUM = 0.50
MIN_CONTAINMENT = 24
DEFAULT_WEIGHTS = {"TP": 0, "FN": 1, "Sujeira": 2, "Cortado": 3, "FP": 5, "Tx_MM": 5}
_BAD_STATES = {"parcial", "fallido", "ausente", "ambiguo", "no_procesado"}
_PENDING_STATES = {
    "referencia_incompleta",
    "pendiente_auditoria",
    "inconcluso",
    "candidato_vacio",
}


def _assignment(scores: list[list[int]]) -> list[int]:
    """Maximiza el peso con el algoritmo húngaro y desempata por recorrido estable."""
    if not scores or not scores[0]:
        return [-1] * len(scores)
    rows, cols = len(scores), len(scores[0])
    # Cada referencia tiene a su disposición una columna ficticia de peso cero.
    width = cols + rows
    u, v = [0] * (rows + 1), [0] * (width + 1)
    owner, parent = [0] * (width + 1), [0] * (width + 1)
    for row in range(1, rows + 1):
        owner[0] = row
        column = 0
        distances = [float("inf")] * (width + 1)
        used = [False] * (width + 1)
        while True:
            used[column] = True
            active = owner[column]
            delta, next_column = float("inf"), 0
            for other in range(1, width + 1):
                if used[other]:
                    continue
                score = scores[active - 1][other - 1] if other <= cols else 0
                distance = -score - u[active] - v[other]
                if distance < distances[other]:
                    distances[other], parent[other] = distance, column
                if distances[other] < delta:
                    delta, next_column = distances[other], other
            for other in range(width + 1):
                if used[other]:
                    u[owner[other]] += delta
                    v[other] -= delta
                else:
                    distances[other] -= delta
            column = next_column
            if owner[column] == 0:
                break
        while column:
            previous = parent[column]
            owner[column] = owner[previous]
            column = previous
    chosen = [-1] * rows
    for column in range(1, cols + 1):
        row = owner[column] - 1
        if row >= 0 and scores[row][column - 1]:
            chosen[row] = column - 1
    return chosen


def _substantial_fragment(short: str, long: str) -> bool:
    if (
        len(short) >= len(long)
        or sum(char.isalnum() for char in short) < MIN_CONTAINMENT
    ):
        return False
    start = long.find(short)
    while start >= 0:
        end = start + len(short)
        if not (
            (start and long[start - 1].isalnum() and short[0].isalnum())
            or (end < len(long) and long[end].isalnum() and short[-1].isalnum())
        ):
            return True
        start = long.find(short, start + 1)
    return False


def _associations(
    references: list[Original], findings: list[Original]
) -> tuple[list[int], list[list[Metrics]], list[dict]]:
    ref_units = [utf16(item.value.text) for item in references]
    out_units = [utf16(item.value.text) for item in findings]
    ref_texts = [comparison_text(item.value.text) for item in references]
    out_texts = [comparison_text(item.value.text) for item in findings]
    metrics = [[measure_units(ref, out) for out in out_units] for ref in ref_units]
    scale = 1_000_000
    exact_bonus = (len(references) + 1) * (scale + 1)
    scores = []
    for i, row in enumerate(metrics):
        weights = []
        for j, result in enumerate(row):
            similarity = result.similaridad or 0
            eligible = (
                similarity >= MATCH_MINIMUM
                or _substantial_fragment(out_texts[j], ref_texts[i])
                or _substantial_fragment(ref_texts[i], out_texts[j])
            )
            weights.append(
                1 + round(similarity * scale) + exact_bonus * (similarity == 1)
                if eligible
                else 0
            )
        scores.append(weights)
    chosen = _assignment(scores)
    total = sum(scores[i][j] for i, j in enumerate(chosen) if j >= 0)
    ambiguous = []
    for i, j in enumerate(chosen):
        if j < 0:
            continue
        original = scores[i][j]
        scores[i][j] = 0
        alternate = _assignment(scores)
        alternate_total = sum(scores[k][l] for k, l in enumerate(alternate) if l >= 0)
        scores[i][j] = original
        if alternate_total == total:
            ambiguous.append(
                {
                    "referencia": references[i].value.id,
                    "candidato": findings[j].value.id,
                    "asignacion_alternativa": [
                        [references[k].value.id, findings[l].value.id]
                        for k, l in enumerate(alternate)
                        if l >= 0
                    ],
                }
            )
    return chosen, metrics, ambiguous


def serialize_items(items: list[Original]) -> list[dict]:
    return [
        {
            "id": item.value.id,
            "idioma": item.value.lang,
            "paginas_fisicas": list(item.value.pages),
            "original": item.data,
        }
        for item in items
    ]


def _missing_output(
    context: dict,
    comparisons: list[Original],
    decision: dict | None,
    diagnostic: dict | None = None,
    *,
    empty: bool = False,
) -> tuple[str | None, str]:
    """Determina el estado de una salida sin referencia asociada."""
    if decision is not None:
        outcome = decision["decision"]
        return ("FP" if outcome == "FP_confirmado" else None), outcome
    if empty:
        return None, "candidato_vacio"
    if diagnostic is not None:
        return None, diagnostic["tipo"]
    if context.get("auditoria") != "completa" or any(
        item.data["validacion"] != "confirmada" for item in comparisons
    ):
        return None, "referencia_incompleta"
    if not comparisons:
        return "FP", "FP_confirmado"
    return None, "pendiente_auditoria"


def _result(
    ref_ids: list[str],
    output_ids: list[str],
    ref_lang: str | None,
    out_lang: str | None,
    metrics: Metrics,
    label: str | None,
    status: str,
    weights: dict,
    **extra,
) -> dict:
    label = label or None
    definite = label is not None and status in ("confirmada", "FP_confirmado")
    observed = weights[label] if label is not None else None
    inconclusive = not definite and (observed is not None or status in _PENDING_STATES)
    minimum = observed if definite else 0
    return {
        "referencias": ref_ids,
        "candidatos": output_ids,
        "idioma_referencia": ref_lang,
        "idioma_entregado": out_lang,
        "metricas": metrics._asdict(),
        "clasificacion": label,
        "estado_clasificacion": status,
        "clasificacion_definitiva": definite,
        "penalidad": observed,
        "inconcluso": inconclusive,
        "penalidad_minima_conocida": minimum,
        "limite_superior_penalidad": max(weights.values()) if inconclusive else minimum,
        **extra,
    }


def _raw_diagnostic(
    j: int,
    findings: list[Original],
    chosen: list[int],
    references: list[Original],
    keys: list[str],
    ref_keys: list[str],
) -> dict | None:
    key = keys[j]
    if not key:
        return None
    duplicates = [
        k
        for k, other in enumerate(keys)
        if other == key and k != j and (k in chosen or k < j)
    ]
    if duplicates:
        return {
            "tipo": "duplicado",
            "candidatos_relacionados": [findings[k].value.id for k in duplicates],
        }
    containers = [
        i for i, other in enumerate(ref_keys) if _substantial_fragment(key, other)
    ]
    other_findings = [
        k for k in chosen if k >= 0 and _substantial_fragment(key, keys[k])
    ]
    if containers or other_findings:
        return {
            "tipo": "fragmento",
            "referencias_relacionadas": [references[i].value.id for i in containers],
            "candidatos_relacionados": [findings[k].value.id for k in other_findings],
        }
    return None


def raw_evaluation(
    context: dict,
    references: list[Original],
    findings: list[Original],
    weights: dict,
    audit,
) -> dict:
    chosen, metrics, ambiguous = _associations(references, findings)
    rows, lang_errors = [], []
    keys = [comparison_text(item.value.text) for item in findings]
    ref_keys = [comparison_text(item.value.text) for item in references]
    for i, ref in enumerate(references):
        value, j = ref.value, chosen[i]
        status = ref.data["validacion"]
        if j < 0:
            rows.append(
                _result(
                    [value.id],
                    [],
                    value.lang,
                    None,
                    measure(value.text, ""),
                    "FN",
                    status,
                    weights,
                )
            )
            continue
        out = findings[j].value
        if out.lang != value.lang:
            lang_errors.append(
                {
                    "candidato": out.id,
                    "referencia": value.id,
                    "entregado": out.lang,
                    "esperado": value.lang,
                }
            )
        rows.append(
            _result(
                [value.id],
                [out.id],
                value.lang,
                out.lang,
                metrics[i][j],
                classify(metrics[i][j]),
                status,
                weights,
                diagnostico=(
                    {"tipo": "fragmento", "referencias_relacionadas": [value.id]}
                    if _substantial_fragment(keys[j], ref_keys[i])
                    else None
                ),
            )
        )
    for j, finding in enumerate(findings):
        if j in chosen:
            continue
        value = finding.value
        diagnostic = _raw_diagnostic(j, findings, chosen, references, keys, ref_keys)
        comparison = measure("", value.text)
        decision = (
            audit("bruta", value.id) if comparison.similaridad is not None else None
        )
        label, status = _missing_output(
            context,
            references,
            decision,
            diagnostic,
            empty=comparison.similaridad is None,
        )
        rows.append(
            _result(
                [],
                [value.id],
                None,
                value.lang,
                comparison,
                label,
                status,
                weights,
                diagnostico=diagnostic,
                auditoria_manual=decision,
            )
        )
    return {"filas": rows, "errores_idioma": lang_errors, "ambiguedades": ambiguous}


def _reference_by_language(references: list[Original]) -> dict[str, dict]:
    grouped = defaultdict(list)
    states = {item.value.id: item.data["validacion"] for item in references}
    for item in references:
        grouped[item.value.lang].append(item.value)
    result = {}
    for lang, group in grouped.items():
        ordered, order = document_order(group)
        validation = max(
            (states[item.id] for item in ordered),
            key=("confirmada", "provisional", "sin_auditar").index,
        )
        result[lang] = {
            "ids": [item.id for item in ordered],
            "orden": order,
            "validacion": validation,
            "texto": "\n\n".join(item.text for item in ordered),
        }
    return result


def consolidate_document(extraction: Extraction, limits: Overlap) -> dict:
    result = {}
    for strategy in STRATEGIES:
        started = perf_counter()
        output = consolidate(
            [item.value for item in extraction.items], strategy, limits
        )
        result[strategy] = {"salidas": output, "segundos": perf_counter() - started}
    return result


def _language_diagnostic(
    lang: str, text: str, reference: dict, originals: list[Original]
) -> dict | None:
    if not reference.keys() - {lang}:
        return None
    targets = [(other, ref["texto"], ref["ids"]) for other, ref in reference.items()]
    targets.extend(
        (ref.value.lang, ref.value.text, [ref.value.id])
        for ref in originals
        if len(reference[ref.value.lang]["ids"]) > 1
    )
    units = utf16(text)
    matches = [
        (score, other, ids)
        for other, target, ids in targets
        if (score := measure_units(utf16(target), units).similaridad) is not None
        and score >= T1
    ]
    best = max((score for score, _, _ in matches), default=None)
    strongest = [(other, ids) for score, other, ids in matches if score == best]
    options = list(dict.fromkeys(other for other, _ in strongest))
    if not options or lang in options:
        return None
    return {
        "entregado": lang,
        "idiomas_posibles": options,
        "similaridad": best,
        "referencias": list(dict.fromkeys(key for _, ids in strongest for key in ids)),
        "ambiguo": len(options) > 1,
    }


def _consolidated(
    context: dict,
    references: list[Original],
    reference: dict,
    consolidation: dict,
    weights: dict,
    strategy: str,
    audit,
) -> dict:
    output = consolidation["salidas"]
    rows = []
    lang_errors = []
    for lang in dict.fromkeys([*reference, *output]):
        ref, out = reference.get(lang, {}), output.get(lang, {})
        text = out.get("texto", "")
        metrics = measure(ref.get("texto", ""), text)
        decision = (
            audit(strategy, lang)
            if out and not ref and metrics.similaridad is not None
            else None
        )
        if not ref:
            label, status = _missing_output(
                context, references, decision, empty=metrics.similaridad is None
            )
        else:
            label, status = classify(metrics), ref["validacion"]
        if out:
            diagnostic = _language_diagnostic(lang, text, reference, references)
            if diagnostic is not None:
                lang_errors.append({**diagnostic, "candidatos": out["candidatos"]})
        rows.append(
            _result(
                ref.get("ids", []),
                out.get("candidatos", []),
                lang if ref else None,
                lang if out else None,
                metrics,
                label,
                status,
                weights,
                idioma=lang,
                auditoria_manual=decision,
            )
        )
    return {**consolidation, "filas": rows, "errores_idioma": lang_errors}


def _transitions(levels: dict) -> list[dict]:
    before, after = (levels[strategy]["filas"] for strategy in STRATEGIES)
    transitions = []
    for a, b in zip(before, after):
        old, new = a["penalidad"], b["penalidad"]
        delta = new - old if old is not None and new is not None else None
        first, second = a["clasificacion"], b["clasificacion"]
        critical = second in ("Tx_MM", "FP") and second != first
        provisional = a["inconcluso"] or b["inconcluso"]
        if delta is None or provisional:
            change = "indeterminada"
        elif delta == 0:
            change = "se_mantiene"
        else:
            change = "mejora" if delta < 0 else "empeora"
        transitions.append(
            {
                "idioma": a["idioma"],
                "clasificacion_anterior": first,
                "clasificacion_posterior": second,
                "estado_anterior": a["estado_clasificacion"],
                "estado_posterior": b["estado_clasificacion"],
                "penalidad_anterior": old,
                "penalidad_posterior": new,
                "variacion_penalidad": delta,
                "cambio": change,
                "comparacion_provisional": provisional,
                "introduce_error_grave": critical,
            }
        )
    return transitions


def evaluate_document(
    context: dict,
    references: list[Original],
    extraction: Extraction,
    weights: dict,
    limits: Overlap,
    audit,
) -> dict:
    levels = {
        "bruta": raw_evaluation(context, references, extraction.items, weights, audit)
    }
    reference = _reference_by_language(references)
    for strategy, value in consolidate_document(extraction, limits).items():
        levels[strategy] = _consolidated(
            context, references, reference, value, weights, strategy, audit
        )
    for level in levels.values():
        level.update(_penalty_summary(level["filas"]))
    return {
        "estado_operativo": extraction.state,
        "fallos_operativos": extraction.failures,
        "diagnostico_original": extraction.metadata,
        "segundos_originales": extraction.seconds,
        "candidatos_originales": serialize_items(extraction.items),
        "referencia_por_idioma": reference,
        "niveles": levels,
        "transiciones": _transitions(levels),
    }


def _divide(num: int, den: int) -> dict:
    return {"numerador": num, "denominador": den, "valor": num / den if den else None}


def _penalty_summary(rows: list[dict]) -> dict:
    inconclusive = sum(row["inconcluso"] for row in rows)
    minimum = sum(row["penalidad_minima_conocida"] for row in rows)
    return {
        "penalidad": sum(row["penalidad"] or 0 for row in rows),
        "penalidad_definitiva": minimum,
        "casos_inconclusos": inconclusive,
        "penalidad_minima_conocida": minimum,
        "limite_superior_penalidad": sum(
            row["limite_superior_penalidad"] for row in rows
        ),
        "comparacion_provisional": inconclusive > 0,
    }


def _quality(
    rows: list[dict], language: str | None = None, *, consolidated: bool = False
) -> dict:
    precision = [
        row
        for row in rows
        if row["candidatos"]
        and (language is None or row["idioma_entregado"] == language)
    ]
    recall = [
        row
        for row in rows
        if row["referencias"]
        and (language is None or row["idioma_referencia"] == language)
    ]
    members = [
        row
        for row in rows
        if language is None
        or (row["idioma_referencia"] or row["idioma_entregado"]) == language
    ]
    categories = Counter(row["clasificacion"] for row in members)
    definitive = Counter(
        row["clasificacion"] for row in members if row["clasificacion_definitiva"]
    )
    statuses = Counter(row["estado_clasificacion"] for row in members)
    diagnostics = Counter(
        row["diagnostico"]["tipo"] for row in members if row.get("diagnostico")
    )
    return {
        "referencias": len(recall),
        "referencias_originales": sum(len(row["referencias"]) for row in recall),
        "salidas": len(precision),
        "clasificaciones": {label: categories[label] for label in DEFAULT_WEIGHTS},
        "clasificaciones_definitivas": {
            label: definitive[label] for label in DEFAULT_WEIGHTS
        },
        "estados": dict(statuses),
        "fp_confirmados": statuses["FP_confirmado"],
        "referencias_incompletas_sin_clasificar": statuses["referencia_incompleta"],
        "diagnosticos_brutos": dict(diagnostics),
        "sin_clasificacion_definitiva": sum(
            not row["clasificacion_definitiva"] for row in members
        ),
        "pendientes_sin_clasificacion": sum(
            statuses[label] for label in _PENDING_STATES
        ),
        "precision": _divide(
            sum(row["clasificacion"] == "TP" for row in precision), len(precision)
        ),
        "recall": _divide(
            sum(row["clasificacion"] == "TP" for row in recall), len(recall)
        ),
        **_penalty_summary(members),
        "unidad_salida": "resumen_consolidado"
        if consolidated
        else "candidato_original",
    }


def summarize(documents: dict[str, dict]) -> dict:
    levels = {}
    for name in ("bruta", *STRATEGIES):
        records = [doc["niveles"][name] for doc in documents.values()]
        rows = [row for record in records for row in record["filas"]]
        langs = sorted(
            {
                lang
                for row in rows
                for lang in (row["idioma_referencia"], row["idioma_entregado"])
                if lang is not None
            }
        )
        diagnostic = Counter(
            event["tipo"]
            for record in records
            for out in record.get("salidas", {}).values()
            for event in out["decisiones"]
        )
        by_lang = {
            lang: _quality(rows, lang, consolidated=name != "bruta") for lang in langs
        }
        for lang, report in by_lang.items():
            report["errores_idioma_entregado"] = sum(
                error["entregado"] == lang
                for record in records
                for error in record["errores_idioma"]
            )
        levels[name] = {
            **_quality(rows, consolidated=name != "bruta"),
            "idiomas": by_lang,
            "decisiones_consolidacion": dict(diagnostic),
            "errores_idioma": sum(len(record["errores_idioma"]) for record in records),
            "ambiguedades": sum(
                len(record.get("ambiguedades", [])) for record in records
            ),
            "segundos_consolidacion": sum(record["segundos"] for record in records)
            if name != "bruta"
            else None,
        }
    times = [
        doc["segundos_originales"]
        for doc in documents.values()
        if doc["segundos_originales"] is not None
    ]
    transitions = [
        {"documento": key, **row}
        for key, doc in documents.items()
        for row in doc["transiciones"]
    ]
    return {
        "documentos": len(documents),
        "candidatos_originales": levels["bruta"]["salidas"],
        "referencias_originales": levels["bruta"]["referencias"],
        "operacion": dict(
            Counter(doc["estado_operativo"] for doc in documents.values())
        ),
        "documentos_afectados": sum(
            doc["estado_operativo"] in _BAD_STATES or bool(doc["fallos_operativos"])
            for doc in documents.values()
        ),
        "fallos_operativos": sum(
            len(doc["fallos_operativos"]) for doc in documents.values()
        ),
        "tiempo_original": {
            "documentos_con_tiempo": len(times),
            "segundos": sum(times) if times else None,
        },
        "niveles": levels,
        "transiciones": dict(Counter(row["cambio"] for row in transitions)),
        "transiciones_clasificacion": [
            {"anterior": first, "posterior": second, "total": len(list(group))}
            for (first, second), group in groupby(
                sorted(
                    (
                        row["clasificacion_anterior"] or "",
                        row["clasificacion_posterior"] or "",
                    )
                    for row in transitions
                )
            )
        ],
        "transiciones_graves": [
            row for row in transitions if row["introduce_error_grave"]
        ],
    }
