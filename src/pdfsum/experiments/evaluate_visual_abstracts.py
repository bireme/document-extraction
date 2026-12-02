"""Evalúa resúmenes visuales y la extracción anterior a partir de archivos guardados."""

from __future__ import annotations

import argparse
import csv
import json
import re
import sys
from collections import Counter
from contextlib import contextmanager
from decimal import ROUND_HALF_UP, Decimal, localcontext
from hashlib import sha256
from io import BytesIO, TextIOWrapper
from itertools import product
from math import ceil, isfinite
from pathlib import Path
from statistics import mean, median
from tempfile import NamedTemporaryFile
from unicodedata import normalize

from .visual_abstract_metrics import (
    T1,
    T2,
    Metrics,
    classify,
    measure,
    measure_units,
    utf16,
)

_LANGUAGES = ("pt", "en")
_SUCCESS = {"completado", "sin_resumenes", "sin_candidatas"}
_EVALUABLE = _SUCCESS | {"parcial"}
_STATES = _EVALUABLE | {"fallido", "ausente", "ambiguo"}
_PROCESSED = _EVALUABLE | {"fallido"}
_ID = re.compile(r"(?:mis-)?([0-9]+)")
_NUMBER = re.compile(r"(?:[0-9]+(?:[.,][0-9]+)?|[.,][0-9]+)\s*%?")
_MATCH_MINIMUM = 0.50
_EVALUATION_METHODOLOGY_VERSION = 2
_BASE_COLUMNS = {
    "referencia": "metadado",
    "texto": "extraido",
    "similaridad": "similaridade",
    "exceso_metadado": "excesso metadado",
    "exceso_extraido": "excesso extraido",
    "clasificacion": "resultado",
}
_REQUIRED = {"id-mis"} | {
    f"{column} {lang}" for column in _BASE_COLUMNS.values() for lang in _LANGUAGES
}
_STRATEGIES = ("base", "vlm_estricto", "vlm_diagnostico")
_COMPARISONS = ("comparacion_estricta", "comparacion_diagnostica")
_VISUAL_METADATA = (
    "candidato",
    "idioma_declarado",
    "header",
    "pages",
    "start_complete",
    "end_complete",
)
_CSV_COLUMNS = [
    "id",
    "idioma",
    "estado",
    "referencia",
    "explicacion_original",
    "base_clasificacion_original",
    *(f"base_{key}_original" for key in Metrics._fields),
    *(f"base_{key}" for key in ("texto", "clasificacion", *Metrics._fields)),
    *(
        f"{strategy}_{key}"
        for strategy in _STRATEGIES[1:]
        for key in ("texto", "clasificacion", *Metrics._fields, *_VISUAL_METADATA)
    ),
    *(
        f"{comparison}_delta_{key}"
        for comparison in _COMPARISONS
        for key in Metrics._fields
    ),
    *(
        f"{comparison}_{key}"
        for comparison in _COMPARISONS
        for key in ("cambio", "transicion")
    ),
    "ambiguedad_estricta",
    "error_idioma_diagnostico",
]


def _header(text: str) -> str:
    return "".join(
        char
        for char in normalize("NFD", " ".join(text.lower().split()))
        if not ("\u0300" <= char <= "\u036f")
    )


def _document_id(value: str, location: str) -> str:
    match = _ID.fullmatch(value.strip())
    if not match:
        raise ValueError(f"ID inválido en {location}")
    return f"mis-{match[1]}"


