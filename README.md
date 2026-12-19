# Video to Skill

![Video → análisis → borrador → tu aprobación](assets/cover.png)

**Convierte lo que enseña un video en una habilidad reutilizable para tu agente de IA.**

Guarda un video en una carpeta. El workflow analiza lo que se dice y lo que se ve, prepara un borrador de skill y crea un ejemplo para que puedas revisarlo. Tú decides si pedir cambios o aprobarlo para usarlo con tu agente.

Una **skill** es un conjunto de instrucciones que enseña a un agente, como Codex o Claude Code, a realizar una tarea de una forma concreta. Por ejemplo: transformar un tutorial de diseño en una guía para revisar y mejorar interfaces.

**[Empezar la instalación](EMPIEZA-AQUI.md)** · [Descargar el proyecto actual](https://github.com/ETfromthemoon/video-to-skill-engine/archive/refs/heads/main.zip) · [Versiones publicadas](https://github.com/ETfromthemoon/video-to-skill-engine/releases)

## Así funciona

1. **Envías un video.** Lo guardas en la carpeta de entrada de tu computador, directamente o desde el teléfono mediante Drive.
2. **El sistema lo analiza.** Combina audio, imágenes y texto visible para identificar las enseñanzas. También admite videos sin voz.
3. **Recibes un borrador y un ejemplo.** Una revisión automática contrasta la skill con el video y señala lo que falta comprobar.
4. **Revisas en tu bóveda.** Ves el ejemplo, eliges el nombre y pides cambios o apruebas la instalación en tu agente.

No necesitas usar GitHub para revisar las skills. La **Bóveda de Skills** es un panel que se abre en el navegador de tu propio computador.

## Qué obtienes

- Un motor que convierte videos en **borradores revisables**, con referencias a las enseñanzas de origen.
- Una bóveda privada con ejemplos, evaluación, cambio de nombre y aprobación.
- Preparación de dependencias y diagnóstico del equipo mediante los scripts de instalación.
- Instalación de las skills aprobadas en tu agente de código.

Este repositorio comparte **el workflow y el motor**. Tus videos, cuentas y skills son tuyos: no se publican en este repositorio. Los borradores y las skills aprobadas se guardan en una biblioteca privada fuera de la carpeta del programa. El agente que elijas recibe la transcripción y las imágenes necesarias para analizarlas; no es un procesamiento íntegramente sin conexión.

## Qué necesitas

| Necesitas | Detalle |
|---|---|
| Un computador compatible | Windows de 64 bits, Mac con Apple Silicon o Linux; las pruebas de Linux se realizan en Ubuntu. Mac Intel no está admitido. |
| Un agente con sesión iniciada | Codex es el recorrido con más pruebas reales. También existen adaptadores para Claude Code y OpenCode. Cada persona utiliza su propia cuenta y cuota. |
| Internet y espacio en disco | La instalación descarga las herramientas y los modelos necesarios. Consulta los requisitos en la guía. |
| Una carpeta de entrada | Puede ser local. Para enviar desde el teléfono, configura una carpeta sincronizada con Drive. En Linux debes aportar tu propia sincronización. |

El computador debe estar encendido para procesar videos y abrir la bóveda. No necesitas contratar un servidor.

## Tu primera prueba

1. Descarga el proyecto y extráelo en una carpeta permanente fuera de Drive. En Windows usa una ruta corta, como `C:\VideoToSkill`.
2. Sigue **[Empieza aquí](EMPIEZA-AQUI.md)**. La guía explica cómo ejecutar `setup.ps1` en Windows o `setup.sh` en macOS/Linux, conectar tu agente y elegir la carpeta.
3. Sube un archivo de video a esa carpeta y abre **Bóveda de Skills**, o visita [la bóveda local](http://127.0.0.1:8766/) después de instalarla.
4. Revisa el ejemplo del borrador antes de aprobarlo. Si falta algo, utiliza **Pedir un cambio**.

También puedes crear un [video de ejemplo sin datos personales](docs/INSTALL.md#video-de-ejemplo-sin-datos-personales) para probar la instalación.

## Qué conviene saber

- **Un borrador necesita tu revisión.** El ejemplo es una prueba acotada; no garantiza que la skill funcione en cualquier proyecto.
- **Enviar un enlace no equivale a enviar el video.** Puedes usar un archivo de video o un `.txt` con un enlace de Instagram, YouTube o TikTok. Para Threads, utiliza el archivo de video. Los enlaces privados, retirados o bloqueados pueden fallar.
- **No se aprueba ni publica por ti.** Si la evaluación deja vacíos, la bóveda los muestra antes de que decidas instalar.
- **Puedes decir para qué quieres la skill.** Escribe la intención en la línea siguiente al enlace del `.txt` o en el campo de corrección de la bóveda.
- **Mejorar una skill crea una versión nueva.** La anterior queda en el historial y tus ediciones manuales no se sobrescriben sin confirmación. También puedes descartar, archivar, desinstalar o reinstalar desde la bóveda ([estados y comandos](docs/USO-AVANZADO.md#estados)).
- **La instalación puede necesitar tu intervención.** Debes iniciar sesión, conceder los permisos necesarios y confirmar que Drive sincroniza. Un agente puede ayudarte siguiendo la guía.

## Acciones de la CLI

Para probar un borrador en estado `draft` o recuperar una prueba en `demo_processing`, ejecuta

```sh
python -m reel_skill_factory action test ITEM_ID --expected-revision SHA256 --json
python -m reel_skill_factory action test ITEM_ID --skill-file RUTA --json
```

La acción espera el bloqueo del trabajador con límite y devuelve JSON aunque omitas `--json`. Por defecto prueba el borrador (`tested="draft"`). Si indicas el SHA-256 de los bytes de SKILL.md y cambió el borrador, la prueba se cancela antes de llamar al modelo. El código 1 indica error. El código 0 indica que terminó la demo, incluso si requiere revisión.

`action test` y `action correct` incluyen `usage` incluso en errores. Por ejemplo,
`{"calls":2,"input":16,"cached_input":4,"output":6,"total":22}`.
`calls` cuenta invocaciones al modelo. Cada contador suma los tokens comunicados por el
harness y vale `null` si falta en alguna llamada o no hubo llamadas.
`total` suma `input` y `output`. Cada acción añade una línea JSON a
`.local-state/usage.jsonl` con `at` (ISO 8601 en UTC), `item_id`, `action`, `ok` y `usage`.
Si falla el registro, la CLI avisa por stderr y conserva la respuesta de la acción.

Con `--skill-file` (`tested="file"`) se prueba el archivo completo en UTF-8, hasta 200 KB, eliminando el BOM inicial y normalizando CRLF y CR a LF. El item debe existir y no estar descartado. Conserva su estado. Combinar esta opción con `--expected-revision` produce un error de argumentos (código 2).

El contexto procede de `jobs/ITEM_ID/result.json`. Para un miembro fusionado del plugin aprobado se reúnen las lecciones de todas las `source_videos` de su `plugin.lock.json`. Cada ID pasa a ser `ITEM_ID:ID_LECCION` con el ID del vídeo de origen. En ambos modos `fidelity_verdict` es una cadena o `null`. Solo se usa el veredicto del borrador si el texto probado coincide con él tras normalizarlo.

Consulta `status` para decidir si pasó. Se exige `verdict=pass`. En interfaces estáticas también se exige `preview_html` no vacío tras filtrar contenido activo y externo, porque solo se generan capturas para movimiento. En movimiento se comprueban tres capturas con al menos dos imágenes distintas. Si falta evidencia visual, aparece «falta prueba visual» en `gaps` y el estado es `needs_review`. La demo no aprueba la skill ni la ejecuta en un proyecto real.

El JSON incluye entrada, salida, pasos, citas por lección y exclusiones. `revision_sha256` identifica los bytes originales y `normalized_revision` el texto probado. Ambos modos conservan la última demo de cada revisión en `jobs/ITEM_ID/demos/<primeros 16 caracteres del hash normalizado>.json`. Solo el modo borrador actualiza `auto-demo.json`. Las capturas del archivo usan `motion-<rev16>-file-<índice>.png`. El catálogo v3 marca la evidencia desactualizada como `stale` y consulta ese historial para las versiones aprobadas.

Para importar una revisión local de Recursos, usa el SHA-256 de los bytes del borrador que revisaste en la Bóveda.

```sh
python -m reel_skill_factory action import-revision ITEM_ID --skill-file revision.md --expected-revision SHA256 --origin Recursos --json
```

El elemento debe estar en `draft` o `needs_review`. El archivo admite UTF-8 con o sin BOM, hasta 200 KB, y debe conservar el `name` del frontmatter YAML. Si cambió el borrador, revisa la versión actual antes de reintentar.

La acción archiva la versión anterior y guarda el texto con limpieza de marca, sin regenerarlo ni crear una demo. Si queda idéntico, responde «Sin cambios». La clasificación y la propuesta de plugin pueden usar el modelo. La propuesta queda pendiente de aprobación y cualquier fallo de esa etapa aparece en `plugin_error` sin deshacer la importación.

`--origin` es opcional. La salida siempre es JSON, incluso sin `--json`. El código de salida es 0 si la acción tuvo éxito y 1 si falló.

## Guías y detalles

| Quiero… | Dónde ir |
|---|---|
| Instalar por primera vez | [Empieza aquí](EMPIEZA-AQUI.md) |
| Resolver un problema de instalación | [Instalación y errores frecuentes](docs/INSTALL.md) |
| Configurar otro agente o usar comandos | [Uso avanzado](docs/USO-AVANZADO.md) |
| Entender qué se ha probado | [Calidad y límites](docs/QUALITY.md) · [Evidencia de validación](docs/VALIDATION.md) |
| Entender o ampliar el motor | [Arquitectura](docs/ARCHITECTURE.md) · [Contribuir](CONTRIBUTING.md) |
| Conectar otro panel local | [Contrato de catálogo](docs/CATALOG-EXPORT.md) |

## Perfil de marca

En `config.local.json`, asigna a `brand_profile` la ruta absoluta al JSON editorial en UTF-8 (máximo 65 536 bytes). Omite la clave o usa `null` para conservar los prompts y borradores originales. El comando `doctor` muestra el nombre o el motivo del aviso. Si falla la carga, el proceso continúa sin perfil.

```json
{
  "schema_version": 1,
  "name": "Editorial",
  "prompt": "Escribe en segunda persona.",
  "cleanup": {
    "remove_lines_starting_with": ["Bio:"],
    "replacements": {"utiliza": "usa"},
    "keep_phrases": ["pull request", "pull requests", "git pull", "git hook", "pre-commit hook"],
    "strip_hashes": true,
    "strip_source_ids": true
  }
}
```

Todos los campos del perfil son obligatorios. El modelo recibe solo el texto de `prompt` (hasta 8000 caracteres) para redactar y corregir, con prioridad para la fidelidad a la fuente. La limpieza se aplica al guardar `SKILL.md`. Recarga la configuración tras editar el perfil.

Distribuido bajo [licencia MIT](LICENSE).
