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
| `complete` | `None` | Sustituto opcional del transporte, con firma `(prompt, tuple[PageImage, ...]) -> str`. |

El transporte usa `urllib.request` con `POST /api/generate`, `stream: false`,
temperatura 0 y contexto solicitado de 16 384 tokens. Envía imágenes en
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
modelo y tiempo de espera.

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
