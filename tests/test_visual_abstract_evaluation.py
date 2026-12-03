"""Pruebas del evaluador experimental con entradas sintéticas."""

import csv
import json
import os
import subprocess
import sys
import unittest
from hashlib import sha256
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

from pdfsum.experiments.evaluate_visual_abstracts import evaluate, main
from pdfsum.experiments.identify_visual_abstract_languages import (
    derive_languages,
)
from pdfsum.experiments.identify_visual_abstract_languages import main as identify_main
from pdfsum.experiments.visual_abstract_metrics import classify, measure

_COLUMNS = [
    "ID-mis",
    "Metadado PT",
    "Extraido PT",
    "Similaridade PT",
    "Excesso Metadado PT",
    "Excesso Extraído PT",
    "Resultado PT",
    "Metadado EN",
    "Extraído EN",
    "Similaridade EN",
    "Excesso Metadado EN",
    "Excesso Extraido EN",
    "Resultado EN",
    "Explicação",
]


def _candidate(lang, text, *, complete=True):
    return {
        "abstract": {"lang": lang, "header": "ABSTRACT", "text": text, "keywords": []},
        "pages": [2],
        "start_complete": True,
        "end_complete": complete,
    }


class TestVisualAbstractMetrics(unittest.TestCase):
    def test_metricas_utf16(self):
        self.assertEqual(measure("", " \ufeff\u00a0\u2028"), (None, None, None))
        self.assertEqual(measure("", "\x85"), (0, None, 1))
        self.assertEqual(measure("   ", "texto"), (0, None, 1))
        self.assertEqual(measure("texto", "\n"), (0, 1, None))
        self.assertEqual(measure("\tAção!\r\n😀\ufeff", "Ação!\r\n😀"), (1, 0, 0))
        self.assertEqual(measure("😀", "😁"), (0.5, 0.5, 0.5))
        self.assertEqual(measure("😀", "\ud83d\ude00"), (1, 0, 0))
        self.assertEqual(measure("abcde", "ace"), (0.6, 0.4, 0))
        self.assertEqual(measure("a  b", "a b"), (0.75, 0.25, 0))
        self.assertEqual(measure("a\r\nb", "a\nb"), (0.75, 0.25, 0))
        self.assertEqual(measure("Á!", "á?"), (0, 1, 1))
        self.assertEqual(measure("é", "e\u0301"), (0, 1, 1))
        self.assertEqual(measure("kitten", "sitting"), (1 - 3 / 7, 2 / 6, 3 / 7))

    def test_clasificaciones_y_umbrales(self):
        cases = [
            ("", "", ""),
            ("", "x", "FP"),
            ("x", "", "FN"),
            ("abc", "abczzz", "Sujeira"),
            ("abczzz", "abc", "Cortado"),
            ("abc", "axy", "Tx_MM"),
            ("abc", "abc", "TP"),
            ("a" * 9 + "b", "a" * 9 + "c", "TP"),
            ("a" * 19 + "b", "a" * 19 + "c" * 10, "TP"),
            ("a" * 19 + "b" * 10, "a" * 19 + "c", "TP"),
            ("a" * 89 + "b" * 11, "a" * 89 + "c" * 11, "Tx_MM"),
        ]
        for reference, extracted, expected in cases:
            with self.subTest(
                expected=expected, reference=reference, extracted=extracted
            ):
                self.assertEqual(classify(measure(reference, extracted)), expected)


