"""Pruebas del selector de páginas candidatas a resúmenes de origen."""

import unittest

from pdfsum.abstract_page_selection import (
    AbstractHeader,
    AbstractPageCandidate,
    select_abstract_pages,
)


class TestAbstractPageSelection(unittest.TestCase):
    def test_documento_sin_paginas(self):
        self.assertEqual(select_abstract_pages([]), [])

    def test_adaptativa_prioriza_encabezados_y_continuaciones(self):
        pages = [
            "Portada",
            "Contenido",
            "",
            "Résumé: Texte original.",
            "Abstract: Original text.",
            None,
            "Resultados",
            "Resumo: Texto de origem.",
        ]
        self.assertEqual(
            select_abstract_pages(pages, adaptive=True),
            [
                AbstractPageCandidate(
                    4, ("encabezado",), (AbstractHeader("Résumé", "fr"),)
                ),
                AbstractPageCandidate(
                    5,
                    ("encabezado", "continuacion"),
                    (AbstractHeader("Abstract", "en"),),
                ),
                AbstractPageCandidate(6, ("continuacion",)),
                AbstractPageCandidate(
                    8, ("encabezado",), (AbstractHeader("Resumo", "pt"),)
                ),
            ],
        )
        self.assertEqual(
            [
                item.page
                for item in select_abstract_pages(
                    pages, adaptive=True, include_continuations=False
                )
            ],
            [4, 5, 8],
        )

    def test_adaptativa_sin_encabezados_usa_ambos_extremos(self):
        pages = [None, "", "Contenido", "", None, "", "", "Final"]
        for size, expected in [(3, [1, 2, 3, 6, 7, 8]), (2, [1, 2, 7, 8]), (0, [])]:
            with self.subTest(size=size):
                self.assertEqual(
                    [
                        item.page
                        for item in select_abstract_pages(
                            pages, initial_pages=size, adaptive=True
                        )
                    ],
                    expected,
                )
        self.assertEqual(select_abstract_pages([], adaptive=True), [])

    def test_adaptativa_conserva_los_motivos_del_solapamiento(self):
        self.assertEqual(
            select_abstract_pages([""] * 4, adaptive=True),
            [
                AbstractPageCandidate(1, ("pagina_inicial",)),
                AbstractPageCandidate(2, ("pagina_inicial", "pagina_final")),
                AbstractPageCandidate(3, ("pagina_inicial", "pagina_final")),
                AbstractPageCandidate(4, ("pagina_final",)),
            ],
        )

    def test_documento_corto(self):
        self.assertEqual(
            select_abstract_pages(["Portada", "Contenido"]),
            [
                AbstractPageCandidate(1, ("pagina_inicial",)),
                AbstractPageCandidate(2, ("pagina_inicial",)),
            ],
        )

    def test_ventana_inicial_predeterminada_sin_expandirla(self):
        self.assertEqual(
            select_abstract_pages(["Contenido"] * 5),
            [
                AbstractPageCandidate(1, ("pagina_inicial",)),
                AbstractPageCandidate(2, ("pagina_inicial",)),
                AbstractPageCandidate(3, ("pagina_inicial",)),
            ],
        )

    def test_ventana_inicial_configurable(self):
        for count in (0, 1, 4):
            with self.subTest(count=count):
                candidates = select_abstract_pages(
                    ["Contenido"] * 5, initial_pages=count
                )
                self.assertEqual(
                    [item.page for item in candidates], list(range(1, count + 1))
                )

    def test_paginas_iniciales_sin_texto_confiable(self):
        self.assertEqual(
            [item.page for item in select_abstract_pages([None, "", "�", None])],
            [1, 2, 3],
        )

    def test_encabezados_multilingues_y_variantes_fuera_de_la_ventana(self):
        for header in (
            "Resumo",
            "rEsUmEn - Texto del estudio",
            "  ABSTRACT:Study results",
            "Resúmo. Resultados",
            "Re\u0301sume\u0301 — Résultats",
            "RIASSUNTO\u00a0–\u00a0Risultati",
            "ZUSAMMENFASSUNG",
            "Título del artículo  RESUMEN: Resultados",
            "Autor y afiliación  ABSTRACT—Study results",
        ):
            with self.subTest(header=header):
                candidates = select_abstract_pages(
                    ["Portada", "", "", "Título\r\n" + header + "\r\nResultados"]
                )
                self.assertEqual(candidates[-1].page, 4)
                self.assertEqual(candidates[-1].reasons, ("encabezado",))
                self.assertEqual(len(candidates[-1].headers), 1)
                self.assertEqual(len(candidates), 4)

    def test_encabezados_mayusculos_unidos_al_texto(self):
        for line, lang in (
            ("RESUMO Este estudo teve como objetivo evaluar la cobertura.", "pt"),
            ("ABSTRACT This study aimed to measure coverage.", "en"),
            ("RESUMEN Este estudio tuvo como objetivo evaluar la cobertura.", "es"),
            ("RÉSUMÉ Résultats de l’étude.", "fr"),
        ):
            with self.subTest(line=line):
                self.assertEqual(
                    select_abstract_pages(["Portada", line, ""], initial_pages=0),
                    [
                        AbstractPageCandidate(
                            2, ("encabezado",), (AbstractHeader(line.split()[0], lang),)
                        ),
                        AbstractPageCandidate(3, ("continuacion",)),
                    ],
                )

    def test_encabezados_unidos_a_indicadores_estructurados(self):
        for line, lang in (
            ("Resumo Objetivo: Avaliar a cobertura.", "pt"),
            ("Resumo Introdução: O estudo analisa a cobertura.", "pt"),
            ("Resumo Métodos: Estudo descritivo.", "pt"),
            ("Resumen Introducción: Las enfermedades estudiadas.", "es"),
            ("Resumen Metodología: Estudio descriptivo.", "es"),
            ("Resumen Antecedentes: Estudios anteriores.", "es"),
            ("Abstract Background: The study examined coverage.", "en"),
            ("Abstract Objective: To evaluate coverage.", "en"),
            ("Abstract Methods: A descriptive study.", "en"),
        ):
            with self.subTest(line=line):
                self.assertEqual(
                    select_abstract_pages([line], initial_pages=0),
                    [
                        AbstractPageCandidate(
                            1, ("encabezado",), (AbstractHeader(line.split()[0], lang),)
                        )
                    ],
                )

    def test_continuacion_sin_texto_y_sin_expansion_recursiva(self):
        pages = ["Introducción", "Abstract:", None, "Contenido"]
        self.assertEqual(
            select_abstract_pages(pages, initial_pages=0),
            [
                AbstractPageCandidate(
                    2, ("encabezado",), (AbstractHeader("Abstract", "en"),)
                ),
                AbstractPageCandidate(3, ("continuacion",)),
            ],
        )

    def test_orden_sin_repeticiones_y_con_todos_los_motivos(self):
        pages = ["Portada", "Resumo\nResultados", "Abstract", None, "Resumen", ""]
        self.assertEqual(
            select_abstract_pages(pages),
            [
                AbstractPageCandidate(1, ("pagina_inicial",)),
                AbstractPageCandidate(
                    2,
                    ("pagina_inicial", "encabezado"),
                    (AbstractHeader("Resumo", "pt"),),
                ),
                AbstractPageCandidate(
                    3,
                    ("pagina_inicial", "encabezado", "continuacion"),
                    (AbstractHeader("Abstract", "en"),),
                ),
                AbstractPageCandidate(4, ("continuacion",)),
                AbstractPageCandidate(
                    5, ("encabezado",), (AbstractHeader("Resumen", "es"),)
                ),
                AbstractPageCandidate(6, ("continuacion",)),
            ],
        )

    def test_ultima_pagina_con_encabezado(self):
        self.assertEqual(
            select_abstract_pages(["Contenido", "Resumen:"], initial_pages=0),
            [
                AbstractPageCandidate(
                    2, ("encabezado",), (AbstractHeader("Resumen", "es"),)
                )
            ],
        )

    def test_continuacion_desactivada(self):
        self.assertEqual(
            select_abstract_pages(
                ["Abstract", "Resultados"], initial_pages=0, include_continuations=False
            ),
            [
                AbstractPageCandidate(
                    1, ("encabezado",), (AbstractHeader("Abstract", "en"),)
                )
            ],
        )

    def test_conserva_encabezados_multilingues_en_pagina_inicial(self):
        (page,) = select_abstract_pages(
            [
                "Resumo: Texto del estudio. ABSTRACT: Study results.\nRe\u0301sume\u0301 — Résultats"
            ]
        )
        self.assertEqual(page.reasons, ("pagina_inicial", "encabezado"))
        self.assertEqual(
            page.headers,
            (
                AbstractHeader("Resumo", "pt"),
                AbstractHeader("ABSTRACT", "en"),
                AbstractHeader("Re\u0301sume\u0301", "fr"),
            ),
        )

    def test_menciones_y_referencias_evidentes(self):
        pages = [
            "ABSTRACTS: revisiones de la literatura",
            "ABSTRACTS",
            "Resumo das atividades realizadas",
            "Resumo dos resultados apresentados na tabela",
            "Resumen de las actividades",
            "Abstract concepts in mathematics",
            "Em resumo, podemos concluir que...",
            "Título del artículo ABSTRACT This study aimed to measure coverage.",
            "Título del artículo Abstract Objective: To evaluate coverage.",
            "RESUMO_EDITORIAL",
            "ABSTRACT-based analysis",
            "preabstract: término del índice",
            "El término abstract aparece dentro de esta oración.",
            "Este resumo describe los resultados de la búsqueda.",
            "RESUMO de las revisiones publicadas en la literatura",
            "ABSTRACT describes a section of an academic paper",
            "Referencias\n1. Pérez A. Resultados de vigilancia [abstract]. Rev Salud. 2024.",
            "2. Pérez A. Abstract. Rev Salud. 2024;12(2):1–2.",
            "3. Pérez A. Abstract: resultados de vigilancia. Rev Salud. 2024;12(2):1–2.",
            "Disponible en https://ejemplo.test/abstract:12345",
        ]
        self.assertEqual(select_abstract_pages(pages, initial_pages=0), [])

    def test_ventana_inicial_invalida(self):
        for value in (-1, True, 2.5, "3", None):
            with (
                self.subTest(value=value),
                self.assertRaisesRegex(ValueError, "initial_pages"),
            ):
                select_abstract_pages([], initial_pages=value)

    def test_continuacion_invalida(self):
        for value in (0, 1, "false", None):
            with (
                self.subTest(value=value),
                self.assertRaisesRegex(ValueError, "include_continuations"),
            ):
                select_abstract_pages([], include_continuations=value)
