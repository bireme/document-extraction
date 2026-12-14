"""Ejecuta la consolidación y la evaluación multilingüe sobre archivos guardados."""

from __future__ import annotations

import argparse
import csv
import json
import math
import sys
from dataclasses import asdict
from pathlib import Path

from ..abstract_consolidation import CONSOLIDATION_VERSION, STRATEGIES, Overlap
from .abstract_evaluation import (
    DEFAULT_WEIGHTS,
    MATCH_MINIMUM,
    METHODOLOGY,
    MIN_CONTAINMENT,
    consolidate_document,
    evaluate_document,
    serialize_items,
    summarize,
)
from .abstract_evaluation_inputs import (
    FORMATS,
    Extraction,
    load_audit,
    load_reference,
    load_source,
)
from .evaluate_visual_abstracts import _atomic_output
from .visual_abstract_metrics import T1, T2

_EVALUATION_FILES = (
    "evaluacion.json",
    "resultados.csv",
    "transiciones.csv",
    "resumen.csv",
)
_CONSOLIDATION_FILES = ("consolidacion.json", "consolidacion.csv")


def _configuration(limits: Overlap) -> dict:
    return {"version": CONSOLIDATION_VERSION, "limites_solapamiento": asdict(limits)}


def _protect(paths: dict[str, Path], inputs: list[Path]) -> None:
    for output in paths.values():
        destination = output.resolve()
        for source in inputs:
            original = source.resolve()
            if destination == original or (
                source.is_dir() and destination.is_relative_to(original)
            ):
                raise ValueError(
                    f"La salida {output} coincide con una entrada o está dentro de ella"
                )


def _weights(path: Path | None) -> dict:
    if path is None:
        return dict(DEFAULT_WEIGHTS)
    overrides = json.loads(path.read_text(encoding="utf-8-sig"))
    if not isinstance(overrides, dict) or any(
        key not in DEFAULT_WEIGHTS
        or type(value) not in (int, float)
        or not math.isfinite(value)
        or value < 0
        for key, value in overrides.items()
    ):
        raise ValueError(
            "Los pesos deben ser números finitos y no negativos para las seis clasificaciones"
        )
    return {**DEFAULT_WEIGHTS, **overrides}


def _write_json(path: Path, data: dict) -> None:
    with _atomic_output(path) as stream:
        json.dump(data, stream, ensure_ascii=False, indent=2, allow_nan=False)
        stream.write("\n")


def _write_csv(path: Path, columns: tuple[str, ...], rows) -> None:
    with _atomic_output(path) as stream:
        writer = csv.DictWriter(stream, fieldnames=columns)
        writer.writeheader()
        for row in rows:
            writer.writerow(
                {
                    key: json.dumps(value, ensure_ascii=False, allow_nan=False)
                    if isinstance(value, (dict, list))
                    else value
                    for key, value in row.items()
                }
            )


def _scopes(source: dict):
    yield "muestra_referencia", source["documentos"], source["resumen"]
    yield (
        "fuera_referencia",
        source["documentos_fuera_referencia"],
        source["resumen_fuera_referencia"],
    )


def _detail_rows(evaluation: dict):
    for name, source in evaluation["fuentes"].items():
        for scope, documents, _ in _scopes(source):
            for key, document in documents.items():
                base = {"fuente": name, "alcance": scope, "documento": key}
                reference = evaluation["documentos_referencia"].get(key)
                yield {
                    **base,
                    "tipo": "documento",
                    "estado": document["estado_operativo"],
                    "datos": {
                        "referencia": reference["original"] if reference else None,
                        "referencia_por_idioma": document["referencia_por_idioma"],
                        "fallos": document["fallos_operativos"],
                        "segundos_originales": document["segundos_originales"],
                        "diagnostico_original": document["diagnostico_original"],
                    },
                }
                if reference:
                    for item in reference["resumenes"]:
                        yield {
                            **base,
                            "tipo": "referencia",
                            "idioma_referencia": item["idioma"],
                            "referencias": [item["id"]],
                            "estado": item["original"]["validacion"],
                            "datos": item,
                        }
                for item in document["candidatos_originales"]:
                    yield {
                        **base,
                        "tipo": "candidato",
                        "idioma_entregado": item["idioma"],
                        "datos": item,
                    }
                for level, result in document["niveles"].items():
                    for row in result["filas"]:
                        yield {
                            **base,
                            "tipo": "clasificacion",
                            "nivel": level,
                            "idioma_referencia": row["idioma_referencia"],
                            "idioma_entregado": row["idioma_entregado"],
                            "referencias": row["referencias"],
                            "candidatos": row["candidatos"],
                            "clasificacion": row["clasificacion"],
                            "estado": row["estado_clasificacion"],
                            "definitiva": row["clasificacion_definitiva"],
                            "penalidad": row["penalidad"],
                            "inconcluso": row["inconcluso"],
                            "penalidad_minima_conocida": row[
                                "penalidad_minima_conocida"
                            ],
                            "limite_superior_penalidad": row[
                                "limite_superior_penalidad"
                            ],
                            **row["metricas"],
                            "datos": {
                                key: row[key]
                                for key in ("diagnostico", "auditoria_manual")
                                if key in row
                            },
                        }
                    for output in result.get("salidas", {}).values():
                        yield {
                            **base,
                            "tipo": "consolidacion",
                            "nivel": level,
                            "idioma_entregado": output["idioma"],
                            "candidatos": output["candidatos"],
                            "datos": {
                                **output,
                                "segundos_consolidacion_documento": result["segundos"],
                            },
                        }
                    for field in ("errores_idioma", "ambiguedades"):
                        for item in result.get(field, []):
                            yield {**base, "tipo": field, "nivel": level, "datos": item}


