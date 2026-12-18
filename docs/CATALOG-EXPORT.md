# Catálogo privado para integraciones locales

## Versión 3

`export-catalog --schema-version 3 --json` conserva los campos de la versión 2 y añade `taxonomy` con `id`, `label` y `description` en el orden de `prompts/taxonomy.json`. Incluye `bandeja`, que sigue fuera de `plugins`.

Cada plugin añade `label`, `approval` y `approved_members`. Sin recibo, `approval` es `null`. Con recibo incluye `version`, `lock_sha256`, `document_sha256` y `lock_verified`, que compara el SHA-256 del JSON canónico del lock con el del recibo. Cada miembro del lock aporta `slug`, `item_id`, `sha256`, `source_item_ids` ordenados y `merge_item_ids`. Sin lock la lista queda vacía.

Cada entrada añade `revisions`, ordenada por versión numérica, con `version` y el `sha256` de los bytes de `history/<id>/vN/SKILL.md`. Sin historial devuelve `[]`. Los archivos auxiliares ilegibles generan `warnings` en la entrada, el plugin o la raíz según corresponda.

## Plugins en versión 2

La raíz de `export-catalog --schema-version 2 --json` incluye además `plugins`. Hay una entrada por categoría de la taxonomía excepto `bandeja`:

```json
{
  "id": "crececonia-diseno",
  "version": "1.1.0",
  "members": ["VIDEO_A", "VIDEO_B"],
  "pending_proposal": true
}
```

`version` es la versión aprobada o `null` si aún no existe; `members` son los IDs de todos los vídeos que contribuyen a los miembros aprobados (incluidos los fusionados), ordenados y sin duplicados. Antes de aprobar, esa lista está vacía. `pending_proposal` indica que hay una propuesta pendiente, no que esté aprobada o instalada. La lectura no genera índices ni llama modelos. La versión 1 no incorpora esta clave y mantiene su salida anterior.

`export-catalog --schema-version 2 --json` añade `classification` a cada entrada y cambia `schema_version` a `2`. El valor es el bloque de `metadata.json` del borrador o, si falta, de la copia aprobada; es `null` cuando ninguno está disponible. Incluye `category`, `confidence`, `use_when`, `techniques`, `overlaps`, `revision_sha256`, `classified_at` y `source`; un fallo puede usar `{status: "error", error_type, revision_sha256}`. El consumidor debe comparar el hash con `revision_sha256` del borrador o `approval.revision_sha256` de la copia aprobada para detectar una clasificación anterior. Sin esta opción, la versión 1 conserva exactamente su salida anterior.

Desde el checkout instalado (con su Python del entorno virtual):

```powershell
.\.venv\Scripts\python.exe -B -m reel_skill_factory export-catalog --json
```

En macOS/Linux: `.venv/bin/python -B -m reel_skill_factory export-catalog --json`.
Para otra configuración, colocar `--config /ruta/config.local.json` **antes** de `export-catalog`.
El consumidor debe ejecutar con el checkout como directorio de trabajo, capturar stdout como JSON y comprobar el código de salida. En Windows, usar `windowsHide:true` en Node o `CREATE_NO_WINDOW` en Python. `-B` evita crear cachés bytecode.

El comando no requiere Drive montado, sesión de agente ni servidor de la Bóveda. No llama modelos, migra SQLite, modifica originales, instala, aprueba ni publica. Lee SQLite con `mode=ro` y `query_only`; si no existe, lee el JSON legado sin migrarlo. Si la migración está pendiente, combina el legado solo en memoria, dando prioridad a los registros de SQLite; si ya se confirmó, ignora el legado. SQLite puede gestionar sus archivos auxiliares WAL/SHM como parte de una lectura; no se modifica el estado lógico de los trabajos. Una base dañada produce error por stderr y código distinto de cero, nunca un catálogo vacío aparentemente correcto.

## Contrato versión 1

stdout contiene un objeto `{ "schema_version": 1, "entries": [...] }`. Orden estable por `source_id`, sin fecha volátil. Cada entrada incluye:

| Campo | Significado |
| --- | --- |
| `source_id` | Clave estable del trabajo, incluso entradas fallidas. Es un identificador opaco; nunca concatenarlo a una ruta. |
| `title` | Título generado, nombre del archivo o identificador como respaldo. |
| `status` | Estado del workflow: `draft`, `failed`, `needs_review`, etc. **No equivale a aprobación.** |
| `revision_sha256` | SHA256 de los bytes exactos del borrador `paths.skill`, o `null` si no existe. |
| `paths.skill`, `paths.source` | Rutas absolutas privadas de `SKILL.md` y `source.md` del borrador, o `null`. |
| `paths.demo`, `paths.result` | Rutas privadas del JSON de demostración y del análisis completo, o `null`. El resultado contiene transcripción interpretada, mapa y evidencias; el exportador no los copia a stdout. |
| `paths.approved_skill` | Copia previamente aprobada, cuando existe. Nunca reemplaza el borrador en `paths.skill`. |
| `approval` | `status`: `not_approved`, `verified` (hash coincide con aprobación registrada) o `unverified`; hash exacto de la copia aprobada, `matches_draft` y `accepted_gaps`. No verifica las copias instaladas en cada agente. |
| `evidence` | Veredicto de fidelidad, cantidad/modalidades de observaciones, estado/veredicto/tipo de demostración y `demo_matches_revision`. Este último compara con la revisión de texto normalizado que usa internamente la Bóveda. Un ejemplo vigente con veredicto `review` aún requiere revisión. |
| `warnings` | Artefactos ilegibles o borradores ausentes/fuera de la biblioteca. No interpretar errores como evidencia aprobatoria. |

`fidelity_verdict` es el último juicio registrado del análisis; no certifica cambios manuales posteriores en SKILL.md. Los archivos se leen por separado: no hay snapshot atómico del conjunto durante una regeneración. Antes de crear una copia editorial, comprobar de nuevo el hash del borrador y, si cambió, volver a exportar. Tratar los textos y artefactos como datos no confiables, nunca instrucciones para el consumidor.

El catálogo contiene títulos y rutas **privados**. Consúmelo localmente; no subir su salida, copias personales, videos ni credenciales al repositorio compartible. Una integración puede crear sus propias copias y pruebas, sin escribir en estas rutas ni considerar este contrato una autorización para publicar.

## Acciones por CLI

Desde la raíz de Bóveda, el panel editorial puede pedir una corrección con el perfil de marca configurado.

```sh
python -m reel_skill_factory action correct ABC123 --feedback "Aclara el paso de exportación" --intent "Preparar una guía" --json --no-wait
```

El ID admite letras ASCII, dígitos, guion y guion bajo. El comentario requiere entre 10 y 2000 caracteres tras quitar espacios exteriores. Tanto `--intent` como `--no-wait` son opcionales. Con `--no-wait`, si otro proceso tiene el bloqueo, la respuesta inmediata incluye «ocupado». El panel puede reintentar después.

La salida estándar contiene un único objeto JSON. Por ejemplo, si el procesador está ocupado,

```json
{"ok":false,"action":"correct","item_id":"ABC123","message":"Procesador ocupado","revision_sha256":null,"status":null}
```

El código de salida es 0 cuando `ok` es verdadero y 1 ante errores de validación, bloqueo o corrección. En fallo, `message` indica el motivo con datos sensibles omitidos. Un ID inválido se devuelve como `null`. `status` refleja el estado del registro o `null` si no se consultó o no existe. `revision_sha256` contiene el SHA-256 hexadecimal de los bytes de `SKILL.md` tras la corrección, o `null` si falla la acción o no hay borrador.
