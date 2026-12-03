# Guion para mostrar Video to Skill

## Preparación de la grabación

Graba una demostración con un video propio sencillo o con `scripts/create_sample_video.py`. El ejemplo sintético enseña alineación y espaciado de formularios, sin audio. Ten un borrador ya procesado para mostrar el resultado después de un corte; no simules que el procesamiento es instantáneo. Para mostrar transcripción, utiliza un segundo video propio con voz.

Usa una biblioteca de demostración o encuadra únicamente la tarjeta del ejemplo. Oculta cuentas, correos, otras skills, rutas personales y notificaciones. No grabes credenciales ni pantallas de inicio de sesión. Para el ejemplo, puedes elegir el nombre `formularios-claros`; antes de aprobar, verifica que no exista otra skill con ese nombre. La aprobación que se muestra debe corresponder a una muestra que hayas revisado realmente.

Muestra en un rótulo los sistemas admitidos: Windows de 64 bits, Mac con Apple Silicon y Linux. Esta versión no admite Mac Intel. No presentes la instalación como universal para cualquier computador.

Enlace de la descripción: https://github.com/ETfromthemoon/video-to-skill-engine

## Versión principal: 2–3 minutos

| Momento | Qué mostrar | Narración sugerida |
| --- | --- | --- |
| 0:00–0:12 · Resultado primero | Video de ejemplo junto a su borrador en la Bóveda. | «Guardas un video porque explica una técnica que quieres aplicar. Este workflow toma esa enseñanza y prepara una skill para tu agente de código. Te muestro cómo revisarla antes de usarla.» |
| 0:12–0:28 · Qué compartes | Portada del repositorio y diagrama del README. | «Estoy compartiendo el motor completo. Una skill es un conjunto de instrucciones reutilizables que le enseña a tu agente cómo abordar una tarea. Cada persona crea las suyas en su computador y conserva su biblioteca privada.» |
| 0:28–0:48 · Instalación | Última versión → ZIP → EMPIEZA-AQUI. Corte al diagnóstico terminado. | «Descargas el proyecto, lo extraes y sigues esta guía. El asistente prepara las herramientas de video, transcripción y análisis visual. Tú conectas tu propia cuenta de agente y eliges la carpeta de entrada. La primera instalación necesita internet y tiempo para descargar dependencias.» |
| 0:48–1:05 · Entrada | Copiar el MP4 de ejemplo a una carpeta de prueba. | «Aquí añado un archivo de video. Si la carpeta está sincronizada con Drive, puedo subirlo desde el teléfono. También admite archivos de texto con enlaces compatibles; compartir un enlace desde Instagram no siempre crea ese archivo automáticamente.» |
| 1:05–1:25 · Interpretación | Primer frame del ejemplo y texto «El video enseña». Añadir rótulo «Procesamiento resumido». | «El motor combina imágenes, texto visible y transcripción cuando hay voz. Este ejemplo no tiene audio: enseña a alinear las etiquetas y mantener el espaciado. El sistema convierte esas enseñanzas en instrucciones y revisa su correspondencia con la fuente.» |
| 1:25–1:50 · Revisión | Abrir una tarjeta y su ejemplo. Mostrar la evaluación real. | «El resultado llega como borrador. Aquí veo lo que entendió, un ejemplo y los vacíos que detectó. Si no representa lo que buscaba, pido un cambio. Por ejemplo: conserva las dos reglas y añade una comprobación visual de cada una. El ejemplo es una prueba acotada, no una garantía sobre todos mis proyectos.» |
| 1:50–2:15 · Decisión | Campo del nombre y botón de aprobación; después, indicación para invocar. | «Cuando lo he revisado, le doy un nombre reconocible y apruebo su instalación. La tarjeta me indica cómo invocarlo. En Codex, abro una conversación nueva y pido: usa formularios claros para revisar este formulario.» |
| 2:15–2:35 · Cierre | Repositorio, guía y botón de ayuda. | «Si falla el programa, el panel también tiene Reparar con Codex, que necesita Codex instalado y una sesión iniciada. Puedes descargar el workflow desde el enlace y empezar con un video corto propio. Necesitas tu cuenta y cuota de agente, y revisar el borrador antes de aprobarlo.» |

Si el ejemplo muestra «Aprobar con vacíos e instalar», conserva ese texto visible y explica el vacío. No lo presentes como aprobado por todas las pruebas. Si la corrección tarda, usa un corte con «Después del procesamiento» y enseña el resultado real.

## Versión corta: unos 60 segundos

«¿Guardas tutoriales que después nunca aplicas? Estoy compartiendo un workflow que convierte lo que enseña un video en un borrador de skill para tu agente de código.

Lo instalas en tu computador, conectas tu cuenta y eliges una carpeta. Añades un video y el motor analiza las imágenes, el texto visible y el audio cuando existe.

Aquí tienes un ejemplo sin voz: enseña alineación y espaciado. El resultado aparece en esta Bóveda con instrucciones y una muestra. Yo reviso si conserva la enseñanza, pido cambios si hace falta y elijo el nombre antes de aprobarlo.

El repositorio incluye el workflow; tus skills quedan en tu biblioteca privada. Necesitas tu propia cuenta de agente y el computador encendido para procesar.

Dejé el enlace y la guía de instalación en la descripción. Empieza con un video corto y revisa el primer borrador.»

Tomas para el corto: resultado → repositorio → MP4 entrando a la carpeta → tarjeta y ejemplo → nombre y aprobación → enlace. Usa cortes durante instalación y procesamiento, con un rótulo que lo indique.

## Texto para acompañar la publicación

**Título:** De un video a una skill revisable para tu agente de código

**Descripción:** Comparto Video to Skill: un workflow local que analiza videos y genera borradores privados de skills, con una Bóveda para ver ejemplos, pedir correcciones y aprobar su instalación. Incluye preparación de dependencias y una guía paso a paso. Usa tu propia cuenta de agente; el análisis consume su cuota. Empieza con un video corto propio y revisa el resultado antes de aprobarlo. Repositorio: https://github.com/ETfromthemoon/video-to-skill-engine

**Texto de portada:** «Del video a una skill»

## Afirmaciones que la demo debe respaldar

- Di «genera borradores revisables»; no prometas que cualquier video produce una skill correcta.
- Habla de instalación guiada; no de ausencia total de cuentas, permisos o configuración.
- Describe el ejemplo como acotado; no como prueba de funcionamiento en cualquier proyecto.
- Explica que el análisis usa el agente conectado: no todo el procesamiento es offline ni gratis.
- La subida directa de archivos es el recorrido simple. Los enlaces dependen de la plataforma y del formato; Threads requiere el archivo de video.
- No presentes el material ni las skills de la biblioteca personal como parte de lo que se descarga del repositorio.
