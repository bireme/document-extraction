"""Pruebas de trazabilidad y calidad de la evaluación multilingüe V2."""

import csv
import io
import itertools
import json
import tempfile
import unittest
from contextlib import redirect_stderr, redirect_stdout
from hashlib import sha256
from pathlib import Path

from pdfsum.abstract_consolidation import Candidate, Overlap
from pdfsum.experiments.abstract_evaluation import (
    DEFAULT_WEIGHTS,
    _assignment,
    evaluate_document,
    summarize,
)
from pdfsum.experiments.abstract_evaluation_inputs import (
    Extraction,
    Original,
    load_reference,
    load_source,
)
from pdfsum.experiments.evaluate_abstracts import main
from pdfsum.experiments.evaluate_visual_abstracts import _REQUIRED

SPANISH = (
    "Evaluamos la cobertura de vacunación en comunidades rurales durante cuatro años."
)
ENGLISH = "A retrospective cohort assessed admissions and reported rates of recovery."
PORTUGUESE = (
    "Estudo longitudinal avaliou a cobertura da vacinação e o acesso aos serviços."
)
JAPANESE = "東京都内の住民を対象とした健康調査を行った。"
OTHER = "ZXQ9# F1!% 1234059876$ ### ---- ? -= xxyyz 98765& ABCDEF " * 3


def ref(id_, lang, text, pages=(), validation="confirmada"):
    return Original(
        Candidate(id_, lang, text, pages),
        {
            "id": id_,
            "lang": lang,
            "text": text,
            "pages": list(pages),
            "validacion": validation,
            "header": "Original",
        },
    )


def candidate(id_, lang, text, pages=()):
    return Original(Candidate(id_, lang, text, pages), {"lang": lang, "text": text})


def evaluate(
    references,
    findings,
    coverage="completa",
    state="completado",
    audit=None,
    weights=None,
):
    failures = [{"categoria": "lectura"}] if state in ("fallido", "parcial") else []
    return evaluate_document(
        {"auditoria": coverage},
        references,
        Extraction(findings, state, 2.0, failures),
        weights if weights is not None else DEFAULT_WEIGHTS,
        Overlap(),
        lambda level, key: (audit or {}).get((level, key)),
    )


