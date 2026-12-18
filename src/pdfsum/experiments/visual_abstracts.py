"""Ejecuta en lote el experimento de extracción visual de resúmenes."""

from __future__ import annotations

import argparse
import json
import re
import sys
from collections import Counter
from contextlib import contextmanager
from dataclasses import asdict, dataclass
from datetime import datetime, timezone
from fcntl import LOCK_EX, LOCK_NB, flock
from hashlib import sha256
from math import ceil
from pathlib import Path
from statistics import mean, median
from tempfile import NamedTemporaryFile
from time import perf_counter

from ..abstract_page_selection import select_abstract_pages
from ..adapters.pdf_metadata import PageCountMismatch, read_pdf_page_texts
from ..adapters.visual_abstract_extraction import (
    extract_visual_abstracts,
    read_visual_model_digest,
    resolve_visual_ollama_host,
)
from ..adapters.visual_abstract_prompts import (
    DEFAULT_PROMPT_VERSION,
    PROMPT_VERSIONS,
    get_prompt_template,
    prompt_template_sha256,
)
from ..adapters.vlm_ocr import resolve_vlm_model

_COMPLETED = {"completado", "sin_resumenes", "sin_candidatas"}
_FAILED = {"fallido", "parcial"}
_ID = re.compile(r"mis-[0-9]+")
_EXPERIMENT_ID = re.compile(r"[a-zA-Z0-9][a-zA-Z0-9_.-]*")
_METHODOLOGY_VERSION = 2
_PAGE_SELECTION_MODES = ("baseline", "adaptive")


@dataclass(frozen=True)
class Settings:
    """Parámetros de selección, rasterización y consulta al VLM."""

    model: str | None = None
    dpi: int = 200
    num_ctx: int = 16384
    max_group_pages: int = 3
    max_extra_pages: int = 2
    initial_pages: int = 3
    timeout: int = 240
    prompt_version: str = DEFAULT_PROMPT_VERSION
    page_selection: str = "baseline"

    def __post_init__(self):
        get_prompt_template(self.prompt_version)
        if self.page_selection not in _PAGE_SELECTION_MODES:
            raise ValueError(
                "El modo de selección de páginas debe ser baseline o adaptive"
            )
        for name, value in asdict(self).items():
            if name in {"model", "prompt_version", "page_selection"}:
                continue
            minimum = 0 if name in {"max_extra_pages", "initial_pages"} else 1
            if type(value) is not int or value < minimum:
                raise ValueError(
                    f"{name} debe ser un entero mayor o igual que {minimum}"
                )


def _read_ids(path: Path) -> list[str]:
    ids = {}
    for line, item in enumerate(path.read_text(encoding="utf-8-sig").splitlines(), 1):
        document_id = item.strip()
        if document_id:
            if not _ID.fullmatch(document_id):
                raise ValueError(f"ID inválido en la línea {line} de {path}")
            ids[document_id] = None
    return list(ids)


def _implementation_id() -> str:
    package = Path(__file__).resolve().parents[1]
    sources = {
        path.relative_to(package).as_posix(): sha256(path.read_bytes()).hexdigest()
        for path in sorted(package.rglob("*.py"))
    }
    return "sha256:" + sha256(json.dumps(sources, sort_keys=True).encode()).hexdigest()


def _write_json(path: Path, data: dict) -> None:
    with NamedTemporaryFile(
        mode="w", encoding="utf-8", dir=path.parent, delete=False
    ) as stream:
        temporary = Path(stream.name)
        try:
            json.dump(data, stream, ensure_ascii=False, indent=2)
            stream.write("\n")
            stream.flush()
            temporary.replace(path)
        finally:
            temporary.unlink(missing_ok=True)


def _read_json(path: Path) -> dict:
    return json.loads(path.read_text(encoding="utf-8"))


@contextmanager
def _timed(times: dict, stage: str):
    started = perf_counter()
    try:
        yield
    finally:
        times[stage] = perf_counter() - started


def _category(diagnostic: dict) -> str | None:
    reason = diagnostic.get("motivo", "").lower()
    if ("cuda" in reason and ("out of memory" in reason or "oom" in reason)) or (
        "cuda_error_out_of_memory" in reason
    ):
        return "cuda_oom"
    if "entire prompt removed by truncation" in reason or (
        "context" in reason
        and any(
            word in reason
            for word in ("exceed", "too long", "too large", "maximum", "overflow")
        )
    ):
        return "contexto_excedido"
    if diagnostic.get("metricas", {}).get("done_reason") == "length":
        return "limite_generacion"
    if "codigo_http" in diagnostic:
        return "ollama_http"
    return None


