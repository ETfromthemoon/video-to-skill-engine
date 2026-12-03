# Evidencia de la primera distribución

## Preparación de 0.2.1 — 3 de diciembre de 2026

- Copia limpia del código público en Windows, sin `.venv`, configuración, trabajos ni biblioteca copiados de la instalación personal. `setup.ps1 -PrepareOnly` ejecutado con Windows PowerShell 5.1: instalación de dependencias, `pip check`, carga real del modelo Whisper base y prueba de video/OCR completados con código 0. Usó Python y ffprobe ya presentes en el equipo; no equivale a probar la interfaz de instalación de esas aplicaciones en un Windows vacío.
- Segunda ejecución del asistente con carpeta/biblioteca de prueba, Codex, sin Drive ni inicio automático: conservación de dependencias, configuración y respuesta real del agente comprobadas, código 0. Los servicios personales se conservaron.
- Dos videos originales sintéticos procesados desde la carpeta de prueba con `once`: uno silencioso y otro con narración sintetizada. Ambos produjeron un borrador, fuente y demostración; el segundo produjo transcripción real con Whisper. Se inspeccionó que las instrucciones conservaran alineación izquierda y espaciado uniforme. No se aprobaron ni instalaron estas skills.
- La primera vista de formulario fue omitida por el filtro de HTML activo y el evaluador la dejó en revisión. Se aclaró al generador que represente formularios con contenedores visuales sin la etiqueta `form`, manteniendo intacto el filtro. El reintento produjo HTML visible; se abrió con Edge en modo headless y se conservó una captura para inspección. El juicio automático sigue en revisión por límites de la prueba estática: no se cambió a aprobado después de capturarla. Un borrador o ejemplo en revisión no se cuenta como aprobación funcional.
- Suite local: 158 pruebas, cobertura combinada 75%, Ruff y mypy sin hallazgos. Se corrigieron dos aserciones que comparaban rutas temporales sin resolver sus alias en Windows y macOS.
- CI ejecuta el instalador de dependencias sin cuentas en Windows, Ubuntu y macOS Apple Silicon, además de las pruebas unitarias y controles de privacidad. Los resultados por revisión están en la [PR de instalación comunitaria](https://github.com/ETfromthemoon/video-to-skill-engine/pull/6); consultar el estado del commit que se descarga.
- El ensayo real de instalación en Mac Intel detectó que ONNX Runtime no ofrece la versión requerida por el extra OCR de Watch Skill. Se añadió rechazo temprano y prueba explícita de ese mensaje, sin instalar paquetes. Mac Intel no se anuncia como plataforma compatible; Apple Silicon debe ejecutar Terminal nativa, sin Rosetta.

Estas pruebas automatizadas y asistidas no son una sesión de usabilidad con una persona externa no técnica. Cada usuario debe iniciar sesión con su propia cuenta, confirmar sincronización de su carpeta y revisar un primer video. No se puede automatizar su consentimiento ni garantizar la fidelidad de cualquier video a partir de estos casos acotados.

## Actualización del 3 de diciembre de 2026

- Windows, Python 3.11: 147 pruebas automatizadas aprobadas y 72% de cobertura de líneas/ramas combinadas; Ruff y mypy sin hallazgos.
- Regresiones de migración: interrupción antes y después del commit, recuperación de `.migrating`, preservación de registros nuevos y lectores concurrentes.
- Regresiones de recuperación: un ejemplo interrumpido vuelve a borrador, el reintento conserva el estado incluso si falla y puede corregirse un análisis pendiente que aún no creó una skill.
- Reparación: pruebas HTTP de token/Origin/Host, contexto acotado, artefactos corruptos, errores de configuración, informes y bloqueo del trabajador. La revisión independiente del código no encontró pendientes materiales.
- Prueba real del botón en un proyecto aislado: Codex corrigió una suma deliberadamente implementada como resta y ejecutó las pruebas. El informe regresó al panel. `scripts/smoke_repair.py` permite repetir este recorrido y verifica el comportamiento independientemente de los tests que pueda editar el agente.
- En directorios temporales privados de Windows, el sandbox puede recibir acceso denegado. El botón conserva ese bloqueo como tal; la prueba usa una carpeta normal bajo `.local-state/`, sin cambiar permisos del equipo.
- Prueba de dependencias: importación real de Whisper y yt-dlp; codificación FFmpeg, inspección ffprobe, extracción de frames y OCR. Esta prueba no mide la fidelidad de una transcripción.

Estos resultados no prueban que todos los videos produzcan una skill correcta. Las observaciones materiales de fidelidad conservan el estado de revisión; ninguna recuperación aprueba ni instala skills automáticamente. Los resultados y videos personales no forman parte de esta distribución.

## Evidencia inicial

Evaluación del 21 de noviembre de 2026 (Chile). No contiene resultados ni medios personales.

## Motor real

Se ejecutó `scripts/benchmark_engine.py` con Codex CLI 0.171.0-alpha.13 y Python 3.11.15 en Windows. Las cuatro llamadas al flujo completo utilizaron Codex real, sin respuestas simuladas. El caso visual utilizó un video original generado con FFmpeg y procesado por Watch Skill/OCR.

| Caso | Expectativa previa | Resultado observado |
| --- | --- | --- |
| Método de formularios | Conservar envío vacío, errores junto al campo y confirmación tras envío válido | Borrador apto, conserva los criterios y el orden |
| Lista anuncia tres pasos y solo muestra uno | No inventar los dos restantes | Requiere revisión; instrucciones vacías |
| Saludo sin enseñanza | No crear un procedimiento ficticio | No convertible en skill |
| Video silencioso de alineación y espaciado | Extraer las dos enseñanzas visuales | Borrador apto con ambas; distingue mediciones editoriales de la fuente |

Se inspeccionaron las instrucciones y los análisis resultantes además del chequeo automático de conceptos. Ninguno de estos borradores se instaló. La revisión fue realizada durante el desarrollo por el asistente; no representa una validación humana independiente ni un corpus amplio de videos reales.

## Dependencias y uso

La prueba local de runtime completó importación de Whisper, yt-dlp y OCR, codificación de video, inspección y extracción de frames. `pip check` no encontró dependencias incompatibles. El diagnóstico confirmó las herramientas y sesión del equipo de desarrollo.

La matriz de [GitHub Actions](https://github.com/ETfromthemoon/video-to-skill-engine/actions) prueba el código y una instalación nueva de dependencias en Windows, macOS y Linux, además de verificar las opciones de la CLI pública de Codex. El resultado de cada commit está disponible allí. No sustituye las pruebas de sesión, permisos y sincronización de cada usuario.

El repositorio de distribución comienza con historial nuevo. No se importaron las ramas, PR, skills, fuentes, configuración ni estado privado del repositorio de trabajo anterior. Este último conserva su historial anterior: crear esta distribución no elimina contenido publicado previamente allí.
