# Extracción visual interna de resúmenes de origen

`pdfsum.adapters.visual_abstract_extraction.extract_visual_abstracts` recibe
la ruta de un PDF y una secuencia de números físicos de página, desde 1.
También acepta directamente los objetos que devuelve `select_abstract_pages`.
Cada candidata conserva en `headers` el texto y el idioma asociado a cada
encabezado identificado, incluso dentro de la ventana inicial. Una página
puede aportar varios idiomas.
La función se puede invocar desde Python de manera independiente del pipeline.

```python
from pdfsum.adapters.visual_abstract_extraction import extract_visual_abstracts

resultado = extract_visual_abstracts("articulo.pdf", [1, 2, 3, 7, 8])
for hallazgo in resultado.abstracts:
    print(hallazgo.pages, hallazgo.possible_pages, hallazgo.abstract.lang, hallazgo.abstract.text)
for fallo in resultado.failures:
    print(fallo.kind.value, fallo.pages, fallo.message)
```

## Parámetros y transporte

| Parámetro | Valor inicial | Comportamiento |
| --- | --- | --- |
| `dpi` | `200` | Resolución de las imágenes PNG generadas con `pdftoppm`. |
| `max_group_pages` | `3` | Máximo de páginas consecutivas por grupo inicial. |
| `max_extra_pages` | `2` | Presupuesto total de páginas adicionales por grupo. Con `0` se desactiva la ampliación. |
| `model` | `None` | Usa `resolve_vlm_model`: valor explícito, `PDFSUM_VLM_MODEL`, `vlm_model` del archivo de configuración y finalmente `qwen3-vl:8b-instruct`. |
| `timeout` | `240` | Tiempo de espera HTTP en segundos por solicitud al VLM. |
| `num_ctx` | `16384` | Ventana de contexto solicitada a Ollama, en tokens. |
| `diagnostic` | `None` | Función opcional que recibe la respuesta original y sus métricas o los detalles de un fallo HTTP, además de la atribución física y la evidencia de idioma de cada resumen conservado. |
| `complete` | `None` | Sustituto opcional del transporte, con firma `(prompt, tuple[PageImage, ...]) -> str`. |