def _process(document_id: str, pdf_dir: Path, config: dict) -> dict:
    started = perf_counter()
    times = {}
    failures = []
    diagnostics = []
    language_diagnostics = []

    def save_diagnostic(item: dict) -> None:
        if item.get("etapa") == "identificacion_idioma":
            language_diagnostics.append(item)
        else:
            diagnostics.append(item)

    record = {
        "id": document_id,
        "pdf": None,
        "coincidencias": [],
        "configuracion": config,
        "candidatas": [],
        "extraccion_visual": None,
        "solicitudes_ollama": diagnostics,
        "diagnosticos_idioma": language_diagnostics,
        "fallos": failures,
        "tiempos_segundos": times,
    }
    stage = "localizacion"
    try:
        with _timed(times, stage):
            number = document_id.removeprefix("mis-")
            matches = sorted(
                path for path in pdf_dir.glob(f"{number}_*.pdf") if path.is_file()
            )
            record["coincidencias"] = [path.name for path in matches]
        if len(matches) != 1:
            record["estado"] = "ambiguo" if matches else "ausente"
            return record

        pdf = matches[0]
        record["pdf"] = pdf.name
        stage = "lectura_texto"
        with _timed(times, stage):
            page_texts = read_pdf_page_texts(pdf)
        stage = "seleccion"
        with _timed(times, stage):
            candidates = select_abstract_pages(
                page_texts,
                initial_pages=config["initial_pages"],
                adaptive=config["page_selection"] == "adaptive",
            )
            record["candidatas"] = [asdict(candidate) for candidate in candidates]

        stage = "extraccion"
        with _timed(times, stage):
            result = extract_visual_abstracts(
                pdf,
                candidates,
                model=config["model"],
                dpi=config["dpi"],
                num_ctx=config["num_ctx"],
                max_group_pages=config["max_group_pages"],
                max_extra_pages=config["max_extra_pages"],
                timeout=config["timeout"],
                prompt_version=config["prompt_version"],
                diagnostic=save_diagnostic,
            )
            record["extraccion_visual"] = {**asdict(result), "partial": result.partial}
            by_pages = {tuple(item["paginas"]): item for item in diagnostics}
            for failure in result.failures:
                diagnostic = by_pages.get(failure.pages, {})
                failures.append(
                    {
                        **asdict(failure),
                        "categoria": _category(diagnostic) or failure.kind.value,
                    }
                )
        if result.failures:
            record["estado"] = "parcial" if result.partial else "fallido"
        elif result.abstracts:
            record["estado"] = "completado"
        else:
            record["estado"] = "sin_resumenes" if candidates else "sin_candidatas"
    except Exception as exc:  # noqa: BLE001
        # Un fallo del documento no debe interrumpir el lote.
        record["estado"] = "fallido"
        detail = getattr(exc, "stderr", None) or str(exc)
        if isinstance(detail, bytes):
            detail = detail.decode("utf-8", errors="replace")
        failures.append(
            {
                "categoria": (
                    "divergencia_paginas"
                    if isinstance(exc, PageCountMismatch)
                    else stage
                ),
                "mensaje": f"Falló la etapa {stage}",
                "detalle_original": detail,
            }
        )
    finally:
        record["tiempo_total_segundos"] = perf_counter() - started
    return record


def _abstract_count(record: dict) -> int:
    return len((record["extraccion_visual"] or {}).get("abstracts", ()))


def _print_result(prefix: str, record: dict, *, omitted: bool = False) -> None:
    action = "Omitido al retomar, resultado guardado" if omitted else "Terminado"
    categories = ", ".join(dict.fromkeys(f["categoria"] for f in record["fallos"]))
    print(
        f"{prefix} {action} · estado={record['estado']} · "
        f"páginas candidatas={len(record['candidatas'])} · "
        f"resúmenes recuperados={_abstract_count(record)} · "
        f"tiempo={record['tiempo_total_segundos']:.2f} s"
        + (f" · categorías de fallo={categories}" if categories else ""),
        flush=True,
    )


