# Instalación y diagnóstico

Para la primera instalación sigue [Empieza aquí](../EMPIEZA-AQUI.md). Esta página amplía opciones y soluciones. El programa y la carpeta de entrada deben ser carpetas distintas; la biblioteca privada también queda fuera del repositorio y de la entrada.

**Sistemas admitidos:** Windows de 64 bits, macOS con Apple Silicon y Linux con Python 3.11/3.12 compatible. En Mac Intel falta una versión compatible de ONNX Runtime requerida por Watch Skill; el instalador se detiene antes de descargar dependencias. Si tienes Apple Silicon, abre Terminal de forma nativa, sin Rosetta. La matriz Linux valida Ubuntu; otras distribuciones pueden requerir preparar Python con su gestor de paquetes.

## Qué se prepara y qué configura cada persona

| Elemento | Preparación |
| --- | --- |
| Python 3.11/3.12 y entorno `.venv` | El instalador busca una versión compatible o intenta instalarla. |
| Whisper, yt-dlp, FFmpeg/ffprobe, Watch Skill y OCR | Se instalan en el entorno del workflow y se comprueban con un video sintético. El modelo Whisper se descarga salvo que se omita expresamente. |
| Codex | Se intenta instalar si se elige; cada persona inicia sesión con su cuenta. |
| Claude Code / OpenCode | Instalar e iniciar sesión antes de ejecutar el asistente. Los adaptadores no tienen la misma evidencia de uso real que Codex. |
| Drive | Instalación opcional en Windows/macOS. El usuario inicia sesión, crea su carpeta y confirma sincronización. Linux requiere sincronización propia o carpeta local. |
| Navegador para ejemplos animados | Edge o Chrome/Chromium. Si falta, la demostración queda pendiente de evidencia visual. |
| Bóveda e inicio automático | Tarea de usuario en Windows; launchd en macOS; systemd de usuario en Linux. Si no puede configurarse, se indican comandos manuales. |

Se requieren internet, espacio disponible y permisos para instalar herramientas. El análisis utiliza la cuota del agente. No hay cuentas, credenciales ni skills del autor incluidas. El código funciona localmente; la Bóveda es una interfaz web local que necesita su proceso de fondo.

## Opciones de instalación

En Windows, desde la carpeta extraída:

```powershell
powershell -NoProfile -ExecutionPolicy Bypass -File .\setup.ps1
```

En macOS/Linux:

```sh
sh setup.sh
```

| Objetivo | Windows | macOS/Linux |
| --- | --- | --- |
| Elegir agente | `-Harness codex` | `--harness codex` |
| Indicar carpeta de entrada | `-InboxDir "C:\Videos"` | `--inbox "/ruta/videos"` |
| Omitir instalación de Drive | `-SkipDriveDesktop` | `--skip-drive-desktop` |
| Omitir inicio automático | `-NoAutostart` | `--no-autostart` |
| Posponer descarga del modelo | `-SkipModelDownload` | `--skip-model-download` |
| Preparar y probar dependencias sin configurar cuentas, entrada o servicios | `-PrepareOnly` | `--prepare-only` |

`PrepareOnly` termina después de la prueba de medios/OCR. **No deja activo el workflow**: vuelve a ejecutar sin esa opción para configurar el agente, la carpeta y el inicio automático. Puede instalar Python o FFmpeg si faltan. Los procesos de CI usan este mismo recorrido, sin cuentas personales. El modelo omitido se descargará cuando sea necesario.

El instalador puede repetirse. Conserva la configuración y avisa si intentas cambiar la entrada existente. No muevas el checkout después de configurar el inicio automático. En macOS necesitas Homebrew previamente; en Linux la disponibilidad de Python 3.11/3.12 depende de tu distribución. Puedes seleccionar un Python compatible mediante `PYTHON=/ruta/python sh setup.sh`.

## Video de ejemplo sin datos personales

Desde el checkout, después de preparar las dependencias:

```powershell
.\.venv\Scripts\python.exe scripts/create_sample_video.py
```

En macOS/Linux usa `.venv/bin/python scripts/create_sample_video.py`. El comando crea `.local-state/sample-video.mp4`: un video sintético, sin audio, sobre alineación y espaciado de un formulario. Cópialo a tu carpeta de entrada y abre la Bóveda. No lo aprueba ni instala automáticamente. Sirve para comprobar el recorrido visual; para comprobar transcripción, añade después un video propio con voz.

## Si el inicio automático no está disponible

En macOS/Linux abre dos terminales en el checkout y mantén estos comandos activos:

```sh
.venv/bin/python -m reel_skill_factory watch
.venv/bin/python -m reel_skill_factory vault --serve
```

En Windows utiliza `.\.venv\Scripts\python.exe` en lugar de `.venv/bin/python`. Esta alternativa es manual; para trabajar sin terminales, repite el instalador y resuelve el error de inicio automático. No inicies otra Bóveda si ya responde en `http://127.0.0.1:8766/`.

El inicio automático depende de la sesión del usuario. El equipo apagado o suspendido no procesa videos. En macOS/Linux, `sh scripts/install-autostart.sh --uninstall` retira los servicios creados por este workflow.

## Problemas frecuentes

| Lo que ves | Qué hacer |
| --- | --- |
| No hay WinGet / Homebrew | Instala el requisito indicado por el asistente y repite. |
| PowerShell bloqueado por una política de empresa | Consulta al administrador. No cambies la política global para instalar. |
| Ruta demasiado larga en Windows | Extrae el programa en una ruta corta, como `C:\VideoToSkill`. |
| El instalador se detuvo o perdió conexión | Conserva el mensaje y ejecútalo de nuevo; no borres la biblioteca. |
| Falta sesión o cuota del agente | Inicia sesión con tu cuenta y comprueba tu plan/proveedor. El workflow no aporta una suscripción. |
| Drive no muestra el video | Comprueba la cuenta, la ruta local y que el archivo esté descargado en el computador. |
| Un enlace no se puede descargar | Puede ser privado, retirado o bloqueado. Usa un archivo de video permitido; para Threads es el recorrido admitido. |
| Preparando ejemplo no avanza | Usa «Crear ejemplo»/«Reintentar ejemplo»; un fallo conserva el borrador. |
| Bóveda no abre | Verifica el inicio automático y los logs; vuelve a ejecutar el instalador. |
| Ejemplo con vacíos | Revisa la evidencia y pide una corrección. No es una aprobación automática. |

Diagnóstico: `python -m reel_skill_factory doctor` usando el Python de `.venv`. Las líneas `FALTA` bloquean la puesta en marcha; `REVISAR` explica avisos o limitaciones. Logs Windows: `.local-state/task.log`; macOS: `.local-state/logs/`; Linux: registros de los servicios de usuario `reel-skill-worker` y `reel-skill-vault`.

Después de aprobar, abre una conversación nueva y usa el nombre mostrado en la tarjeta. Las skills personales quedan en `~/.reel-skill-factory/library`, nunca en el repositorio público. `Reparar con Codex` sirve para fallos del programa; «Pedir un cambio» sirve para corregir lo que enseña un borrador.
