# Evaluación multilingüe V2 de resúmenes de origen

Los comandos experimentales leen candidatos ya guardados. Pueden comparar
en una misma corrida el extractor léxico, el léxico con revisión por LLM
y los lotes visuales G1, G2 y G3. Tampoco necesitan PDFs ni servicios de
inferencia. El comando histórico `evaluate_visual_abstracts` conserva su
metodología y sigue disponible.

## Ejecución

Desde el checkout, con Python 3.10 o una versión posterior:

```sh
PYTHONPATH=src python -m pdfsum.experiments.evaluate_abstracts consolidar \
  --fuente G1 visual output/experiments/visual-abstracts/desarrollo-ctx8k-g1 \
  --salida output/consolidacion-v2

PYTHONPATH=src python -m pdfsum.experiments.evaluate_abstracts evaluar \
  --referencia input/referencia-multilingue.json \
  --fuente lexico lexico output/benchmark-lexico \
  --fuente lexico-llm lexico-llm output/lexico-llm \
  --reporte lexico-llm logs/lexico-llm/report.json \
  --eventos lexico-llm logs/lexico-llm/events.jsonl \
  --fuente G1 visual output/experiments/visual-abstracts/desarrollo-ctx8k-g1 \
  --fuente G2 visual output/experiments/visual-abstracts/desarrollo-ctx8k-g2 \
  --fuente G3 visual output/experiments/visual-abstracts/desarrollo-ctx8k-g3 \
  --salida output/evaluacion-multilingue-v2
```

Ajusta las rutas a tus corridas. Con el paquete instalado, puedes omitir
`PYTHONPATH=src`. Se admite cualquier cantidad de opciones `--fuente`.
El nombre de cada fuente es libre y debe ser único dentro de la corrida.
Usa un directorio de salida fuera de los directorios de entrada.

| Formato | Archivos requeridos y diagnósticos disponibles |
| --- | --- |
| `lexico` | El directorio `benchmark-lexico` o su archivo `documentos.json`, cuya raíz es una lista de documentos con `id`, `pdf`, `abstracts`, `estado`, `tiempo_total`, `tiempo_lectura` y `tiempo_extraccion`. Cada candidato conserva `lang`, `header`, `text` y `keywords`. Los tiempos de las etapas y el estado original quedan en el detalle y se incorpora el `informe.json` agregado cuando está disponible. Este formato también admite los artefactos del lote siguiente. |
| `lexico-llm` | Un directorio de trabajo con `abstracts/`, el propio directorio `abstracts/`, un JSON por documento o un objeto JSON con la lista `documents`. Cada documento lleva `doc_id` y su lista guardada `ai_extracted_abstract` o `abstracts`. |
| `visual` | El directorio de la corrida que contiene `configuracion.json` y los JSON de `documentos/`. G1, G2 y G3 se distinguen por el nombre de fuente. Se preservan las listas guardadas, los estados, la configuración, las páginas y los diagnósticos. También se leen los JSON fuera del manifiesto y se identifican en el informe. |
| `csv-historico` | El mismo CSV del evaluador histórico. Usa solo los dos campos de extracción `Extraído PT` y `Extraído EN` como candidatos, con PT primero para serializar. El formato perdió cualquier candidato que no quedó en esas dos celdas y no registra el orden entre idiomas ni los tiempos. Úsalo como una fuente con esa limitación explícita. |

Para los lotes léxicos, `--reporte NOMBRE RUTA` y `--eventos NOMBRE RUTA`
son opcionales. El lector busca `summaries/report.json` en el directorio de
trabajo y `events.jsonl` junto al reporte si existen. El reporte operativo
de `extract-abstracts` puede omitir los textos, que se leen de
`abstracts/<id>.json`. Si los eventos contienen varias corridas, se usa
el `run_id` del reporte para escoger la corrida. Los tiempos sin un valor
guardado quedan como nulos. Los IDs puramente numéricos se equiparan con
los IDs `mis-` del mismo número, incluidos los ceros a la izquierda.

Solo en `lexico-llm`, un `doc_id` con la forma `<número>_<título>`
se equipara con `mis-<número>`. Por ejemplo, `73432_conhecimento_do_medico`
se asocia con `mis-73432`. Se conserva el ID original en
`diagnostico_original.doc_id`. El lector reúne artefactos, filas del reporte
y eventos por su ID original. Si dos IDs originales llegan al mismo ID
normalizado dentro de la fuente, la corrida falla e indica la colisión.