class TestVisualAbstractEvaluation(unittest.TestCase):
    def setUp(self):
        temporary = TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name)
        self.reference = self.root / "base.csv"
        self.experiment = self.root / "experimento"
        self.documents = self.experiment / "documentos"
        self.documents.mkdir(parents=True)
        self.output = self.experiment / "evaluacion"

    def _csv(self, rows, columns=_COLUMNS, delimiter=","):
        with self.reference.open("w", encoding="utf-8-sig", newline="") as stream:
            writer = csv.writer(stream, delimiter=delimiter)
            writer.writerow(columns)
            writer.writerows(rows)

    def _row(self, number, *, pt="Texto português.", en="", **fields):
        row = dict.fromkeys(_COLUMNS, "")
        row.update({"ID-mis": number, "Metadado PT": pt, "Metadado EN": en})
        row.update(fields)
        return [row[column] for column in _COLUMNS]

    def _manifest(self, *numbers):
        self._write(
            self.experiment / "configuracion.json",
            {"ids": [f"mis-{number}" for number in numbers]},
        )

    def _write(self, path, item):
        path.write_text(json.dumps(item), encoding="utf-8")

    def _document(self, number, state, *candidates, duration=1):
        self._write(
            self.documents / f"mis-{number}.json",
            {
                "id": f"mis-{number}",
                "estado": state,
                "candidatas": [{"page": 2, "reasons": ["encabezado"]}],
                "extraccion_visual": {"abstracts": candidates},
                "fallos": [{"categoria": "comunicacion"}]
                if state in {"parcial", "fallido"}
                else [],
                "tiempo_total_segundos": duration,
            },
        )

    def _read(self, name):
        return json.loads((self.output / name).read_text(encoding="utf-8"))

    def _run(self):
        return evaluate(self.reference, self.experiment, self.output)

    def _rejected_document(self, number, *requests):
        self._document(number, "fallido")
        path = self.documents / f"mis-{number}.json"
        record = json.loads(path.read_bytes())
        record["configuracion"] = {"max_group_pages": 1}
        record["candidatas"] = [
            {"page": 1, "headers": [{"text": "Resumo", "lang": "pt"}]}
        ]
        record["solicitudes_ollama"] = requests
        failures = [
            {
                "kind": "respuesta_invalida",
                "pages": request["paginas"],
                "message": "Páginas de origen inválidas en el resumen 1",
            }
            for request in requests
        ]
        record["extraccion_visual"].update(
            failures=failures, successful_groups=0, partial=False
        )
        record["fallos"] = [
            {**failure, "categoria": "respuesta_invalida"} for failure in failures
        ]
        return path, record

    def test_recupera_paginas_del_lote_y_evalua_el_resultado(self):
        cases = {74874: 187, 75198: 166, 75453: 74, 75896: 14, 76170: 126}
        text = "saúde de"
        english = "The results of this study were consistent with their findings."
        self._manifest(*cases)
        for number, editorial in cases.items():
            reply = {
                "abstracts": [
                    {
                        "lang": "und",
                        "header": None,
                        "text": text,
                        "pages": [editorial],
                        "start_complete": True,
                        "end_complete": False,
                    }
                ]
            }
            path, record = self._rejected_document(
                number, {"paginas": [1], "respuesta_original": json.dumps(reply)}
            )
            record["estado"] = "parcial"
            record["candidatas"].append({"page": 2})
            record["extraccion_visual"].update(
                successful_groups=1, partial=True, abstracts=[_candidate("en", english)]
            )
            self._write(path, record)
        originals = {
            path: path.read_bytes() for path in self.experiment.rglob("*.json")
        }
        self._csv([self._row(number, pt=text, en=english) for number in cases])
        derived = self.root / "paginas"
        with (
            patch("subprocess.run") as run,
            patch("urllib.request.urlopen") as request,
        ):
            self.assertEqual(
                identify_main([str(self.experiment), str(derived), "--recover-pages"]),
                0,
            )
        run.assert_not_called()
        request.assert_not_called()
        self.assertEqual(
            originals,
            {path: path.read_bytes() for path in self.experiment.rglob("*.json")},
        )
        evaluate(self.reference, derived, self.output)
        evaluated = self._read("evaluacion.json")["documentos"]
        for (number, editorial), document in zip(cases.items(), evaluated, strict=True):
            path = derived / "documentos" / f"mis-{number}.json"
            record = json.loads(path.read_bytes())
            self.assertEqual(record["estado"], "completado")
            self.assertFalse(record["fallos"])
            self.assertEqual(record["extraccion_visual"]["successful_groups"], 2)
            original, finding = record["extraccion_visual"]["abstracts"]
            self.assertEqual(original["abstract"]["text"], english)
            self.assertEqual(finding["abstract"]["text"], text)
            self.assertEqual(finding["abstract"]["lang"], "pt")
            self.assertEqual(finding["pages"], [1])
            self.assertEqual(finding["reported_pages"], [editorial])
            self.assertEqual(finding["possible_pages"], [])
            self.assertEqual(finding["page_method"], "ventana_unica")
            self.assertFalse(finding["end_complete"])
            self.assertEqual(
                document["idiomas"]["pt"]["vlm_estricto"]["clasificacion"], "TP"
            )
            self.assertEqual(
                record["solicitudes_ollama"],
                json.loads(originals[self.documents / path.name])["solicitudes_ollama"],
            )
        report = json.loads((derived / "recuperacion_paginas.json").read_bytes())
        self.assertEqual(report["resumenes_recuperados"], len(cases))

    def test_conserva_fallos_ajenos_a_la_atribucion(self):
        self._manifest(1)
        abstract = {
            "lang": "und",
            "header": None,
            "text": "saúde de",
            "pages": [187],
            "start_complete": True,
            "end_complete": True,
        }
        raw = json.dumps({"abstracts": [abstract]})
        path, record = self._rejected_document(
            1,
            {"paginas": [1], "respuesta_original": raw},
            {"paginas": [2], "respuesta_original": raw},
            {
                "paginas": [3],
                "respuesta_original": raw,
                "metricas": {"done_reason": "length"},
            },
            {
                "paginas": [4],
                "respuesta_original": json.dumps(
                    {"abstracts": [abstract, {**abstract, "text": ""}]}
                ),
            },
            {"paginas": [5]},
            {"paginas": [6, 7], "respuesta_original": raw},
        )
        record["fallos"][1].update(categoria="comunicacion", kind="comunicacion")
        record["extraccion_visual"]["failures"][1]["kind"] = "comunicacion"
        self._write(path, record)
        derived = self.root / "paginas"
        derive_languages(self.experiment, derived, recover_pages=True)
        recovered = json.loads((derived / "documentos" / path.name).read_bytes())
        self.assertEqual(recovered["estado"], "parcial")
        self.assertTrue(recovered["extraccion_visual"]["partial"])
        self.assertEqual(recovered["fallos"], record["fallos"][1:-1])
        self.assertEqual(
            recovered["extraccion_visual"]["failures"],
            record["extraccion_visual"]["failures"][1:-1],
        )
        confirmed, uncertain = recovered["extraccion_visual"]["abstracts"]
        self.assertEqual(confirmed["abstract"]["lang"], "pt")
        self.assertEqual(uncertain["abstract"]["lang"], "und")
        self.assertEqual(uncertain["pages"], [])
        self.assertEqual(uncertain["possible_pages"], [6, 7])

    def test_deriva_idiomas_y_evalua_el_resultado(self):
        pt = "  O objetivo foi avaliar a saúde das pessoas após o tratamento.\n"
        en = "The results of this study were consistent with their findings."
        self._manifest(1, 2, 3)
        self._document(1, "completado", _candidate("und", pt), _candidate("pt", en))
        self._document(2, "parcial", _candidate("und", "de que"))
        (self.experiment / "informe.json").write_bytes(b"{}\n")
        originals = {
            path: path.read_bytes() for path in self.experiment.rglob("*.json")
        }
        derived = self.root / "idiomas"

        with patch("subprocess.run") as run:
            report = derive_languages(self.experiment, derived)
        run.assert_not_called()
        self.assertFalse(self.reference.exists())
        self.assertEqual(originals, {path: path.read_bytes() for path in originals})
        self.assertEqual(set(self.experiment.rglob("*.json")), set(originals))
        self.assertFalse((derived / "documentos/mis-3.json").exists())
        self.assertEqual(report["resumenes"], 3)
        self.assertEqual(
            [
                (
                    item["id"],
                    item["resumen"],
                    item["idioma_anterior"],
                    item["idioma_final"],
                )
                for item in report["cambios"]
            ],
            [("mis-1", 1, "und", "pt"), ("mis-1", 2, "pt", "en")],
        )
        changes = json.loads((derived / "cambios_idioma.json").read_bytes())
        self.assertEqual(changes, report)
        self.assertGreater(changes["cambios"][0]["evidencia"]["margin"], 0)
        self._csv([self._row("1", pt=pt, en=en), self._row("2"), self._row("3")])
        evaluate(self.reference, derived, self.root / "evaluacion")
        evaluated = json.loads((self.root / "evaluacion/evaluacion.json").read_bytes())
        document, partial, missing = evaluated["documentos"]
        self.assertEqual(partial["estado"], "parcial")
        self.assertEqual(missing["estado"], "no_procesado")
        for index, (text, lang, declared) in enumerate(
            [(pt, "pt", "und"), (en, "en", "pt")]
        ):
            finding = document["resumenes_visuales"][index]
            self.assertEqual(finding["abstract"]["text"], text)
            self.assertEqual(finding["declared_lang"], declared)
            self.assertEqual(finding["language_method"], "lexico")
            self.assertEqual(
                finding["language_evidence"], changes["cambios"][index]["evidencia"]
            )
            self.assertEqual(
                document["idiomas"][lang]["vlm_estricto"]["clasificacion"], "TP"
            )

    def test_recupera_encabezados_de_pdfs_solo_en_candidatas_guardadas(self):
        self._manifest(1)
        findings = [_candidate("und", "saúde de") for _ in range(3)]
        for item, page in zip(findings, (2, 3, 4)):
            item["abstract"]["header"] = ""
            item["pages"] = [page]
        self._document(1, "completado", *findings)
        source = self.documents / "mis-1.json"
        record = json.loads(source.read_bytes())
        record["pdf"] = "1_original.pdf"
        record["candidatas"].append(
            {"page": 3, "reasons": ["continuacion"], "headers": []}
        )
        self._write(source, record)
        original = source.read_bytes()
        pdfs = self.root / "pdfs"
        pdfs.mkdir()
        pdf = pdfs / record["pdf"]
        pdf.touch()
        derived = self.root / "idiomas"
        responses = [
            subprocess.CompletedProcess([], 0, "Pages: 4\n"),
            subprocess.CompletedProcess([], 0, "Abstract\fResumo\fResumo\fResumo\f"),
        ]
        with patch("subprocess.run", side_effect=responses) as run, patch("sys.stdout"):
            status = identify_main(
                [str(self.experiment), str(derived), "--pdf-dir", str(pdfs)]
            )
        self.assertEqual(status, 0)
        self.assertEqual(
            [call.args[0] for call in run.call_args_list],
            [["pdfinfo", str(pdf)], ["pdftotext", "-enc", "UTF-8", str(pdf), "-"]],
        )
        self.assertEqual(source.read_bytes(), original)
        self.assertEqual(pdf.read_bytes(), b"")
        result = json.loads((derived / "documentos/mis-1.json").read_bytes())
        self.assertEqual(
            result["candidatas"],
            [
                {
                    "page": 2,
                    "reasons": ["encabezado"],
                    "headers": [{"text": "Resumo", "lang": "pt"}],
                },
                record["candidatas"][1],
            ],
        )
        results = result["extraccion_visual"]["abstracts"]
        self.assertEqual(
            [item["abstract"]["lang"] for item in results], ["pt", "und", "und"]
        )
        self.assertEqual([item["pages"] for item in results], [[2], [3], [4]])
        self.assertEqual(results[0]["language_evidence"]["page_languages"], ["pt"])
        self.assertEqual(result["recuperacion_encabezados"]["estado"], "recuperado")

    def test_deriva_concordancia_con_el_idioma_original(self):
        self._manifest(1)
        text = "saúde não das" + " participantes" * 57
        findings = [
            {**_candidate("und", text), "declared_lang": " POR "},
            _candidate("pt", text),
            {**_candidate("pt", text), "declared_lang": "es"},
        ]
        for finding in findings:
            finding["abstract"]["header"] = "Resumo"
        self._document(1, "completado", *findings)
        derived = self.root / "idiomas"
        report = derive_languages(self.experiment, derived)
        self.assertEqual(report["version_metodo"], 2)
        record = json.loads((derived / "documentos/mis-1.json").read_bytes())
        results = record["extraccion_visual"]["abstracts"]
        self.assertEqual(
            [(item["abstract"]["lang"], item["language_method"]) for item in results],
            [
                ("pt", "lexico_encabezado_vlm"),
                ("pt", "lexico_encabezado_vlm"),
                ("und", "indeterminado"),
            ],
        )
        change, _ = report["cambios"]
        self.assertEqual(change["idioma_vlm"], " POR ")
        self.assertEqual(change["evidencia"], results[0]["language_evidence"])

    def test_registra_pdfs_ausentes_o_ilegibles(self):
        self._manifest(1, 2)
        pdfs = self.root / "pdfs"
        pdfs.mkdir()
        for number in (1, 2):
            self._document(number, "completado", _candidate("und", "saúde de"))
            source = self.documents / f"mis-{number}.json"
            record = json.loads(source.read_bytes())
            record["pdf"] = f"{number}_original.pdf"
            self._write(source, record)
        (pdfs / "2_original.pdf").touch()
        derived = self.root / "idiomas"
        responses = [
            subprocess.CompletedProcess([], 0, "Pages: 2\n"),
            subprocess.TimeoutExpired("pdftotext", 120),
        ]
        with patch("subprocess.run", side_effect=responses) as run:
            derive_languages(self.experiment, derived, pdf_dir=pdfs)
        self.assertEqual(run.call_count, 2)
        for number, state in ((1, "pdf_ausente"), (2, "lectura_fallida")):
            result = json.loads(
                (derived / f"documentos/mis-{number}.json").read_bytes()
            )
            self.assertEqual(result["recuperacion_encabezados"]["estado"], state)
            self.assertNotIn("headers", result["candidatas"][0])
            (item,) = result["extraccion_visual"]["abstracts"]
            self.assertEqual(item["abstract"]["lang"], "und")

    def test_rechaza_salidas_que_puedan_sobrescribir_archivos(self):
        self._manifest(1)
        for output in (self.experiment, self.documents / "idiomas", self.root):
            with self.subTest(output=output), self.assertRaises(ValueError):
                derive_languages(self.experiment, output)
        derived = self.root / "idiomas"
        derived.mkdir()
        (derived / "archivo").write_bytes(b"original")
        with self.assertRaises(FileExistsError):
            derive_languages(self.experiment, derived)
        self.assertEqual((derived / "archivo").read_bytes(), b"original")

    def test_reportes_y_verificacion(self):
        reference = "Ação, saúde\r\n🌎."
        self._csv(
            [
                self._row("mis-8"),
                self._row(
                    "4",
                    pt=reference,
                    en="abc",
                    **{
                        "Extraido PT": " " + reference + " ",
                        "Similaridade PT": "100,00%",
                        "Excesso Metadado PT": "0,0%",
                        "Excesso Extraído PT": "0%",
                        "Resultado PT": "Cortado + Sujeira",
                        "Extraído EN": "axc",
                        "Similaridade EN": "67%",
                        "Excesso Metadado EN": "0.33",
                        "Excesso Extraido EN": "50%",
                        "Resultado EN": "Tx_MM",
                        "Explicação": "linha 1,\nlinha 2",
                    },
                ),
            ],
            delimiter=";",
        )
        self._manifest(4)
        self._document(
            4,
            "completado",
            _candidate("pt", "Texto diferente"),
            _candidate("en", "abc"),
        )
        (self.documents / "mis-8.json").write_text("inválido", encoding="utf-8")
        report = self._run()
        [detail] = self._read("evaluacion.json")["documentos"]
        self.assertEqual(detail["id"], "mis-4")
        pt, en = detail["idiomas"].values()
        self.assertEqual(pt["referencia"], reference)
        self.assertEqual(pt["base"]["clasificacion_original"], "Cortado + Sujeira")
        self.assertEqual(pt["base"]["clasificacion"], "TP")
        self.assertEqual(detail["explicacion_original"], "linha 1,\nlinha 2")
        self.assertEqual(pt["comparacion_estricta"]["cambio"], "regresion")
        self.assertEqual(en["comparacion_estricta"]["cambio"], "mejora")
        self.assertAlmostEqual(
            en["comparacion_estricta"]["diferencias"]["similaridad"], 1 / 3
        )
        self.assertEqual(
            report["exitosos"]["comparacion_estricta"]["total"]["transiciones"][
                "Tx_MM"
            ]["TP"],
            1,
        )
        verification = self._read("verificacion_metodologia.json")
        self.assertEqual(verification["metricas_verificadas"], 6)
        self.assertEqual(
            [d["campo"] for d in verification["divergencias"]],
            ["clasificacion", "exceso_extraido"],
        )
        self.assertEqual(self._read("informe.json"), report)
        with (self.output / "evaluacion.csv").open(
            encoding="utf-8", newline=""
        ) as stream:
            rows = list(csv.DictReader(stream))
        self.assertEqual(
            [(row["id"], row["idioma"]) for row in rows],
            [("mis-4", "pt"), ("mis-4", "en")],
        )
        self.assertEqual(rows[0]["referencia"], reference)
        self.assertEqual(rows[1]["vlm_estricto_clasificacion"], "TP")

    def test_rechaza_entradas_invalidas(self):
        self._manifest(1)
        self._csv([["1"]], ["ID-mis"])
        with self.assertRaisesRegex(ValueError, "columnas obligatorias"):
            self._run()
        self._csv([self._row("1"), self._row("mis-1")])
        with self.assertRaisesRegex(ValueError, "ID duplicado"):
            self._run()
        self._csv([self._row("2")])
        with self.assertRaisesRegex(ValueError, "sin referencia.*mis-1"):
            self._run()
        self._csv([self._row("1")])
        self._manifest(1, 1)
        with self.assertRaisesRegex(ValueError, "ID duplicado"):
            self._run()
        self.assertFalse(self.output.exists())

    def test_idiomas_y_ambiguedad(self):
        self._manifest(1)
        self._csv([self._row("1", pt="Amostra visual.", en="Visual sample.")])
        self._document(
            1,
            "completado",
            _candidate("pt", "Visual sample.", complete=False),
            _candidate("pt", "Outro resultado"),
            _candidate("und", "Amostra visual."),
            _candidate("en", "Sem correspondência"),
        )
        report = self._run()
        [detail] = self._read("evaluacion.json")["documentos"]
        self.assertEqual(len(detail["resumenes_visuales"]), 4)
        self.assertEqual(detail["ambiguedades"], {"pt": [1, 2]})
        self.assertEqual(detail["sin_asociacion_diagnostica"], [2, 4])
        self.assertEqual(
            detail["errores_idioma"],
            [
                {"candidato": 3, "declarado": "und", "referencia": "pt"},
                {"candidato": 1, "declarado": "pt", "referencia": "en"},
            ],
        )
        pt, en = detail["idiomas"].values()
        self.assertEqual(pt["vlm_estricto"]["candidato"], 1)
        self.assertFalse(pt["vlm_estricto"]["end_complete"])
        self.assertEqual(pt["vlm_estricto"]["pages"], [2])
        self.assertEqual(pt["vlm_estricto"]["header"], "ABSTRACT")
        self.assertEqual(en["vlm_estricto"]["candidato"], 4)
        self.assertEqual(pt["vlm_diagnostico"]["candidato"], 3)
        self.assertEqual(en["vlm_diagnostico"]["candidato"], 1)
        self.assertEqual(report["errores_idioma"]["total"], 2)
        self.assertEqual(report["resumenes_sin_asociacion_diagnostica"]["total"], 2)
        self.assertEqual(
            report["recuperacion_efectiva"]["vlm_diagnostico"]["total"]["precision"],
            0.5,
        )

    def test_asociacion_umbral_y_desempate(self):
        self._manifest(1, 2, 3)
        self._csv(
            [
                self._row("1", pt="ab", en="ab"),
                self._row("2", pt="ab", en="ab"),
                self._row("3", pt="ab", en="ac"),
            ]
        )
        self._document(1, "completado", _candidate("en", "ax"), _candidate("und", "zz"))
        self._document(2, "completado", _candidate("en", "ax"), _candidate("pt", "ay"))
        self._document(3, "completado", _candidate("en", "ac"), _candidate("en", "ab"))
        self._run()
        documents = self._read("evaluacion.json")["documentos"]
        self.assertEqual(
            [
                [
                    item["vlm_diagnostico"]["candidato"]
                    for item in doc["idiomas"].values()
                ]
                for doc in documents
            ],
            [[1, None], [1, 2], [2, 1]],
        )

    def test_denominadores_por_idioma(self):
        self._manifest(1)
        self._csv([self._row("1", pt="aaaa", en="bbbb")])
        self._document(
            1,
            "completado",
            _candidate("und", "aaaa"),
            _candidate("pt", "bbbb"),
            _candidate("pt", "bbbb"),
            _candidate("und", "cccc"),
            _candidate("en", "bbbb"),
        )
        report = self._run()
        strict = report["recuperacion_efectiva"]["vlm_estricto"]
        diagnostic = report["recuperacion_efectiva"]["vlm_diagnostico"]
        self.assertEqual(strict["total"]["predicciones"], 5)
        self.assertEqual(strict["pt"]["predicciones"], 2)
        self.assertEqual(strict["pt"]["precision"], 0)
        self.assertEqual(strict["en"]["predicciones"], 1)
        self.assertEqual(strict["en"]["precision"], 1)
        self.assertEqual(diagnostic["total"]["predicciones"], 5)
        self.assertEqual(diagnostic["total"]["precision"], 2 / 5)
        for lang in ("pt", "en"):
            self.assertEqual(diagnostic[lang]["recall"], 1)
            self.assertIsNone(diagnostic[lang]["precision"])
            self.assertIsNone(diagnostic[lang]["predicciones"])
            self.assertIsNone(
                report["exitosos"]["vlm_diagnostico"][lang]["recuperacion"]["precision"]
            )
        self.assertEqual(report["errores_idioma"]["total"], 2)
        self.assertEqual(
            report["resumenes_sin_asociacion_diagnostica"]["por_idioma_declarado"],
            {"pt": 1, "und": 1, "en": 1},
        )

    def test_niveles_de_recuperacion(self):
        self._manifest(1, 2, 3, 4, 5, 6, 7)
        pairs = [
            ("abc", "abc"),
            ("abc", "abczzz"),
            ("abczzz", "abc"),
            ("abc", "abx"),
            ("abc", " \ufeff "),
            ("abc", "abc"),
            ("abc", "abc"),
        ]
        self._csv(
            [
                self._row(str(index), pt=ref, **{"Extraido PT": extracted})
                for index, (ref, extracted) in enumerate(pairs, 1)
            ]
        )
        for index, (_, extracted) in enumerate(pairs[:4], 1):
            self._document(index, "completado", _candidate("pt", extracted))
        self._document(5, "sin_resumenes")
        self._document(6, "parcial", _candidate("pt", "abc"))
        self._document(7, "fallido")
        report = self._run()
        for strategy in ("base", "vlm_estricto", "vlm_diagnostico"):
            with self.subTest(estrategia=strategy):
                success = report["exitosos"][strategy]["pt"]["recuperacion"]
                self.assertEqual(
                    success["referencias_tp"], {"cantidad": 1, "tasa": 1 / 5}
                )
                self.assertEqual(
                    success["referencias_tp_sujeira_cortado"],
                    {"cantidad": 3, "tasa": 3 / 5},
                )
                self.assertEqual(
                    success["referencias_con_texto"], {"cantidad": 4, "tasa": 4 / 5}
                )
                self.assertEqual(success["referencias_sin_texto_tras_exito"], 1)
                partial = report["parciales"][strategy]["pt"]["recuperacion"]
                self.assertEqual(partial["referencias_tp"], {"cantidad": 1, "tasa": 1})
                effective = report["recuperacion_efectiva"][strategy]["total"]
                self.assertEqual(
                    effective["referencias_tp"]["tasa"], effective["recall"]
                )
                blocked = effective["referencias_afectadas_por_fallos"]
                self.assertEqual(blocked, None if strategy == "base" else 1)
                unfilled = report["recuperacion_efectiva"][strategy]["en"]
                self.assertEqual(
                    unfilled["referencias_con_texto"], {"cantidad": 0, "tasa": None}
                )

    def test_umbral_configurable(self):
        self._manifest(1)
        self._csv([self._row("1", pt="ab", en="cd")])
        self._document(1, "completado", _candidate("pt", "ax"), _candidate("en", "cd"))
        for minimum, selected in ((0, 1), (0.50, 1), (0.51, None), (1, None)):
            with self.subTest(umbral=minimum), patch("builtins.print"):
                self.assertEqual(
                    main(
                        [
                            str(self.reference),
                            str(self.experiment),
                            str(self.output),
                            "--match-minimum",
                            str(minimum),
                        ]
                    ),
                    0,
                )
                detail = self._read("evaluacion.json")
                self.assertEqual(
                    detail["umbrales"]["similaridad_minima_diagnostica"], minimum
                )
                [document] = detail["documentos"]
                self.assertEqual(
                    document["idiomas"]["pt"]["vlm_diagnostico"]["candidato"], selected
                )
                self.assertEqual(
                    document["idiomas"]["pt"]["vlm_estricto"]["candidato"], 1
                )
                self.assertEqual(
                    document["idiomas"]["en"]["vlm_diagnostico"]["candidato"], 2
                )

    def test_umbral_invalido(self):
        for minimum in (-0.01, 1.01, float("nan"), float("inf")):
            with (
                self.subTest(umbral=minimum),
                self.assertRaisesRegex(ValueError, "entre 0 y 1"),
            ):
                evaluate(
                    self.reference, self.experiment, self.output, match_minimum=minimum
                )
        self.assertFalse(self.output.exists())

    def test_trazabilidad(self):
        manifest = {
            "ids": ["mis-1"],
            "configuracion": {
                "experimento": "corrida-sintetica",
                "dpi": 150,
                "version_metodologia": 1,
            },
            "metadatos": {
                "inicio_utc": "2026-01-01T00:00:00+00:00",
                "digest_modelo": None,
            },
        }
        path = self.experiment / "configuracion.json"
        self._write(path, manifest)
        self._csv([self._row("1")])
        original = path.read_bytes()
        report = evaluate(
            self.reference, self.experiment, self.output, match_minimum=0.7
        )
        self.assertEqual(
            report["umbrales"],
            {"t1": 0.9, "t2": 0.05, "similaridad_minima_diagnostica": 0.7},
        )
        self.assertEqual(
            report["trazabilidad"],
            {
                "experimento": "corrida-sintetica",
                "configuracion": manifest["configuracion"],
                "metadatos": manifest["metadatos"],
                "sha256_csv_referencia": sha256(
                    self.reference.read_bytes()
                ).hexdigest(),
                "version_metodologia_evaluacion": 2,
            },
        )
        for name in (
            "evaluacion.json",
            "informe.json",
            "verificacion_metodologia.json",
        ):
            saved = self._read(name)
            self.assertEqual(saved["trazabilidad"], report["trazabilidad"])
            self.assertEqual(saved["umbrales"], report["umbrales"])
        self.assertEqual(path.read_bytes(), original)

    def test_trazabilidad_manifiesto_anterior(self):
        self._manifest(1)
        self._csv([self._row("1")])
        report = self._run()
        self.assertEqual(report["umbrales"]["similaridad_minima_diagnostica"], 0.50)
        for name in ("experimento", "configuracion", "metadatos"):
            self.assertIsNone(report["trazabilidad"][name])
        self._write(
            self.experiment / "configuracion.json",
            {
                "ids": ["mis-1"],
                "experimento": "corrida-anterior",
                "configuracion": {"dpi": 150},
            },
        )
        report = self._run()
        self.assertEqual(report["trazabilidad"]["experimento"], "corrida-anterior")
        self.assertEqual(report["trazabilidad"]["configuracion"], {"dpi": 150})
        self.assertIsNone(report["trazabilidad"]["metadatos"])

    def test_estados_y_denominadores(self):
        self._manifest(1, 2, 3, 4, 5, 6, 7, 8)
        self._csv([self._row(str(number)) for number in range(1, 9)])
        self._document(
            1, "completado", _candidate("pt", "Texto português."), duration=2
        )
        self._document(2, "sin_resumenes", duration=3)
        self._document(3, "sin_candidatas", duration=4)
        self._document(4, "parcial", _candidate("pt", "Texto português."), duration=5)
        self._document(5, "fallido", duration=6)
        self._document(6, "ausente", duration=50)
        self._document(7, "ambiguo", duration=50)
        report = self._run()
        self.assertEqual(
            report["cobertura_operativa"],
            {
                "solicitados": 8,
                "exitosos": 3,
                "parciales": 1,
                "evaluados": 4,
                "sin_evaluacion": 4,
                "tasa_exito": 3 / 8,
            },
        )
        self.assertEqual(
            report["tiempos_segundos"],
            {"documentos": 5, "promedio": 4, "mediana": 4, "p95": 6},
        )
        self.assertEqual(
            report["exitosos"]["vlm_estricto"]["pt"]["clasificaciones"],
            {"TP": 1, "FN": 2},
        )
        self.assertEqual(report["parciales"]["vlm_estricto"]["pt"]["identicos"], 1)
        recovery = report["recuperacion_efectiva"]["vlm_estricto"]["total"]
        self.assertEqual(recovery["recall"], 2 / 8)
        self.assertEqual(recovery["precision"], 1)
        self.assertEqual(recovery["referencias_sin_texto_tras_exito"], 2)
        self.assertEqual(recovery["referencias_afectadas_por_fallos"], 4)
        self.assertEqual(
            recovery["no_recuperados_por_estado"],
            {
                "sin_resumenes": 1,
                "sin_candidatas": 1,
                "fallido": 1,
                "ausente": 1,
                "ambiguo": 1,
                "no_procesado": 1,
            },
        )
        details = self._read("evaluacion.json")["documentos"]
        self.assertEqual(details[7]["estado"], "no_procesado")
        for doc in details[4:]:
            self.assertIsNone(doc["idiomas"]["pt"]["vlm_estricto"])
            self.assertIsNone(doc["idiomas"]["pt"]["comparacion_estricta"])

    def test_protege_los_archivos_de_entrada(self):
        self._manifest(1)
        self._csv([self._row("1")])
        original = self.experiment / "informe.json"
        original.write_text("{}", encoding="utf-8")
        for output in (self.experiment, self.documents):
            with self.assertRaisesRegex(ValueError, "resultados brutos"):
                evaluate(self.reference, self.experiment, output)
        self.assertEqual(original.read_text(encoding="utf-8"), "{}")

    def test_muestra_vacia(self):
        self._manifest()
        self._csv([])
        report = self._run()
        self.assertIsNone(report["cobertura_operativa"]["tasa_exito"])
        self.assertEqual(self._read("evaluacion.json")["documentos"], [])
        with (self.output / "evaluacion.csv").open(
            encoding="utf-8", newline=""
        ) as stream:
            reader = csv.DictReader(stream)
            self.assertIn("vlm_estricto_clasificacion", reader.fieldnames)
            self.assertEqual(list(reader), [])

    def test_rechaza_resultado_exitoso_invalido(self):
        self._manifest(1)
        self._csv([self._row("1")])
        self._document(1, "completado")
        with self.assertRaisesRegex(ValueError, "no concuerdan"):
            self._run()
        self.assertFalse(self.output.exists())

    def test_comando_independiente(self):
        self._manifest(1)
        self._csv([self._row("1")])
        self._document(1, "sin_resumenes")
        before = {path: path.read_bytes() for path in self.experiment.rglob("*.json")}
        result = subprocess.run(
            [
                sys.executable,
                "-m",
                "pdfsum.experiments.evaluate_visual_abstracts",
                str(self.reference),
                str(self.experiment),
                str(self.output),
            ],
            capture_output=True,
            text=True,
            check=True,
            env={
                **os.environ,
                "PYTHONPATH": str(Path(__file__).resolve().parents[1] / "src"),
            },
        )
        self.assertIn("Informe guardado", result.stdout)
        self.assertEqual({path: path.read_bytes() for path in before}, before)
        self.assertTrue((self.output / "informe.json").is_file())