def _summary_rows(evaluation: dict):
    provenance = {
        key: evaluation[key]
        for key in ("referencia", "metodologia", "consolidacion", "pesos")
    }
    for name, source in evaluation["fuentes"].items():
        for scope, _, summary in _scopes(source):
            base = {"fuente": name, "alcance": scope}
            yield {
                **base,
                "tipo": "fuente",
                "documentos": summary["documentos"],
                "candidatos_originales": summary["candidatos_originales"],
                "referencias_originales": summary["referencias_originales"],
                "documentos_afectados": summary["documentos_afectados"],
                "fallos_operativos": summary["fallos_operativos"],
                "segundos_originales": summary["tiempo_original"]["segundos"],
                "datos": {
                    **provenance,
                    **{key: val for key, val in summary.items() if key != "niveles"},
                },
            }
            for level, item in summary["niveles"].items():
                yield {
                    **base,
                    "tipo": "nivel",
                    "nivel": level,
                    **_summary_columns(item),
                    "segundos_consolidacion": item["segundos_consolidacion"],
                    "datos": {
                        key: val for key, val in item.items() if key != "idiomas"
                    },
                }
                for lang, report in item["idiomas"].items():
                    yield {
                        **base,
                        "tipo": "idioma",
                        "nivel": level,
                        "idioma": lang,
                        **_summary_columns(report),
                        "datos": report,
                    }


def _summary_columns(report: dict) -> dict:
    return {
        "referencias": report["referencias"],
        "referencias_originales": report["referencias_originales"],
        "salidas": report["salidas"],
        **report["clasificaciones"],
        "pendientes": report["pendientes_sin_clasificacion"],
        "sin_clasificacion_definitiva": report["sin_clasificacion_definitiva"],
        "penalidad": report["penalidad"],
        "penalidad_definitiva": report["penalidad_definitiva"],
        "casos_inconclusos": report["casos_inconclusos"],
        "penalidad_minima_conocida": report["penalidad_minima_conocida"],
        "limite_superior_penalidad": report["limite_superior_penalidad"],
        "comparacion_provisional": report["comparacion_provisional"],
        **{
            f"{metric}_{field}": value
            for metric in ("precision", "recall")
            for field, value in report[metric].items()
        },
    }


def _transition_rows(evaluation: dict):
    for name, source in evaluation["fuentes"].items():
        for scope, documents, _ in _scopes(source):
            for key, document in documents.items():
                for row in document["transiciones"]:
                    yield {"fuente": name, "alcance": scope, "documento": key, **row}