def _report(
    records: list[dict],
    processed: int,
    skipped: int,
    retained: int,
    elapsed: float,
    config: dict,
) -> dict:
    durations = sorted(
        item["tiempo_total_segundos"]
        for item in records
        if item["estado"] in _COMPLETED | _FAILED
    )
    return {
        "configuracion": config,
        "solicitados": len(records),
        "procesados": processed,
        "ignorados_completados": skipped,
        "fallos_previos_sin_reintento": retained,
        "ausentes": [item["id"] for item in records if item["estado"] == "ausente"],
        "ambiguos": {
            item["id"]: item["coincidencias"]
            for item in records
            if item["estado"] == "ambiguo"
        },
        "documentos_con_fallos": sum(item["estado"] in _FAILED for item in records),
        "abstracts_recuperados": sum(_abstract_count(item) for item in records),
        "estados": dict(Counter(item["estado"] for item in records)),
        "fallos_por_categoria": dict(
            Counter(
                failure["categoria"] for item in records for failure in item["fallos"]
            )
        ),
        "tiempos_segundos": {
            "corrida": elapsed,
            "total_documentos": sum(durations),
            "promedio": mean(durations) if durations else None,
            "mediana": median(durations) if durations else None,
            "p95": durations[ceil(0.95 * len(durations)) - 1] if durations else None,
        },
    }


def run_experiment(
    ids_file: Path,
    pdf_dir: Path,
    output_dir: Path,
    experiment_id: str,
    settings: Settings,
    *,
    retry_failures: bool = False,
) -> dict:
    """Guarda cada documento y consolida el informe de los IDs solicitados."""
    started = perf_counter()
    if not _EXPERIMENT_ID.fullmatch(experiment_id):
        raise ValueError(
            "El identificador del experimento debe comenzar con una letra o un número y solo puede contener letras ASCII, números, puntos, guiones y guiones bajos"
        )
    ids = _read_ids(ids_file)
    pdf_dir = pdf_dir.resolve()
    if not pdf_dir.is_dir():
        raise ValueError(f"No existe el directorio de PDFs {pdf_dir}")
    config = {
        **asdict(settings),
        "prompt_template_sha256": prompt_template_sha256(settings.prompt_version),
        "model": resolve_vlm_model(settings.model),
        "ollama_host": resolve_visual_ollama_host(),
        "directorio_pdfs": str(pdf_dir),
        "experimento": experiment_id,
        "implementacion": _implementation_id(),
        "version_metodologia": _METHODOLOGY_VERSION,
    }
    experiment_dir = output_dir / experiment_id
    experiment_dir.mkdir(parents=True, exist_ok=True)
    with (experiment_dir / ".bloqueo").open("a") as lock:
        try:
            flock(lock, LOCK_EX | LOCK_NB)
        except BlockingIOError as exc:
            raise ValueError("Ya hay una corrida activa para este experimento") from exc
        manifest = experiment_dir / "configuracion.json"
        documents = experiment_dir / "documentos"
        if manifest.exists():
            previous_manifest = _read_json(manifest)
            previous_config = previous_manifest.get("configuracion", {})
            if previous_config.get("implementacion") != config["implementacion"]:
                raise ValueError(
                    "La implementación difiere de la guardada o no está identificada. "
                    "Usa otro identificador de experimento."
                )
            if previous_config != config or previous_manifest.get("ids") != ids:
                raise ValueError(
                    "La configuración difiere de la guardada. Usa otro identificador de experimento."
                )
        elif documents.exists():
            raise ValueError(
                "Falta la configuración del experimento. Usa otro identificador."
            )
        else:
            started_at = datetime.now(timezone.utc).isoformat()
            _write_json(
                manifest,
                {
                    "configuracion": config,
                    "ids": ids,
                    "metadatos": {
                        "inicio_utc": started_at,
                        "digest_modelo": read_visual_model_digest(
                            config["ollama_host"], config["model"]
                        ),
                    },
                },
            )
        documents.mkdir(exist_ok=True)

        records = []
        processed = skipped = retained = 0
        for position, document_id in enumerate(ids, 1):
            prefix = f"[{position}/{len(ids)}] {document_id}"
            destination = documents / f"{document_id}.json"
            if destination.exists():
                previous = _read_json(destination)
                if previous["configuracion"] != config:
                    raise ValueError(
                        f"La configuración guardada de {document_id} difiere del experimento"
                    )
                if previous["estado"] in _COMPLETED:
                    records.append(previous)
                    skipped += 1
                    _print_result(prefix, previous, omitted=True)
                    continue
                if previous["estado"] in _FAILED and not retry_failures:
                    records.append(previous)
                    retained += 1
                    _print_result(prefix, previous, omitted=True)
                    continue
            print(f"{prefix} Iniciando el procesamiento", flush=True)
            record = _process(document_id, pdf_dir, config)
            _write_json(destination, record)
            records.append(record)
            processed += record["estado"] not in {"ausente", "ambiguo"}
            _print_result(prefix, record)
        report = _report(
            records, processed, skipped, retained, perf_counter() - started, config
        )
        _write_json(experiment_dir / "informe.json", report)
    return report


