# Del video a tu primera skill

Este programa convierte lo que enseña un video en un **borrador de instrucciones para tu agente de código**. Después puedes ver un ejemplo, pedir cambios y decidir si lo instalas. Tus videos y skills quedan en tu computador; no se publican en este repositorio.

## 1. Antes de empezar

- Un computador Windows de 64 bits, macOS **con Apple Silicon (M1 o posterior)** o Linux, con internet y al menos 3 GB libres. La descarga puede ocupar varios GB; 8 GB de RAM o más es una recomendación práctica para transcribir con comodidad. Mac Intel no es compatible con las dependencias actuales.
- Tu propia cuenta y cuota de un agente de código. **Codex es el recorrido con más pruebas reales de este proyecto.** Claude Code y OpenCode tienen adaptadores, pero debes instalarlos e iniciar sesión antes.
- Una carpeta local para recibir videos. Si quieres enviarlos desde el teléfono, configura Google Drive para escritorio y espera a que la carpeta se sincronice.
- En Windows se necesita WinGet; si falta, instala «App Installer» desde Microsoft Store. En macOS se necesita Homebrew. En Linux la instalación puede solicitar `sudo` y la sincronización de Drive se configura por separado.

El análisis envía texto e imágenes del video al agente elegido y consume su cuota. Whisper transcribe localmente. Para ejemplos de movimiento, ten Edge o Chrome/Chromium instalado.

## 2. Descargar y preparar

Descarga el ZIP de la [última versión](https://github.com/ETfromthemoon/video-to-skill-engine/releases/latest) y **extráelo** en una carpeta permanente, fuera de Drive. En Windows utiliza una ruta corta, por ejemplo `C:\VideoToSkill`. No abras el programa dentro del ZIP.

**Windows:** abre la carpeta extraída, haz clic derecho → «Abrir en Terminal» y pega:

```powershell
powershell -NoProfile -ExecutionPolicy Bypass -File .\setup.ps1
```

La excepción de ejecución afecta solamente ese proceso, no cambia la política general del equipo. Si una política de empresa impide ejecutarlo, consulta al administrador.

**macOS o Linux:** abre Terminal en la carpeta extraída y ejecuta:

```sh
sh setup.sh
```

El asistente prepara Python, las herramientas de video, la transcripción y el análisis visual. También ejecuta una prueba real con un video sintético. La primera ejecución tarda por las descargas: espera a que termine, sin cerrar la terminal.

Cuando pregunte por tu agente, elige el que utilizas. Si eliges Codex, puede instalarlo y pedirte iniciar sesión. Cuando pregunte por la carpeta de entrada, pega la **ruta que aparece en el Explorador o Finder**, no el enlace web de Drive. Puedes usar una carpeta local y configurar la sincronización después.

Al terminar debe indicar que la instalación finalizó, sin líneas `FALTA`. Las líneas `REVISAR` pueden ser recordatorios: lee su explicación.

## 3. Hacer la primera prueba

1. Guarda en la carpeta de entrada un `.mp4` corto, propio o autorizado. Para una primera prueba, usa una enseñanza sencilla y concreta. También puedes crear nuestro video de ejemplo con las instrucciones de [instalación](docs/INSTALL.md#video-de-ejemplo-sin-datos-personales).
2. Abre **Bóveda de Skills** desde el escritorio de Windows. En cualquier sistema puedes abrir `http://127.0.0.1:8766/` en el navegador.
3. Espera el procesamiento y pulsa **Actualizar progreso**. En Windows la carpeta se revisa cada cinco minutos; después el análisis puede tardar varios minutos adicionales.
4. Abre la tarjeta. Compara **El video enseña**, las instrucciones y el ejemplo. Una muestra con vacíos necesita revisión; no demuestra que funcione en cualquier proyecto.
5. Si falta algo, usa **Pedir un cambio**. Si estás conforme, escribe un nombre reconocible y pulsa **Aprobar e instalar**. La tarjeta muestra cómo invocarla en tu agente; empieza una conversación nueva para probarla.

Tus borradores y aprobaciones se guardan en `~/.reel-skill-factory/library`. No necesitas cuenta de GitHub. El nombre descriptivo que recibe el video en la carpeta lo genera el análisis.

## 4. Enviar desde el teléfono

Desde iPhone o Android, sube el **archivo de video** a tu carpeta de Drive y espera a que llegue al computador. Para un Reel, YouTube o TikTok público también puedes guardar un `.txt` con un único enlace. **Compartir un enlace directamente desde Instagram a Drive no garantiza crear ese archivo:** depende de las acciones disponibles en tu teléfono. Para Threads, utiliza el archivo de video.

El computador debe estar encendido y con la sesión iniciada. El instalador configura ejecución en segundo plano en Windows y la intenta en macOS/Linux. Si muestra que no pudo activar el inicio automático, sigue los [pasos manuales](docs/INSTALL.md#si-el-inicio-automático-no-está-disponible).

## Si algo falla

Abre **Ayuda con este módulo → Reparar con Codex** o **Ayuda con el workflow**. Necesita Codex instalado y con sesión iniciada, incluso si generas skills con otro agente. Deja un informe de corrección, diagnóstico o bloqueo; no publica ni aprueba skills.

Si el panel no abre, vuelve a ejecutar el instalador o consulta [problemas frecuentes](docs/INSTALL.md#problemas-frecuentes). No borres la biblioteca para reinstalar. Si el informe de reparación requiere reiniciar el motor y tienes el inicio automático instalado, guarda tu trabajo y reinicia el computador; cerrar la pestaña no reinicia el proceso.

## Si prefieres que tu agente te ayude a instalar

Copia este mensaje en Codex o Claude Code, con la carpeta del repositorio abierta:

> Instala este workflow siguiendo EMPIEZA-AQUI.md y docs/INSTALL.md. Comprueba mi sistema y conserva cualquier configuración previa. Prepara las dependencias, ayúdame a conectar mi propia cuenta y elegir una carpeta local de entrada. Usa un video de ejemplo para comprobar el recorrido hasta un borrador visible en la Bóveda. No apruebes ni instales skills sin que yo revise el ejemplo, ni publiques datos o archivos personales. Informa qué pasó, qué falta y cómo abrir el panel.
