"""Lee referencias y resultados persistidos para la evaluación multilingüe."""

from __future__ import annotations

import json
import math
import re
from collections import defaultdict
from collections.abc import Callable
from collections.abc import Set as AbstractSet
from dataclasses import dataclass, field
from hashlib import sha256
from pathlib import Path

from ..abstract_consolidation import Candidate
from ..workspace import _validate_doc_id
from .evaluate_visual_abstracts import _load_base

VALIDATION = ("confirmada", "provisional", "sin_auditar")
AUDIT_COVERAGE = ("completa", "parcial", "sin_auditar")
AUDIT_DECISIONS = ("FP_confirmado", "referencia_incompleta", "inconcluso")
FORMATS = ("lexico", "lexico-llm", "visual", "csv-historico")


@dataclass
class Original:
    """Candidato o referencia con su registro original."""

    value: Candidate
    data: dict


@dataclass
class Extraction:
    """Resultado operativo guardado, con todos sus candidatos."""

    items: list[Original] = field(default_factory=list)
    state: str = "no_procesado"
    seconds: float | None = None
    failures: list[dict] = field(default_factory=list)
    metadata: dict = field(default_factory=dict)


def _required_text(value, label: str) -> str:
    if not isinstance(value, str) or not value.strip():
        raise ValueError(f"El campo {label} debe contener texto")
    return value


def document_id(value) -> str:
    value = _original_document_id(value)
    return f"mis-{value}" if re.fullmatch(r"[0-9]+", value) else value


def _original_document_id(value) -> str:
    return _validate_doc_id(_required_text(value, "ID"))


def _object(data, label: str) -> dict:
    if not isinstance(data, dict):
        raise TypeError(f"Se esperaba un objeto en {label}")
    return data


def _objects(data, label: str) -> list[dict]:
    if not isinstance(data, list):
        raise TypeError(f"Se esperaba una lista en {label}")
    return [_object(item, label) for item in data]


def _read(path: Path) -> dict:
    return _object(json.loads(path.read_text(encoding="utf-8-sig")), str(path))


def _pages(pages) -> tuple[int, ...]:
    if not isinstance(pages, list) or any(
        type(page) is not int or page < 1 for page in pages
    ):
        raise ValueError("Las páginas físicas deben ser enteros positivos")
    return tuple(pages)


def _language(value) -> str:
    return _required_text(value, "idioma").strip().lower()


def _seconds(value) -> float | None:
    if value is not None and (
        type(value) not in (int, float) or not math.isfinite(value) or value < 0
    ):
        raise ValueError("El tiempo original debe ser un número finito y no negativo")
    return value


def load_reference(path: Path) -> tuple[dict, dict[str, tuple[dict, list[Original]]]]:
    contents = path.read_bytes()
    root = _object(json.loads(contents.decode("utf-8-sig")), str(path))
    source_metadata = {}
    if "documents" in root:
        source_metadata = {
            key: value for key, value in root.items() if key != "documents"
        }
        root = _candidate_reference(root)
    version = _required_text(root.get("version"), "version")
    documents = {}
    for entry in _objects(root.get("documentos"), "documentos de referencia"):
        key = document_id(entry.get("id"))
        if key in documents:
            raise ValueError(f"ID de documento repetido en la referencia: {key}")
        if entry.get("auditoria") not in AUDIT_COVERAGE:
            raise ValueError(f"Estado de auditoría inválido para {key}")
        digest = entry.get("sha256_pdf")
        if digest is not None and (
            not isinstance(digest, str) or not re.fullmatch(r"[0-9a-fA-F]{64}", digest)
        ):
            raise ValueError(f"SHA-256 del PDF inválido para {key}")
        abstracts = []
        ids = set()
        for item in _objects(entry.get("abstracts"), f"resúmenes de {key}"):
            item_id = _required_text(item.get("id"), "ID de resumen")
            if item_id in ids or item.get("validacion") not in VALIDATION:
                raise ValueError(
                    f"ID repetido o estado de validación inválido para {key}/{item_id}"
                )
            if "header" not in item or (
                item["header"] is not None and not isinstance(item["header"], str)
            ):
                raise ValueError(f"Encabezado inválido para {key}/{item_id}")
            ids.add(item_id)
            candidate = Candidate(
                item_id,
                _language(item.get("lang")),
                _required_text(item.get("text"), "text"),
                _pages(item.get("pages", [])),
            )
            abstracts.append(Original(candidate, item))
        documents[key] = (entry, abstracts)
    return {
        "version": version,
        "sha256": sha256(contents).hexdigest(),
        "archivo": str(path),
        **({"metadatos_originales": source_metadata} if source_metadata else {}),
    }, documents


