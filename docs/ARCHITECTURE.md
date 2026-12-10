# Arquitectura del workflow

## Plugins de marca

`classify.classified_index` reúne `item_id`, `slug` y título por categoría desde borradores y aprobadas, con prioridad del borrador. Omite clasificaciones de modelo obsoletas y elementos descartados/archivados; lee el estado sin migrarlo. El trabajador y `classify --all` entregan ese contexto al clasificador para detectar solapes. Después de clasificar, el trabajador propone el plugin de esa categoría; un fallo queda en `plugin_error` del registro sin invalidar el borrador.

`plugins.py` ensambla exclusivamente dentro de `library/plugins/`. Hay un plugin por categoría de la taxonomía salvo `bandeja`. Su árbol contiene `.claude-plugin/plugin.json`, `.codex-plugin/plugin.json` (misma versión), `plugin.lock.json`, `CHANGELOG.md`, `skills/<plugin>/SKILL.md` como índice y `skills/<slug>/SKILL.md` por miembro. `proposal/` contiene el mismo árbol más `proposal.json`. Recalcular acumula los vídeos elegibles en una sola propuesta y sólo reemplaza la anterior al completar todas las etapas. La versión aprobada permanece intacta hasta aprobar.

Los solapes de al menos 0.85 (`MERGE_THRESHOLD`) se fusionan solo si incluyen la semilla (primer origen) del grupo y todos los solapes declarados con sus miembros alcanzan ese umbral; no se exige declarar a los demás miembros. Entre varios grupos compatibles se elige el de mayor puntuación con la semilla. La misma regla se aplica a las correcciones de miembros existentes; los grupos aprobados se conservan. La fusión se realiza mediante `merge_skills.md`; cada sección declara sus vídeos y cada retirada tiene texto y motivo. Al añadir un vídeo se conserva la síntesis aprobada como entrada existente; si cambian o desaparecen sus fuentes, se reconstruye desde los originales vigentes. La skill fusionada incorpora la trazabilidad y el lock conserva hashes de las fuentes separados del hash de la skill ensamblada. El índice recibe descripciones y `use_when`. Ambos prompts tratan los textos como datos no confiables, sin búsquedas; las pruebas usan dobles de modelo. La atribución se valida estructuralmente, pero la fidelidad semántica sigue requiriendo revisión.

La aprobación exige el hash de todo el árbol pendiente y verifica nuevamente las fuentes. Archiva la versión anterior en `history/v<versión>/`, con `plugin.lock.json` escrito al final como marcador de archivo completo: un historial completo nunca se sobrescribe y una operación interrumpida puede reintentarse. La propuesta se conserva hasta terminar la promoción y regenerar el marketplace privado; `approval.json` permite reconocer el reintento de una aprobación ya terminada. Las mutaciones de CLI y HTTP usan `worker_lock`; las acciones HTTP conservan las comprobaciones de Host, Origin y CSRF.

El marketplace generado es `library/plugins/.claude-plugin/marketplace.json`, con nombre `crececonia`. Aprobar no instala ni registra nada en el sistema. `plugin_installs.py` exige HOME de Codex, raíz de marketplace Claude y archivo TOML Codex. Codex usa `.agents/plugins/marketplace.json` en HOME con fuentes locales hacia `.codex/plugins/<id>` y nombre configurable (por defecto `sergio-local`); Claude conserva su formato `crececonia`. La CLI `plugins install` adquiere `worker_lock`. Se registran hashes y entradas en `installed-plugins.json`, incluidos registros pendientes para reintentos; las copias manuales idénticas se adoptan y los registros antiguos se conservan por ruta. Las rutas escritas deben quedar fuera de la biblioteca y sin solaparse, aunque HOME puede contener la biblioteca y una raíz Claude separada. Las pruebas usan carpetas temporales sin registrar marketplaces reales ni ejecutar agentes.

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

`classify --all` selecciona una sola copia por `item_id`, con precedencia del borrador sobre la aprobada, y mantiene una sola entrada por origen en el contexto `existing`. `--apply` actualiza únicamente la copia seleccionada; `set-category` sigue actualizando ambas copias.
