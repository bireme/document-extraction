"""Genera un lote evaluable con idiomas derivados de resúmenes guardados."""

from __future__ import annotations

import argparse
import json
import sys
from dataclasses import asdict
from pathlib import Path
from subprocess import SubprocessError
from tempfile import TemporaryDirectory

from ..abstract_language import LANGUAGE_METHOD_VERSION, analyze_abstract_language
from ..abstract_page_selection import select_abstract_pages
from ..adapters.pdf_metadata import read_pdf_page_texts
from .evaluate_visual_abstracts import _load_ids, _load_visual, _read_object


def _write_json(path: Path, data: dict) -> None:
    path.write_text(
        json.dumps(data, ensure_ascii=False, indent=2) + "\n", encoding="utf-8"
    )


def _restore_page_headers(record: dict, pdf_dir: Path) -> None:
    missing = [
        candidate
        for candidate in record.get("candidatas", ())
        if "headers" not in candidate
    ]
    if not missing:
        return

    status = {
        "estado": "pdf_ausente",
        "paginas": [candidate["page"] for candidate in missing],
    }
    record["recuperacion_encabezados"] = status
    filename = record.get("pdf")
    if not filename or Path(filename).name != filename:
        return
    pdf = pdf_dir / filename
    if not pdf.is_file():
        return
    try:
        texts = read_pdf_page_texts(pdf)
    except (OSError, SubprocessError, ValueError):
        status["estado"] = "lectura_fallida"
        return
    if any(not 1 <= page <= len(texts) for page in status["paginas"]):
        status["estado"] = "divergencia_paginas"
        return

    recovered = {
        candidate.page: [asdict(header) for header in candidate.headers]
        for candidate in select_abstract_pages(
            texts, initial_pages=0, include_continuations=False
        )
    }
    for candidate in missing:
        candidate["headers"] = recovered.get(candidate["page"], [])
    status["estado"] = "recuperado"


def _identify_document(record: dict, findings: list[dict]) -> list[dict]:
    page_languages = {
        candidate["page"]: {header["lang"] for header in candidate.get("headers", ())}
        for candidate in record.get("candidatas", ())
    }
    changes = []
    for index, finding in enumerate(findings, start=1):
        abstract = finding["abstract"]
        previous = abstract["lang"]
        declared = finding.get("declared_lang")
        if declared is None:
            declared = previous
        decision = analyze_abstract_language(
            abstract["text"],
            header=abstract.get("header") or "",
            declared_lang=declared,
            page_languages=(
                lang
                for page in finding.get("pages", ())
                for lang in page_languages.get(page, ())
            ),
        )
        evidence = asdict(decision.evidence)
        abstract["lang"] = decision.lang
        finding.update(
            declared_lang=declared,
            language_method=decision.method,
            language_evidence=evidence,
        )
        if decision.lang != previous:
            changes.append(
                {
                    "id": record["id"],
                    "resumen": index,
                    "idioma_anterior": previous,
                    "idioma_vlm": declared,
                    "idioma_final": decision.lang,
                    "metodo": decision.method,
                    "evidencia": evidence,
                }
            )
    return changes


def derive_languages(
    experiment: Path, output: Path, *, pdf_dir: Path | None = None
) -> dict:
    """Identifica los idiomas del lote persistido y publica una copia evaluable."""
    experiment = experiment.resolve()
    requested_output, output = output, output.resolve()
    if output.is_relative_to(experiment) or experiment.is_relative_to(output):
        raise ValueError("La salida debe quedar fuera del directorio del experimento")
    if output.exists() or requested_output.is_symlink():
        raise FileExistsError(f"El directorio de salida ya existe ({requested_output})")
    if pdf_dir is not None:
        pdf_dir = pdf_dir.resolve()
        if not pdf_dir.is_dir():
            raise ValueError(
                f"El directorio de los PDFs originales no existe ({pdf_dir})"
            )

    manifest = _read_object(experiment / "configuracion.json")
    ids = _load_ids(manifest)
    metadata = manifest.get("metadatos") or {}
    derivation = {
        "directorio_origen": experiment.name,
        "version_metodo": LANGUAGE_METHOD_VERSION,
    }
    manifest["metadatos"] = {**metadata, "identificacion_idioma": derivation}
    report = {**derivation, "resumenes": 0, "cambios": []}

    output.parent.mkdir(parents=True, exist_ok=True)
    with TemporaryDirectory(prefix=".idiomas-", dir=output.parent) as temporary:
        staging = Path(temporary) / "lote"
        documents = staging / "documentos"
        documents.mkdir(parents=True)
        for document_id in ids:
            record, findings = _load_visual(experiment, document_id)
            if record["estado"] == "no_procesado":
                continue
            if pdf_dir is not None:
                _restore_page_headers(record, pdf_dir)
            report["resumenes"] += len(findings)
            report["cambios"].extend(_identify_document(record, findings))
            _write_json(documents / f"{document_id}.json", record)
        _write_json(staging / "configuracion.json", manifest)
        _write_json(staging / "cambios_idioma.json", report)
        output.mkdir()
        staging.replace(output)
    return report


class _Parser(argparse.ArgumentParser):
    def error(self, _message):
        self.exit(2, "Argumentos inválidos. Consulta --help para ver el uso.\n")


def main(argv: list[str] | None = None) -> int:
    parser = _Parser(
        usage=argparse.SUPPRESS,
        description=(
            "Identifica los idiomas de un experimento visual guardado.\n\n"
            "Uso: python -m pdfsum.experiments.identify_visual_abstract_languages "
            "experimento salida [--pdf-dir DIRECTORIO]"
        ),
        formatter_class=argparse.RawDescriptionHelpFormatter,
        add_help=False,
    )
    parser.add_argument_group("Ayuda").add_argument(
        "-h", "--help", action="help", help="Muestra esta ayuda."
    )
    arguments = parser.add_argument_group("Argumentos obligatorios")
    arguments.add_argument(
        "experimento", type=Path, help="Directorio del lote original."
    )
    arguments.add_argument(
        "salida", type=Path, help="Directorio nuevo para el lote derivado."
    )
    parser.add_argument_group("Opciones").add_argument(
        "--pdf-dir",
        type=Path,
        metavar="DIRECTORIO",
        help="Directorio de los PDFs originales para recuperar encabezados faltantes.",
    )
    args = parser.parse_args(argv)
    try:
        report = derive_languages(args.experimento, args.salida, pdf_dir=args.pdf_dir)
    except FileExistsError:
        print(f"El directorio de salida ya existe ({args.salida}).", file=sys.stderr)
        return 2
    except OSError as exc:
        print(
            f"No se pudo acceder a los archivos del lote ({exc.filename or args.salida}).",
            file=sys.stderr,
        )
        return 2
    except (UnicodeError, json.JSONDecodeError, TypeError, KeyError):
        print("Un archivo del lote tiene un formato inválido.", file=sys.stderr)
        return 2
    except ValueError as exc:
        print(exc, file=sys.stderr)
        return 2
    print(f"Cambios de idioma guardados: {len(report['cambios'])} ({args.salida})")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