def _candidate_reference(root: dict) -> dict:
    """Adapta el inventario provisional sin sustituir sus campos originales."""
    if (
        root.get("schema_version") != 2
        or root.get("validation_status") != "provisional"
    ):
        raise ValueError("Se esperaba un inventario provisional con schema_version 2")
    documents = []
    for entry in _objects(root["documents"], "documents"):
        if entry.get("validation_status") != "pendiente_revision_integral":
            raise ValueError("Estado de revisión integral desconocido en el inventario")
        abstracts = []
        for item in _objects(entry.get("abstracts"), "abstracts"):
            if item.get("validation_status") != "pendiente_revision_final":
                raise ValueError(
                    "Estado de revisión final desconocido en el inventario"
                )
            abstracts.append(
                {**item, "id": item.get("abstract_id"), "validacion": "provisional"}
            )
        documents.append(
            {
                **entry,
                "id": entry.get("doc_id"),
                "auditoria": "sin_auditar",
                "sha256_pdf": entry.get("pdf_sha256"),
                "abstracts": abstracts,
            }
        )
    return {"version": root.get("reference_version"), "documentos": documents}


def load_audit(path: Path | None) -> tuple[dict | None, dict[tuple[str, ...], dict]]:
    if path is None:
        return None, {}
    contents = path.read_bytes()
    root = _object(json.loads(contents.decode("utf-8-sig")), str(path))
    actions = {}
    for item in _objects(root.get("decisiones"), "decisiones de auditoría"):
        level = item.get("nivel")
        if (
            level not in ("bruta", "CONS-01", "CONS-02")
            or item.get("decision") not in AUDIT_DECISIONS
        ):
            raise ValueError("Nivel o decisión de auditoría inválidos")
        key = (
            _required_text(item.get("fuente"), "fuente"),
            document_id(item.get("documento")),
            level,
            _required_text(item.get("candidato"), "candidato")
            if level == "bruta"
            else _language(item.get("idioma")),
        )
        if key in actions:
            raise ValueError(f"Decisión de auditoría repetida para {'/'.join(key)}")
        _required_text(item.get("evidencia"), "evidencia de auditoría")
        actions[key] = item
    return {"archivo": str(path), "sha256": sha256(contents).hexdigest()}, actions


def _items(values, *, visual: bool = False) -> list[Original]:
    result = []
    for index, data in enumerate(_objects(values, "candidatos"), 1):
        body = _object(data.get("abstract"), "resumen visual") if visual else data
        text = body.get("text")
        if not isinstance(text, str):
            raise TypeError(f"Texto inválido en el candidato {index}")
        lang = body.get("lang")
        candidate = Candidate(
            str(index),
            "und"
            if lang is None or (isinstance(lang, str) and not lang.strip())
            else _language(lang),
            text,
            _pages(data.get("pages", []))
            if data.get("page_method") != "incierta"
            else (),
        )
        result.append(Original(candidate, data))
    return result


