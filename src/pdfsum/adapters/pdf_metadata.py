"""Extracción de metadata embebida del PDF (adaptador, capa externa).

Lee el document-info del PDF vía `pdfinfo` (poppler-utils, requisito duro
ya existente del proyecto) y lo normaliza a un dict plano para el dominio
(bibframe.merge_bib_sources). Tolerante a fallos: binario ausente, PDF
corrupto, timeout o campos vacíos -> dict vacío o parcial, nunca lanza.
"""

from __future__ import annotations

import subprocess
from pathlib import Path

# Campos de pdfinfo -> clave normalizada del dict resultado.
_FIELDS = {
    "Title": "title",
    "Subject": "subject",
    "Author": "author",
    "Keywords": "keywords",
    "CreationDate": "creation_date",
    "Pages": "pages",
}


def read_pdf_info(path: str, timeout: int = 15) -> dict:
    """Metadata embebida del PDF como dict normalizado (posiblemente vacío).

    Claves: title, subject, author, keywords, creation_date, pages.
    Solo incluye claves con valor no vacío.
    """
    try:
        proc = subprocess.run(
            ["pdfinfo", str(path)],
            capture_output=True,
            text=True,
            timeout=timeout,
            check=False,
        )
    except (OSError, subprocess.SubprocessError):
        return {}
    if proc.returncode != 0:
        return {}

    out: dict = {}
    for line in proc.stdout.splitlines():
        if ":" not in line:
            continue
        key, _, value = line.partition(":")
        norm = _FIELDS.get(key.strip())
        if not norm:
            continue
        value = value.strip()
        if not value:
            continue
        if norm == "pages":
            try:
                out[norm] = int(value)
            except ValueError:
                continue
        else:
            out[norm] = value
    return out


class PageCountMismatch(ValueError):
    """El texto nativo y el PDF tienen cantidades de páginas distintas."""


def read_pdf_page_texts(pdf: Path) -> list[str]:
    """Lee el texto nativo y comprueba su correspondencia con las páginas físicas."""
    physical_pages = read_pdf_info(str(pdf)).get("pages", 0)
    if physical_pages < 1:
        raise ValueError("No se pudo determinar la cantidad de páginas físicas")
    native = subprocess.run(
        ["pdftotext", "-enc", "UTF-8", str(pdf), "-"],
        check=True,
        capture_output=True,
        encoding="utf-8",
        timeout=120,
    ).stdout
    if not native.endswith("\f"):
        raise ValueError("Poppler no devolvió las fronteras de las páginas físicas")
    pages = native[:-1].split("\f")
    if len(pages) != physical_pages:
        raise PageCountMismatch(
            f"Poppler separó {len(pages)} páginas de texto y el PDF tiene "
            f"{physical_pages} páginas físicas"
        )
    return pages
