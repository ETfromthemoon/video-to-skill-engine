# Reel Skill Factory

![Del video al borrador privado de skill](assets/workflow.png)

Workflow local para convertir videos en skills de Codex. Este repositorio comparte **el programa**, no las skills de quien lo usa. Cada persona configura su propia carpeta de entrada y conserva sus borradores y aprobaciones en una biblioteca privada fuera del checkout.

```text
Teléfono → video o enlace de Reel en Drive → carpeta sincronizada
  → Watch Skill: frames, OCR y subtítulos → Whisper si hace falta audio
  → Codex: mapa de enseñanzas → skill → control de fidelidad
  → biblioteca privada: borrador + demostración automática → corrección o aprobación → instalación local
```

Un video sin voz puede generar una skill visual. El trabajador de enlaces `.txt` acepta **Reels de Instagram, videos y Shorts de YouTube y videos de TikTok**; para otras plataformas (por ejemplo Threads), guarda el archivo de video y súbelo a la carpeta. Los videos privados o retirados pueden fallar.

## Instalar

**Primera vez:** sigue [Empieza aquí](EMPIEZA-AQUI.md). Consulta [las pruebas y sus límites](docs/QUALITY.md) antes de distribuir el workflow. La cuenta y cuota de Codex pertenecen a cada usuario.

1. Descarga el ZIP del repositorio y descomprímelo en una carpeta permanente. Instala Google Drive para escritorio si aún no lo tienes; inicia sesión y crea una carpeta para recibir videos. Espera a que la carpeta aparezca también en el computador.
2. En Windows abre PowerShell en la carpeta descomprimida y ejecuta `./setup.ps1`. El instalador prepara Python, Codex CLI, FFmpeg, ffprobe, yt-dlp, Whisper, Watch Skill y OCR; te pide la **ruta local** de la carpeta, ayuda a iniciar sesión en Codex, ejecuta el diagnóstico y activa la tarea de fondo y la bóveda. También puedes usar `./setup.ps1 -InboxDir "G:\Mi unidad\VIDEO TO SKILL"` si ya conoces la ruta. No necesitas editar JSON ni tener GitHub.
3. En macOS/Linux ejecuta `sh setup.sh` y responde la misma pregunta de la carpeta. El instalador verifica dependencias y Codex. Al terminar instala el inicio automático del trabajador y la bóveda con `launchd` (macOS) o `systemd --user` (Linux) mediante `scripts/install-autostart.sh`. Usa `--no-autostart` para omitirlo y `sh scripts/install-autostart.sh --uninstall` para retirarlo.
4. Sube un video propio desde el teléfono a la carpeta de Drive. Abre **Bóveda de Skills** en el escritorio de Windows o `http://127.0.0.1:8766/`. Pulsa «Actualizar progreso» hasta ver el borrador privado y su demostración automática.

Si PowerShell impide ejecutar scripts, consulta la [guía de instalación paso a paso](docs/INSTALL.md). El instalador requiere internet y puede pedir permisos para instalar aplicaciones. `-SkipModelDownload` o `--skip-model-download` pospone el modelo de Whisper; `-SkipDriveDesktop` o `--skip-drive-desktop` omite Drive si ya tienes otra sincronización. `-NoAutostart` omite la tarea de fondo en Windows. Puedes repetir el instalador: conserva tu configuración existente y no sustituye una carpeta distinta en silencio.

En Linux no hay cliente oficial de Drive para escritorio: usa una carpeta local o una sincronización que configures tú. La biblioteca privada predeterminada es `~/.reel-skill-factory/library`, fuera del checkout y de Drive. Si necesitas cambiarla, edita `config.local.json` después de instalar.

## Enviar videos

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

Si necesitas una prueba adicional con otro caso, usa el comando `evaluate ID --scenario "Caso concreto..." --expected "Resultado esperado..."`; su informe queda en `.local-state/jobs/ID/evaluations/`. El sandbox limita escrituras, pero no es una máquina virtual aislada de las lecturas del equipo. En este entorno Windows Codex puede iniciar en solo lectura incluso al solicitar `workspace-write`; en ese caso la prueba indica el vacío y no afirma haber validado archivos ni el navegador.

Cuando estés conforme, escribe el **nombre de la skill** junto al botón **Aprobar e instalar**. Usa minúsculas, números y guiones, por ejemplo `mejorar-interfaz`. En Codex puedes pedir `Usa $mejorar-interfaz para revisar esta pantalla`. La bóveda muestra `$nombre` en la tarjeta de la skill instalada. Si ya la aprobaste, abre **Cambiar nombre** y guarda otro nombre: el workflow actualiza la biblioteca privada y las carpetas locales gestionadas. No reemplaza un nombre ocupado ni ediciones manuales. Si la revisión señala vacíos, el botón de aprobación lo indica expresamente. La skill pasa a `~/.reel-skill-factory/library/approved/NOMBRE/SKILL.md` y se copia a `~/.codex/skills` y `~/.agents/skills`. No hay publicación remota. Para otro agente, indica su carpeta de skills con `activate ID --target RUTA` o `sync-skills --target RUTA`.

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

## Motor de modelo, caché y métricas

`model_backend` en `config.local.json` elige el motor: `codex` (predeterminado) o `claude` (Claude Code CLI en modo `-p`, con herramientas de solo lectura). `python -m reel_skill_factory doctor` comprueba el motor elegido. La prueba adicional `evaluate` sigue usando Codex porque necesita su sandbox `workspace-write`.

Con `model_cache: true`, cada etapa guarda su respuesta en `.local-state/model-cache/` según un hash del motor, el prompt, el esquema, la entrada y los frames, así un `retry` con la misma entrada no repite llamadas. Cada intento guarda `metrics.jsonl` con la duración de cada etapa y si vino de la caché.

## Estado local

El estado de los trabajos vive en `.local-state/results.sqlite3` (SQLite en modo WAL, con transacciones). Si existía un `results.json` anterior, se migra automáticamente la primera vez y queda renombrado como `results.json.migrated`.

## Privacidad y límites

El motor elegido (Codex o Claude Code) recibe la transcripción, OCR y frames seleccionados para analizar el video. La bóveda solo responde a peticiones con cabecera `Host` `127.0.0.1:8766` o `localhost:8766`, lo que bloquea ataques de DNS rebinding desde otras webs. El repositorio compartido contiene únicamente código, prompts genéricos, documentación y pruebas. La biblioteca privada se guarda fuera de él; `.local-state/` y `config.local.json` están ignorados. No subas manualmente videos, transcripciones ni bibliotecas personales a un repositorio público. La licencia MIT cubre el código original, no concede derechos sobre videos de terceros.

## Pruebas y desarrollo

```text
pip install -e ".[dev]"
python -m unittest discover -s tests -v
ruff check reel_skill_factory tests scripts
mypy
coverage run -m unittest discover -s tests && coverage report
```

`requirements.lock` fija todas las dependencias con hashes (generado con `uv pip compile requirements.txt --generate-hashes --universal`). Para una instalación verificada en Windows o macOS: `pip install --require-hashes -r requirements.lock`. En Linux el instalador añade antes PyTorch CPU desde su índice propio, así que allí sigue usando `requirements.txt`. Las convenciones de código y de idioma están en [CONTRIBUTING.md](CONTRIBUTING.md).

La arquitectura y los estados están en [docs/ARCHITECTURE.md](docs/ARCHITECTURE.md).