def _load_base(contents: bytes) -> dict[str, dict]:
    rows = {}
    with TextIOWrapper(BytesIO(contents), encoding="utf-8-sig", newline="") as stream:
        headers = {}
        for delimiter in (",", ";"):
            stream.seek(0)
            columns = next(csv.reader(stream, delimiter=delimiter), [])
            headers[delimiter] = [_header(column) for column in columns]
        delimiter, columns = max(
            headers.items(), key=lambda entry: len(_REQUIRED.intersection(entry[1]))
        )
        if missing := _REQUIRED - set(columns):
            raise ValueError(
                f"Faltan columnas obligatorias en el CSV: {', '.join(sorted(missing))}"
            )
        relevant = _REQUIRED | {"explicacao"}
        if repeated := [
            name
            for name, count in Counter(columns).items()
            if name in relevant and count > 1
        ]:
            raise ValueError(f"Columnas duplicadas en el CSV: {', '.join(repeated)}")

        stream.seek(0)
        reader = csv.reader(stream, delimiter=delimiter, strict=True)
        next(reader)
        for values in reader:
            if not values:
                continue
            location = f"la línea {reader.line_num} del CSV"
            if len(values) != len(columns):
                raise ValueError(f"Cantidad de campos inválida en {location}")
            row = dict(zip(columns, values))
            document_id = _document_id(row["id-mis"], location)
            if document_id in rows:
                raise ValueError(f"ID duplicado en el CSV: {document_id}")
            rows[document_id] = row
    return rows


def _read_object(path: Path) -> dict:
    data = json.loads(path.read_text(encoding="utf-8"))
    if not isinstance(data, dict):
        raise TypeError(f"Se esperaba un objeto JSON en {path}")
    return data


def _load_ids(manifest: dict) -> list[str]:
    values = manifest.get("ids")
    if not isinstance(values, list) or any(
        not isinstance(value, str) or not re.fullmatch(r"mis-[0-9]+", value)
        for value in values
    ):
        raise ValueError(
            "El manifiesto debe contener una lista de IDs con formato mis- seguido de dígitos"
        )
    if repeated := [value for value, count in Counter(values).items() if count > 1]:
        raise ValueError(f"ID duplicado en el manifiesto: {', '.join(repeated)}")
    return values


def _load_visual(experiment: Path, document_id: str) -> tuple[dict, list[dict]]:
    path = experiment / "documentos" / f"{document_id}.json"
    try:
        record = _read_object(path)
    except FileNotFoundError:
        return {"estado": "no_procesado"}, []
    state = record.get("estado")
    if (
        not isinstance(state, str)
        or state not in _STATES
        or record.get("id") != document_id
    ):
        raise ValueError(f"ID o estado inválido en {path}")
    extraction = record.get("extraccion_visual")
    findings = (
        []
        if extraction is None and state not in _EVALUABLE
        else (extraction.get("abstracts") if isinstance(extraction, dict) else None)
    )
    if not isinstance(findings, list):
        raise TypeError(f"Colección de resúmenes inválida en {path}")
    for finding in findings:
        abstract = finding.get("abstract") if isinstance(finding, dict) else None
        if not isinstance(abstract, dict) or any(
            not isinstance(abstract.get(key), str) for key in ("lang", "text")
        ):
            raise ValueError(f"Resumen visual inválido en {path}")
    if (state == "completado" and not findings) or (
        state in {"sin_resumenes", "sin_candidatas"} and findings
    ):
        raise ValueError(
            f"El estado y la colección de resúmenes no concuerdan en {path}"
        )
    failures = record.get("fallos", [])
    if not isinstance(failures, list) or any(
        not isinstance(failure, dict) or not isinstance(failure.get("categoria"), str)
        for failure in failures
    ):
        raise ValueError(f"Fallos operativos inválidos en {path}")
    return record, findings


def _original_metric_matches(raw: str, calculated: float | None) -> bool:
    text = raw.strip()
    if not text:
        return calculated is None
    if not _NUMBER.fullmatch(text):
        raise ValueError(f"Valor de métrica inválido: {raw!r}")
    percent = text.endswith("%")
    scale = 100 if percent else 1
    displayed = Decimal(text.removesuffix("%").strip().replace(",", "."))
    if not 0 <= displayed <= scale:
        raise ValueError(f"Valor de métrica fuera de rango: {raw!r}")
    if calculated is None:
        return False
    with localcontext() as context:
        exponent = displayed.as_tuple().exponent
        context.prec = max(25, 3 - exponent)
        unit = Decimal(1).scaleb(exponent)
        value = Decimal(str(calculated)) * scale
        return value.quantize(unit, rounding=ROUND_HALF_UP) == displayed