def _visual(path: Path) -> tuple[dict, dict[str, Extraction]]:
    manifest = _read(path / "configuracion.json")
    ids = manifest.get("ids")
    if not isinstance(ids, list):
        raise TypeError("El manifiesto visual debe contener una lista de IDs")
    for saved_id in ids:
        document_id(saved_id)
    documents_dir = path / "documentos"
    additional = sorted({file.stem for file in documents_dir.glob("*.json")} - set(ids))
    documents = {}
    for stored_id in [*ids, *additional]:
        key = document_id(stored_id)
        if key in documents:
            raise ValueError(f"ID duplicado en el manifiesto visual: {key}")
        saved = documents_dir / f"{stored_id}.json"
        if not saved.exists():
            documents[key] = Extraction()
            continue
        record = _read(saved)
        state = record.get("estado")
        if document_id(record.get("id")) != key or state not in (
            "completado",
            "sin_resumenes",
            "sin_candidatas",
            "parcial",
            "fallido",
            "ausente",
            "ambiguo",
        ):
            raise ValueError(f"ID o estado inválido en {saved}")
        raw = record.get("extraccion_visual")
        if raw is None and state in ("fallido", "ausente", "ambiguo"):
            raw = {"abstracts": []}
        raw = _object(raw, str(saved))
        items = _items(raw.get("abstracts"), visual=True)
        failures = _objects(
            record.get("fallos", raw.get("failures", [])), "fallos visuales"
        )
        metadata = {k: v for k, v in record.items() if k != "extraccion_visual"}
        metadata["extraccion_visual"] = {
            k: v for k, v in raw.items() if k != "abstracts"
        }
        documents[key] = Extraction(
            items,
            state,
            _seconds(record.get("tiempo_total_segundos")),
            failures,
            metadata,
        )
    report_path = path / "informe.json"
    if report_path.is_file():
        manifest = {**manifest, "informe_original": _read(report_path)}
    return {**manifest, "archivos_fuera_manifiesto": additional}, documents


def _batch_records(path: Path | None) -> tuple[dict, list[dict]]:
    if path is None:
        return {}, []
    root = _read(path)
    if "documents" in root:
        rows = _objects(root["documents"], "documentos del lote")
        return {key: value for key, value in root.items() if key != "documents"}, rows
    return {}, [root]


def _batch_events(
    path: Path | None,
    run_id: str | None,
    key_for_id: Callable[[str], str] = document_id,
) -> dict[str, list[dict]]:
    events = defaultdict(list)
    if path is None:
        return events
    with path.open(encoding="utf-8-sig") as stream:
        for line in stream:
            if not line.strip():
                continue
            record = _object(json.loads(line), "evento")
            if record.get("doc_id") is not None and (
                run_id is None or record.get("run_id") == run_id
            ):
                events[key_for_id(record["doc_id"])].append(record)
    if run_id is None:
        runs = {
            record.get("run_id") for records in events.values() for record in records
        }
        if len(runs) > 1:
            raise ValueError(
                "El archivo de eventos contiene varias corridas. Indica su reporte con run_id"
            )
    return events


