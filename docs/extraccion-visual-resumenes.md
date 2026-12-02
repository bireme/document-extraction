# Extracción visual interna de resúmenes de origen

`pdfsum.adapters.visual_abstract_extraction.extract_visual_abstracts` recibe
la ruta de un PDF y una secuencia de números físicos de página, desde 1.
También acepta directamente los objetos que devuelve `select_abstract_pages`.
La función se puede invocar desde Python de manera independiente del pipeline.

```python
from pdfsum.adapters.visual_abstract_extraction import extract_visual_abstracts

resultado = extract_visual_abstracts("articulo.pdf", [1, 2, 3, 7, 8])
for hallazgo in resultado.abstracts:
    print(hallazgo.pages, hallazgo.abstract.lang, hallazgo.abstract.text)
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
| `diagnostic` | `None` | Función opcional que recibe la respuesta original y sus métricas, o el código y motivo de un fallo HTTP. |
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
Las lecturas ambiguas se conservan. El resultado se ordena por primera
página de origen.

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
las cadenas vacías y los códigos fuera de este conjunto se guardan como
`und` y el resumen se conserva. Las páginas deben ser enteros físicos distintos en
orden ascendente y pertenecer a la ventana. Los extremos son booleanos.
La ausencia de resúmenes se expresa con `{"abstracts": []}`.

`VisualExtractionResult.abstracts` contiene objetos `VisualAbstract`. Cada
uno encapsula el `Abstract` existente, con las palabras clave vacías, y
agrega `pages`, `start_complete` y `end_complete`. El texto se conserva
tal como lo devuelve el modelo. Los fallos incluyen la categoría
(`renderizacion`, `comunicacion` o `respuesta_invalida`), las páginas de la
ventana y un mensaje. Un fallo del documento completo lleva páginas vacías.
`successful_groups` cuenta los grupos iniciales con respuesta válida, incluso
si fue vacía. `partial` indica que hubo al menos uno de esos grupos y también
algún fallo, ya sea inicial o durante una ampliación.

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
enviar imágenes. En documentos escaneados, las páginas iniciales
configuradas pueden seleccionarse aunque estén vacías de texto nativo. Las
consultas se hacen en serie con el adaptador visual. Para comparar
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

### Resultados y reanudación

Cada experimento guarda `configuracion.json`, `documentos/mis-….json` e
`informe.json`. Cada resultado se escribe al terminar su documento mediante
un reemplazo atómico. Incluye las candidatas, el resultado completo del
adaptador, los tiempos por etapa y las solicitudes a Ollama con la respuesta
original y las métricas disponibles. Las duraciones de Ollama se guardan en
nanosegundos, tal como llegan del servidor. Los fallos HTTP incluyen su código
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
ordenada de IDs sin duplicados. La huella se calcula a partir del paquete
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
usa otro identificador. Los manifiestos anteriores sin identificación de
la implementación también requieren un identificador nuevo.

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