def _evaluation(text: str, metrics: Metrics) -> dict:
    return {
        "texto": text,
        "metricas": metrics._asdict(),
        "clasificacion": classify(metrics),
    }


def _baseline(
    row: dict, lang: str, document_id: str, verification: dict
) -> tuple[str, dict]:
    fields = {key: row[f"{column} {lang}"] for key, column in _BASE_COLUMNS.items()}
    result = _evaluation(
        fields["texto"], measure(fields["referencia"], fields["texto"])
    )
    result["metricas_originales"] = {key: fields[key] for key in Metrics._fields}
    result["clasificacion_original"] = fields["clasificacion"]
    for key, calculated in {
        **result["metricas"],
        "clasificacion": result["clasificacion"],
    }.items():
        original = fields[key]
        try:
            if key == "clasificacion":
                matches = original.strip() == calculated
                verification["clasificaciones_verificadas"] += 1
            else:
                matches = _original_metric_matches(original, calculated)
                verification["metricas_verificadas"] += 1
        except ValueError as exc:
            raise ValueError(f"{document_id}, {lang}, {key}: {exc}") from exc
        if not matches:
            verification["divergencias"].append(
                {
                    "id": document_id,
                    "idioma": lang,
                    "campo": key,
                    "original": original,
                    "recalculado": calculated,
                }
            )
    return fields["referencia"], result


def _association(
    scores: dict[str, dict[int, Metrics]], size: int, match_minimum: float
) -> dict[str, int]:
    options = []
    for lang in _LANGUAGES:
        eligible = [
            (metrics.similaridad, index)
            for index, metrics in scores[lang].items()
            if metrics.similaridad is not None and metrics.similaridad >= match_minimum
        ]
        eligible.sort(key=lambda item: (-item[0], item[1]))
        # Con dos idiomas basta conservar las dos mejores opciones de cada uno.
        options.append([*eligible[:2], (0.0, size + 1)])

    def priority(pair):
        (pt_score, pt), (en_score, en) = pair
        return ((pt <= size) + (en <= size), pt_score + en_score, -pt, -en)

    selected = max(
        (
            pair
            for pair in product(*options)
            if pair[0][1] != pair[1][1] or pair[0][1] > size
        ),
        key=priority,
    )
    return {
        lang: index for lang, (_, index) in zip(_LANGUAGES, selected) if index <= size
    }


def _visual_evaluation(
    reference: tuple[int, ...],
    index: int | None,
    findings: list[dict],
    scores: dict[int, Metrics],
) -> dict:
    finding = findings[index - 1] if index is not None else {}
    abstract = finding.get("abstract", {})
    metrics = scores[index] if index is not None else measure_units(reference, ())
    return {
        **_evaluation(abstract.get("text", ""), metrics),
        "candidato": index,
        "idioma_declarado": abstract.get("lang"),
        "header": abstract.get("header"),
        "pages": finding.get("pages"),
        "start_complete": finding.get("start_complete"),
        "end_complete": finding.get("end_complete"),
    }


def _comparison(base: dict, visual: dict) -> dict:
    differences = {}
    for key, value in visual["metricas"].items():
        original = base["metricas"][key]
        differences[key] = (
            value - original if value is not None and original is not None else None
        )
    similarity = differences["similaridad"]
    change = "sin_comparacion"
    if similarity is not None:
        change = (
            "mejora"
            if similarity > 0
            else "regresion"
            if similarity < 0
            else "sin_cambio"
        )
    return {
        "diferencias": differences,
        "transicion": [base["clasificacion"], visual["clasificacion"]],
        "cambio": change,
    }


