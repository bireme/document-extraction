"""Pruebas de identificación léxica por resumen."""

import unittest

from pdfsum.abstract_language import (
    analyze_abstract_language,
    identify_abstract_language,
)


class TestAbstractLanguage(unittest.TestCase):
    def test_identifica_seis_idiomas(self):
        cases = {
            "pt": "O objetivo foi avaliar a saúde das pessoas após o tratamento.",
            "en": "The results of this study were consistent with their findings.",
            "es": "Este estudio evaluó la salud de los pacientes con esta enfermedad.",
            "fr": "Cette étude examine les résultats des patients avec cette maladie.",
            "it": "Questa ricerca esamina i risultati dei pazienti con questa malattia.",
            "de": "Die Ergebnisse der Studie zeigen, dass sich die Behandlung auf die Gesundheit auswirkt.",
        }
        for lang, text in cases.items():
            with self.subTest(lang=lang):
                self.assertEqual(identify_abstract_language(text), (lang, "lexico"))

    def test_se_abstiene_con_poca_evidencia(self):
        for text in ("42 ± 3", "de que", "the the the the", "saúde de"):
            with self.subTest(text=text):
                self.assertEqual(
                    identify_abstract_language(text), ("und", "indeterminado")
                )
        self.assertEqual(
            identify_abstract_language("saúde de", page_languages={"en", "pt"}),
            ("und", "indeterminado"),
        )
        self.assertEqual(
            identify_abstract_language(
                "42 ± 3", header="Abstract", page_languages={"en"}
            ),
            ("und", "indeterminado"),
        )

    def test_encabezado_complementa_la_evidencia_del_texto(self):
        self.assertEqual(
            identify_abstract_language("saúde de", header="Resumo:"),
            ("pt", "lexico_encabezado"),
        )
        self.assertEqual(
            identify_abstract_language(
                "saúde de", header="Abstract", page_languages={"pt"}
            ),
            ("und", "indeterminado"),
        )
        self.assertEqual(
            identify_abstract_language("The results of this study", header="Resumo"),
            ("en", "lexico"),
        )

    def test_registra_evidencia_lexica_y_de_encabezados(self):
        decision = analyze_abstract_language(
            "saúde de saúde palavra", header="Abstract:", page_languages=["pt", "pt"]
        )
        self.assertEqual((decision.lang, decision.method), ("und", "indeterminado"))
        self.assertEqual(
            decision.evidence.lexical_scores,
            {"pt": 2, "es": 1, "en": 0, "fr": 1, "it": 0, "de": 0},
        )
        self.assertEqual(decision.evidence.margin, 1)
        self.assertEqual(decision.evidence.recognized_word_ratio, 0.75)
        self.assertEqual(decision.evidence.header_language, "en")
        self.assertEqual(decision.evidence.page_languages, ["pt"])
        empty = analyze_abstract_language("42 ± 3").evidence
        self.assertEqual(empty.margin, 0)
        self.assertEqual(empty.recognized_word_ratio, 0.0)
