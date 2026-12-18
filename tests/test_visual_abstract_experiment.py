"""Pruebas del ejecutor experimental con Poppler y Ollama simulados."""

import io
import json
import subprocess
import unittest
from hashlib import sha256
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch
from urllib.error import HTTPError

from pdfsum.adapters.visual_abstract_extraction import read_visual_model_digest
from pdfsum.adapters.visual_abstract_prompts import get_prompt_template
from pdfsum.experiments.visual_abstracts import Settings, main, run_experiment

_MODULE = "pdfsum.experiments.visual_abstracts"


class TestVisualAbstractExperiment(unittest.TestCase):
    def setUp(self):
        temporary = TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        root = Path(temporary.name)
        self.ids = root / "ids.txt"
        self.input = root / "pdfs"
        self.output = root / "salida"
        self.input.mkdir()
        self.result = self.output / "prueba"
        self.poppler = self._patch("subprocess.run", side_effect=self._poppler)
        self.digest = self._patch(
            f"{_MODULE}.read_visual_model_digest", return_value=None
        )
        self.progress = self._patch("builtins.print")
        self.ollama = self._patch("urllib.request.urlopen")
        self.reply = '{"abstracts": []}'
        self.metrics = {
            "total_duration": 101,
            "load_duration": 1,
            "prompt_eval_count": 10,
            "prompt_eval_duration": 20,
            "eval_count": 30,
            "eval_duration": 80,
            "done_reason": "stop",
        }
        self.ollama.side_effect = lambda *args, **kwargs: self._response()
        self.text = "Portada\f\fResumen: Texto de origen.\fFinal.\f"
        self.rendered = []
        self.page_count = 4

    def _patch(self, target, **kwargs):
        patcher = patch(target, **kwargs)
        self.addCleanup(patcher.stop)
        return patcher.start()

    def _response(self):
        return io.BytesIO(
            json.dumps({"done": True, "response": self.reply, **self.metrics}).encode()
        )

    def _poppler(self, command, **kwargs):
        if command[0] == "pdftotext":
            return subprocess.CompletedProcess(command, 0, self.text)
        if command[0] == "pdfinfo":
            return subprocess.CompletedProcess(
                command, 0, f"Pages: {self.page_count}\n"
            )
        self.assertEqual(command[0], "pdftoppm")
        page = int(command[command.index("-f") + 1])
        dpi = int(command[command.index("-r") + 1])
        self.rendered.append((page, dpi))
        Path(command[-1]).with_suffix(".png").write_bytes(b"imagen simulada")
        return subprocess.CompletedProcess(command, 0)

    def _inputs(self, numbers, *pdf_names):
        self.ids.write_text(
            "".join(f"mis-{number}\n" for number in numbers), encoding="utf-8"
        )
        for name in pdf_names:
            (self.input / name).touch()

    def _run(self, settings=None, **kwargs):
        return run_experiment(
            self.ids,
            self.input,
            self.output,
            "prueba",
            settings or Settings(),
            **kwargs,
        )

    def _json(self, path):
        return json.loads(path.read_text(encoding="utf-8"))

    def _document(self, number):
        return self._json(self.result / "documentos" / f"mis-{number}.json")

    def test_resolucion_y_reporte(self):
        self._inputs(
            [1, 2, 3, 1], "1_unico.pdf", "2_a.pdf", "2_b.pdf", "31_distinto.pdf"
        )
        (self.input / "1_directorio.pdf").mkdir()
        report = self._run()
        manifest = self._json(self.result / "configuracion.json")
        self.assertEqual(manifest["ids"], ["mis-1", "mis-2", "mis-3"])
        self.assertRegex(
            manifest["configuracion"]["implementacion"], r"^sha256:[a-f0-9]{64}$"
        )
        self.assertEqual(report, self._json(self.result / "informe.json"))
        self.assertEqual(report["solicitados"], 3)
        self.assertEqual(report["procesados"], 1)
        self.assertEqual(report["ambiguos"], {"mis-2": ["2_a.pdf", "2_b.pdf"]})
        self.assertEqual(report["ausentes"], ["mis-3"])
        self.assertEqual(report["documentos_con_fallos"], 0)
        self.assertEqual(self._document(1)["pdf"], "1_unico.pdf")
        self.assertIsNone(self._document(2)["pdf"])
        self.assertEqual(self._document(3)["estado"], "ausente")
        durations = report["tiempos_segundos"]
        for key in ("total_documentos", "promedio", "mediana", "p95"):
            self.assertEqual(durations[key], self._document(1)["tiempo_total_segundos"])

    def test_parametros_y_persistencia(self):
        self._inputs([1], "1_unico.pdf")
        settings = Settings(
            model="modelo-de-prueba",
            dpi=120,
            num_ctx=4096,
            max_group_pages=1,
            max_extra_pages=0,
            initial_pages=0,
            timeout=19,
            prompt_version="PROMPT-03",
        )
        self.reply = json.dumps(
            {
                "abstracts": [
                    {
                        "lang": " SPA ",
                        "text": "Este estudio evaluó la salud de los pacientes.",
                        "header": "Resumen",
                        "pages": [3],
                        "start_complete": True,
                        "end_complete": False,
                    }
                ]
            }
        )
        self.ollama.side_effect = [
            self._response(),
            io.BytesIO(
                json.dumps({"done": True, "response": '{"abstracts": []}'}).encode()
            ),
        ]
        report = self._run(settings)
        result = self._document(1)
        self.assertEqual(self.rendered, [(3, 120), (4, 120)])
        self.assertEqual(
            result["candidatas"],
            [
                {
                    "page": 3,
                    "reasons": ["encabezado"],
                    "headers": [{"text": "Resumen", "lang": "es"}],
                },
                {"page": 4, "reasons": ["continuacion"], "headers": []},
            ],
        )
        self.assertEqual(result["configuracion"], report["configuracion"])
        for call in self.ollama.call_args_list:
            body = json.loads(call.args[0].data)
            self.assertEqual(body["model"], settings.model)
            self.assertEqual(body["options"]["num_ctx"], settings.num_ctx)
            self.assertEqual(call.kwargs["timeout"], settings.timeout)
            self.assertEqual(len(body["images"]), 1)
        (abstract,) = result["extraccion_visual"]["abstracts"]
        self.assertEqual(abstract["abstract"]["lang"], "es")
        self.assertEqual(
            abstract["abstract"]["text"],
            "Este estudio evaluó la salud de los pacientes.",
        )
        self.assertEqual(abstract["declared_lang"], " SPA ")
        self.assertEqual(abstract["language_method"], "lexico")
        self.assertEqual(len(result["solicitudes_ollama"]), 2)
        (language_diagnostic,) = result["diagnosticos_idioma"]
        self.assertEqual(
            language_diagnostic["evidencia"], abstract["language_evidence"]
        )
        self.assertEqual(abstract["language_evidence"]["header_language"], "es")
        self.assertEqual(abstract["language_evidence"]["page_languages"], ["es"])
        self.assertEqual(abstract["pages"], [3])
        self.assertTrue(abstract["start_complete"])
        self.assertFalse(abstract["end_complete"])
        self.assertEqual(report["abstracts_recuperados"], 1)
        self.assertEqual(
            set(result["tiempos_segundos"]),
            {
                "localizacion",
                "lectura_texto",
                "seleccion",
                "extraccion",
            },
        )
        self.assertEqual(result["estado"], "completado")
        self.assertEqual(
            result["solicitudes_ollama"][0]["respuesta_original"], self.reply
        )
        self.assertEqual(result["solicitudes_ollama"][0]["metricas"], self.metrics)
        self.assertEqual(result["solicitudes_ollama"][1]["metricas"], {})

    def test_reanudacion_y_configuracion(self):
        self._inputs([1, 2], "1_a.pdf", "2_b.pdf")
        self.ollama.side_effect = [self._response(), KeyboardInterrupt]
        settings = Settings(initial_pages=0, max_group_pages=2)
        with self.assertRaises(KeyboardInterrupt):
            self._run(settings)
        saved = self._document(1)
        manifest = self.result / "configuracion.json"
        saved_manifest = self._json(manifest)
        self.assertTrue(saved_manifest["metadatos"]["inicio_utc"].endswith("+00:00"))
        self.assertFalse((self.result / "documentos" / "mis-2.json").exists())
        with self.assertRaisesRegex(ValueError, "configuración difiere"):
            self._run(Settings(dpi=300))
        with self.assertRaisesRegex(ValueError, "configuración difiere"):
            self._run(
                Settings(initial_pages=0, max_group_pages=2, prompt_version="PROMPT-01")
            )
        self.ollama.side_effect = [self._response()]
        report = self._run(settings)
        self.assertEqual(self._document(1), saved)
        self.assertEqual(self._json(manifest), saved_manifest)
        self.digest.assert_called_once()
        self.assertEqual(report["procesados"], 1)
        self.assertEqual(report["ignorados_completados"], 1)
        self.assertEqual(report["estados"], {"sin_resumenes": 2})

    def test_rechaza_cambios_en_el_manifiesto(self):
        self._inputs([1, 2])
        self._run()
        with (
            patch(f"{_MODULE}._implementation_id", return_value="otra"),
            self.assertRaisesRegex(ValueError, "implementación difiere"),
        ):
            self._run()
        with (
            patch(f"{_MODULE}._METHODOLOGY_VERSION", 99),
            self.assertRaisesRegex(ValueError, "configuración difiere"),
        ):
            self._run()
        self._inputs([2, 1])
        with self.assertRaisesRegex(ValueError, "configuración difiere"):
            self._run()
        manifest = self.result / "configuracion.json"
        manifest.write_text(json.dumps({"experimento": "prueba"}), encoding="utf-8")
        with self.assertRaisesRegex(ValueError, "no está identificada"):
            self._run()

    def test_registra_digest_del_modelo(self):
        self._inputs([1])
        self.digest.side_effect = read_visual_model_digest
        self.ollama.side_effect = [
            io.BytesIO(b'{"models":[{"name":"modelo:latest","digest":"abc123"}]}')
        ]
        self._run(Settings(model="modelo"))
        self.assertEqual(
            self._json(self.result / "configuracion.json")["metadatos"][
                "digest_modelo"
            ],
            "abc123",
        )
        self.assertTrue(self.ollama.call_args.args[0].endswith("/api/tags"))
        self.assertEqual(self.ollama.call_args.kwargs["timeout"], 3)

    def test_divergencia_de_paginas_fisicas(self):
        self._inputs([1], "1_a.pdf")
        self.text = "Portada\fResumen: Texto de origen.\f"
        report = self._run()
        record = self._document(1)
        self.assertEqual(record["estado"], "fallido")
        self.assertEqual(report["fallos_por_categoria"], {"divergencia_paginas": 1})
        self.assertIn("2 páginas de texto", record["fallos"][0]["detalle_original"])
        self.assertIn("4 páginas físicas", record["fallos"][0]["detalle_original"])
        self.assertEqual(record["candidatas"], [])
        self.assertEqual(self.rendered, [])
        self.ollama.assert_not_called()

    def test_progreso_del_lote(self):
        self._inputs([1, 2], "1_a.pdf", "2_b.pdf")
        self.poppler.side_effect = self._poppler_con_fallo
        self._run()
        first, failed, second, completed = self.progress.call_args_list
        self.assertEqual(first.args[0], "[1/2] mis-1 Iniciando el procesamiento")
        self.assertIn("estado=fallido", failed.args[0])
        self.assertIn("categorías de fallo=lectura_texto", failed.args[0])
        self.assertEqual(second.args[0], "[2/2] mis-2 Iniciando el procesamiento")
        self.assertRegex(
            completed.args[0],
            r"estado=sin_resumenes .* páginas candidatas=4 .* "
            r"resúmenes recuperados=0 .* tiempo=\d+\.\d{2} s",
        )
        self.assertTrue(
            all(call.kwargs == {"flush": True} for call in self.progress.call_args_list)
        )
        self.progress.reset_mock()
        self._run()
        self.assertEqual(self.progress.call_count, 2)
        for position, call in enumerate(self.progress.call_args_list, 1):
            self.assertTrue(
                call.args[0].startswith(
                    f"[{position}/2] mis-{position} Omitido al retomar"
                )
            )
            self.assertEqual(call.kwargs, {"flush": True})

    def test_fallos_y_reintento(self):
        self._inputs([1, 2, 3], "1_a.pdf", "2_b.pdf", "3_c.pdf")
        settings = Settings(initial_pages=0, max_group_pages=2)
        self.poppler.side_effect = self._poppler_con_fallo
        report = self._run(settings)
        self.assertEqual(report["documentos_con_fallos"], 1)
        self.assertEqual(report["fallos_por_categoria"], {"lectura_texto": 1})
        self.assertEqual(self._document(1)["estado"], "fallido")
        self.assertEqual(
            self._document(1)["fallos"][0]["detalle_original"], "Tiempo agotado"
        )
        self.assertEqual(self._document(2)["estado"], "sin_resumenes")
        self.assertEqual(self._document(3)["estado"], "sin_resumenes")
        report = self._run(settings)
        self.assertEqual(report["fallos_previos_sin_reintento"], 1)
        self.assertEqual(report["procesados"], 0)
        self.poppler.side_effect = self._poppler
        report = self._run(settings, retry_failures=True)
        self.assertEqual(report["documentos_con_fallos"], 0)
        self.assertEqual(report["procesados"], 1)
        self.assertEqual(report["ignorados_completados"], 2)

    def _poppler_con_fallo(self, command, **kwargs):
        if command[0] == "pdftotext" and Path(command[-2]).name == "1_a.pdf":
            raise subprocess.TimeoutExpired("pdftotext", 120, stderr=b"Tiempo agotado")
        return self._poppler(command, **kwargs)

    def test_diagnostico_de_respuesta_sin_normalizar(self):
        self._inputs([1], "1_a.pdf")
        self.reply = "  respuesta inválida\n"
        report = self._run(Settings(initial_pages=0))
        self.assertEqual(report["fallos_por_categoria"], {"respuesta_invalida": 1})
        self.assertEqual(
            self._document(1)["solicitudes_ollama"][0]["respuesta_original"], self.reply
        )

    def test_diagnostico_de_errores_http(self):
        self._inputs([1, 2, 3], "1_a.pdf", "2_b.pdf", "3_c.pdf")
        reasons = (
            "CUDA error: out of memory",
            "the input length exceeds the context length",
            "Failed to create new sequence: entire prompt removed by truncation",
        )
        self.ollama.side_effect = [
            HTTPError(
                "http://ollama/api/generate",
                code,
                "error",
                {},
                io.BytesIO(json.dumps({"error": reason}).encode()),
            )
            for code, reason in zip((500, 400, 500), reasons)
        ]
        report = self._run(Settings(initial_pages=0))
        self.assertEqual(
            report["fallos_por_categoria"], {"cuda_oom": 1, "contexto_excedido": 2}
        )
        for number, code, reason in zip((1, 2, 3), (500, 400, 500), reasons):
            (diagnostic,) = self._document(number)["solicitudes_ollama"]
            self.assertEqual(diagnostic["codigo_http"], code)
            self.assertEqual(diagnostic["motivo"], reason)
            call = self.ollama.call_args_list[number - 1]
            prompt = json.loads(call.args[0].data)["prompt"]
            self.assertEqual(diagnostic["prompt"], prompt)
            self.assertEqual(
                diagnostic["prompt_sha256"], sha256(prompt.encode()).hexdigest()
            )

    def test_trazabilidad_cuando_se_agota_el_tiempo(self):
        self._inputs([1], "1_a.pdf")
        self.ollama.side_effect = TimeoutError
        report = self._run(Settings(initial_pages=0))
        self.assertEqual(report["fallos_por_categoria"], {"comunicacion": 1})
        (diagnostic,) = self._document(1)["solicitudes_ollama"]
        prompt = json.loads(self.ollama.call_args.args[0].data)["prompt"]
        self.assertEqual(diagnostic["prompt"], prompt)
        self.assertEqual(
            diagnostic["prompt_sha256"], sha256(prompt.encode()).hexdigest()
        )

    def test_resultado_parcial_y_limite_de_generacion(self):
        self._inputs([1], "1_a.pdf")
        self.metrics["done_reason"] = "length"
        truncated = self._response()
        self.metrics["done_reason"] = "stop"
        self.ollama.side_effect = [self._response(), truncated]
        report = self._run(Settings(initial_pages=0, max_group_pages=1))
        record = self._document(1)
        self.assertEqual(record["estado"], "parcial")
        self.assertTrue(record["extraccion_visual"]["partial"])
        self.assertEqual(record["extraccion_visual"]["successful_groups"], 1)
        self.assertEqual(report["fallos_por_categoria"], {"limite_generacion": 1})

    def test_sin_candidatas_no_consulta_el_modelo(self):
        self._inputs([1], "1_a.pdf")
        self.text = "\f" * 4
        report = self._run(Settings(initial_pages=0))
        self.assertEqual(report["estados"], {"sin_candidatas": 1})
        self.assertEqual(report["documentos_con_fallos"], 0)
        self.ollama.assert_not_called()

    def test_comando_independiente(self):
        self._inputs([5])
        with patch("builtins.print"):
            status = main(
                [
                    str(self.ids),
                    str(self.input),
                    str(self.output),
                    "prueba",
                    "--num-ctx",
                    "8192",
                ]
            )
        self.assertEqual(status, 0)
        self.assertEqual(self._document(5)["configuracion"]["num_ctx"], 8192)

    def test_seleccion_adaptativa_por_comando(self):
        self._inputs([1], "1_unico.pdf")
        args = [str(self.ids), str(self.input), str(self.output)]
        vlm = [
            "--model",
            "modelo-de-prueba",
            "--prompt-version",
            "PROMPT-00",
            "--dpi",
            "150",
            "--num-ctx",
            "8192",
            "--max-group-pages",
            "2",
            "--max-extra-pages",
            "0",
            "--initial-pages",
            "3",
            "--timeout",
            "240",
        ]
        self.assertEqual(main([*args, "base", *vlm]), 0)
        base = self._json(self.output / "base" / "documentos" / "mis-1.json")
        self.assertEqual(base["configuracion"]["page_selection"], "baseline")
        self.assertEqual([item["page"] for item in base["candidatas"]], [1, 2, 3, 4])
        self.assertEqual(
            [item["paginas"] for item in base["solicitudes_ollama"]], [[1, 2], [3, 4]]
        )

        self.rendered.clear()
        self.assertEqual(
            main([*args, "prueba", *vlm, "--page-selection", "adaptive"]), 0
        )
        record = self._document(1)
        manifest = self._json(self.result / "configuracion.json")
        self.assertEqual(record["configuracion"], manifest["configuracion"])
        self.assertEqual(record["configuracion"]["page_selection"], "adaptive")
        for key in (
            "model",
            "prompt_version",
            "prompt_template_sha256",
            "dpi",
            "num_ctx",
            "max_group_pages",
            "max_extra_pages",
            "initial_pages",
            "timeout",
        ):
            self.assertEqual(record["configuracion"][key], base["configuracion"][key])
        self.assertEqual(self.rendered, [(3, 150), (4, 150)])
        self.assertEqual(
            [item["reasons"] for item in record["candidatas"]],
            [["encabezado"], ["continuacion"]],
        )
        self.assertEqual(
            [item["paginas"] for item in record["solicitudes_ollama"]], [[3, 4]]
        )

    def test_seleccion_adaptativa_agrupa_los_extremos_sin_cruzar_el_hueco(self):
        self._inputs([1], "1_unico.pdf")
        self.page_count = 8
        self.text = "\f" * self.page_count
        self._run(Settings(page_selection="adaptive", max_group_pages=2))
        record = self._document(1)
        self.assertEqual(
            [item["page"] for item in record["candidatas"]], [1, 2, 3, 6, 7, 8]
        )
        self.assertEqual(
            [item["paginas"] for item in record["solicitudes_ollama"]],
            [[1, 2], [3], [6, 7], [8]],
        )

    def test_reanuda_solo_con_el_mismo_modo_de_seleccion(self):
        self._inputs([1], "1_unico.pdf")
        settings = Settings(page_selection="adaptive")
        self._run(settings)
        saved = self._document(1)
        with self.assertRaisesRegex(ValueError, "configuración difiere"):
            self._run()
        self.assertEqual(self._run(settings)["ignorados_completados"], 1)
        self.assertEqual(self._document(1), saved)
        self.digest.assert_called_once()
        self.ollama.assert_called_once()

    def test_versiones_del_prompt_y_trazabilidad(self):
        self._inputs([1], "1_a.pdf")
        self.reply = json.dumps(
            {
                "abstracts": [
                    {
                        "lang": "es",
                        "header": None,
                        "text": "La muestra incluyó 120 participantes.",
                        "pages": [1],
                        "start_complete": False,
                        "end_complete": True,
                    }
                ]
            }
        )
        args = [str(self.ids), str(self.input), str(self.output)]
        prompts = {}
        hashes = set()
        for version in ("PROMPT-00", "PROMPT-01", "PROMPT-02", "PROMPT-03"):
            with self.subTest(version=version):
                self.result = self.output / version
                self.ollama.reset_mock()
                self.ollama.side_effect = [
                    self._response(),
                    io.BytesIO(b'{"done":true,"response":"{\\"abstracts\\":[]}"}'),
                ]
                self.assertEqual(main([*args, version, "--prompt-version", version]), 0)
                config = self._json(self.result / "configuracion.json")["configuracion"]
                record = self._document(1)
                (abstract,) = record["extraccion_visual"]["abstracts"]
                self.assertEqual(abstract["abstract"]["header"], "")
                self.assertFalse(abstract["start_complete"])
                self.assertTrue(abstract["end_complete"])
                self.assertEqual(record["configuracion"], config)
                self.assertEqual(
                    self._json(self.result / "informe.json")["configuracion"], config
                )
                self.assertEqual(config["prompt_version"], version)
                expected_hash = sha256(
                    get_prompt_template(version).encode()
                ).hexdigest()
                self.assertEqual(config["prompt_template_sha256"], expected_hash)
                hashes.add(expected_hash)

                self.assertEqual(config["dpi"], 200)
                self.assertEqual(config["num_ctx"], 16384)
                self.assertEqual(config["max_group_pages"], 3)
                self.assertEqual(config["max_extra_pages"], 2)
                self.assertEqual(config["initial_pages"], 3)
                self.assertEqual(config["timeout"], 240)
                diagnostics = record["solicitudes_ollama"]
                self.assertTrue(diagnostics)
                for call, diagnostic in zip(
                    self.ollama.call_args_list, diagnostics, strict=True
                ):
                    body = json.loads(call.args[0].data)
                    self.assertEqual(
                        body["options"], {"temperature": 0, "num_ctx": 16384}
                    )
                    self.assertEqual(call.kwargs["timeout"], 240)
                    prompt = body["prompt"]
                    prompts.setdefault(version, prompt)
                    self.assertEqual(diagnostic["prompt"], prompt)
                    self.assertEqual(
                        diagnostic["prompt_sha256"], sha256(prompt.encode()).hexdigest()
                    )
                    self.assertNotIn("{{", prompt)

        self.assertEqual(len(hashes), 4)
        self.assertIn("Imagen 1: página física 1\n", prompts["PROMPT-00"])
        self.assertIn("Image 1: physical page 1\n", prompts["PROMPT-01"])
        unwrapped = (
            prompts["PROMPT-02"]
            .replace("<image_page_mapping>\n", "")
            .removesuffix("</image_page_mapping>\n")
        )
        self.assertEqual(unwrapped, prompts["PROMPT-01"])
        optimized = prompts["PROMPT-03"]
        self.assertIn("<image_page_mapping>\nImage 1: physical page 1\n", optimized)
        self.assertIn("An abstract heading is not required", optimized)
        self.assertIn("Stop transcription at the end of the abstract.", optimized)
        self.assertIn("even if either boundary is missing.", optimized)

    def test_rechaza_version_invalida_del_prompt(self):
        self._inputs([1])
        with self.assertRaisesRegex(ValueError, "Versión del prompt inválida"):
            Settings(prompt_version="PROMPT-04")
        with self.assertRaises(SystemExit) as exited:
            main(
                [
                    str(self.ids),
                    str(self.input),
                    str(self.output),
                    "prueba",
                    "--prompt-version",
                    "PROMPT-04",
                ]
            )
        self.assertEqual(exited.exception.code, 2)
        self.assertFalse(self.result.exists())
        self.ollama.assert_not_called()