def _evaluate_document(
    document_id: str,
    row: dict,
    record: dict,
    findings: list[dict],
    verification: dict,
    match_minimum: float,
) -> dict:
    state = record["estado"]
    baselines = {
        lang: _baseline(row, lang, document_id, verification) for lang in _LANGUAGES
    }
    references = {lang: utf16(text) for lang, (text, _) in baselines.items()}
    declared = {
        lang: [
            index
            for index, finding in enumerate(findings, 1)
            if finding["abstract"]["lang"] == lang
        ]
        for lang in _LANGUAGES
    }
    units = (
        {
            index: utf16(finding["abstract"]["text"])
            for index, finding in enumerate(findings, 1)
        }
        if state in _EVALUABLE
        else {}
    )
    scores = {
        lang: {index: measure_units(reference, text) for index, text in units.items()}
        for lang, reference in references.items()
    }
    diagnostic = _association(
        {lang: values if references[lang] else {} for lang, values in scores.items()},
        len(findings),
        match_minimum,
    )
    strict = {lang: indexes[0] for lang, indexes in declared.items() if indexes}
    results = {}
    for lang, (text, base) in baselines.items():
        item = {
            "referencia": text,
            "hay_referencia": bool(references[lang]),
            "base": base,
        }
        for strategy, comparison, selection in zip(
            _STRATEGIES[1:], _COMPARISONS, (strict, diagnostic)
        ):
            visual = (
                _visual_evaluation(
                    references[lang], selection.get(lang), findings, scores[lang]
                )
                if state in _EVALUABLE
                else None
            )
            item[strategy] = visual
            item[comparison] = _comparison(base, visual) if visual is not None else None
        results[lang] = item
    return {
        "id": document_id,
        "estado": state,
        "explicacion_original": row.get("explicacao") or None,
        "resumenes_visuales": findings,
        "ambiguedades": {
            lang: indexes for lang, indexes in declared.items() if len(indexes) > 1
        },
        "sin_seleccion_estricta": sorted(units.keys() - strict.values()),
        "sin_asociacion_diagnostica": sorted(units.keys() - diagnostic.values()),
        "errores_idioma": [
            {
                "candidato": index,
                "declarado": findings[index - 1]["abstract"]["lang"],
                "referencia": lang,
            }
            for lang, index in diagnostic.items()
            if findings[index - 1]["abstract"]["lang"] != lang
        ],
        "fallos": record.get("fallos", []),
        "tiempos_segundos": record.get("tiempos_segundos", {}),
        "tiempo_total_segundos": record.get("tiempo_total_segundos"),
        "idiomas": results,
    }


def _items(documents: list[dict], lang: str | None):
    for document in documents:
        for code, item in document["idiomas"].items():
            if lang is None or lang == code:
                yield document, item


def _recovery(documents: list[dict], strategy: str, lang: str | None) -> dict:
    references = recovered = recovered_with_defects = filled = 0
    empty_after_success = blocked = predictions = 0
    missed = Counter()
    for document, item in _items(documents, lang):
        result = item[strategy]
        classification = result["clasificacion"] if result is not None else None
        has_text = (
            result is not None and result["metricas"]["exceso_extraido"] is not None
        )
        if strategy == "base":
            predictions += has_text
        if not item["hay_referencia"]:
            continue
        references += 1
        recovered += classification == "TP"
        recovered_with_defects += classification in {"TP", "Sujeira", "Cortado"}
        filled += has_text
        if classification != "TP":
            missed[document["estado"]] += 1
        empty_after_success += not has_text and document["estado"] in _SUCCESS
        blocked += result is None

    if strategy == "vlm_diagnostico" and lang is not None:
        predictions = None
    elif strategy != "base":
        predictions += sum(
            lang is None or finding["abstract"]["lang"] == lang
            for document in documents
            if document["estado"] in _EVALUABLE
            for finding in document["resumenes_visuales"]
        )
    rates = {
        "referencias_tp": recovered,
        "referencias_tp_sujeira_cortado": recovered_with_defects,
        "referencias_con_texto": filled,
    }
    return {
        "referencias": references,
        "predicciones": predictions,
        "recuperados": recovered,
        "precision": recovered / predictions if predictions else None,
        "recall": recovered / references if references else None,
        "no_recuperados_por_estado": dict(missed),
        **{
            key: {"cantidad": count, "tasa": count / references if references else None}
            for key, count in rates.items()
        },
        "referencias_sin_texto_tras_exito": empty_after_success,
        "referencias_afectadas_por_fallos": blocked if strategy != "base" else None,
    }


