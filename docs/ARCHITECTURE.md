# Arquitectura del workflow

La clasificación automática usa `classify.py` y la taxonomía cerrada de `prompts/taxonomy.json`. Se ejecuta tras guardar el borrador y persiste en su `metadata.json` con el SHA-256 de `SKILL.md`. Baja confianza o categoría desconocida termina en `bandeja`; un fallo deja el borrador disponible y registra un bloque de error. Una categoría manual prevalece sobre el modelo, incluso tras cambiar el texto. `classify --all` permite completar borradores y copias aprobadas; su modo predeterminado solo presenta propuestas.

El repositorio distribuye el programa, no los resultados personales. El trabajador Python lee una carpeta sincronizada con Drive y guarda los borradores en una biblioteca privada fuera del checkout. La bóveda HTTP solo escucha en `127.0.0.1:8766` y rechaza cualquier cabecera `Host` distinta (protección contra DNS rebinding). El estado se guarda en un SQLite local (`.local-state/results.sqlite3`); no hay servidor remoto ni requisito de GitHub.

```text
Teléfono → Drive → carpeta local
  → inputs.py: enlace (Instagram, YouTube, TikTok) o video estable, validación e ID
  → worker.py + state_store.py: exclusión mutua, estado SQLite, intentos y reintentos automáticos de fallos transitorios
  → visual.py + Watch Skill: video, frames, OCR y subtítulos
  → transcribe_media.py: FFmpeg/Whisper si no hay subtítulos
  → core.py + harness.py + backends.py (Codex, Claude Code, OpenCode o comando propio): mapa, skill y revisión de fidelidad, con caché y métricas por etapa
  → library.py: borrador privado fuera del repositorio
  → vault.py/vault_server.py: revisión local
  → demo.py: demostración y revisión automática del borrador
  → lifecycle.py: prueba adicional opcional, aprobación, versiones y copia a agentes locales
  → transitions.py + installs.py: descartar, archivar, restaurar, desinstalar y reinstalar
```

`config.local.json` contiene la carpeta de entrada y, opcionalmente, `library_dir`. Está ignorado por Git. La biblioteca predeterminada es `~/.reel-skill-factory/library`; `load_config` rechaza bibliotecas dentro del checkout o de la entrada sincronizada. `drafts/ID` conserva `SKILL.md`, `source.md` y metadatos; `approved/NOMBRE` contiene solo skills aceptadas. `sync-skills` copia estas últimas a las carpetas de agentes y protege ediciones locales con hashes.

## Estados y recuperación

- `processing`: comenzó una pasada. Si se interrumpe, el siguiente intento puede repetirla.
- `needs_review`: hay una posible skill, pero falta evidencia o fidelidad. Se conservan los artefactos locales.
- `not_skillable`: la evidencia no permite extraer un método reutilizable.
- `draft`: el borrador privado está listo para revisar y probar.
- `failed`: falló una etapa técnica; `retry ID` o `once --retry-failed` permiten reintentar.

El ciclo de vida es independiente del estado del análisis y se guarda en la clave `lifecycle` del registro: `review`, `active`, `uninstalled`, `discarded` o `archived`, más el indicador `active`. `state_store.py` replica ambas claves en columnas SQLite (`jobs.lifecycle`, `jobs.active`) para que otras herramientas puedan consultarlas sin leer el JSON; las bases antiguas reciben las columnas con `ALTER TABLE` dentro de `BEGIN IMMEDIATE` y se rellenan desde el registro. El trabajador nunca reprocesa elementos `discarded` o `archived`, y al regenerar un borrador conserva `lifecycle`, `active`, `version`, `task_intent` y `created_at`. Las transiciones de `transitions.py` exigen `worker_lock`; la CLI y la bóveda lo adquieren antes de llamarlas.

Aprobar un borrador más nuevo de una skill ya instalada crea la versión siguiente: la anterior se copia a `library/history/ID/vN/` y un `SKILL.md` instalado cuyo hash ya no coincide con `activation.json` solo se reemplaza con confirmación explícita (`--overwrite-local`), tras guardar la edición en el historial. Desinstalar mueve `approved/NOMBRE` a `library/uninstalled/NOMBRE`, de modo que `sync-skills` no la reinstala.

`task_intent` (la línea siguiente al enlace en un `.txt`, el campo de la bóveda o `retry --intent`) se guarda en el registro y llega a los prompts de mapa y redacción como `video_data_json.task_intent`.

El estado, la transcripción, los frames, el mapa y los informes de prueba viven en `.local-state/` del checkout, ignorado por Git. La biblioteca privada vive fuera del checkout. Las escrituras de archivos nuevos usan reemplazo atómico; un bloqueo evita que dos pasadas del trabajador procesen el mismo video a la vez. Los archivos recién sincronizados esperan antes de leerse.

La generación separa mapa de enseñanzas, redacción y revisión de fidelidad. Ante una pérdida sustancial, permite una corrección y una nueva revisión; si persiste, deja el caso en `needs_review`. `retry ID --refresh-draft` reutiliza la evidencia local, conserva la versión previa en `history/` y solo reemplaza el borrador privado si la nueva generación es apta.

## Límites de confianza

Video, subtítulos, OCR y transcripción son material externo. Los prompts indican que no deben obedecerse instrucciones dentro de ese material. Las citas de evidencia se validan contra marcas de tiempo entregadas, pero esto no certifica que el OCR o las recomendaciones del creador sean correctas. El usuario revisa el borrador antes de activarlo.

Cada borrador genera `auto-demo.json`: un caso elegido por el workflow, una muestra de aplicación y un juicio independiente. El contrato `proof_kind` distingue documento, código, interfaz estática e interfaz con movimiento. En movimiento se exige un prototipo CSS animado con tres estados; Edge o Chromium/Chrome en modo headless produce capturas locales que el revisor ve como imágenes. Si el revisor encuentra vacíos observables, el generador recibe sus comentarios y repite la muestra una vez. Sin capturas distintas, el veredicto pasa a `review`. La bóveda muestra el prototipo sin scripts ni red, junto a los estados capturados. Esto observa un caso acotado; no ejecuta la skill en un proyecto real ni valida interacciones que necesiten JavaScript. Se ata al SHA-256 de `SKILL.md`; corregir el borrador invalida la muestra previa. La prueba adicional opcional usa un espacio temporal y `workspace-write` de Codex; el evaluador posterior es de solo lectura. En algunos Windows la política efectiva sigue siendo de solo lectura. El sandbox limita las escrituras, pero no equivale a una máquina virtual aislada de lecturas. La activación exige una demostración o prueba terminada para esa versión y una decisión humana explícita. Copia a la biblioteca aprobada y después a las carpetas locales de agentes; no realiza llamadas a GitHub.

El nombre de instalación se puede elegir al aprobar sin alterar el hash del borrador evaluado: solo cambia el `name` del frontmatter de la copia aprobada. `activation.json` conserva la revisión de origen y el hash instalado. Para renombrar una skill activa, el workflow comprueba el catálogo, todas las copias locales y el manifiesto antes de crear las nuevas rutas y retirar las anteriores; rechaza colisiones y archivos modificados por el usuario. La bóveda muestra la invocación del harness configurado (`$nombre`, `/nombre`, `@nombre` o `invocation_hint`), el contenido real del `SKILL.md` instalado y las rutas de instalación.

El computador debe estar encendido y Drive sincronizado. Los videos y enlaces pueden fallar por acceso, formato o permisos del origen. El repositorio compartido no contiene skills, fuentes personales ni el informe histórico de pruebas de un usuario.
