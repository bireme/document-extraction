"""Pruebas de unión literal, procedencia y diagnóstico de candidatos."""

import unittest

from pdfsum.abstract_consolidation import Candidate, Overlap, consolidate


class TestConsolidacion(unittest.TestCase):
    def union(self, *texts: str) -> dict:
        items = [Candidate(str(i), "es", text) for i, text in enumerate(texts, 1)]
        return consolidate(items, "CONS-02")["es"]

    def test_unico_preserva_texto_literal(self):
        text = "  RÉSUMÉ\ncon espacios\t y guión suave\u00ad. "
        self.assertEqual(self.union(text)["texto"], text)
        self.assertEqual(self.union(text)["decisiones"], [])

    def test_duplicados_y_fragmentos_en_ambos_sentidos(self):
        for items, decision in (
            (("ABCDEF", "ABCDEF"), "duplicado"),
            (("La cobertura aumentó.", "cobertura"), "fragmento_contenido"),
            (("cobertura", "La cobertura aumentó."), "fragmento_contenido"),
        ):
            with self.subTest(items=items):
                result = self.union(*items)
                self.assertEqual(result["texto"], max(items, key=len))
                self.assertEqual(result["decisiones"][0]["tipo"], decision)
                self.assertEqual(result["candidatos"], ["1", "2"])

    def test_contencion_respeta_palabras_y_busca_todas_las_ocurrencias(self):
        for full, fragment in (
            ("ABCDEF", "CDE"),
            ("La hipertensión aumentó.", "tensión"),
            ("El plan pre-clínico terminó.", "clínico"),
            ("La muestra cafe\u0301\u0301", "café"),
            ("L'étude continue.", "étude"),
            ("東京都内地域住民健康研究を行った。", "住民"),
        ):
            for first, second in ((full, fragment), (fragment, full)):
                with self.subTest(first=first, second=second):
                    result = self.union(first, second)
                    self.assertEqual(result["texto"], first + "\n\n" + second)
                    self.assertEqual(result["decisiones"][0]["tipo"], "concatenacion")
        self.assertEqual(
            self.union("La hipertensión y la tensión arterial.", "tensión")["texto"],
            "La hipertensión y la tensión arterial.",
        )
        self.assertEqual(
            self.union(
                "東京都内地域住民健康研究を行った。", "東京都内地域住民健康研究"
            )["decisiones"][0]["tipo"],
            "fragmento_contenido",
        )

    def test_contencion_en_texto_acumulado_respeta_palabras(self):
        items = ("El riesgo cardiometabólico", "juvenil creció.", "metabólico juvenil")
        self.assertEqual(self.union(*items)["texto"], "\n\n".join(items))
        complete = ("El riesgo metabólico", "juvenil creció.", "metabólico juvenil")
        self.assertEqual(self.union(*complete)["texto"], "\n\n".join(complete[:2]))

    def test_solapamiento_parcial_y_tres_candidatos(self):
        output = self.union(
            "Comienzo. Medición controlada",
            "Medición controlada en comunidades rurales",
            "comunidades rurales durante cuatro años.",
        )
        self.assertEqual(
            output["texto"],
            "Comienzo. Medición controlada en comunidades rurales durante cuatro años.",
        )
        self.assertEqual(
            [item["texto_retirado"] for item in output["decisiones"]],
            ["Medición controlada", "comunidades rurales"],
        )

    def test_concatenacion_sin_solapamiento_e_independientes(self):
        for first, second in (
            ("ABC", "DEF"),
            ("ABCDEF", "XYZ"),
            (
                "Primer resumen con población rural.",
                "Segundo resumen de un ensayo clínico.",
            ),
        ):
            with self.subTest(first=first):
                result = self.union(first, second)
                self.assertEqual(result["texto"], first + "\n\n" + second)
                self.assertEqual(result["decisiones"][0]["tipo"], "concatenacion")

    def test_rechaza_solapamiento_de_una_palabra_o_de_corte_interno(self):
        for first, second in (
            ("Se hizo seguimiento", "seguimiento de los casos"),
            ("Texto y la", "y la segunda parte"),
            (
                "Hubo posintervención comunitaria",
                "intervención comunitaria en escuelas",
            ),
            ("Hubo intervención comunitaria", "intervención comunitariamente visible"),
        ):
            with self.subTest(first=first):
                self.assertEqual(
                    self.union(first, second)["texto"], first + "\n\n" + second
                )

    def test_normalizacion_conservadora_y_preservacion(self):
        first = "inicio: evaluación\tpertinente"
        second = "  evaluacio\u0301n\npertinente   de campo. "
        result = self.union(first, second)
        self.assertEqual(result["texto"], first + "   de campo. ")
        self.assertEqual(
            result["decisiones"][0]["texto_retirado"], "  evaluacio\u0301n\npertinente"
        )
        self.assertEqual(
            self.union("estudio", "Estudio")["texto"], "estudio\n\nEstudio"
        )
        self.assertEqual(self.union("a-b", "ab")["texto"], "a-b\n\nab")

    def test_pagina_confirmada_orden_original_e_incierta(self):
        later = Candidate("a", "es", "Texto posterior.", (5,))
        earlier = Candidate("b", "es", "Texto anterior.", (2,))
        uncertain = Candidate("c", "es", "Ubicación incierta.")
        same_range = Candidate("d", "es", "Comparte una página.", (2, 5))
        self.assertEqual(
            consolidate([later, earlier], "CONS-01")["es"]["texto"], later.text
        )
        result = consolidate([later, earlier], "CONS-02")["es"]
        self.assertEqual(result["texto"], earlier.text + "\n\n" + later.text)
        self.assertEqual(result["paginas_por_candidato"], {"b": [2], "a": [5]})
        for items in ([later, earlier, uncertain], [later, same_range]):
            with self.subTest(items=items):
                result = consolidate(items, "CONS-02")["es"]
                self.assertEqual(result["orden"], "orden_original")
                self.assertEqual(result["candidatos"], [item.id for item in items])

    def test_idiomas_e_indeterminado(self):
        items = [
            Candidate(str(i), lang, lang)
            for i, lang in enumerate(("pt", "en", "und", "ja"))
        ]
        for strategy in ("CONS-01", "CONS-02"):
            self.assertEqual(
                list(consolidate(items, strategy)), ["pt", "en", "und", "ja"]
            )

    def test_recomposicion_en_escritura_continua_y_limites_configurables(self):
        shared = "東京都内地域住民健康研究"
        self.assertEqual(
            self.union("開始" + shared, shared + "終了")["texto"],
            "開始" + shared + "終了",
        )
        items = [
            Candidate("a", "es", "Inicio de la"),
            Candidate("b", "es", "de la unidad"),
        ]
        self.assertEqual(
            consolidate(items, "CONS-02", Overlap(min_alphanumeric=4))["es"]["texto"],
            "Inicio de la unidad",
        )
        with self.assertRaises(ValueError):
            Overlap(min_words=0)