def _quality(items: list[dict], strategy: str) -> dict:
    results = [item[strategy] for item in items]
    classes = Counter(result["clasificacion"] for result in results)
    values = {
        key: [
            result["metricas"][key]
            for result in results
            if result["metricas"][key] is not None
        ]
        for key in Metrics._fields
    }
    similarities = values["similaridad"]
    report = {
        "clasificaciones": dict(classes),
        "promedios": {
            key: mean(group) if group else None for key, group in values.items()
        },
        "valores_por_metrica": {key: len(group) for key, group in values.items()},
        "mediana_similaridad": median(similarities) if similarities else None,
        "identicos": sum(value == 1 for value in similarities),
    }
    if strategy == "base":
        report["clasificaciones_originales"] = dict(
            Counter(result["clasificacion_original"] for result in results)
        )
    return report


def _transitions(items: list[dict], comparison: str) -> dict:
    matrix: dict[str, Counter] = {}
    changes = Counter()
    for item in items:
        result = item[comparison]
        origin, destination = result["transicion"]
        matrix.setdefault(origin, Counter())[destination] += 1
        changes[result["cambio"]] += 1
    return {
        "transiciones": matrix,
        "mejoras": changes["mejora"],
        "regresiones": changes["regresion"],
        "sin_cambio": changes["sin_cambio"],
        "sin_comparacion": changes["sin_comparacion"],
    }


def _cohort(documents: list[dict]) -> dict:
    report = {
        "documentos": len(documents),
        **{key: {} for key in _STRATEGIES + _COMPARISONS},
    }
    for lang in (None, *_LANGUAGES):
        key = lang or "total"
        items = [item for _, item in _items(documents, lang)]
        for strategy in _STRATEGIES:
            report[strategy][key] = {
                **_quality(items, strategy),
                "recuperacion": _recovery(documents, strategy, lang),
            }
        for comparison in _COMPARISONS:
            report[comparison][key] = _transitions(items, comparison)
    return report


def _report(documents: list[dict]) -> dict:
    states = Counter(document["estado"] for document in documents)
    successful = [document for document in documents if document["estado"] in _SUCCESS]
    partial = [document for document in documents if document["estado"] == "parcial"]
    durations = sorted(
        duration
        for document in documents
        if document["estado"] in _PROCESSED
        and type(duration := document["tiempo_total_segundos"]) in (int, float)
        and isfinite(duration)
        and duration >= 0
    )
    language_errors = Counter(
        (error["declarado"], error["referencia"])
        for document in documents
        for error in document["errores_idioma"]
    )
    unassigned = Counter(
        document["resumenes_visuales"][index - 1]["abstract"]["lang"]
        for document in documents
        for index in document["sin_asociacion_diagnostica"]
    )
    evaluated = len(successful) + len(partial)
    return {
        "cobertura_operativa": {
            "solicitados": len(documents),
            "exitosos": len(successful),
            "parciales": len(partial),
            "evaluados": evaluated,
            "sin_evaluacion": len(documents) - evaluated,
            "tasa_exito": len(successful) / len(documents) if documents else None,
        },
        "estados": dict(states),
        "fallos_operativos": {
            "por_estado": {
                state: count for state, count in states.items() if state not in _SUCCESS
            },
            "por_categoria": dict(
                Counter(
                    failure["categoria"]
                    for document in documents
                    for failure in document["fallos"]
                )
            ),
        },
        "tiempos_segundos": {
            "documentos": len(durations),
            "promedio": mean(durations) if durations else None,
            "mediana": median(durations) if durations else None,
            "p95": durations[ceil(0.95 * len(durations)) - 1] if durations else None,
        },
        "errores_idioma": {
            "total": sum(language_errors.values()),
            "por_par": [
                {"declarado": origin, "referencia": target, "total": count}
                for (origin, target), count in sorted(language_errors.items())
            ],
        },
        "resumenes_sin_asociacion_diagnostica": {
            "total": sum(unassigned.values()),
            "por_idioma_declarado": dict(unassigned),
        },
        "documentos_con_ambiguedad_de_resumenes": sum(
            bool(document["ambiguedades"]) for document in documents
        ),
        "exitosos": _cohort(successful),
        "parciales": _cohort(partial),
        "base_muestra_completa": {
            lang or "total": _quality(
                [item for _, item in _items(documents, lang)], "base"
            )
            for lang in (None, *_LANGUAGES)
        },
        "recuperacion_efectiva": {
            strategy: {
                lang or "total": _recovery(documents, strategy, lang)
                for lang in (None, *_LANGUAGES)
            }
            for strategy in _STRATEGIES
        },
    }