El título debe contener algo más que espacios y guiones bajos. Un segundo
segmento puramente numérico, como en `73432_12345_titulo`, es ambiguo y se
rechaza. Si solo el ID original figura en la referencia, se usa esa
coincidencia exacta. Si figuran tanto el original como el normalizado, la
corrida falla por ambigüedad. Los documentos sin una entrada correspondiente
siguen en `documentos_fuera_referencia`.

## Referencia

El comando recibe un objeto JSON UTF-8 con una versión y un arreglo de
documentos. Cada resumen tiene un ID único dentro del documento y se guarda
de forma independiente. El orden del arreglo corresponde al orden documental
cuando las páginas no permiten establecerlo.

| Nivel | Campos obligatorios | Campos opcionales |
| --- | --- | --- |
| Raíz | `version` (cadena no vacía), `documentos` (lista de objetos, puede estar vacía). | Los campos adicionales de la raíz quedan fuera del informe. |
| Documento | `id` (cadena no vacía y única tras equiparar IDs numéricos con `mis-`), `auditoria` (`completa`, `parcial` o `sin_auditar`), `abstracts` (lista de objetos, puede estar vacía). | `sha256_pdf` (64 dígitos hexadecimales o `null`), `evidencias`, `observaciones` y otros metadatos. |
| Resumen | `id` (cadena no vacía y única dentro del documento), `lang` y `text` (cadenas no vacías), `header` (cadena o `null`), `validacion` (`confirmada`, `provisional` o `sin_auditar`). | `pages` (lista de enteros positivos, usa `[]` si falta), `evidencias`, `observaciones` y otros metadatos. |

El lector admite directamente el inventario `referencia_gold_v2_candidata.json`
con `schema_version: 2` y estado raíz `provisional`. Usa `reference_version`
y `documents`, y toma los identificadores y hashes de `doc_id`,
`abstract_id` y `pdf_sha256`. A efectos de evaluación,
`pendiente_revision_integral` se interpreta como `sin_auditar` y
`pendiente_revision_final` como `provisional`. El informe conserva los
campos originales, las evidencias, los metadatos de la raíz y el hash del
archivo fuente. El texto de cada resumen se conserva literalmente.

```json
{
  "version": "desarrollo-candidata-1",
  "documentos": [
    {
      "id": "mis-42",
      "auditoria": "parcial",
      "sha256_pdf": "0123456789abcdef0123456789abcdef0123456789abcdef0123456789abcdef",
      "evidencias": ["La página física 2 muestra el primer resumen."],
      "observaciones": "Falta verificar si el documento tiene un resumen al final.",
      "abstracts": [
        {
          "id": "es-1",
          "lang": "es",
          "header": "RESUMEN",
          "text": "Texto original del resumen.",
          "pages": [2],
          "validacion": "confirmada",
          "evidencias": ["Cotejado con la página física 2."]
        }
      ]
    },
    {"id": "mis-43", "auditoria": "completa", "abstracts": []},
    {"id": "mis-44", "auditoria": "sin_auditar", "abstracts": []}
  ]
}
```

- La cobertura de auditoría del documento puede ser `completa`, `parcial`
  o `sin_auditar`. Una lista vacía con auditoría completa significa que
  se confirmó la ausencia de resúmenes. Una lista vacía con auditoría
  parcial o pendiente significa que todavía puede haberlos.
- La validación de cada resumen puede ser `confirmada`, `provisional`
  o `sin_auditar`. Si uno de los textos de una referencia consolidada
  todavía requiere validación, la comparación consolidada hereda el estado
  menos confirmado.
- El idioma admite cualquier código. Para agrupar se recortan los extremos
  del código y se pasa a minúsculas. El encabezado admite `null` cuando
  se desconoce. Las páginas físicas empiezan en uno y la lista se puede
  omitir si faltan. El hash opcional del PDF, las evidencias y las
  observaciones quedan en el informe tal como se entregaron. El informe
  calcula el SHA-256 de los bytes del JSON de referencia.
- Si hay varios resúmenes legítimos del mismo idioma, la referencia bruta
  conserva cada uno. Para la evaluación consolidada, la política experimental
  une sus textos literales con un salto de párrafo. Se ordenan por páginas
  físicas si todos los rangos del idioma son conocidos y disjuntos, y por
  el orden documental del JSON en los demás casos. Se conserva todo el texto,
  incluidas las repeticiones legítimas entre resúmenes.

## Estrategias y criterios de comparación

