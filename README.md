# Reel Skill Factory

![Del video al borrador privado de skill](assets/workflow.png)

Workflow local para convertir videos en **borradores revisables de skills** para tu agente de código. Codex es el recorrido con más pruebas reales; hay adaptadores para Claude Code, OpenCode y comandos personalizados. Este repositorio comparte **el programa**, no las skills de quien lo usa. Cada persona configura su propia carpeta de entrada y conserva sus borradores y aprobaciones en una biblioteca privada fuera del checkout.

```text
Teléfono → video o enlace de Reel en Drive → carpeta sincronizada
  → Watch Skill: frames, OCR y subtítulos → Whisper si hace falta audio
  → tu agente de código (Codex, Claude Code, OpenCode u otro): mapa de enseñanzas → skill → control de fidelidad
  → biblioteca privada: borrador + demostración automática → corrección o aprobación → instalación local
```

Un video sin voz puede generar una skill visual. El trabajador de enlaces `.txt` acepta **Reels de Instagram, videos y Shorts de YouTube y videos de TikTok**; para otras plataformas (por ejemplo Threads), guarda el archivo de video y súbelo a la carpeta. Los videos privados o retirados pueden fallar.

## Instalar

Sistemas admitidos: **Windows de 64 bits, macOS Apple Silicon y Linux** con Python 3.11/3.12. Mac Intel no es compatible con las dependencias actuales; el asistente lo detecta antes de instalar. La matriz de Linux valida Ubuntu.

**Primera vez:** sigue [Empieza aquí](EMPIEZA-AQUI.md). Consulta [las pruebas y sus límites](docs/QUALITY.md) antes de distribuir el workflow. La cuenta y la cuota del agente de código que elijas pertenecen a cada usuario.

1. Descarga el ZIP del repositorio y descomprímelo en una carpeta permanente **de ruta corta** (por ejemplo `C:\ReelSkillFactory`): Windows limita las rutas a 260 caracteres y una carpeta muy anidada hace fallar la instalación. Instala Google Drive para escritorio si aún no lo tienes; inicia sesión y crea una carpeta para recibir videos. Espera a que la carpeta aparezca también en el computador.
2. En Windows abre PowerShell en la carpeta descomprimida y ejecuta `./setup.ps1`. El instalador detecta qué agente de código tienes (o te pregunta cuál usarás), prepara Python, FFmpeg, ffprobe, yt-dlp, Whisper, Watch Skill y OCR, te pide la **ruta local** de la carpeta, ejecuta el diagnóstico y activa la tarea de fondo y la bóveda. Solo instala Codex si eliges Codex. Para fijar el agente: `./setup.ps1 -Harness claude`. También puedes usar `./setup.ps1 -InboxDir "G:\Mi unidad\VIDEO TO SKILL"` si ya conoces la ruta. No necesitas editar JSON ni tener GitHub.
3. En macOS/Linux ejecuta `sh setup.sh` y responde la misma pregunta de la carpeta. El instalador verifica las dependencias y el agente elegido (`sh setup.sh --harness opencode`). Al terminar instala el inicio automático del trabajador y la bóveda con `launchd` (macOS) o `systemd --user` (Linux) mediante `scripts/install-autostart.sh`. Usa `--no-autostart` para omitirlo y `sh scripts/install-autostart.sh --uninstall` para retirarlo.
4. Sube un video propio desde el teléfono a la carpeta de Drive. Abre **Bóveda de Skills** en el escritorio de Windows o `http://127.0.0.1:8766/`. Pulsa «Actualizar progreso» hasta ver el borrador privado y su demostración automática.

Si PowerShell impide ejecutar scripts, consulta la [guía de instalación paso a paso](docs/INSTALL.md). El instalador requiere internet y puede pedir permisos para instalar aplicaciones. `-SkipModelDownload` o `--skip-model-download` pospone el modelo de Whisper; `-SkipDriveDesktop` o `--skip-drive-desktop` omite Drive si ya tienes otra sincronización. `-NoAutostart` omite la tarea de fondo en Windows. Puedes repetir el instalador: conserva tu configuración existente y no sustituye una carpeta distinta en silencio.

En Linux no hay cliente oficial de Drive para escritorio: usa una carpeta local o una sincronización que configures tú. La biblioteca privada predeterminada es `~/.reel-skill-factory/library`, fuera del checkout y de Drive. Si necesitas cambiarla, edita `config.local.json` después de instalar.

## Enviar videos

