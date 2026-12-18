# Cambios

## Sin publicar

- `action test` devuelve en JSON la prueba de la Bóveda, con control opcional de revisión y validación visual. El catálogo v3 incorpora las citas por lección, las brechas y el resultado histórico por versión aprobada.

- La demo automática distingue entrada y salida, coteja citas literales por lección del vídeo y muestra los veredictos en la Bóveda. Los vacíos de cobertura o evidencia requieren revisión.

- Las correcciones conservan el slug del miembro aprobado del plugin. Si falta, se usa el nombre de activación y luego el slug del borrador. Así el plugin mantiene el miembro aunque el modelo sugiera otro nombre.

## Sin publicar — espera de Drive

- `action import-revision` incorpora revisiones externas con control de SHA-256, historial y propuesta de plugin pendiente de aprobación, sin regenerar la skill.

- `action correct --json` permite al panel editorial corregir borradores y consultar su SHA-256 con la opción `--no-wait`.

- Perfil de marca opcional para redactar, corregir y limpiar borradores, con diagnóstico en `doctor`.

- `export-catalog --schema-version 3` añade taxonomía, aprobaciones y miembros de plugins e historial de revisiones en modo de solo lectura.

- `once` espera sin error cuando falta la carpeta de Drive, conserva el inicio de la espera y falla si supera dos horas. Al reaparecer la carpeta, limpia el registro y continúa el procesamiento.

## Sin publicar — coherencia de dependencias

- Prueba de coherencia entre los pines directos de `requirements.txt` y `requirements.lock`, con normalización de nombres y extras. Se ignoran los metadatos locales `*.egg-info/`.

## Sin publicar — servidor único de la Bóveda

- Puerto exclusivo en Windows y endpoint `/health` con validación de Host. La tarea programada comprueba la salud HTTP y registra el PID que responde para evitar servidores duplicados.

## Sin publicar — instalación de marketplaces

- Marketplace nativo Codex `sergio-local` bajo HOME, separado del formato Claude `crececonia`; preservación de entradas ajenas y configuración.
- CLI `plugins install` con tres rutas obligatorias, bloqueo del trabajador y salida JSON.
- Adopción de instalaciones manuales idénticas, conservando protección de ediciones, respaldos y reintentos.

## Sin publicar — fusión conservadora

- Umbral de fusión 0.85 y compatibilidad obligatoria con la semilla, sin encadenamiento por otros miembros; selección por mayor puntuación con la semilla también en correcciones.
- `classify --all` clasifica una vez por `item_id`, prioriza el borrador y evita duplicados en el contexto.

## Sin publicar — A2: plugins de marca

- Un plugin privado por categoría, salvo `bandeja`, con manifiestos Claude/Codex, lock, índice orquestador y una propuesta acumulativa revisable.
- Fusiones con fuentes por sección y retiradas justificadas; versiones semánticas, aprobación por SHA-256 e historial recuperable. Mover, rechazar fusiones y descartar conservan el control humano.
- Contexto de skills clasificadas compartido por CLI y trabajador; un fallo al proponer no pierde el borrador. Bóveda con tarjetas Plugins y acciones protegidas; catálogo v2 incluye plugins, v1 conserva su contrato.
- Instalador programático con destinos obligatorios, protección de ediciones locales y respaldos. Sin registro automático en marketplaces del sistema.

## Sin publicar — A1: clasificación automática

- Taxonomía cerrada de cuatro áreas y bandeja, clasificación por revisión y categoría manual protegida.
- Clasificación tolerante a fallos al crear borradores; comandos `classify` y `set-category`, tarjeta de la Bóveda y exportación opcional del catálogo v2.

## Sin publicar — Fase 0: ordenar la Bóveda

- Versiones de skills aprobadas: mejorar una skill instalada crea `vN+1`, guarda la anterior en `library/history/ID/vN/` y no sobrescribe un `SKILL.md` editado a mano sin `--overwrite-local` o la casilla de la bóveda.
- Estados de ciclo de vida `review`, `active`, `uninstalled`, `discarded` y `archived`, con indicador `active` en columnas SQLite (migración automática de bases existentes). Nuevos comandos `discard`, `archive`, `restore`, `uninstall [--force]` y `reinstall`, y botones equivalentes en la bóveda.
- `task_intent`: la línea siguiente al enlace en un `.txt`, el campo de corrección de la bóveda o `retry --intent` llegan al prompt de generación.
- Bóveda ordenada por fecha, contador de pendientes, contenido real del `SKILL.md` instalado e invocación según el harness configurado.

## 0.2.1 — 2026-12-03

- Instaladores con modo de preparación sin cuentas ni servicios y prueba real de medios/OCR antes de completar la instalación. CI ejecuta este mismo recorrido en Windows, Ubuntu y macOS Apple Silicon; Mac Intel se rechaza antes de instalar por dependencias incompatibles.
- Guías unificadas para primera instalación, cuentas propias, entrada desde el teléfono, inicio automático y solución de errores; prompt para pedir ayuda a un agente.
- Video sintético reproducible para probar el análisis visual sin datos personales.
- Exportador JSON de solo lectura para integraciones locales: estados, rutas privadas, SHA256 y evidencias; sin aprobar ni publicar skills.

## 0.2.0 — 2026-12-03

- Bóveda con «Reparar con Codex»: contexto técnico, proceso en segundo plano, informe local y distinción entre corrección, diagnóstico y bloqueo.
- Migración SQLite recuperable ante interrupciones, con importación transaccional y sin sobrescribir registros más recientes.
- Recuperación de demostraciones interrumpidas desde panel y CLI. Los análisis pendientes también pueden corregirse antes de tener una skill.
- Corrección del conteo de listas: enseñanzas adicionales y recursos prometidos fuera del video no se confunden con elementos faltantes. La revisión sigue contrastando omisiones con audio y frames.
- Errores de archivos de entrada visibles en el panel. Los enlaces de Threads explican la alternativa de subir el video.
- Integración del trabajo previo: agentes Codex/Claude Code/OpenCode/custom, caché, reintentos, tareas de inicio multiplataforma y correcciones del instalador Windows.
- Motor, documentación y pruebas compartibles; biblioteca, videos, configuración e informes permanecen privados.