def _batch(
    path: Path,
    report: Path | None,
    events_file: Path | None,
    *,
    key_for_id: Callable[[str], str] = document_id,
) -> tuple[dict, dict[str, Extraction]]:
    if path.is_dir():
        candidates_dir = path / "abstracts" if (path / "abstracts").is_dir() else path
        workspace = (
            path.parent if candidates_dir == path and path.name == "abstracts" else path
        )
        default_report = workspace / "summaries" / "report.json"
        report = report or (default_report if default_report.is_file() else None)
        files = sorted(candidates_dir.glob("*.json"))
        metadata, rows = _batch_records(report)
    else:
        files = []
        metadata, rows = _batch_records(path)
        if report is not None:
            report_metadata, report_rows = _batch_records(report)
            rows_by_id = {key_for_id(row.get("doc_id")): row for row in report_rows}
            if len(rows_by_id) != len(report_rows):
                raise ValueError("Hay IDs repetidos en el reporte del lote")
            rows = [
                _merge_artifact(row, rows_by_id.pop(key_for_id(row.get("doc_id")), {}))
                for row in rows
            ] + list(rows_by_id.values())
            metadata = {**metadata, **report_metadata}
        elif "run_id" in metadata:
            report = path
    if (
        events_file is None
        and report is not None
        and (report.parent / "events.jsonl").is_file()
    ):
        events_file = report.parent / "events.jsonl"
    events = _batch_events(events_file, metadata.get("run_id"), key_for_id)
    records = {}
    for row in rows:
        key = key_for_id(row.get("doc_id"))
        if key in records:
            raise ValueError(f"ID repetido en el reporte del lote: {key}")
        records[key] = row
    artifacts = set()
    for saved in files:
        if report is not None and saved.resolve() == report.resolve():
            continue
        data = _read(saved)
        key = key_for_id(data.get("doc_id"))
        if key in artifacts:
            raise ValueError(f"ID repetido en los artefactos del lote: {key}")
        artifacts.add(key)
        records[key] = _merge_artifact(data, records.get(key, {}))
    documents = {}
    for key in dict.fromkeys([*records, *events]):
        row = records.get(key, {})
        event_list = events.get(key, [])
        terminal = next(
            (
                event
                for event in reversed(event_list)
                if event.get("event")
                in (
                    "document_completed",
                    "document_failed",
                    "document_started",
                )
            ),
            {},
        )
        details = _object(
            row.get("abstract_extraction", {}), "diagnóstico de extracción"
        )
        failures = [
            event
            for event in event_list
            if event.get("event") in ("document_failed", "abstract_refine_fallback")
        ]
        if details.get("fallback") and not any(
            event.get("event") == "abstract_refine_fallback" for event in failures
        ):
            failures.append(details)
        values = row.get("ai_extracted_abstract", row.get("abstracts"))
        if values is None and row.get("status") == "found":
            failures.append({"categoria": "artefacto_ausente"})
        items = _items(values if values is not None else [])
        if terminal.get("event") == "document_failed" or (
            values is None and row.get("status") == "found"
        ):
            state = "parcial" if items else "fallido"
        elif failures and (values is not None or row):
            state = "parcial"
        elif values is not None or row.get("status") == "not_found":
            state = "completado" if items else "sin_resumenes"
        else:
            state = "no_procesado"
        seconds = terminal.get(
            "seconds", row.get("tiempo_total_segundos", row.get("seconds"))
        )
        row_metadata = {
            k: v
            for k, v in row.items()
            if k not in ("ai_extracted_abstract", "abstracts")
        }
        documents[key] = Extraction(
            items,
            state,
            _seconds(seconds),
            failures,
            {**row_metadata, "eventos": event_list},
        )
    return {
        **metadata,
        "reporte": str(report) if report else None,
        "eventos": str(events_file) if events_file else None,
    }, documents


def _merge_artifact(artifact: dict, row: dict) -> dict:
    key = "ai_extracted_abstract"
    original = artifact.get(key, artifact.get("abstracts"))
    checkpoint = row.get(key, row.get("abstracts"))
    if original is not None and checkpoint is not None and original != checkpoint:
        raise ValueError(
            f"El artefacto y el reporte difieren para {artifact['doc_id']}"
        )
    return {**artifact, **row}