class _Parser(argparse.ArgumentParser):
    def error(self, _message):
        self.exit(2, "Argumentos inválidos. Consulta --help para ver el uso.\n")


def main(argv: list[str] | None = None) -> int:
    parser = _Parser(
        usage=argparse.SUPPRESS,
        description=(
            "Ejecuta en lote la extracción visual experimental de resúmenes.\n\n"
            "Uso: python -m pdfsum.experiments.visual_abstracts "
            "ids pdfs salida experimento [opciones]"
        ),
        formatter_class=argparse.RawDescriptionHelpFormatter,
        add_help=False,
    )
    parser.add_argument_group("Ayuda").add_argument(
        "-h", "--help", action="help", help="Muestra esta ayuda."
    )
    arguments = parser.add_argument_group("Argumentos obligatorios")
    arguments.add_argument("ids", type=Path, help="Archivo TXT con un ID por línea.")
    arguments.add_argument("pdfs", type=Path, help="Directorio de los PDFs.")
    arguments.add_argument(
        "salida", type=Path, help="Directorio para los experimentos."
    )
    arguments.add_argument("experimento", help="Identificador del experimento.")
    options = parser.add_argument_group("Opciones")
    options.add_argument("--model", help="Modelo VLM de Ollama.")
    options.add_argument(
        "--prompt-version",
        choices=PROMPT_VERSIONS,
        default=DEFAULT_PROMPT_VERSION,
        help="Versión del prompt de extracción visual (PROMPT-00).",
    )
    options.add_argument(
        "--dpi", type=int, default=200, help="Resolución de las imágenes (200)."
    )
    options.add_argument(
        "--num-ctx",
        type=int,
        default=16384,
        help="Ventana de contexto en tokens (16384).",
    )
    options.add_argument(
        "--max-group-pages",
        type=int,
        default=3,
        help="Máximo de páginas por grupo inicial (3).",
    )
    options.add_argument(
        "--max-extra-pages",
        type=int,
        default=2,
        help="Máximo de páginas adicionales por grupo (2).",
    )
    options.add_argument(
        "--page-selection",
        choices=_PAGE_SELECTION_MODES,
        default="baseline",
        help="Modo de selección de páginas candidatas (baseline).",
    )
    options.add_argument(
        "--initial-pages",
        type=int,
        default=3,
        help=(
            "Número de páginas iniciales en baseline o de cada extremo "
            "en adaptive si no hay encabezados (3)."
        ),
    )
    options.add_argument(
        "--timeout",
        type=int,
        default=240,
        help="Tiempo de espera por solicitud a Ollama en segundos (240).",
    )
    options.add_argument(
        "--retry-failures",
        action="store_true",
        help="Reintenta documentos fallidos o parciales.",
    )
    args = parser.parse_args(argv)
    try:
        run_experiment(
            args.ids,
            args.pdfs,
            args.salida,
            args.experimento,
            Settings(
                model=args.model,
                dpi=args.dpi,
                num_ctx=args.num_ctx,
                max_group_pages=args.max_group_pages,
                max_extra_pages=args.max_extra_pages,
                initial_pages=args.initial_pages,
                timeout=args.timeout,
                prompt_version=args.prompt_version,
                page_selection=args.page_selection,
            ),
            retry_failures=args.retry_failures,
        )
    except OSError as exc:
        print(
            f"No se pudo acceder a los archivos del experimento ({exc.filename or args.salida}).",
            file=sys.stderr,
        )
        return 2
    except (UnicodeError, json.JSONDecodeError):
        print(
            "No se pudo leer un archivo del experimento en el formato esperado.",
            file=sys.stderr,
        )
        return 2
    except ValueError as exc:
        print(exc, file=sys.stderr)
        return 2
    print(
        f"Informe guardado en {args.salida / args.experimento / 'informe.json'}",
        flush=True,
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