**CONS-01** entrega el primer candidato de cada idioma en el orden guardado.
**CONS-02** ordena cada idioma por rangos físicos confirmados y disjuntos si
todos sus candidatos los tienen. En los otros casos usa el orden guardado.
Las páginas posibles siguen en el diagnóstico y quedan fuera de la decisión
de orden. Las dos estrategias conservan `und` como grupo propio.

CONS-02 elimina igualdades completas y fragmentos contenidos, y busca el
mayor sufijo que coincida exactamente con el prefijo del texto siguiente.
La comparación iguala espacios y formas canónicas NFC. Conserva mayúsculas,
acentos y puntuación. La contención exige límites textuales en ambos
extremos, tanto en un candidato individual como en el texto acumulado.
Las marcas combinantes y los conectores internos forman parte de la palabra.
En han, kana y hangul, un corte interno sin separador exige el mínimo
configurado de caracteres de escritura continua. Para quitar un solapamiento parcial se requieren
límites de palabra, **dos palabras completas y 12 caracteres
alfanuméricos**. En escrituras continuas se aceptan al menos 12 caracteres
ideográficos o silábicos de los rangos de han, kana y hangul. Cuando el
criterio no se cumple, añade el siguiente texto con dos saltos de línea.
La unión conserva los tramos literales que toma de cada candidato. El informe
registra los límites, el orden, las páginas, los identificadores de los
candidatos y cada eliminación o concatenación. Los límites son configurables
con `--min-palabras`, `--min-alfanumericos` y `--min-escritura-continua`.

La versión `multilingue-v2.1` usa las métricas históricas de Levenshtein y
LCS en UTF-16 y la misma clasificación estricta de Excel. Los umbrales son
0,90 para similitud y 0,05 para cada exceso. Todas las métricas se calculan
sobre los textos finales de cada comparación, con el recorte histórico de
los extremos.

- **Bruta.** Admite un par si alcanza 0,50 de similitud o hay contención
  textual exacta con límites de palabra y al menos 24 caracteres
  alfanuméricos en el texto menor. Optimiza un emparejamiento uno a uno
  por documento. Maximiza primero las coincidencias exactas y luego la
  suma de similitudes a seis decimales, con un incremento mínimo por cada
  par admitido. Recorre las referencias y los candidatos en su orden
  original para resolver empates y registra asignaciones alternativas
  con la misma puntuación. Se evalúan los textos aunque difieran los
  idiomas etiquetados. Las referencias sin par quedan como `FN`.
- **Consolidada.** Compara directamente por documento e idioma entregado
  para cada estrategia, incluso cuando la similitud es inferior a 0,50.
  Una referencia sin texto entregado en su idioma queda como `FN`.
  Una coincidencia en otro idioma se publica como diagnóstico si alcanza
  0,90 y su puntuación supera a las del idioma entregado. Se consulta la
  unión por idioma y, cuando hay varios resúmenes legítimos en un idioma,
  también cada original. Si los mejores resultados apuntan a varios
  idiomas ajenos al idioma entregado, se informa la ambigüedad. Este
  diagnóstico no cambia la clasificación principal ni añade peso.

Las duplicaciones y los fragmentos quedan identificados en el diagnóstico.
Un fragmento que sea el par principal se clasifica con las métricas del
texto. Los fragmentos y duplicados brutos adicionales conservan sus IDs
y su relación, sin una penalidad propia. La salida consolidada se clasifica
por el texto entregado, incluidas las consecuencias de una concatenación
incorrecta.

### Decisiones de auditoría

Un candidato sin referencia asociada en un documento auditado y confirmado
sin resúmenes cuenta como `FP`. Si existe una referencia posiblemente
incompleta, la salida queda con estado `referencia_incompleta`. En los
demás casos sin evidencia suficiente queda `pendiente_auditoria`. Los
casos sin clasificación definitiva conservan su fila y su estado. Una
clasificación textual sobre una referencia provisional se publica como
observada, con `clasificacion_definitiva: false`.

Con `--auditoria input/decisiones.json` se pueden resolver salidas no vacías
que quedaron sin referencia asociada. En bruta, se identifica el candidato
por su ID ordinal guardado en el informe, empezando en 1. En cada estrategia
consolidada se identifica el idioma entregado. Las decisiones válidas son
`FP_confirmado`, `referencia_incompleta` e `inconcluso`. Cada decisión
requiere evidencia y debe poder aplicarse a una fila de la corrida.