def _csv_rows(documents: list[dict]):
    for document in documents:
        for lang, item in document["idiomas"].items():
            row = {
                "id": document["id"],
                "idioma": lang,
                "estado": document["estado"],
                "referencia": item["referencia"],
                "explicacion_original": document["explicacion_original"],
                "base_clasificacion_original": item["base"]["clasificacion_original"],
                **{
                    f"base_{key}_original": value
                    for key, value in item["base"]["metricas_originales"].items()
                },
            }
            for strategy in _STRATEGIES:
                result = item[strategy] or {}
                for key in ("texto", "clasificacion"):
                    row[f"{strategy}_{key}"] = result.get(key)
                for key in Metrics._fields:
                    row[f"{strategy}_{key}"] = result.get("metricas", {}).get(key)
                if strategy != "base":
                    for key in _VISUAL_METADATA:
                        row[f"{strategy}_{key}"] = result.get(key)
            for comparison in _COMPARISONS:
                result = item[comparison] or {}
                for key in Metrics._fields:
                    row[f"{comparison}_delta_{key}"] = result.get(
                        "diferencias", {}
                    ).get(key)
                for key in ("cambio", "transicion"):
                    row[f"{comparison}_{key}"] = result.get(key)
            row["ambiguedad_estricta"] = document["ambiguedades"].get(lang, [])
            row["error_idioma_diagnostico"] = any(
                error["referencia"] == lang for error in document["errores_idioma"]
            )
            yield {
                key: json.dumps(value, ensure_ascii=False)
                if isinstance(value, list)
                else value
                for key, value in row.items()
            }


@contextmanager
def _atomic_output(path: Path):
    with NamedTemporaryFile(
        mode="w", encoding="utf-8", newline="", dir=path.parent, delete=False
    ) as stream:
        temporary = Path(stream.name)
        try:
            yield stream
            stream.close()
            temporary.replace(path)
        finally:
            temporary.unlink(missing_ok=True)