class TestEvaluacionMultilingue(unittest.TestCase):
    def test_penalidad_observada_baja_no_resuelve_comparacion_con_pendientes(self):
        references = [ref("a", "es", SPANISH)]
        weights = {**DEFAULT_WEIGHTS, "Tx_MM": 9}
        known = evaluate(references, [], weights=weights)
        uncertain = evaluate(
            references,
            [
                candidate("1", "es", SPANISH),
                candidate("2", "ar", OTHER),
                candidate("3", "ja", JAPANESE),
                candidate("4", "es", SPANISH),
            ],
            weights=weights,
        )
        for level in ("bruta", "CONS-01", "CONS-02"):
            earlier = summarize({"d": known})["niveles"][level]
            later = summarize({"d": uncertain})["niveles"][level]
            self.assertEqual(
                (
                    earlier["penalidad_minima_conocida"],
                    earlier["limite_superior_penalidad"],
                ),
                (1, 1),
            )
            self.assertFalse(earlier["comparacion_provisional"])
            self.assertLess(later["penalidad"], earlier["penalidad"])
            self.assertEqual(later["penalidad_minima_conocida"], 0)
            self.assertEqual(later["limite_superior_penalidad"], 18)
            self.assertEqual(later["casos_inconclusos"], 2)
            self.assertTrue(later["comparacion_provisional"])
            self.assertEqual(later["fp_confirmados"], 0)
            self.assertEqual(later["idiomas"]["ja"]["limite_superior_penalidad"], 9)

    def test_penalidad_de_referencia_provisional_se_sustituye_en_el_limite(self):
        document = evaluate(
            [
                ref("a", "es", SPANISH, validation="provisional"),
                ref("b", "en", ENGLISH),
            ],
            [candidate("1", "es", OTHER)],
            weights={**DEFAULT_WEIGHTS, "Tx_MM": 9},
        )
        summary = summarize({"d": document})["niveles"]["CONS-01"]
        self.assertEqual(summary["penalidad"], 10)
        self.assertEqual(summary["penalidad_minima_conocida"], 1)
        self.assertEqual(summary["limite_superior_penalidad"], 10)
        self.assertEqual(summary["casos_inconclusos"], 1)
        self.assertEqual(
            document["niveles"]["CONS-01"]["limite_superior_penalidad"], 10
        )
        self.assertEqual(document["transiciones"][0]["cambio"], "indeterminada")
        self.assertTrue(document["transiciones"][0]["comparacion_provisional"])

    def test_idiomas_arbitrarios_y_contabilizacion_integral(self):
        texts = {"es": SPANISH, "en": ENGLISH, "pt": PORTUGUESE, "ja": JAPANESE}
        references = [ref(lang, lang, body) for lang, body in texts.items()]
        findings = [candidate(lang, lang, body) for lang, body in texts.items()]
        findings.append(candidate("und", "und", OTHER))
        document = evaluate(references, findings)
        summary = summarize({"muestra": document})
        self.assertEqual(summary["candidatos_originales"], 5)
        self.assertEqual(summary["referencias_originales"], 4)
        for level in summary["niveles"].values():
            self.assertEqual(level["clasificaciones"]["TP"], 4)
            self.assertEqual(
                level["precision"], {"numerador": 4, "denominador": 5, "valor": 0.8}
            )
            self.assertEqual(level["recall"]["denominador"], 4)
            self.assertEqual(level["estados"]["pendiente_auditoria"], 1)
            self.assertIn("und", level["idiomas"])

    def test_referencia_independiente_del_mismo_idioma_y_orden_fisico(self):
        second = "Otro ensayo analiza el seguimiento clínico de pacientes."
        references = [
            ref("segundo", "es", second, (8,)),
            ref("primero", "es", SPANISH, (2,)),
        ]
        findings = [
            candidate("A", "es", second, (8,)),
            candidate("B", "es", SPANISH, (2,)),
        ]
        document = evaluate(references, findings)
        self.assertEqual(
            document["referencia_por_idioma"]["es"]["ids"], ["primero", "segundo"]
        )
        self.assertEqual(
            document["referencia_por_idioma"]["es"]["texto"], SPANISH + "\n\n" + second
        )
        self.assertEqual(
            [row["clasificacion"] for row in document["niveles"]["bruta"]["filas"]],
            ["TP", "TP"],
        )
        summary = summarize({"d": document})["niveles"]["CONS-02"]
        self.assertEqual(summary["referencias_originales"], 2)
        self.assertEqual(summary["referencias"], 1)
        self.assertEqual(summary["clasificaciones"]["TP"], 1)

    def test_idioma_equivocado_solo_cuenta_como_tp_en_bruta(self):
        document = evaluate([ref("en", "en", ENGLISH)], [candidate("1", "es", ENGLISH)])
        raw = document["niveles"]["bruta"]
        self.assertEqual(raw["filas"][0]["clasificacion"], "TP")
        self.assertEqual(raw["errores_idioma"][0]["esperado"], "en")
        for level in ("CONS-01", "CONS-02"):
            result = document["niveles"][level]
            self.assertEqual(
                [row["clasificacion"] for row in result["filas"]], ["FN", None]
            )
            self.assertEqual(result["errores_idioma"][0]["idiomas_posibles"], ["en"])

    def test_tx_mm_por_idioma_aunque_no_alcance_umbral_bruto(self):
        document = evaluate([ref("a", "es", SPANISH)], [candidate("1", "es", OTHER)])
        rows = document["niveles"]["bruta"]["filas"]
        self.assertEqual([row["clasificacion"] for row in rows], ["FN", None])
        for level in ("CONS-01", "CONS-02"):
            row = document["niveles"][level]["filas"][0]
            self.assertEqual(row["clasificacion"], "Tx_MM")
            self.assertLess(row["metricas"]["similaridad"], 0.50)
            self.assertEqual(row["penalidad"], 5)

    def test_texto_indebido_concatenado_y_transiciones_graves(self):
        references = [ref("a", "es", SPANISH)]
        findings = [candidate("1", "es", SPANISH), candidate("2", "es", OTHER)]
        document = evaluate(references, findings)
        self.assertEqual(
            document["niveles"]["bruta"]["filas"][1]["estado_clasificacion"],
            "pendiente_auditoria",
        )
        self.assertEqual(
            document["niveles"]["CONS-02"]["filas"][0]["clasificacion"], "Sujeira"
        )
        transition = document["transiciones"][0]
        self.assertEqual(
            (
                transition["clasificacion_anterior"],
                transition["clasificacion_posterior"],
            ),
            ("TP", "Sujeira"),
        )
        self.assertEqual(
            (transition["variacion_penalidad"], transition["cambio"]), (2, "empeora")
        )
        portion = "Evaluamos la cobertura de vacunación"
        bad = evaluate(
            references, [candidate("1", "es", portion), candidate("2", "es", OTHER)]
        )
        severe = summarize({"d": bad})["transiciones_graves"]
        self.assertEqual(severe[0]["clasificacion_posterior"], "Tx_MM")
        self.assertEqual(severe[0]["variacion_penalidad"], 2)

    def test_fragmentacion_recompuesta_y_duplicado_sin_penalidad_propia(self):
        left, right = SPANISH.split(" en ", 1)
        items = [
            candidate("1", "es", left + " en comunidades rurales"),
            candidate("2", "es", "comunidades rurales durante cuatro años."),
            candidate("3", "es", left + " en comunidades rurales"),
        ]
        document = evaluate([ref("a", "es", left + " en " + right)], items)
        raw = document["niveles"]["bruta"]["filas"]
        self.assertEqual(
            [row["estado_clasificacion"] for row in raw],
            ["confirmada", "fragmento", "duplicado"],
        )
        self.assertIsNone(raw[2]["penalidad"])
        after = document["niveles"]["CONS-02"]
        self.assertEqual(after["filas"][0]["clasificacion"], "TP")
        self.assertEqual(after["salidas"]["es"]["candidatos"], ["1", "2", "3"])
        self.assertEqual(document["transiciones"][0]["cambio"], "mejora")

    def test_vacio_provisional_no_auditado_y_fp_confirmado(self):
        empty = evaluate([], [], state="sin_resumenes")
        self.assertEqual(empty["niveles"]["bruta"]["filas"], [])
        self.assertIsNone(
            summarize({"d": empty})["niveles"]["CONS-01"]["recall"]["valor"]
        )
        findings = [candidate("1", "en", ENGLISH)]
        provisional = [ref("es", "es", SPANISH, validation="provisional")]
        for coverage, references, expected in (
            ("completa", [], "FP_confirmado"),
            ("parcial", [], "referencia_incompleta"),
            ("sin_auditar", [], "referencia_incompleta"),
            ("completa", provisional, "referencia_incompleta"),
        ):
            with self.subTest(coverage=coverage, expected=expected):
                result = evaluate(references, findings, coverage)["niveles"]["bruta"][
                    "filas"
                ]
                self.assertEqual(result[-1]["estado_clasificacion"], expected)
                if references:
                    self.assertEqual(result[0]["clasificacion"], "FN")
                    self.assertFalse(result[0]["clasificacion_definitiva"])

    def test_auditoria_manual_distingue_fp_inconcluso_y_referencia_incompleta(self):
        decisions = {
            ("bruta", "1"): {
                "decision": "FP_confirmado",
                "evidencia": "El PDF confirma que es una afiliación.",
            },
            ("bruta", "2"): {"decision": "inconcluso", "evidencia": "Página ilegible."},
            ("CONS-01", "en"): {
                "decision": "referencia_incompleta",
                "evidencia": "Falta auditar el final.",
            },
            ("CONS-02", "en"): {
                "decision": "FP_confirmado",
                "evidencia": "La unión incorpora una afiliación.",
            },
        }
        document = evaluate(
            [ref("es", "es", SPANISH)],
            [candidate("1", "en", OTHER), candidate("2", "en", JAPANESE)],
            audit=decisions,
        )
        self.assertEqual(
            [r["estado_clasificacion"] for r in document["niveles"]["bruta"]["filas"]],
            ["confirmada", "FP_confirmado", "inconcluso"],
        )
        transition = next(r for r in document["transiciones"] if r["idioma"] == "en")
        self.assertTrue(transition["introduce_error_grave"])
        self.assertEqual(transition["clasificacion_posterior"], "FP")
        self.assertIsNone(transition["variacion_penalidad"])

    def test_fallos_totales_parciales_y_ausentes_en_recall(self):
        references = [ref("a", "es", SPANISH)]
        documents = {
            "total": evaluate(references, [], state="fallido"),
            "parcial": evaluate(
                references, [candidate("1", "es", SPANISH)], state="parcial"
            ),
            "ausente": evaluate(references, [], state="no_procesado"),
        }
        report = summarize(documents)
        self.assertEqual(report["documentos_afectados"], 3)
        self.assertEqual(report["fallos_operativos"], 2)
        for result in report["niveles"].values():
            self.assertEqual(result["clasificaciones"]["FN"], 2)
            self.assertEqual(result["recall"]["denominador"], 3)
            self.assertEqual(result["recall"]["numerador"], 1)

    def test_asociacion_ambigua_y_emparejamiento_optimo(self):
        document = evaluate(
            [ref("a", "es", SPANISH)],
            [candidate("1", "es", SPANISH), candidate("2", "es", SPANISH)],
        )
        raw = document["niveles"]["bruta"]
        self.assertEqual(raw["filas"][0]["candidatos"], ["1"])
        self.assertEqual(raw["ambiguedades"][0]["asignacion_alternativa"], [["a", "2"]])
        self.assertEqual(_assignment([[9, 7], [8, 0]]), [1, 0])
        for weights in itertools.product(range(3), repeat=6):
            a, b, c, d, e, f = weights
            matrix = [[a, b, c], [d, e, f]]
            assignment = _assignment(matrix)
            actual = sum(matrix[i][j] for i, j in enumerate(assignment) if j >= 0)
            expected = max(
                matrix[0][x] + matrix[1][y]
                for x, y in itertools.permutations(range(3), 2)
            )
            self.assertEqual(actual, expected)


