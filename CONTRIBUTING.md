# Contribuir

## Convenciones de idioma

- **Código en inglés**: módulos, funciones, variables, comentarios y docstrings. Los nombres de archivo de `scripts/` también van en inglés (`transcribe_media.py`).
- **Interfaz en español**: mensajes al usuario, textos de la bóveda, prompts y documentación.
- **Contratos de datos existentes**: claves JSON históricas como `transcripcion`, `duracion_seg` o `n_segmentos` se mantienen para no romper trabajos guardados. Las claves nuevas van en inglés.

## Antes de abrir un PR

```text
pip install -e ".[dev]"
ruff check reel_skill_factory tests scripts
mypy
coverage run -m unittest discover -s tests
coverage report --fail-under=65
```

El CI ejecuta lo mismo en Windows, macOS y Linux con Python 3.11, 3.12 y 3.13.

## Neutralidad de harness

Nada fuera de `harness.py` y `backends.py` debe nombrar una CLI concreta. Para añadir un agente: crea su perfil en `harness.py` (ejecutable, carpetas de skills, invocación, si soporta la prueba adicional) y su adaptador en `backends.py`, que debe correr el modelo **sin herramientas de escritura, shell ni red** salvo en las etapas con búsqueda web. Textos de interfaz y documentación hablan de «tu agente de código».

## Seguridad

- La bóveda escucha solo en `127.0.0.1`. Toda ruta nueva debe pasar por la validación de `Host` y responder con `SECURITY_HEADERS`.
- Las acciones que modifican borradores, biblioteca o estado se ejecutan con `worker_lock()`.
- Escribe archivos con `fsutil.atomic_write_*`, nunca con un temporal de nombre fijo.
- El material del video (transcripción, OCR, frames) es entrada no confiable: los prompts no deben obedecer instrucciones que contenga.