def evaluate(
    reference: Path,
    experiment: Path,
    output: Path,
    *,
    match_minimum: float = _MATCH_MINIMUM,
) -> dict:
    """Compara la muestra del manifiesto y guarda los cuatro informes."""
    if not 0 <= match_minimum <= 1:
        raise ValueError("El umbral --match-minimum debe estar entre 0 y 1.")
    experiment = experiment.resolve()
    output = output.resolve()
    raw_documents = (experiment / "documentos").resolve()
    if output == experiment or output.is_relative_to(raw_documents):
        raise ValueError(
            "El directorio de salida debe quedar separado de los resultados brutos"
        )
    paths = {
        name: output / name
        for name in (
            "evaluacion.json",
            "evaluacion.csv",
            "informe.json",
            "verificacion_metodologia.json",
        )
    }
    if {reference.resolve(), reference.parent.resolve() / reference.name}.intersection(
        paths.values()
    ):
        raise ValueError(
            "El archivo CSV de referencia coincide con un archivo de salida"
        )

    manifest = _read_object(experiment / "configuracion.json")
    ids = _load_ids(manifest)
    reference_contents = reference.read_bytes()
    base = _load_base(reference_contents)
    if missing := [document_id for document_id in ids if document_id not in base]:
        raise ValueError(
            f"IDs del manifiesto sin referencia en el CSV: {', '.join(missing)}"
        )
    verification = {
        "metricas_verificadas": 0,
        "clasificaciones_verificadas": 0,
        "divergencias": [],
    }
    documents = [
        _evaluate_document(
            document_id,
            base[document_id],
            *_load_visual(experiment, document_id),
            verification,
            match_minimum,
        )
        for document_id in ids
    ]
    verification["total_divergencias"] = len(verification["divergencias"])
    verification["divergencias_por_campo"] = dict(
        Counter(item["campo"] for item in verification["divergencias"])
    )
    rules = {"t1": T1, "t2": T2, "similaridad_minima_diagnostica": match_minimum}
    config = manifest.get("configuracion")
    experiment_id = config.get("experimento") if isinstance(config, dict) else None
    report_context = {
        "umbrales": rules,
        "trazabilidad": {
            "experimento": experiment_id or manifest.get("experimento"),
            "configuracion": config,
            "metadatos": manifest.get("metadatos"),
            "sha256_csv_referencia": sha256(reference_contents).hexdigest(),
            "version_metodologia_evaluacion": _EVALUATION_METHODOLOGY_VERSION,
        },
    }
    report = {**report_context, **_report(documents)}
    output.mkdir(parents=True, exist_ok=True)
    for name, data in (
        ("evaluacion.json", {**report_context, "documentos": documents}),
        ("verificacion_metodologia.json", {**report_context, **verification}),
        ("informe.json", report),
    ):
        with _atomic_output(paths[name]) as stream:
            json.dump(data, stream, ensure_ascii=False, indent=2)
            stream.write("\n")
    with _atomic_output(paths["evaluacion.csv"]) as stream:
        writer = csv.DictWriter(stream, fieldnames=_CSV_COLUMNS)
        writer.writeheader()
        writer.writerows(_csv_rows(documents))
    return report


class _Parser(argparse.ArgumentParser):
    def error(self, _message):
        self.exit(2, "Argumentos inválidos. Consulta --help para ver el uso.\n")


def main(argv: list[str] | None = None) -> int:
    parser = _Parser(
        usage=argparse.SUPPRESS,
        description=(
            "Evalúa resultados guardados de la extracción visual.\n\n"
            "Uso: python -m pdfsum.experiments.evaluate_visual_abstracts "
            "referencia experimento salida [--match-minimum UMBRAL]"
        ),
        formatter_class=argparse.RawDescriptionHelpFormatter,
        add_help=False,
    )
    parser.add_argument_group("Ayuda").add_argument(
        "-h", "--help", action="help", help="Muestra esta ayuda."
    )
    arguments = parser.add_argument_group("Argumentos obligatorios")
    arguments.add_argument(
        "referencia", type=Path, help="CSV con la referencia y la extracción anterior."
    )
    arguments.add_argument(
        "experimento", type=Path, help="Directorio del experimento visual."
    )
    arguments.add_argument("salida", type=Path, help="Directorio para la evaluación.")
    parser.add_argument_group("Opciones").add_argument(
        "--match-minimum",
        type=float,
        default=_MATCH_MINIMUM,
        metavar="UMBRAL",
        help="Similitud mínima de la asociación diagnóstica, entre 0 y 1 (0.50).",
    )
    args = parser.parse_args(argv)
    try:
        evaluate(
            args.referencia,
            args.experimento,
            args.salida,
            match_minimum=args.match_minimum,
        )
    except OSError as exc:
        print(
            f"No se pudo acceder a los archivos de la evaluación ({exc.filename or args.salida}).",
            file=sys.stderr,
        )
        return 2
    except (UnicodeError, json.JSONDecodeError, csv.Error):
        print(
            "No se pudo leer un archivo de la evaluación en el formato esperado.",
            file=sys.stderr,
        )
        return 2
    except (ValueError, TypeError) as exc:
        print(exc, file=sys.stderr)
        return 2
    print(f"Informe guardado en {args.salida / 'informe.json'}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