El transporte usa `urllib.request` con `POST /api/generate`, `stream: false`,
temperatura 0 y el contexto indicado por `num_ctx`. Envía imágenes en
base64 y un esquema JSON en `format`. El prompt relaciona cada posición del
arreglo de imágenes con su número de página física. Esta interfaz HTTP
permite enviar varias imágenes y pedir una salida estructurada en la misma
solicitud. El host se toma de `OLLAMA_HOST`, con
`http://localhost:11434` como valor predeterminado. El modelo debe estar
disponible en ese Ollama. [API de Ollama](https://docs.ollama.com/api/generate)

Un transporte inyectado puede consultar `page` y `path` en cada `PageImage`.
Las rutas se pueden usar durante la llamada y se eliminan al cerrar el
directorio temporal de la ejecución. El transporte inyectado devuelve el
JSON interno como texto y puede lanzar `OSError` o `TimeoutError` para
informar fallos de comunicación. Ese transporte administra su propio
modelo, tiempo de espera, contexto y diagnóstico.

## Ventanas y continuaciones

`pdfinfo` valida el documento y obtiene el total de páginas. Se validan
todas las candidatas antes de rasterizar. Si la lista es vacía y el PDF se
puede leer, el resultado es vacío. Las candidatas se ordenan y deduplican.
Un salto físico o el límite de tamaño abre otro grupo. Por ejemplo,
`[1, 2, 3, 7, 8, 15]` produce `(1, 2, 3)`, `(7, 8)` y `(15,)`.

Si el modelo marca un inicio o final incompleto, se puede agregar una
página contigua del lado correspondiente, hasta el límite del PDF y del
presupuesto. Si se necesitan ambos lados y solo queda una página del
presupuesto, se prioriza la anterior. Cada ampliación reenvía todas las
páginas de la ventana. Una ejecución reutiliza las imágenes ya rasterizadas
y los resultados de las ventanas ya consultadas, incluidos los fallos.
Las llamadas se hacen en serie.

Un fragmento se conserva si no hay una lectura que lo sustituya de forma
inequívoca. Se deduplican lecturas idénticas y se puede sustituir un
fragmento si otra lectura compatible abarca sus páginas y contiene
literalmente el texto en la posición esperada según los extremos completos.
Las lecturas ambiguas se conservan. Solo se deduplican resúmenes con
páginas confirmadas. El resultado se ordena por la primera página
confirmada o, si la atribución es incierta, por el inicio de la ventana.
En caso de empate se mantiene el orden de hallazgo.

## Respuesta y fallos

El modelo debe responder con un objeto con la colección `abstracts`.

```json
{
  "abstracts": [
    {
      "lang": "es",
      "header": "Resumen",
      "text": "Objetivo: Medir la cobertura.\nResultados: 42 participantes.",
      "pages": [2, 3],
      "start_complete": true,
      "end_complete": true
    }
  ]
}
```

`header` admite `null` cuando el encabezado no se ve. El cuerpo debe tener
contenido. `lang` debe ser una cadena. Se aceptan los códigos ISO 639-1
`pt`, `es`, `en`, `fr`, `it` y `de`, con o sin mayúsculas y espacios
alrededor. Los alias `por`, `spa`, `eng`, `fra`/`fre`, `ita` y
`deu`/`ger` se convierten a sus códigos de dos letras. El valor `und`,
las cadenas vacías y los códigos fuera de este conjunto se tratan como
`und` durante la deduplicación. El campo `pages` del VLM debe ser una
lista no vacía de enteros. Los extremos son booleanos.
La ausencia de resúmenes se expresa con `{"abstracts": []}`.

La atribución física se aplica por resumen después de validar sus campos.
La lista devuelta por el modelo se conserva en `reported_pages` con su
orden original.

| `page_method` | `pages` confirmadas | `possible_pages` |
| --- | --- | --- |
| `ventana_unica` | La única página física enviada, aunque el número devuelto difiera. | Vacías. |
| `vlm` | Las páginas devueltas en una ventana de varias imágenes, si pertenecen a la ventana y están en orden ascendente sin repeticiones. | Vacías. |
| `incierta` | Vacías. | Todas las páginas enviadas. Cada una es una fuente posible. |

`VisualExtractionResult.abstracts` contiene objetos `VisualAbstract`. Cada
uno encapsula el `Abstract` existente, con las palabras clave vacías, y
registra la atribución, `start_complete`, `end_complete`, `declared_lang` con el
código literal del VLM y `language_method` con el método del idioma final
guardado en `abstract.lang`. El texto se conserva tal como lo devuelve el
modelo. Los fallos incluyen la categoría
(`renderizacion`, `comunicacion` o `respuesta_invalida`), las páginas de la
ventana y un mensaje. Un fallo del documento completo lleva páginas vacías.
`successful_groups` cuenta los grupos iniciales con respuesta válida, incluso
si fue vacía. `partial` indica que hubo al menos uno de esos grupos y también
algún fallo, ya sea inicial o durante una ampliación.

## Identificación del idioma

Después de deduplicar, el detector compara las palabras de cada resumen en
portugués, inglés, español, francés, italiano y alemán. El idioma ganador
debe cubrir al menos el 10 % de las palabras del texto para los métodos
habituales. La decisión
`lexico` exige al menos tres indicadores distintos y una ventaja de dos
sobre el siguiente idioma. Con al menos dos indicadores distintos y una
ventaja de uno, un encabezado propio concordante puede confirmar el idioma
(`lexico_encabezado`). Si el encabezado propio no aporta un idioma
reconocido, las páginas de origen pueden confirmar la misma decisión
cuando la atribución física está confirmada y sus encabezados apuntan a un solo idioma
(`lexico_encabezado_pagina`).

La regla complementaria `lexico_encabezado_vlm` admite una cobertura
desde el 5 % y por debajo del 10 % si el idioma ganador tiene al menos
tres indicadores léxicos distintos y una ventaja de dos, y coincide con
el código normalizado del VLM y con el idioma del encabezado propio. Si
el encabezado propio no aporta un idioma reconocido, los encabezados de
las páginas de origen deben apuntar a un solo idioma y coincidir con el
ganador.

Con evidencia insuficiente, el código final es `und`
(`indeterminado`). Los métodos habituales pueden corregir un idioma
declarado. El detector funciona de forma local con la biblioteca
estándar de Python.

Cada resumen guarda `language_evidence`, incluso si el idioma es `und`.
Los eventos de diagnóstico con `etapa: identificacion_idioma` incluyen la
misma evidencia, la posición del resumen en el resultado y la atribución
física en `paginas`, `paginas_posibles`, `paginas_vlm` y `metodo_paginas`.
El lote visual guarda esos eventos en `diagnosticos_idioma`.

| Campo | Qué registra |
| --- | --- |
| `lexical_scores` | Cantidad de palabras indicadoras distintas para cada idioma, incluidos los que obtienen cero. |
| `margin` | Diferencia de puntuación entre los dos idiomas con mayor puntuación. |
| `recognized_word_ratio` | Fracción de palabras que reconoce el idioma con mayor puntuación, contando repeticiones. Vale cero para un texto sin palabras. |
| `header_language` | Idioma asociado al encabezado del resumen, o `null` si no se reconoce. |
| `page_languages` | Idiomas asociados a los encabezados disponibles en las páginas de origen del resumen. |

## Límites de esta etapa

La cobertura depende de las candidatas y de que el modelo reconozca los
fragmentos cortados. La deduplicación es conservadora y puede conservar
lecturas con diferencias de transcripción. La validación comprueba la
estructura y la procedencia declarada. La fidelidad del texto, el orden de
lectura en diseños complejos, la asociación visual de varias páginas y el
consumo de contexto, memoria y tiempo con hasta cinco imágenes requieren
validación con Ollama y documentos representativos. El componente está
disponible como interfaz interna de Python.

## Experimento en lote

El ejecutor recibe un TXT UTF-8 con un ID por línea, el directorio de los
PDFs, un directorio de salida y un identificador de experimento. Por ejemplo,
`mis-74595` busca `74595_*.pdf` directamente en el directorio de entrada.
Si falta el PDF o hay varias coincidencias, el JSON guarda el estado y la
lista de coincidencias. Las líneas vacías se omiten y cada ID se procesa una
sola vez por corrida, en el orden en que aparece por primera vez.

El ejecutor compara la cantidad de páginas de texto nativo de Poppler con
la cantidad de páginas físicas que devuelve `pdfinfo`. Conserva las páginas
sin texto en su posición original. Si las cantidades difieren, registra
`divergencia_paginas` y termina el documento antes de seleccionar o
enviar imágenes. En documentos escaneados, las posiciones sin texto
nativo siguen disponibles para la selección. Las consultas se hacen en
serie con el adaptador visual. Para comparar
configuraciones sobre la misma muestra, usa el mismo TXT y un identificador
distinto para cada configuración.

### Ejecución local

Desde el repositorio, con Python y Poppler disponibles y el modelo instalado
en el Ollama indicado por `OLLAMA_HOST`:

```bash
PYTHONPATH=src OLLAMA_HOST=http://localhost:11434 \
  python -m pdfsum.experiments.visual_abstracts \
  input/desarrollo.txt input/pdfs output/experimentos desarrollo-ctx16k \
  --model qwen3-vl:8b-instruct --dpi 200 --num-ctx 16384 \
  --max-group-pages 3 --max-extra-pages 2 --initial-pages 3 --timeout 240
```

Usa `--help` para consultar las opciones. `--initial-pages 0` selecciona por
encabezados y continuaciones. `--max-extra-pages 0` desactiva la ampliación.
`--max-group-pages` limita el grupo inicial. Si se permite la ampliación
con `--max-extra-pages`, una solicitud posterior puede enviar más imágenes
que ese límite inicial.
`--timeout` se aplica por solicitud al modelo. Si omites `--model`, se
aplica la resolución habitual del adaptador.

### Selección de páginas

- `--page-selection baseline` es el modo predeterminado. Conserva la ventana
  inicial y agrega las páginas con encabezados y sus continuaciones.
- `--page-selection adaptive` busca los mismos encabezados en todo el
  documento. Si encuentra alguno, usa sus páginas y la página siguiente a
  cada una cuando exista. Si no encuentra encabezados, usa las primeras y
  las últimas `--initial-pages` páginas, incluso en PDFs escaneados sin
  texto nativo. Con el valor 3, un PDF de hasta seis páginas se selecciona
  completo. Con 0, solo se seleccionan encabezados y sus continuaciones.

Cada página figura una sola vez y conserva todos sus motivos. En el respaldo
por extremos se registran `pagina_inicial` y `pagina_final` según corresponda.
La continuación léxica ocurre antes de agrupar y se conserva con
`--max-extra-pages 0`. Si hay huecos en la selección, se forman grupos
distintos, así que una reducción de páginas no garantiza menos solicitudes.

### Versiones experimentales del prompt

Usa `--prompt-version` para seleccionar el texto enviado al modelo.

- `PROMPT-00` conserva el prompt original en español y es el valor predeterminado.
- `PROMPT-01` traduce al inglés las instrucciones y la correspondencia de páginas.
- `PROMPT-02` conserva las instrucciones de `PROMPT-01` y delimita la
  correspondencia con etiquetas XML.
- `PROMPT-03` simplifica las instrucciones y precisa cómo reconocer fragmentos
  sin encabezado, distinguir secciones del artículo y detener la transcripción.

Para comparar las cuatro versiones con grupos iniciales de hasta dos páginas,
usa la misma muestra y los mismos parámetros en cada corrida.

```bash
for version in PROMPT-00 PROMPT-01 PROMPT-02 PROMPT-03; do
  PYTHONPATH=src python -m pdfsum.experiments.visual_abstracts \
    input/desarrollo.txt input/pdfs output/experimentos "desarrollo-g2-${version}" \
    --max-group-pages 2 --prompt-version "${version}"
done
```

La opción también está disponible al ejecutar el runner con Docker Compose.
Usa el mismo modelo y el mismo entorno para todas las corridas.

### Ejecución con Docker Compose

Coloca el TXT en `input/desarrollo.txt` y los PDFs en `input/pdfs/`. El
servicio `pdfsum` ya monta `input/` y `output/` e incluye Poppler. Desde el
repositorio, ejecuta lo siguiente con Ollama disponible en el host y el
modelo ya descargado:

```bash
mkdir -p output
docker compose build pdfsum
docker compose run --rm --user "$(id -u):$(id -g)" \
  -e OLLAMA_HOST=http://host.docker.internal:11434 pdfsum \
  python -m pdfsum.experiments.visual_abstracts \
  /input/desarrollo.txt /input/pdfs /output/experimentos desarrollo-ctx16k \
  --model qwen3-vl:8b-instruct --dpi 200 --num-ctx 16384 \
  --max-group-pages 3 --max-extra-pages 2 --initial-pages 3 --timeout 240
```

Si usas el servicio Ollama del perfil `gpu`, puedes iniciarlo con
`docker compose --profile gpu up -d ollama`, descargar el modelo con
`docker compose --profile gpu exec ollama ollama pull qwen3-vl:8b-instruct`
y usar `-e OLLAMA_HOST=http://ollama:11434` en la corrida. La configuración
versionada de Compose sirve para ambos modos.

### Ejecución en ServerIA-stg

Ejecuta desde la carpeta padre del repositorio, donde está el Compose del
servidor. Usa una imagen de `pdfsum` que incluya el ejecutor de esta rama.
El servicio ya tiene `OLLAMA_HOST=http://ollama:11434` y comparte la red
con Ollama, donde debe estar instalado `qwen3-vl:8b-instruct`. Deja la
lista `desarrollo.txt` en el volumen montado en
`/output/experiments/visual-abstracts`. Este ejemplo ejecuta las tres
configuraciones en serie sobre los mismos IDs:

```bash
for grupo in 1 2 3; do
  docker compose run --rm -T --no-deps pdfsum \
    python -m pdfsum.experiments.visual_abstracts \
    /output/experiments/visual-abstracts/desarrollo.txt /input/MS-all \
    /output/experiments/visual-abstracts "desarrollo-ctx8k-g${grupo}" \
    --model qwen3-vl:8b-instruct --dpi 150 --num-ctx 8192 \
    --initial-pages 3 --max-extra-pages 0 --max-group-pages "$grupo" || break
done
```

Para ejecutar un grupo en segundo plano y revisar su progreso en el log:

```bash
nohup docker compose run --rm -T --no-deps pdfsum \
  python -m pdfsum.experiments.visual_abstracts \
  /output/experiments/visual-abstracts/desarrollo.txt /input/MS-all \
  /output/experiments/visual-abstracts desarrollo-ctx8k-g1 \
  --model qwen3-vl:8b-instruct --dpi 150 --num-ctx 8192 \
  --initial-pages 3 --max-extra-pages 0 --max-group-pages 1 \
  >> desarrollo-ctx8k-g1.log 2>&1 < /dev/null &
```

#### Comparación de la selección adaptativa con PROMPT-00/G2

Con la imagen de `pdfsum` reconstruida desde la rama, usa la misma muestra,
los mismos PDFs y el Ollama de la corrida original. Comprueba que los IDs
de `samples/development.txt` coincidan en orden con el manifiesto de la base.

```bash
base=/output/experiments/visual-abstracts
corrida=desarrollo-g2-PROMPT-00-adaptativa-v1

docker compose run --rm -T --no-deps pdfsum \
  python -m pdfsum.experiments.visual_abstracts \
  "$base/samples/development.txt" /input/MS-all "$base" "$corrida" \
  --page-selection adaptive --prompt-version PROMPT-00 \
  --model qwen3-vl:8b-instruct --dpi 150 --num-ctx 8192 \
  --max-group-pages 2 --initial-pages 3 --max-extra-pages 0 --timeout 240

docker compose run --rm -T --no-deps pdfsum \
  python -m pdfsum.experiments.evaluate_abstracts evaluar \
  --referencia "$base/referencia_gold_v2_candidata.json" \
  --fuente base visual "$base/desarrollo-g2-PROMPT-00-v2" \
  --fuente adaptativa visual "$base/$corrida" \
  --salida "$base/evaluaciones/$corrida"
```

Comprueba los parámetros y los digests del modelo en ambos manifiestos.
En `resumen.csv` compara las filas de nivel `CONS-01`, y en `resultados.csv`
revisa los cambios por documento e idioma. El JSON registra la versión del
evaluador. Vuelve a medir la base con ese mismo evaluador y verifica si
reproduce el informe histórico antes de atribuirle una diferencia a la
selección. Suma las longitudes de `candidatas` y `solicitudes_ollama` de los
JSON de los IDs de cada manifiesto, y compara los tiempos y fallos en
`informe.json`.

### Resultados y reanudación

Cada experimento guarda `configuracion.json`, `documentos/mis-….json` e
`informe.json`. Cada resultado se escribe al terminar su documento mediante
un reemplazo atómico. Incluye las candidatas, el resultado completo del
adaptador, los tiempos por etapa y las solicitudes a Ollama con la respuesta
original y las métricas disponibles, entre ellas `prompt_eval_count`,
`prompt_eval_duration`, `eval_count` y `eval_duration`. Cada solicitud registra
las páginas, el texto completo en `prompt` y su SHA-256 en `prompt_sha256`,
calculado sobre el texto UTF-8. Los intentos con fallos de comunicación
también guardan el prompt y su huella. Las duraciones de Ollama se guardan
en nanosegundos, tal como llegan del servidor. Los fallos HTTP incluyen su código
y el motivo de Ollama cuando está disponible. Los mensajes de CUDA OOM o de
contexto excedido se clasifican por el motivo devuelto. Una respuesta con
`done_reason: length` se registra como límite de generación.

El progreso se escribe en stdout y se vacía al momento, incluso si se
redirige a un archivo. Cada línea identifica la posición en el lote y el
ID. Al terminar se muestran el estado, las cantidades de páginas
candidatas y resúmenes recuperados, el tiempo y las categorías de fallo
cuando corresponda. Los documentos omitidos al retomar muestran sus
resultados y tiempos guardados.

El manifiesto guarda como datos fijos la configuración, la versión de la
metodología, la huella SHA-256 de los módulos Python de `pdfsum` y la lista
ordenada de IDs sin duplicados. La configuración incluye `page_selection`,
`prompt_version` y `prompt_template_sha256`, la huella SHA-256 del template UTF-8 antes de
sustituir la correspondencia entre imágenes y páginas físicas. La huella
de la implementación se calcula a partir del paquete
ejecutado y funciona en imágenes Docker sin `.git`. Una modificación en
cualquier módulo del paquete cambia la huella. Los metadatos informativos
guardan la fecha de inicio en UTC y el digest del modelo al iniciar, si
Ollama lo devuelve en una consulta breve a `/api/tags`. El digest queda en
`null` si no está disponible y se conserva junto con la fecha al retomar.

Repite el mismo comando para retomar la corrida. Se omiten `completado`,
`sin_resumenes` y `sin_candidatas` y se vuelven a buscar los PDFs `ausente`
o `ambiguo`. Agrega `--retry-failures` para reintentar los estados
`fallido` y `parcial`. Un reintento sustituye el resultado anterior al
terminar. Usa el mismo directorio de PDFs y el mismo entorno (local o
contenedor) al retomar. Si cambias los parámetros, el host o el directorio
de PDFs, la lista ordenada de IDs, la metodología o la implementación,
usa otro identificador. Esto incluye cambios de versión o template del prompt.
Los resultados históricos siguen disponibles para evaluación. Para correr
con esta implementación, usa un identificador nuevo. Los manifiestos
anteriores sin identificación de la implementación también requieren un
identificador nuevo.

El informe cuenta los intentos nuevos en `procesados` y los resultados
exitosos reutilizados en `ignorados_completados`. Los totales de resúmenes,
estados y fallos se calculan sobre los resultados vigentes de todos los IDs
del TXT, incluidos los reutilizados. Los fallos por categoría se cuentan por
ocurrencia y `documentos_con_fallos` cuenta cada documento una sola vez.
`corrida` mide el tiempo de la invocación actual hasta consolidar los
resultados. El total, el promedio, la mediana y el p95 por documento usan
los tiempos guardados de los documentos procesados, incluidos los parciales
y fallidos. El p95 usa el rango superior más próximo.

Guarda las listas de trabajo, los PDFs y los resultados en `input/` y
`output/`, que Git ignora. Conserva el corpus original durante la corrida
y los reintentos, ya que la reanudación reutiliza los resultados por ID.

## Identificación en resultados guardados

Después de terminar la corrida original, puedes identificar los idiomas
del EXP-01 u otro lote guardado a partir de sus JSON. El comando solo
requiere el directorio del lote y un directorio nuevo fuera de este.

```sh
PYTHONPATH=src python -m pdfsum.experiments.identify_visual_abstract_languages \
  output/experiments/visual-abstracts/EXP-01 \
  output/experiments/visual-abstracts/EXP-01-idiomas
```

La salida contiene el manifiesto con la versión del método,
`documentos/mis-….json` con el idioma final y su procedencia, y
`cambios_idioma.json` con el total de resúmenes revisados y cada cambio
por ID y posición. La evidencia se guarda en cada resumen y en cada
entrada de cambio. Los documentos pendientes conservan su estado al
evaluarse. En lotes anteriores, `declared_lang` recupera el código
normalizado guardado. Los JSON de origen quedan intactos, incluidas las
respuestas originales del VLM que se hayan guardado.

Si tienes los PDFs originales, agrega `--pdf-dir input/pdfs` al comando
para recuperar encabezados de lotes anteriores. Se usa el nombre de PDF
guardado en cada registro y se lee el texto nativo con Poppler
(`pdftotext` y `pdfinfo`). El selector aporta encabezados solo a candidatas
guardadas que carecen del campo `headers`. Se conservan las páginas, su
orden y sus motivos de selección. Los encabezados ya guardados se
reutilizan, incluidas las listas vacías. Si el PDF falta, falla la lectura
o difieren las páginas, el lote sigue con la evidencia que ya tenía y
registra el estado en `recuperacion_encabezados`. Este paso usa solo el
texto disponible y funciona sin OCR, VLM ni Ollama.

### Recuperación de la atribución de páginas

En EXP-01 se rechazaron ventanas de una imagen en las que el VLM devolvió
números distintos de la página física enviada. Para volver a validar esas
respuestas guardadas y generar un lote para el evaluador, usa
`--recover-pages` con un directorio de salida nuevo.

```sh
PYTHONPATH=src python -m pdfsum.experiments.identify_visual_abstract_languages \
  output/experiments/visual-abstracts/EXP-01 \
  output/experiments/visual-abstracts/EXP-01-paginas --recover-pages
```

La derivación cruza los fallos de atribución del formato anterior con
las solicitudes guardadas de la misma ventana. Revalida cada respuesta
completa con el parser actual y agrega sus hallazgos después de los ya
guardados. Aplica el detector de idioma actual con los encabezados de
las páginas confirmadas. Conserva los demás fallos y actualiza el estado
de los documentos recuperados. `recuperacion_paginas.json` registra los
fallos resueltos y los totales de resúmenes recuperados por documento.
El manifiesto guarda la procedencia y la versión del método de recuperación.

El lote original queda intacto y las solicitudes de Ollama se conservan en
la copia. La derivación usa solo las respuestas ya persistidas, incluso
cuando los indicadores de un resumen recuperado hubieran permitido ampliar
la ventana durante la corrida original. Para evaluar la copia, pasa
`EXP-01-paginas` como directorio del experimento al evaluador.

Usa el directorio derivado como argumento `experimento` del evaluador.
El CSV se usa en ese paso para medir el resultado. Si omites `--pdf-dir`,
la identificación lee solo los JSON del lote. En Docker puedes ejecutar
el mismo módulo con `--entrypoint python` y las rutas de los volúmenes
`/output` y, para los PDFs, `/input`.

## Evaluación de resultados guardados

El evaluador compara la extracción anterior (base) con la visual en portugués
e inglés. Lee el CSV y los JSON de la corrida. La muestra y su orden vienen de
`ids` en `configuracion.json`. Guarda la evaluación en otro directorio, que
puede ser una subcarpeta del experimento fuera de `documentos/`. Para que los
informes correspondan al mismo conjunto de resultados, evalúa cuando se hayan
cerrado la corrida y sus reintentos. No requiere Ollama, GPU, OCR ni los PDFs.

### Ejecución local y en ServerIA-stg

Desde el repositorio, con Python 3.10 o posterior:

```bash
PYTHONPATH=src python -m pdfsum.experiments.evaluate_visual_abstracts \
  input/referencia.csv \
  output/experiments/visual-abstracts/desarrollo-ctx8k-g1 \
  output/evaluaciones/desarrollo-ctx8k-g1 \
  --match-minimum 0.50
```

En ServerIA-stg, ejecuta desde la carpeta del Compose del servidor y usa una
imagen del servicio `pdfsum` que incluya el evaluador. Para este ejemplo, deja
el CSV y el experimento en el volumen de `/output`. Se usan los montajes
existentes y `--no-deps` permite evaluar sin arrancar Ollama.

```bash
docker compose run --rm -T --no-deps pdfsum \
  python -m pdfsum.experiments.evaluate_visual_abstracts \
  /output/experiments/visual-abstracts/referencia.csv \
  /output/experiments/visual-abstracts/desarrollo-ctx8k-g1 \
  /output/experiments/visual-abstracts/evaluaciones/desarrollo-ctx8k-g1
```

El evaluador puede leer manifiestos y resultados de la implementación
anterior. Agregar el evaluador al paquete cambia la huella que verifica el
ejecutor al retomar una corrida. Si necesitas retomar una corrida anterior,
usa la misma implementación del ejecutor con que la iniciaste.

Mantén la base de 633 documentos fuera de Git y usa el manifiesto de cada
muestra para evaluar desarrollo (35), validación (100) o prueba final (498).
El CSV debe usar UTF-8, con o sin BOM, y comas o punto y coma como separador.
Usa comillas para delimitar los campos que contengan el separador o saltos de
línea. Se aceptan `ID-mis` numéricos o con prefijo `mis-`, y variantes
acentuadas de los encabezados. Para cada idioma se requieren las columnas
`Metadado`, `Extraido`, `Similaridade`, `Excesso Metadado`,
`Excesso Extraído` y `Resultado`, con sufijo `PT` o `EN`. La columna
`Explicação` es opcional. Los IDs duplicados y los IDs del manifiesto sin
fila en el CSV detienen la evaluación. Una fila con un metadato vacío sí es
una referencia válida al documento.

### Métricas y verificación del Excel

Los informes conservan los textos de entrada. Al comparar, se recortan solo
los extremos como en `String(valor).trim()` de JavaScript. Las longitudes,
Levenshtein y la mayor **subsecuencia** común (LCS) usan unidades UTF-16.
La similitud es `1 − distancia / longitud máxima` y cada exceso es
`(longitud del lado − LCS) / longitud del lado`. Si ambos lados quedan vacíos,
las tres métricas son nulas. Si queda vacío un solo lado, la similitud es
cero, el exceso del lado vacío es nulo y el del otro lado es uno.

La clasificación automática usa los valores sin redondear, con comparaciones
estrictas respecto a 0,90 y 0,05. Aplica en orden el resultado vacío, `FP`,
`FN`, `Sujeira`, `Cortado`, `Tx_MM` y `TP`. `ISBLANK` en Excel comprueba
si la celda está vacía. Una celda con espacios o con una fórmula que devuelve
una cadena vacía puede dar falso en `ISBLANK` y quedar vacía al aplicar
`trim()`. La evaluación automática usa el vacío después de recortar y la
verificación deja constancia de las diferencias con la clasificación guardada.
La etiqueta original `Cortado + Sujeira` se conserva y no se genera de forma
automática.

Las métricas originales se conservan como campos del CSV, incluida su
precisión. Se aceptan porcentajes con `%` o proporciones de 0 a 1, con
punto o coma decimal. Para verificar cada valor se redondea el resultado
recalculado a los decimales publicados, con mitades hacia arriba. Una celda
vacía en una columna de métricas se compara con un resultado nulo.

### Selección de resúmenes y comparación

- **Estricta.** Para cada idioma se usa el primer candidato con ese idioma en
  el orden guardado por el ejecutor. Se conservan todos los candidatos y se
  registran los casos con más de uno del mismo idioma evaluado. No se juntan
  fragmentos ni se usa la referencia para escoger el candidato.
- **Diagnóstica.** Se comparan los candidatos con las referencias no vacías de
  su documento, independientemente del idioma declarado. Un par es admisible
  si su similitud de Levenshtein alcanza el umbral de `--match-minimum`.
  La opción acepta valores entre 0 y 1, inclusive, y su valor inicial es 0,50.
  Se maximiza primero la
  cantidad de pares sin reutilizar candidatos y luego la suma de sus
  similitudes sin redondear. Si persiste el empate, se prioriza el menor
  índice guardado para PT y luego para EN, considerando que una asociación
  ausente va después de cualquier candidato. Si el idioma declarado de un
  par difiere del de referencia se registra como error de idioma en esta
  evaluación. También se registran los candidatos sin asociación. Este
  diagnóstico usa la referencia y solo se puede hacer después de extraer.

Las diferencias son el valor visual menos el de la base, cuando ambos
existen. Un aumento de similitud es una mejora y una disminución, una
regresión. Si la similitud no cambia o falta en algún lado, se cuenta por
separado. La matriz cruza la clasificación automática de la base con la
visual, incluyendo la clasificación vacía cuando corresponde.

### Denominadores e informes

| Indicador | Universo o denominador |
| --- | --- |
| Cobertura exitosa | Documentos `completado`, `sin_resumenes` y `sin_candidatas` sobre todos los IDs del manifiesto. |
| Documentos evaluados | Los exitosos y los `parcial`. La calidad y las transiciones de estos dos grupos se publican por separado. Para comparar estrategias se usa la base del mismo grupo. También se publica la calidad de la base sobre la muestra completa. |
| Promedios y mediana | Pares documento-idioma del grupo para los que la métrica correspondiente tiene valor. Los textos idénticos son pares no vacíos con similitud 1. Se publica el número de valores por métrica. |
| Precisión de recuperación | Pares clasificados `TP` sobre las predicciones. En la base, cada extracción no vacía después de recortar es una predicción. Para el VLM, el denominador global incluye todos los candidatos de documentos evaluables, incluidos duplicados, candidatos sin seleccionar o asociar, y candidatos declarados con otros idiomas o `und`. La precisión estricta por idioma cuenta las predicciones según el idioma declarado. La precisión diagnóstica y su denominador de predicciones se publican solo para el total. |
| Recall de recuperación y `referencias_tp` | Pares clasificados `TP` sobre los pares con referencia no vacía después de recortar. En el diagnóstico, el idioma del recall es el de la referencia. En la recuperación efectiva se usa todo el manifiesto y se cuentan los `TP` de los parciales. Las referencias sin clasificación `TP` se desglosan por estado. |
| `referencias_tp_sujeira_cortado` | Cantidad de pares clasificados `TP`, `Sujeira` o `Cortado`. Para la tasa se divide entre las referencias no vacías del grupo. `Tx_MM` queda fuera de este indicador. |
| `referencias_con_texto` | Cantidad de referencias no vacías con texto seleccionado o asociado no vacío después de recortar. Para la tasa se divide entre las referencias no vacías del grupo. Mide la presencia de texto, independientemente de su clasificación. |
| `referencias_sin_texto_tras_exito` | Cantidad de referencias no vacías sin texto después de recortar en documentos con estado exitoso. Para la base se usa el mismo grupo de documentos que para el VLM. |
| `referencias_afectadas_por_fallos` | Cantidad de referencias no vacías sin evaluación visual por estado `fallido`, `ausente`, `ambiguo` o `no_procesado`. Los parciales se informan en su propio grupo. Para la base, el valor es nulo porque el CSV carece de estados operativos propios. |
| Tiempo visual | Tiempos totales persistidos de documentos exitosos, parciales y fallidos con duración válida. El p95 usa el rango superior más próximo. |

Un resultado `sin_resumenes` o `sin_candidatas` se evalúa como una extracción
vacía. Los estados `fallido`, `ausente`, `ambiguo` y `no_procesado` (sin JSON
de documento) quedan sin clasificación ni transición visual. Sus referencias
entran en el denominador del recall efectivo. Si el denominador es cero, el
indicador se guarda como nulo en JSON.

Los indicadores de recuperación se publican para la muestra completa y para
los grupos exitoso y parcial, con totales y desglose por idioma. En el
diagnóstico, los candidatos sin asociación se cuentan por idioma declarado
en `resumenes_sin_asociacion_diagnostica`.

- `evaluacion.json` conserva los detalles por documento e idioma, las
  clasificaciones originales, todos los candidatos y los diagnósticos
  operativos. Los índices de candidatos comienzan en 1.
- `evaluacion.csv` presenta una fila por documento e idioma, con textos,
  métricas, transiciones e indicadores de idioma y completitud. Los campos
  de lista se exportan como JSON dentro del CSV.
- `informe.json` consolida cobertura, calidad, recuperación, transiciones,
  errores de idioma, candidatos sin asociación, fallos y tiempos.
- `verificacion_metodologia.json` cuenta las métricas y clasificaciones
  verificadas, y detalla las diferencias entre la base original y la
  recalculada.

Los tres informes JSON incluyen los umbrales usados y un bloque de
trazabilidad con el identificador de la corrida, la configuración y los
metadatos guardados en el manifiesto, el SHA-256 de los bytes del CSV y la
versión de la metodología del evaluador. Con un manifiesto anterior se
conserva la información disponible y se indica con `null` cuando falta un
campo completo de trazabilidad del manifiesto.