def _evaluate(
    args, paths: dict, sources: dict, limits: Overlap, reference_data
) -> None:
    reference, entries = reference_data
    audit, actions = load_audit(args.auditoria)
    weights = _weights(args.pesos)
    result = {
        "metodologia": {
            "version": METHODOLOGY,
            "asociacion_minima_bruta": MATCH_MINIMUM,
            "minimo_alfanumerico_contencion_bruta": MIN_CONTAINMENT,
            "similitud_historica": T1,
            "exceso_historico": T2,
            "precision": "TP sobre todas las salidas del nivel, incluidas las pendientes",
            "recall": "TP sobre todas las referencias del nivel, incluidas las de documentos con fallos",
        },
        "referencia": reference,
        "auditoria_manual": audit,
        "consolidacion": _configuration(limits),
        "pesos": weights,
        "documentos_referencia": {
            key: {
                "original": {k: v for k, v in context.items() if k != "abstracts"},
                "resumenes": serialize_items(items),
            }
            for key, (context, items) in entries.items()
        },
        "fuentes": {},
    }
    used_actions = set()
    for name, (metadata, extraction) in sources.items():
        documents, supplemental = {}, {}
        for key in dict.fromkeys([*entries, *extraction]):
            context, items = entries.get(key, ({}, []))

            def decision(level: str, item: str, *, key=key, name=name) -> dict | None:
                index = (name, key, level, item)
                if index in actions:
                    used_actions.add(index)
                return actions.get(index)

            destination = documents if key in entries else supplemental
            destination[key] = evaluate_document(
                context,
                items,
                extraction.get(key, Extraction()),
                weights,
                limits,
                decision,
            )
        result["fuentes"][name] = {
            "origen": metadata,
            "documentos": documents,
            "resumen": summarize(documents),
            "documentos_fuera_referencia": supplemental,
            "resumen_fuera_referencia": summarize(supplemental),
        }
    if unused := sorted(actions.keys() - used_actions):
        raise ValueError(
            f"Hay decisiones sin una salida aplicable: {', '.join('/'.join(key) for key in unused)}"
        )

    _write_json(paths["evaluacion.json"], result)
    _write_csv(
        paths["resultados.csv"],
        (
            "fuente",
            "alcance",
            "documento",
            "tipo",
            "nivel",
            "idioma_referencia",
            "idioma_entregado",
            "referencias",
            "candidatos",
            "clasificacion",
            "estado",
            "definitiva",
            "penalidad",
            "inconcluso",
            "penalidad_minima_conocida",
            "limite_superior_penalidad",
            "similaridad",
            "exceso_metadado",
            "exceso_extraido",
            "datos",
        ),
        _detail_rows(result),
    )
    _write_csv(
        paths["transiciones.csv"],
        (
            "fuente",
            "alcance",
            "documento",
            "idioma",
            "clasificacion_anterior",
            "clasificacion_posterior",
            "estado_anterior",
            "estado_posterior",
            "penalidad_anterior",
            "penalidad_posterior",
            "variacion_penalidad",
            "cambio",
            "comparacion_provisional",
            "introduce_error_grave",
        ),
        _transition_rows(result),
    )
    _write_csv(
        paths["resumen.csv"],
        (
            "fuente",
            "alcance",
            "tipo",
            "nivel",
            "idioma",
            "documentos",
            "candidatos_originales",
            "referencias_originales",
            "referencias",
            "salidas",
            *DEFAULT_WEIGHTS,
            "pendientes",
            "sin_clasificacion_definitiva",
            "precision_numerador",
            "precision_denominador",
            "precision_valor",
            "recall_numerador",
            "recall_denominador",
            "recall_valor",
            "penalidad",
            "penalidad_definitiva",
            "casos_inconclusos",
            "penalidad_minima_conocida",
            "limite_superior_penalidad",
            "comparacion_provisional",
            "documentos_afectados",
            "fallos_operativos",
            "segundos_originales",
            "segundos_consolidacion",
            "datos",
        ),
        _summary_rows(result),
    )


def _consolidate(paths: dict, sources: dict, limits: Overlap) -> None:
    result = {"consolidacion": _configuration(limits), "fuentes": {}}
    for name, (metadata, extraction) in sources.items():
        documents = {}
        for key, document in extraction.items():
            documents[key] = {
                "estado_operativo": document.state,
                "segundos_originales": document.seconds,
                "fallos_operativos": document.failures,
                "diagnostico_original": document.metadata,
                "candidatos_originales": serialize_items(document.items),
                "estrategias": consolidate_document(document, limits),
            }
        result["fuentes"][name] = {"origen": metadata, "documentos": documents}
    _write_json(paths["consolidacion.json"], result)
    _write_csv(
        paths["consolidacion.csv"],
        ("fuente", "documento", "estrategia", "segundos", "datos"),
        (
            {
                "fuente": name,
                "documento": key,
                "estrategia": strategy,
                "segundos": document["estrategias"][strategy]["segundos"],
                "datos": {**document, "estrategias": document["estrategias"][strategy]},
            }
            for name, source in result["fuentes"].items()
            for key, document in source["documentos"].items()
            for strategy in STRATEGIES
        ),
    )


class _Formatter(argparse.HelpFormatter):
    def add_usage(self, usage, actions, groups, prefix=None):
        super().add_usage(usage, actions, groups, prefix or "Uso: ")


class _Parser(argparse.ArgumentParser):
    def __init__(self, *args, **kwargs):
        super().__init__(*args, formatter_class=_Formatter, **kwargs)
        self._optionals.title = "opciones"
        self._positionals.title = "acciones"

    def error(self, _message):
        self.exit(2, "Argumentos inválidos. Consulta --help para ver el uso.\n")