class TestEntradasYReportesV2(unittest.TestCase):
    def test_referencia_candidata_v2_conserva_campos_originales(self):
        item = {
            "abstract_id": "a1",
            "lang": "pt",
            "header": None,
            "text": "  Texto\noriginal.  ",
            "pages": [2, 3],
            "validation_status": "pendiente_revision_final",
            "evidence": {"origen": "inventario"},
        }
        doc = {
            "doc_id": "mis-12",
            "pdf_sha256": "a" * 64,
            "pdf": "12.pdf",
            "validation_status": "pendiente_revision_integral",
            "abstracts": [item],
        }
        root = {
            "schema_version": 2,
            "reference_version": "candidata",
            "validation_status": "provisional",
            "source_inventory_sha256": "b" * 64,
            "documents": [doc],
        }
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "referencia.json"
            self.write_json(path, root)
            before = path.read_bytes()
            metadata, documents = load_reference(path)
            entry, (abstract,) = documents["mis-12"]
            self.assertEqual(metadata["sha256"], sha256(before).hexdigest())
            self.assertEqual(
                metadata["metadatos_originales"]["source_inventory_sha256"], "b" * 64
            )
            self.assertEqual(
                {k: entry[k] for k in doc if k != "abstracts"},
                {k: v for k, v in doc.items() if k != "abstracts"},
            )
            self.assertEqual(entry["auditoria"], "sin_auditar")
            self.assertEqual(entry["sha256_pdf"], doc["pdf_sha256"])
            self.assertEqual(
                abstract.value, Candidate("a1", "pt", item["text"], (2, 3))
            )
            self.assertEqual(
                abstract.data, {**item, "id": "a1", "validacion": "provisional"}
            )
            self.assertEqual(path.read_bytes(), before)

    def test_benchmark_lexico_real_acepta_lista_y_conserva_tiempos_y_estados(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "benchmark-lexico"
            records = [
                {
                    "id": "mis-1",
                    "pdf": "1.pdf",
                    "estado": "completado",
                    "paginas": 5,
                    "caracteres": 1024,
                    "tiempo_total": 2.5,
                    "tiempo_lectura": 2,
                    "tiempo_extraccion": 0.5,
                    "abstracts": [
                        {
                            "lang": "es",
                            "header": "RESUMEN",
                            "text": SPANISH,
                            "keywords": "vacunación",
                        },
                        {
                            "lang": "en",
                            "header": "ABSTRACT",
                            "text": ENGLISH,
                            "keywords": "",
                        },
                    ],
                },
                {
                    "id": 2,
                    "pdf": "2.pdf",
                    "estado": "error_lectura",
                    "tiempo_total": 1,
                    "tiempo_lectura": 1,
                    "tiempo_extraccion": None,
                    "abstracts": [],
                },
            ]
            collection = path / "documentos.json"
            self.write_json(collection, records)
            self.write_json(path / "informe.json", {"total": 2, "errores": 1})
            for source in (path, collection):
                with self.subTest(source=source):
                    metadata, documents = load_source("lexico", source)
                    self.assertEqual(list(documents), ["mis-1", "mis-2"])
                    self.assertEqual(
                        [item.data for item in documents["mis-1"].items],
                        records[0]["abstracts"],
                    )
                    self.assertEqual(documents["mis-1"].seconds, 2.5)
                    self.assertEqual(documents["mis-1"].metadata["tiempo_lectura"], 2)
                    self.assertEqual(
                        documents["mis-1"].metadata["tiempo_extraccion"], 0.5
                    )
                    self.assertEqual(documents["mis-1"].state, "completado")
                    self.assertEqual(documents["mis-1"].metadata["paginas"], 5)
                    self.assertEqual(documents["mis-2"].state, "error_lectura")
                    self.assertIsNone(documents["mis-2"].metadata["tiempo_extraccion"])
                    self.assertEqual(len(documents["mis-2"].failures), 1)
                    self.assertEqual(
                        metadata["metadatos"]["informe_original"],
                        {"total": 2, "errores": 1},
                    )

    def test_benchmark_lexico_cuenta_en_recall_un_fallo_sin_abstracts(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "documentos.json"
            row = {
                "id": "mis-1",
                "estado": "fallido",
                "error": "No se pudo leer el PDF",
                "tiempo_total": 1.5,
                "tiempo_lectura": 1,
            }
            self.write_json(path, [row])
            _, documents = load_source("lexico", path)
            extraction = documents["mis-1"]
            self.assertEqual(extraction.items, [])
            self.assertEqual(extraction.state, "fallido")
            self.assertEqual(extraction.seconds, 1.5)
            self.assertEqual(extraction.metadata, row)
            self.assertEqual(
                extraction.failures, [{"estado": "fallido", "detalle": row["error"]}]
            )
            document = evaluate_document(
                {"auditoria": "completa"},
                [ref("a", "es", SPANISH)],
                extraction,
                DEFAULT_WEIGHTS,
                Overlap(),
                lambda level, key: None,
            )
            for result in summarize({"mis-1": document})["niveles"].values():
                self.assertEqual(result["recall"]["denominador"], 1)
                self.assertEqual(result["recall"]["numerador"], 0)

            self.write_json(path, [{"id": "mis-1", "estado": "completado"}])
            with self.assertRaisesRegex(
                TypeError, "Se esperaba una lista en candidatos"
            ):
                load_source("lexico", path)

    def write_json(self, path: Path, data: dict) -> None:
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps(data, ensure_ascii=False), encoding="utf-8")

    def test_lexico_llm_rechaza_colisiones_entre_artefactos_reportes_y_eventos(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            artifact = root / "abstracts" / "73432_titulo.json"
            self.write_json(artifact, {"doc_id": "73432_titulo", "abstracts": []})
            report = root / "report.json"
            events = root / "eventos.jsonl"
            for source in ("artefacto", "reporte", "eventos"):
                with self.subTest(source=source):
                    other = {"doc_id": "mis-73432"}
                    self.write_json(
                        root / "abstracts" / "otro.json",
                        other if source == "artefacto" else {"doc_id": "distinto"},
                    )
                    self.write_json(
                        report, {"documents": [other] if source == "reporte" else []}
                    )
                    events.write_text(
                        json.dumps(other) if source == "eventos" else "",
                        encoding="utf-8",
                    )
                    with self.assertRaisesRegex(ValueError, "Colisión de IDs") as error:
                        load_source("lexico-llm", root, report, events)
                    self.assertIn("73432_titulo", str(error.exception))
                    self.assertIn("mis-73432", str(error.exception))

    def test_lexico_llm_rechaza_ids_ambiguos(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "lote.json"
            for raw_id in ("73432_", "73432_12345_titulo"):
                with self.subTest(raw_id=raw_id):
                    self.write_json(path, {"doc_id": raw_id, "abstracts": []})
                    with self.assertRaisesRegex(ValueError, "ID ambiguo"):
                        load_source("lexico-llm", path)
            raw_id = "73432_conhecimento_do_medico"
            self.write_json(path, {"doc_id": raw_id, "abstracts": []})
            with self.assertRaisesRegex(ValueError, "coincide con dos IDs"):
                load_source("lexico-llm", path, reference_ids={raw_id, "mis-73432"})
            _, documents = load_source("lexico-llm", path, reference_ids={raw_id})
            self.assertEqual(list(documents), [raw_id])
            _, documents = load_source("lexico", path)
            self.assertEqual(list(documents), [raw_id])

    def test_adaptadores_y_comandos_preservan_las_entradas(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            reference = root / "gold.json"
            self.write_json(
                reference,
                {
                    "version": "candidata-1",
                    "documentos": [
                        {
                            "id": "1",
                            "auditoria": "completa",
                            "sha256_pdf": "a" * 64,
                            "abstracts": [ref("a", "es", SPANISH, (2,)).data],
                        },
                        {
                            "id": "2",
                            "auditoria": "completa",
                            "abstracts": [ref("b", "pt", PORTUGUESE).data],
                        },
                    ],
                },
            )
            lexical = root / "lexico.json"
            self.write_json(
                lexical,
                {
                    "documents": [
                        {
                            "doc_id": "1",
                            "ai_extracted_abstract": [{"lang": "es", "text": SPANISH}],
                        },
                        {
                            "doc_id": "3",
                            "ai_extracted_abstract": [{"lang": "ja", "text": JAPANESE}],
                        },
                    ]
                },
            )
            batch = root / "lote"
            raw_id = "1_conhecimento_do_medico"
            self.write_json(
                batch / "abstracts" / f"{raw_id}.json",
                {
                    "doc_id": raw_id,
                    "status": "found",
                    "ai_extracted_abstract": [
                        {"lang": "es", "text": SPANISH},
                        {"lang": "und", "text": OTHER},
                    ],
                },
            )
            report = root / "logs" / "report.json"
            self.write_json(
                report,
                {
                    "run_id": "run",
                    "documents": [
                        {
                            "doc_id": raw_id,
                            "status": "found",
                            "abstract_extraction": {
                                "fallback": True,
                                "fallback_reason": "timeout",
                            },
                        }
                    ],
                },
            )
            events = report.parent / "events.jsonl"
            events.write_text(
                "\n".join(
                    json.dumps(item)
                    for item in [
                        {
                            "run_id": "viejo",
                            "doc_id": raw_id,
                            "event": "document_completed",
                            "seconds": 90,
                        },
                        {
                            "run_id": "run",
                            "doc_id": raw_id,
                            "event": "document_completed",
                            "seconds": 3,
                        },
                        {
                            "run_id": "run",
                            "doc_id": "2_fallo",
                            "event": "document_failed",
                            "error": "PDF",
                        },
                    ]
                ),
                encoding="utf-8",
            )
            destination = root / "resultados"
            sources = [
                "--fuente",
                "lex",
                "lexico",
                str(lexical),
                "--fuente",
                "llm",
                "lexico-llm",
                str(batch),
                "--reporte",
                "llm",
                str(report),
            ]
            for group in ("G1", "G2", "G3"):
                visual = root / group
                self.write_json(
                    visual / "configuracion.json", {"ids": ["mis-1", "mis-2"]}
                )
                self.write_json(
                    visual / "documentos" / "mis-1.json",
                    {
                        "id": "mis-1",
                        "estado": "parcial",
                        "tiempo_total_segundos": 4,
                        "fallos": [{"categoria": "comunicacion"}],
                        "extraccion_visual": {
                            "abstracts": [
                                {
                                    "abstract": {"lang": "es", "text": SPANISH},
                                    "pages": [4],
                                },
                                {
                                    "abstract": {"lang": "ES", "text": SPANISH},
                                    "pages": [],
                                    "possible_pages": [2],
                                    "reported_pages": [9],
                                    "page_method": "incierta",
                                    "declared_lang": "spa",
                                },
                            ]
                        },
                    },
                )
                sources.extend(["--fuente", group, "visual", str(visual)])
                if group == "G3":
                    self.write_json(
                        visual / "documentos" / "mis-5.json",
                        {
                            "id": "mis-5",
                            "estado": "completado",
                            "extraccion_visual": {
                                "abstracts": [
                                    {"abstract": {"lang": "ja", "text": JAPANESE}}
                                ]
                            },
                        },
                    )
            audit = root / "auditoria.json"
            self.write_json(
                audit,
                {
                    "decisiones": [
                        {
                            "fuente": "llm",
                            "documento": "1",
                            "nivel": "bruta",
                            "candidato": "2",
                            "decision": "FP_confirmado",
                            "evidencia": "Se comprobó el PDF.",
                        }
                    ]
                },
            )
            weights = root / "pesos.json"
            self.write_json(weights, {"FP": 7})
            before = {
                path: path.read_bytes() for path in root.rglob("*") if path.is_file()
            }
            with redirect_stdout(io.StringIO()):
                result = main(
                    [
                        "evaluar",
                        *sources,
                        "--referencia",
                        str(reference),
                        "--auditoria",
                        str(audit),
                        "--pesos",
                        str(weights),
                        "--salida",
                        str(destination),
                    ]
                )
                consolidated = main(
                    [
                        "consolidar",
                        *sources,
                        "--salida",
                        str(root / "uniones"),
                        "--min-palabras",
                        "3",
                    ]
                )
            self.assertEqual((result, consolidated), (0, 0))
            for path, contents in before.items():
                self.assertEqual(path.read_bytes(), contents)
            result = json.loads((destination / "evaluacion.json").read_text())
            self.assertEqual(
                result["referencia"]["sha256"], sha256(before[reference]).hexdigest()
            )
            self.assertEqual(list(result["fuentes"]), ["lex", "llm", "G1", "G2", "G3"])
            g3 = result["fuentes"]["G3"]
            self.assertIn("mis-5", g3["documentos_fuera_referencia"])
            self.assertEqual(
                g3["origen"]["metadatos"]["archivos_fuera_manifiesto"], ["mis-5"]
            )
            self.assertIn(
                "mis-3", result["fuentes"]["lex"]["documentos_fuera_referencia"]
            )
            llm = result["fuentes"]["llm"]["documentos"]
            self.assertEqual(
                result["fuentes"]["llm"]["documentos_fuera_referencia"], {}
            )
            self.assertEqual(llm["mis-1"]["diagnostico_original"]["doc_id"], raw_id)
            self.assertEqual(llm["mis-2"]["diagnostico_original"]["doc_id"], "2_fallo")
            self.assertEqual(
                llm["mis-1"]["niveles"]["bruta"]["filas"][0]["clasificacion"], "TP"
            )
            self.assertEqual(
                llm["mis-1"]["niveles"]["bruta"]["filas"][1]["penalidad"], 7
            )
            self.assertEqual(
                (llm["mis-1"]["estado_operativo"], llm["mis-2"]["estado_operativo"]),
                ("parcial", "fallido"),
            )
            self.assertEqual(llm["mis-1"]["segundos_originales"], 3)
            g1 = result["fuentes"]["G1"]["documentos"]
            self.assertEqual(g1["mis-2"]["estado_operativo"], "no_procesado")
            self.assertEqual(
                g1["mis-1"]["candidatos_originales"][1]["original"]["possible_pages"],
                [2],
            )
            self.assertEqual(
                g1["mis-1"]["niveles"]["CONS-02"]["salidas"]["es"]["orden"],
                "orden_original",
            )
            with (destination / "transiciones.csv").open(
                encoding="utf-8", newline=""
            ) as stream:
                self.assertTrue(
                    any(
                        row["fuente"] == "G1" and row["idioma"] == "es"
                        for row in csv.DictReader(stream)
                    )
                )
            with (destination / "resultados.csv").open(
                encoding="utf-8", newline=""
            ) as stream:
                rows = list(csv.DictReader(stream))
            self.assertEqual(
                sum(
                    row["tipo"] == "candidato" and row["fuente"] == "G1" for row in rows
                ),
                2,
            )
            with (destination / "resumen.csv").open(
                encoding="utf-8", newline=""
            ) as stream:
                row = next(
                    row
                    for row in csv.DictReader(stream)
                    if row["fuente"] == "G1"
                    and row["alcance"] == "muestra_referencia"
                    and row["tipo"] == "nivel"
                    and row["nivel"] == "bruta"
                )
            self.assertEqual(
                (row["precision_denominador"], row["recall_numerador"]), ("2", "1")
            )
            uniones = json.loads((root / "uniones" / "consolidacion.json").read_text())
            self.assertEqual(
                uniones["consolidacion"]["limites_solapamiento"]["min_words"], 3
            )

    def test_csv_historico_y_proteccion_de_salidas(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            source = root / "base.csv"
            with source.open("w", encoding="utf-8", newline="") as stream:
                writer = csv.DictWriter(
                    stream, fieldnames=sorted(_REQUIRED), delimiter=";"
                )
                writer.writeheader()
                writer.writerow(
                    {"id-mis": "1", "extraido pt": PORTUGUESE, "extraido en": ENGLISH}
                )
            metadata, docs = load_source("csv-historico", source)
            self.assertEqual(
                [item.value.lang for item in docs["mis-1"].items], ["pt", "en"]
            )
            self.assertIn("limitacion", metadata["metadatos"])
            with redirect_stderr(io.StringIO()) as error:
                code = main(
                    [
                        "consolidar",
                        "--fuente",
                        "lex",
                        "lexico",
                        str(root),
                        "--salida",
                        str(root),
                    ]
                )
            self.assertEqual(code, 1)
            self.assertIn("coincide con una entrada", error.getvalue())