def _lexical_benchmark(
    rows: list, path: Path, report: Path | None, events_file: Path | None
) -> tuple[dict, dict[str, Extraction]]:
    report_path = report or path.with_name("informe.json")
    aggregate = _read(report_path) if report or report_path.is_file() else None
    events = _batch_events(events_file, (aggregate or {}).get("run_id"))
    documents = {}
    for row in _objects(rows, str(path)):
        stored_id = row.get("id")
        key = document_id(str(stored_id) if type(stored_id) is int else stored_id)
        if key in documents:
            raise ValueError(f"ID repetido en el benchmark léxico: {key}")
        state = _required_text(row.get("estado"), "estado")
        metadata = {
            field: value for field, value in row.items() if field != "abstracts"
        }
        if key in events:
            metadata["eventos"] = events[key]
        for time_key in ("tiempo_total", "tiempo_lectura", "tiempo_extraccion"):
            _seconds(row.get(time_key))
        failures = _objects(row.get("fallos", []), "fallos del benchmark léxico")
        if not failures and (
            row.get("error") or state.startswith(("error", "fallo", "fallid"))
        ):
            failures = [{"estado": state, "detalle": row.get("error")}]
        values = row.get("abstracts", [] if state == "fallido" else None)
        documents[key] = Extraction(
            _items(values),
            state,
            row.get("tiempo_total"),
            failures,
            metadata,
        )
    return {
        "documentos": str(path),
        "informe_original": aggregate,
    }, documents


def _lexical(
    path: Path, report: Path | None, events: Path | None
) -> tuple[dict, dict[str, Extraction]]:
    benchmark = path / "documentos.json" if path.is_dir() else path
    if benchmark.name == "documentos.json" and benchmark.is_file():
        stored = json.loads(benchmark.read_text(encoding="utf-8-sig"))
        if isinstance(stored, list):
            return _lexical_benchmark(stored, benchmark, report, events)
    return _batch(path, report, events)


def _lexical_llm(
    path: Path,
    report: Path | None,
    events: Path | None,
    reference_ids: AbstractSet[str],
) -> tuple[dict, dict[str, Extraction]]:
    metadata, original = _batch(path, report, events, key_for_id=_original_document_id)
    documents = {}
    for raw_id, extraction in original.items():
        number, separator, title = raw_id.partition("_")
        key = document_id(raw_id)
        if separator and re.fullmatch(r"[0-9]+", number):
            if not title.strip("_ ") or re.match(r"[0-9]+(?:_|$)", title):
                raise ValueError(f"ID ambiguo en lexico-llm: {raw_id!r}")
            key = f"mis-{number}"
            if raw_id in reference_ids:
                if key in reference_ids:
                    raise ValueError(
                        f"ID ambiguo en lexico-llm: {raw_id!r} coincide con dos IDs "
                        f"de referencia ({raw_id!r} y {key!r})"
                    )
                key = raw_id
        if key in documents:
            previous = documents[key].metadata["doc_id"]
            raise ValueError(
                f"Colisión de IDs en lexico-llm: {previous!r} y {raw_id!r} "
                f"se corresponden con {key!r}"
            )
        extraction.metadata["doc_id"] = raw_id
        documents[key] = extraction
    return metadata, documents


def load_source(
    kind: str,
    path: Path,
    report: Path | None = None,
    events: Path | None = None,
    *,
    reference_ids: AbstractSet[str] = frozenset(),
) -> tuple[dict, dict[str, Extraction]]:
    if kind == "visual":
        metadata, documents = _visual(path)
    elif kind == "lexico":
        metadata, documents = _lexical(path, report, events)
    elif kind == "lexico-llm":
        metadata, documents = _lexical_llm(path, report, events, reference_ids)
    elif kind == "csv-historico":
        contents = path.read_bytes()
        documents = {}
        for key, row in _load_base(contents).items():
            values = [
                {"lang": lang, "text": row[f"extraido {lang}"]}
                for lang in ("pt", "en")
                if row[f"extraido {lang}"].strip()
            ]
            documents[key] = Extraction(
                _items(values),
                "estado_operativo_desconocido",
                metadata={"fila_csv": row},
            )
        metadata = {
            "sha256": sha256(contents).hexdigest(),
            "limitacion": "El CSV histórico guarda un campo por idioma y carece de orden entre idiomas y tiempos operativos.",
        }
    else:
        raise ValueError(f"Formato de fuente desconocido: {kind}")
    return {"formato": kind, "ruta": str(path), "metadatos": metadata}, documents