```json
{
  "decisiones": [
    {
      "fuente": "G1",
      "documento": "mis-42",
      "nivel": "bruta",
      "candidato": "2",
      "decision": "FP_confirmado",
      "evidencia": "La página física 3 confirma que el texto es una afiliación."
    },
    {
      "fuente": "G1",
      "documento": "mis-42",
      "nivel": "CONS-02",
      "idioma": "en",
      "decision": "inconcluso",
      "evidencia": "La página del posible resumen está ilegible."
    }
  ]
}
```

## Informes y denominadores

`consolidar` escribe `consolidacion.json` y `consolidacion.csv`.
`evaluar` escribe `evaluacion.json`, `resultados.csv`, `resumen.csv` y
`transiciones.csv`. El detalle incluye todos los candidatos originales,
referencias individuales, estados de auditoría, salidas, tiempos y fallos.
Los campos estructurados del CSV se escriben como JSON dentro de la celda.

| Indicador | Cálculo |
| --- | --- |
| Precisión bruta | Pares `TP` divididos entre todos los candidatos originales, incluidos duplicados, fragmentos y pendientes. Por idioma, se atribuye al idioma entregado. |
| Recall bruto | Pares `TP` divididos entre todos los resúmenes de referencia. Por idioma, se atribuye al idioma de referencia. |
| Precisión consolidada | Pares `TP` divididos entre todas las salidas de la estrategia, una por documento e idioma entregado, incluidas las pendientes. |
| Recall consolidado | Pares `TP` divididos entre todas las referencias por documento e idioma, con todos los IDs originales en el detalle. |
| Penalidad observada (`penalidad`) | Suma de los pesos de las clasificaciones observadas, incluidas las provisionales. Cada salida sin clasificar conserva un valor nulo en el detalle. |
| Casos inconclusos (`casos_inconclusos`) | Filas pendientes de auditoría, inconclusas, con referencia incompleta, con candidato vacío sin clasificar o con clasificación sobre una referencia provisional o sin auditar. |
| Penalidad mínima conocida | Suma de los pesos de las clasificaciones definitivas. Coincide con `penalidad_definitiva`. |
| Límite superior potencial | Penalidad mínima conocida más el mayor peso configurado por cada fila inconclusa. Si ya existe una clasificación provisional, el cálculo usa el máximo en lugar de sumar también su peso observado. |
| Comparación provisional | `comparacion_provisional` se activa si hay al menos una fila inconclusa. |
| Tiempo original | Suma de las duraciones por documento que estaban guardadas y cantidad de documentos con duración disponible. |
| Tiempo adicional | Duración local de cada estrategia de consolidación, por documento y total. |

Un denominador cero produce un valor nulo. Los indicadores principales
incluyen las comparaciones observadas de referencias provisionales y muestran
su estado. Los documentos con fallos totales y los que carecen de resultado
conservan sus referencias en el recall. Los fallos parciales conservan
también los candidatos que se obtuvieron. Los documentos guardados fuera de
la muestra de referencia quedan en el alcance `fuera_referencia`, con
todos los candidatos rastreables e indicadores propios para que las cinco
estrategias compartan el mismo alcance principal.

Los pesos iniciales son `TP=0`, `FN=1`, `Sujeira=2`, `Cortado=3`,
`FP=5` y `Tx_MM=5`. Para cambiar uno o varios, pasa
`--pesos input/pesos.json` con un objeto como `{"FP": 8, "Tx_MM": 8}`.
El informe registra todos los pesos efectivos.

Los límites se calculan para las filas del alcance evaluado. Un duplicado
o fragmento bruto adicional con diagnóstico resuelto aporta cero al intervalo.
El límite superior representa un escenario conservador, sin confirmar nuevos
FP. Si los intervalos se solapan, una menor penalidad observada por sí sola
no permite afirmar que una fuente sea mejor. Por ejemplo, una fuente con
penalidad observada 0 y dos pendientes puede tener un intervalo de 0 a 10.
Otra fuente con un único FN confirmado tiene un intervalo de 1 a 1.

Las transiciones muestran por fuente, documento e idioma la clasificación
y el estado antes y después, la penalidad de las dos salidas y su diferencia
(CONS-02 menos CONS-01). Una diferencia negativa indica mejora, una positiva
indica empeoramiento y cero indica mantenimiento según la escala ponderada.
Si falta una clasificación o alguno de los dos resultados es inconcluso,
la transición queda indeterminada. Toda transición que introduzca `Tx_MM` o `FP` lleva una
marca de error grave y aparece en `transiciones_graves` en el resumen JSON.