def _parser() -> _Parser:
    parser = _Parser(
        add_help=False,
        prog="python -m pdfsum.experiments.evaluate_abstracts",
        usage="%(prog)s {evaluar,consolidar} [opciones]",
        description="Evalúa o consolida los resúmenes de corridas guardadas.",
    )
    parser.add_argument(
        "-h", "--help", action="help", help="Muestra esta ayuda y sale."
    )
    subparsers = parser.add_subparsers(dest="accion", required=True)
    defaults = Overlap()
    for action, description in (
        ("evaluar", "Compara las extracciones guardadas con la referencia."),
        ("consolidar", "Consolida extracciones guardadas por idioma."),
    ):
        sub = subparsers.add_parser(
            action,
            add_help=False,
            prog=f"{parser.prog} {action}",
            help=description,
            usage="%(prog)s --fuente NOMBRE FORMATO RUTA --salida RUTA [opciones]",
        )
        sub.add_argument(
            "-h", "--help", action="help", help="Muestra esta ayuda y sale."
        )
        sub.add_argument(
            "--fuente",
            action="append",
            nargs=3,
            required=True,
            metavar=("NOMBRE", "FORMATO", "RUTA"),
            help=f"Fuente guardada. Formatos disponibles: {', '.join(FORMATS)}. Se puede repetir.",
        )
        sub.add_argument(
            "--reporte",
            action="append",
            nargs=2,
            default=[],
            metavar=("NOMBRE", "RUTA"),
            help="Reporte operativo de un lote léxico.",
        )
        sub.add_argument(
            "--eventos",
            action="append",
            nargs=2,
            default=[],
            metavar=("NOMBRE", "RUTA"),
            help="Eventos operativos de un lote léxico.",
        )
        sub.add_argument(
            "--salida",
            required=True,
            type=Path,
            help="Directorio de los informes nuevos.",
        )
        sub.add_argument(
            "--min-palabras",
            type=int,
            default=defaults.min_words,
            help="Mínimo de palabras completas del solapamiento.",
        )
        sub.add_argument(
            "--min-alfanumericos",
            type=int,
            default=defaults.min_alphanumeric,
            help="Mínimo de caracteres alfanuméricos del solapamiento.",
        )
        sub.add_argument(
            "--min-escritura-continua",
            type=int,
            default=defaults.min_continuous_characters,
            help="Mínimo de signos en escrituras continuas.",
        )
        if action == "evaluar":
            sub.add_argument(
                "--referencia",
                required=True,
                type=Path,
                help="Archivo JSON de referencia.",
            )
            sub.add_argument(
                "--auditoria", type=Path, help="Archivo JSON con decisiones manuales."
            )
            sub.add_argument(
                "--pesos",
                type=Path,
                help="Archivo JSON con los pesos que se desean cambiar.",
            )
    return parser


def _labeled_paths(options: list[list[str]], allowed: set[str]) -> dict[str, Path]:
    locations = {}
    for name, location in options:
        if name not in allowed or name in locations:
            raise ValueError(
                f"Fuente léxica desconocida o repetida en las opciones: {name}"
            )
        locations[name] = Path(location)
    return locations


def main(argv: list[str] | None = None) -> int:
    args = _parser().parse_args(argv)
    try:
        limits = Overlap(
            args.min_palabras, args.min_alfanumericos, args.min_escritura_continua
        )
        allowed = {
            name for name, kind, _ in args.fuente if kind in ("lexico", "lexico-llm")
        }
        reports = _labeled_paths(args.reporte, allowed)
        events = _labeled_paths(args.eventos, allowed)
        evaluating = args.accion == "evaluar"
        files = _EVALUATION_FILES if evaluating else _CONSOLIDATION_FILES
        paths = {filename: args.salida / filename for filename in files}
        extra = [args.referencia, args.auditoria, args.pesos] if evaluating else []
        inputs = [Path(location) for _, _, location in args.fuente]
        _protect(
            paths,
            [*inputs, *reports.values(), *events.values(), *(p for p in extra if p)],
        )
        reference_data = load_reference(args.referencia) if evaluating else None
        reference_ids = reference_data[1].keys() if evaluating else frozenset()
        sources = {}
        for name, kind, location in args.fuente:
            if not name.strip() or name in sources:
                raise ValueError(f"Nombre de fuente vacío o repetido: {name}")
            sources[name] = load_source(
                kind,
                Path(location),
                reports.get(name),
                events.get(name),
                reference_ids=reference_ids,
            )
        args.salida.mkdir(parents=True, exist_ok=True)
        if evaluating:
            _evaluate(args, paths, sources, limits, reference_data)
        else:
            _consolidate(paths, sources, limits)
    except (UnicodeError, csv.Error, json.JSONDecodeError):
        print(
            "Hay un archivo de entrada con formato o codificación inválidos.",
            file=sys.stderr,
        )
        return 1
    except OSError as exc:
        print(f"No se pudo acceder al archivo {exc.filename or ''}.", file=sys.stderr)
        return 1
    except (TypeError, ValueError) as exc:
        print(str(exc), file=sys.stderr)
        return 1
    print(f"Informes guardados en {args.salida}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