Para la primera prueba puedes crear un [video sintético de ejemplo](docs/INSTALL.md#video-de-ejemplo-sin-datos-personales), sin material personal. Si quieres enseñar el proyecto en contenido, tienes un [guion con tomas y narración](docs/GUION-VIDEO.md).

Desde iPhone o Android sube un `.mp4`, `.mov`, `.m4v`, `.webm` o `.mkv` de hasta 500 MB a la carpeta sincronizada. También puedes guardar allí un `.txt` que contenga un único enlace público de Instagram, YouTube o TikTok. Si Instagram solo comparte el enlace, necesitas una acción móvil que cree ese archivo `.txt`; compartir un enlace a la carpeta no descarga el video.

Opcionalmente, [Code.gs](google_apps_script/Code.gs) puede recibir un correo enviado desde la hoja Compartir del teléfono y crear el `.txt` en Drive. Cada usuario autoriza y configura su propia cuenta de Google. La entrada por correo no es requisito del trabajador local.

El computador debe estar encendido y la carpeta sincronizada. El trabajador espera que un archivo deje de cambiar antes de procesarlo. Los fallos **transitorios** (red, tiempo agotado, cuota o límite de uso del modelo) se reintentan solos hasta 3 veces con espera creciente (15, 30 y 60 minutos). Los fallos permanentes, como un formato inválido, esperan a que uses `once --retry-failed` o `retry ID`.

Al obtener un borrador apto, el archivo de entrada se renombra con el título descriptivo del análisis (transcripción e imágenes), un identificador corto y su extensión original. También se aplica al `.txt` de un Reel; no cambia el nombre del video en Instagram. El nombre original queda registrado. El cambio no vuelve a procesar el contenido ni reemplaza un archivo existente. Si Drive bloquea el cambio, el borrador se conserva y se registra el error.

## Bóveda, prueba y activación

En Windows abre **Bóveda de Skills** desde el escritorio, o visita `http://127.0.0.1:8766/`. La bóveda solo escucha en el propio computador. Cada tarjeta muestra el tema del video, un ejemplo de lo que hace la skill, una evaluación breve y las decisiones de corregir o aprobar. Cada resultado apto queda en:

```text
~/.reel-skill-factory/library/drafts/ID/SKILL.md
~/.reel-skill-factory/library/drafts/ID/source.md
```

Los frames, transcripciones e informes de trabajo permanecen en `.local-state/jobs/ID/` del checkout y Git los ignora. El video original permanece en la carpeta de entrada. Ni los borradores ni las skills aprobadas se envían a este repositorio.

Cada borrador nuevo llega con un caso de ejemplo, criterios, una muestra aplicada y una revisión independiente en `.local-state/jobs/ID/auto-demo.json`. El workflow distingue documento, código, interfaz estática e interfaz con movimiento. Para movimiento genera un prototipo animado y, si hay Edge o Chromium/Chrome instalado, captura tres momentos en el navegador para que el revisor observe cambios reales. Las capturas privadas se guardan en `.local-state/jobs/ID/motion-*.png` y aparecen juntas en la bóveda. Si el revisor encuentra vacíos visibles, el workflow intenta corregir el prototipo una vez y vuelve a evaluarlo. Si el navegador falta, las capturas son iguales o la técnica necesita interacción o un proyecto real, el resultado queda marcado para revisión; no se declara que el movimiento fue probado. El prototipo bloquea scripts y recursos externos. **Es una prueba acotada del caso, no una ejecución comprobada en tu proyecto.** Compara el ejemplo con el video y la skill. Si no corresponde, escribe qué falta en «Pedir un cambio»: el trabajador reutiliza el video y la transcripción, regenera el borrador y prepara otra muestra. Si estás conforme, pulsa **Aprobar e instalar**. La muestra nunca se publica en este repositorio.

Si necesitas una prueba adicional con otro caso, usa el comando `evaluate ID --scenario "Caso concreto..." --expected "Resultado esperado..."`; su informe queda en `.local-state/jobs/ID/evaluations/`. El sandbox limita escrituras, pero no es una máquina virtual aislada de las lecturas del equipo. Esta prueba necesita un agente con escritura acotada: funciona con **Codex** (sandbox `workspace-write`) y **Claude Code** (solo lectura y escritura dentro del directorio temporal, sin shell ni red). Con OpenCode o un harness personalizado no está disponible y la bóveda lo indica; la demostración automática sigue funcionando. En algunos Windows, Codex inicia en solo lectura aunque se pida `workspace-write`; entonces la prueba indica el vacío y no afirma haber validado archivos.

Cuando estés conforme, escribe el **nombre de la skill** junto al botón **Aprobar e instalar**. Usa minúsculas, números y guiones, por ejemplo `mejorar-interfaz`. La bóveda muestra cómo invocarla en tu agente: `$mejorar-interfaz` en Codex, `/mejorar-interfaz` en Claude Code, `@mejorar-interfaz` en OpenCode. Los agentes también pueden activarla solos cuando la tarea coincide con su descripción. Si ya la aprobaste, abre **Cambiar nombre** y guarda otro nombre: el workflow actualiza la biblioteca privada y las carpetas locales gestionadas. No reemplaza un nombre ocupado ni ediciones manuales. Si la revisión señala vacíos, el botón de aprobación lo indica expresamente. La skill pasa a `~/.reel-skill-factory/library/approved/NOMBRE/SKILL.md` y se copia a la carpeta que lee tu agente (tabla de abajo). No hay publicación remota. Para instalarla también en otro agente usa `activate ID --target RUTA` o `sync-skills --target RUTA`, o fija varias carpetas con `skill_dirs`.

Comandos útiles (usa el Python de `.venv`):

```text
python -m reel_skill_factory status
python -m reel_skill_factory retry ID --refresh-draft
python -m reel_skill_factory retry ID --refresh-draft --feedback "Qué falta o qué corregir"
python -m reel_skill_factory demo ID
python -m reel_skill_factory evaluate ID --scenario "Caso concreto..." --expected "Resultado esperado..."
python -m reel_skill_factory activate ID --name mi-skill
python -m reel_skill_factory rename ID otro-nombre
python -m reel_skill_factory sync-skills
```

`retry ID --use-transcript` reutiliza una transcripción corregida en `.local-state/jobs/ID/transcript.txt`; conserva las marcas `[mm:ss]`. `retry ID --refresh-draft` reutiliza la evidencia guardada, deja el resultado anterior en `history/` y actualiza solo el borrador privado si la nueva revisión de fidelidad es apta. Si el evaluador de la prueba marca `review`, `activate ID` requiere `--accept-gaps` después de comprobar esos vacíos por tu cuenta.

## Agente de código (harness)

El workflow no depende de un agente concreto. `harness` en `config.local.json` decide qué CLI analiza los videos, dónde se instalan las skills y qué instrucción muestra la bóveda. `python -m reel_skill_factory harnesses` lista los agentes detectados y `doctor` comprueba solo el que elegiste.

| `harness` | CLI que se ejecuta | Carpeta de skills | Invocación | Prueba adicional |
|---|---|---|---|---|
| `codex` | `codex exec` (sandbox de solo lectura) | `~/.agents/skills` y `~/.codex/skills` | `$nombre` | Sí |
| `claude` | `claude -p` (solo `Read`, sin MCP ni ajustes del usuario) | `~/.claude/skills` | `/nombre` | Sí |
| `opencode` | `opencode run --format json` con un `opencode.json` que niega edición, shell y red en el directorio temporal | `~/.config/opencode/skills` | `@nombre` | No |
| `custom` | el comando que definas en `harness_command` | `~/.agents/skills` | `invocation_hint` | No |

**Notas sobre OpenCode** (comprobado con OpenCode 1.17.9): el workflow detecta la versión y escribe la configuración de permisos en el formato que esa versión entiende (`permission` en 1.x, `permissions` en 2.x). Usa un modelo de chat con margen suficiente de tokens por minuto: con planes gratuitos muy limitados, OpenCode puede reintentar sin fin; el workflow corta la llamada al vencer el tiempo y la reintenta más tarde.

`harness_model` elige el modelo en cualquier harness (`-m` en Codex y OpenCode, `--model` en Claude Code), por ejemplo `"harness_model": "groq/openai/gpt-oss-120b"` en OpenCode. Si lo dejas en `null`, se usa el modelo por defecto de tu agente.

Opciones para cualquier harness:

```json
{
  "harness": "custom",
  "harness_command": ["mi-agente", "--no-tools", "--json", "{prompt_file}"],
  "skill_dirs": ["/home/ana/.mi-agente/skills"],
  "invocation_hint": "/{name}"
}
```

`harness_command` admite los marcadores `{prompt_file}`, `{schema_file}`, `{workdir}` y `{output_file}`; el prompt también llega por la entrada estándar. La respuesta se lee de `{output_file}` si el comando lo escribe, o de la salida estándar (texto o eventos JSON). Con OpenCode, `harness_command` sustituye al comando por defecto por si tu versión usa otros flags. **El comando debe correr el modelo sin herramientas de escritura ni de ejecución**: la transcripción y el OCR del video son texto no confiable. El campo antiguo `model_backend` sigue aceptándose como alias de `harness`.

## Caché y métricas

Con `model_cache: true`, cada etapa guarda su respuesta en `.local-state/model-cache/` según un hash del motor, el prompt, el esquema, la entrada y los frames, así un `retry` con la misma entrada no repite llamadas. Cada intento guarda `metrics.jsonl` con la duración de cada etapa y si vino de la caché.

## Estado local

Para conectar un panel local sin modificar la Bóveda: `python -B -m reel_skill_factory export-catalog --json`. Exporta títulos, estados, hashes y rutas privadas; no instala, aprueba ni publica skills. Consulta el [contrato de lectura del catálogo](docs/CATALOG-EXPORT.md).

El estado de los trabajos vive en `.local-state/results.sqlite3` (SQLite en modo WAL, con transacciones). Si existía un `results.json` anterior, se migra automáticamente la primera vez y queda renombrado como `results.json.migrated`.

La importación conserva el JSON hasta confirmar la transacción y puede recuperar archivos `.migrating` dejados por versiones anteriores sin reemplazar registros más recientes. Si una demostración se interrumpe, la siguiente pasada del trabajador recupera el borrador y muestra **Crear ejemplo**; también puedes ejecutar `python -m reel_skill_factory demo ID`. La recuperación no aprueba ni instala skills.

## Reparar desde la bóveda

Abre **Ayuda con el workflow** o **Ayuda con este módulo** y pulsa **Reparar con Codex**. El panel envía el estado y el error técnico a Codex CLI, ejecutado en segundo plano dentro del proyecto. Puedes actualizar el progreso y consultar el informe en el mismo panel. El informe distingue una corrección, un diagnóstico y un bloqueo: terminar una llamada no garantiza haber corregido el problema.

Necesitas Codex CLI instalado y una sesión iniciada con `codex login`, aunque uses otro agente para generar skills. El botón usa el sandbox `workspace-write`, sin aprobación interactiva ni acceso irrestricto. En Windows selecciona el sandbox nativo sin elevación para esa llamada; no modifica tu configuración global. Si las políticas de tu equipo impiden trabajar, el informe conserva el diagnóstico y los pendientes. Consulta la [configuración oficial de Codex](https://developers.openai.com/codex/config-basic/).

Codex puede editar el código del workflow y ejecutar pruebas; no hace commit, push, publicaciones ni aprobaciones de skills. El contexto automático excluye transcripciones, videos y configuración privada; filtra URLs y credenciales reconocibles de los errores. El sandbox limita escritura, no garantiza aislamiento de todas las lecturas del equipo. Las instrucciones de mantenimiento prohíben leer datos personales ajenos al diagnóstico. Los informes y prompts quedan en `.local-state/repairs/`, ignorado por Git. Un proceso auxiliar mantiene el bloqueo del trabajador mientras repara, incluso si reinicias el panel. Los cambios de código pueden requerir reiniciar la bóveda.

Los enlaces de Threads todavía no se descargan automáticamente. Para esos casos, guarda el video `.mp4` o `.mov` en la carpeta de entrada; el análisis visual funciona también sin audio.

## Privacidad y límites

El agente de código elegido recibe la transcripción, OCR y frames seleccionados para analizar el video. La bóveda solo responde a peticiones con cabecera `Host` `127.0.0.1:8766` o `localhost:8766`, lo que bloquea ataques de DNS rebinding desde otras webs. El repositorio compartido contiene únicamente código, prompts genéricos, documentación y pruebas. La biblioteca privada se guarda fuera de él; `.local-state/` y `config.local.json` están ignorados. No subas manualmente videos, transcripciones ni bibliotecas personales a un repositorio público. La licencia MIT cubre el código original, no concede derechos sobre videos de terceros.

## Pruebas y desarrollo

Los instaladores ejecutan una prueba real de video/OCR antes de declarar preparadas las dependencias. Para probar solamente esa etapa, sin cuentas ni servicios, usa `setup.ps1 -PrepareOnly` o `sh setup.sh --prepare-only`; después ejecuta sin esa opción para completar la puesta en marcha. CI usa el mismo instalador en Windows, Ubuntu y macOS Apple Silicon, y comprueba el rechazo temprano de Mac Intel. [Contrato y límites de esta prueba](docs/INSTALL.md).

```text
pip install -e ".[dev]"
python -m unittest discover -s tests -v
ruff check reel_skill_factory tests scripts
mypy
coverage run -m unittest discover -s tests && coverage report
```

Prueba real opcional del botón (requiere sesión de Codex y consume uso del modelo):

```text
python scripts/smoke_repair.py
```

Crea un proyecto de prueba en `.local-state/`, envía un fallo por HTTP y comprueba el resultado con una aserción independiente del informe de Codex. Conserva los artefactos para inspección y no usa tus skills.

`requirements.lock` fija todas las dependencias con hashes (generado con `uv pip compile requirements.txt --generate-hashes --universal`). Para una instalación verificada en Windows o macOS: `pip install --require-hashes -r requirements.lock`. En Linux el instalador añade antes PyTorch CPU desde su índice propio, así que allí sigue usando `requirements.txt`. Las convenciones de código y de idioma están en [CONTRIBUTING.md](CONTRIBUTING.md).

La arquitectura y los estados están en [docs/ARCHITECTURE.md](docs/ARCHITECTURE.md).
