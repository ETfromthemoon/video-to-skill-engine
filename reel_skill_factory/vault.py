"""Render a small, offline skill library from local review artifacts."""

from __future__ import annotations

import json
import re
from html import escape
from pathlib import Path

from . import harness, plugins
from .classify import taxonomy
from .core import Config, WorkflowError
from .demo import motion_evidence_ready, read_demo, requires_motion, skill_revision
from .fsutil import atomic_write_text
from .installs import installed_preview, local_edits, read_activation, version_of
from .repair import WORKFLOW_ID, card_id, read_report
from .state_store import effective_lifecycle
import contextlib


STYLE = """body{font:16px system-ui,sans-serif;max-width:860px;margin:32px auto;padding:0 18px;background:#f7f6f2;color:#20232b}h1{font-size:2rem}h2{margin:8px 0}h3{margin-bottom:8px}p{line-height:1.5}.grid{display:grid;gap:18px}.card{background:white;border:1px solid #ddd;border-radius:16px;padding:22px;box-shadow:0 2px 10px #0001}.meta{color:#626873;font-size:.9rem;overflow-wrap:anywhere}.badge{display:inline-block;background:#e7f4ec;color:#176438;border-radius:99px;padding:4px 10px}a{color:#185caa}details{margin-top:14px}summary{cursor:pointer;font-weight:650}pre{white-space:pre-wrap;overflow-wrap:anywhere;font:14px/1.5 ui-monospace,monospace;background:#f5f5f5;padding:16px;border-radius:10px}img{max-width:180px;max-height:130px;object-fit:cover;border-radius:8px;float:right;margin:0 0 12px 16px}.motion-frames{display:grid;grid-template-columns:repeat(3,minmax(0,1fr));gap:10px}.motion-frames figure{margin:0}.motion-frames img{float:none;display:block;width:100%;max-width:none;max-height:none;aspect-ratio:3/2;object-fit:contain;background:#17191e}.motion-frames figcaption{font-size:.8rem;line-height:1.35;margin-top:6px}form{clear:both;margin:14px 0 0}label{display:block;margin:8px 0;font-weight:600}textarea{display:block;width:100%;min-height:72px;box-sizing:border-box;margin-top:5px;font:inherit}button{background:#176438;color:white;border:0;border-radius:8px;padding:10px 14px;cursor:pointer;font:inherit}button.caution{background:#8a4700}button:focus-visible,summary:focus-visible,textarea:focus-visible,input:focus-visible{outline:3px solid #185caa;outline-offset:2px}.hint{background:#eef3fa;border-left:4px solid #185caa;padding:12px 16px;border-radius:8px}.warning{background:#fff4e6;border-left:4px solid #ae5a00;padding:12px 16px;border-radius:8px}.example{clear:both;border-top:1px solid #eee;margin-top:18px;padding-top:10px}.actions{clear:both;border-top:1px solid #eee;margin-top:18px;padding-top:6px}@media(max-width:600px){img{float:none;display:block;margin:0 0 12px}.motion-frames{grid-template-columns:1fr}}"""
STATUS_LABELS = {"draft": "Borrador privado", "processing": "Procesando", "failed": "Error",
                 "needs_review": "Requiere revisión", "not_skillable": "Sin skill reutilizable",
                 "skillable": "Creando borrador", "demo_processing": "Preparando demostración"}
STYLE += "input[name=skill_name]{display:block;box-sizing:border-box;width:100%;padding:10px;margin-top:5px;font:inherit;border:1px solid #aaa;border-radius:8px}input[name=skill_name]:focus-visible{outline:3px solid #185caa;outline-offset:2px}code{font:600 1em ui-monospace,monospace}"
STYLE += ".pending{display:inline-block;background:#fff4e6;color:#7a3e00;border-radius:99px;padding:6px 14px;font-weight:650}.lifecycle{clear:both;display:flex;flex-wrap:wrap;gap:8px;align-items:center;border-top:1px solid #eee;margin-top:18px;padding-top:12px}.lifecycle form{margin:0}button.quiet{background:#e9ebef;color:#20232b}.parked{margin-top:28px}.parked>summary{font-size:1.1rem}"
LIFECYCLE_LABELS = {"active": "Activa", "uninstalled": "Desinstalada", "discarded": "Descartada",
                    "archived": "Archivada"}
PARKED = frozenset({"discarded", "archived"})
STYLE += ".card{margin:0}.card>summary{display:list-item}.card-title{display:block;font-size:1.25rem;margin:8px 0 0}.card>summary .meta{display:block;margin-top:4px;font-weight:400}.card-content{margin-top:14px}.example pre{max-height:260px;overflow:auto}.example iframe{height:300px}"
STYLE += ".plugins{margin:28px 0}.plugins select{font:inherit;max-width:100%;padding:8px}.plugins select:focus-visible{outline:3px solid #185caa;outline-offset:2px}.plugins pre{max-height:360px;overflow:auto}"


def _text(value: object) -> str:
    return escape(str(value or ""), quote=True)


def _dict(value: object) -> dict:
    return value if isinstance(value, dict) else {}


def _list(value: object) -> list:
    return value if isinstance(value, list) else []


def presentation(config: object | None) -> tuple[str, str]:
    """(invocation template, harness label) for the configured harness, e.g. ("/{name}", "Claude Code")."""
    name = getattr(config, "harness", "codex") if config is not None else "codex"
    try:
        profile = harness.get_profile(str(name))
    except ValueError:
        profile = harness.get_profile("codex")
    return (getattr(config, "invocation_hint", None) or profile.invocation), profile.label


def _form(token: str, item_id: str, body: str) -> str:
    return (f'<form method="post" action="/action"><input type="hidden" name="token" value="{_text(token)}">'
            f'<input type="hidden" name="item_id" value="{_text(item_id)}">{body}</form>')


def _correct_form(token: str, item_id: str, intent: str, *, label: str, button: str) -> str:
    return _form(token, item_id,
                 f'<label>{_text(label)}<textarea name="feedback" minlength="10" maxlength="2000" required '
                 'placeholder="Ej.: La skill omitió el paso visual de los primeros segundos y la muestra no lo aplica"></textarea></label>'
                 '<label>Para qué quieres usar esta skill (opcional)<textarea name="intent" maxlength="500" '
                 f'placeholder="Ej.: Rediseñar paneles de administración que ya existen">{_text(intent)}</textarea></label>'
                 f'<button name="action" value="correct">{_text(button)}</button>')


def _lifecycle_controls(token: str, item_id: str, lifecycle: str, status: str, edited: bool) -> str:
    """Buttons for the transitions allowed from ``lifecycle`` (validated again on the server)."""
    if status in {"processing", "demo_processing", "skillable"}:
        return ""
    buttons = {
        "review": [("discard", "Descartar", "caution"), ("archive", "Archivar", "quiet")],
        "discarded": [("restore", "Restaurar", ""), ("archive", "Archivar", "quiet")],
        "archived": [("restore", "Restaurar", "")],
        "active": [("uninstall", "Desinstalar", "caution")],
        "uninstalled": [("reinstall", "Reinstalar", ""), ("archive", "Archivar", "quiet")],
    }.get(lifecycle, [])
    forms = []
    for action, label, style in buttons:
        extra = ""
        if action == "uninstall" and edited:
            extra = ('<label class="warning"><input type="checkbox" name="force" value="1" required> '
                     'Desinstalar aunque la edité a mano (mi edición se guarda en el historial)</label>')
        css = f' class="{style}"' if style else ""
        forms.append(_form(token, item_id, f'{extra}<button{css} name="action" value="{action}">{label}</button>'))
    return f'<div class="lifecycle">{"".join(forms)}</div>' if forms else ""


def _installed_section(activation: dict, edited: list[Path]) -> str:
    """Show the SKILL.md the harness really reads, which may differ from the generated draft."""
    html = ""
    if edited:
        html += ('<p class="warning">Editaste a mano la skill instalada. Una versión nueva no la reemplazará '
                 'sin tu confirmación, y tu edición se guardará en el historial.</p>')
    preview = installed_preview(activation)
    if preview:
        path, content = preview
        html += (f'<details><summary>Ver SKILL.md instalado</summary><p class="meta">{_text(path)}</p>'
                 f'<pre>{_text(content)}</pre></details>')
    return html


def _card_date(record: dict, job: Path) -> float:
    """Newest first: when the video entered the vault, else when its job folder last changed."""
    for key in ("created_at", "updated_at"):
        value = record.get(key)
        if isinstance(value, (int, float)):
            return float(value)
    try:
        return job.stat().st_mtime
    except OSError:
        return 0.0


def _repair_controls(item_id: str, token: str, state_dir: Path, activity: dict | None) -> str:
    report = read_report(state_dir, item_id)
    message = (activity or {}).get(item_id, "")
    summary = ""
    if report:
        label = {"completed": "Informe de Codex", "failed": "Reparación pendiente",
                 "running": "Reparación en curso o interrumpida"}.get(str(report.get("status")), "Informe")
        summary = f'<details><summary>{_text(label)}</summary><pre>{_text(report.get("summary"))}</pre></details>'
    help_title = "Ayuda con el workflow" if item_id == WORKFLOW_ID else "Ayuda con este módulo"
    return (f'<details class="repair"><summary>{help_title}</summary>'
            '<p class="meta">Codex recibirá el contexto técnico y podrá corregir este proyecto en segundo plano. '
            'Los cambios y el informe quedan en tu equipo; no se publican ni se aprueban skills. '
            'Requiere Codex instalado y una sesión iniciada.</p>'
            f'<form method="post" action="/action"><input type="hidden" name="token" value="{_text(token)}">'
            f'<input type="hidden" name="item_id" value="{_text(item_id)}">'
            '<button name="action" value="repair">Reparar con Codex</button></form>'
            f'<p role="status">{_text(message)}</p></details>{summary}')


def _video_sources(videos: object) -> dict[str, str]:
    return {str(video["item_id"]): str(video.get("source", "")) for video in _list(videos)
            if isinstance(video, dict) and video.get("item_id")}


def _plugin_video_controls(token: str, plugin_id: str, item_id: str, *, merged: bool) -> str:
    hidden = f'<input type="hidden" name="plugin_id" value="{_text(plugin_id)}">'
    options = "".join(f'<option value="{_text(category["id"])}">{_text(category["label"])}</option>'
                      for category in taxonomy()["categories"])
    forms = _form(token, item_id, hidden
                  + f'<label>Mover skill a…<select name="category" required>{options}</select></label>'
                  '<button name="action" value="plugin-move">Mover skill</button>')
    if merged:
        forms += _form(token, item_id, hidden
                       + '<button class="quiet" name="action" value="plugin-reject-merge">Rechazar fusión</button>')
    forms += _form(token, item_id, hidden
                   + '<button class="caution" name="action" value="discard">Descartar vídeo</button>')
    return forms


def _plugin_member(member: dict, sources: dict[str, str], plugin_id: str, token: str | None,
                   activity: dict | None) -> str:
    confidence = member.get("confidence")
    confidence_text = f" · confianza {confidence:.0%}" if isinstance(confidence, (int, float)) else ""
    html = f'<h4>{_text(member.get("slug"))}{_text(confidence_text)}</h4>'
    member_sources = {**sources, **_video_sources(member.get("source_videos"))}
    for section in _list(member.get("sections")):
        if not isinstance(section, dict):
            continue
        references = "; ".join(f"{item_id}: {member_sources.get(str(item_id), '')}"
                                for item_id in _list(section.get("source_item_ids")))
        html += f'<p><strong>{_text(section.get("title"))}</strong> · Vídeos de origen: {_text(references)}</p>'
    if member.get("diff"):
        label = "Diff de fusión" if member.get("contribution") == "merged" else "Diff de skill"
        html += f'<details><summary>{label}</summary><pre>{_text(member["diff"])}</pre></details>'
    removed = [entry for entry in _list(member.get("removed")) if isinstance(entry, dict)]
    if removed:
        html += '<details><summary>Texto retirado y motivo</summary><ul>'
        html += "".join(f'<li>{_text(entry.get("text"))} — {_text(entry.get("reason"))}</li>' for entry in removed)
        html += '</ul></details>'
    ids = list(_video_sources(member.get("source_videos"))) or [str(member.get("item_id", ""))]
    for item_id in ids:
        html += f'<p class="meta">{_text(item_id)}: {_text(member_sources.get(item_id, ""))}</p>'
        if token and item_id:
            html += _plugin_video_controls(token, plugin_id, item_id,
                                           merged=item_id in _list(member.get("merge_item_ids")))
        message = (activity or {}).get(item_id)
        if message:
            html += f'<p role="status">{_text(message)}</p>'
    return html


def _plugin_cards(config: Config | None, token: str | None, activity: dict | None) -> str:
    if config is None:
        return ""
    cards = []
    try:
        summaries = plugins.list_plugins(config)
        for summary in summaries:
            if not summary.get("pending_proposal"):
                continue
            plugin_id = str(summary["id"])
            proposal = plugins.show(config, plugin_id)
            if proposal is None:
                continue
            old = proposal.get("base_version")
            version = f'v{old}' if old else "Sin versión aprobada"
            version += f' → v{proposal.get("version", "")} (propuesta)'
            html = (f'<article class="card"><h3>{_text(plugin_id)}</h3>'
                    f'<p class="badge">{_text(version)}</p>')
            sources = _video_sources(proposal.get("source_videos"))
            html += '<h4>Vídeos de origen</h4><ul>'
            html += "".join(f'<li>{_text(item_id)}: {_text(source)}</li>' for item_id, source in sources.items())
            html += '</ul>'
            for contribution, label in (("new", "Nuevos"), ("merged", "Fusionados"),
                                         ("unchanged", "Sin cambios"), ("corrected", "Corregidos")):
                members = [member for member in _list(proposal.get("members"))
                           if isinstance(member, dict) and member.get("contribution") == contribution]
                if members:
                    html += f'<details open><summary>{label} ({len(members)})</summary>'
                    html += "".join(_plugin_member(member, sources, plugin_id, token, activity) for member in members)
                    html += '</details>'
            html += ('<details><summary>Diff del índice</summary>'
                     f'<pre>{_text(proposal.get("index_diff"))}</pre></details>')
            if token:
                html += _form(token, plugin_id,
                              f'<input type="hidden" name="plugin_id" value="{_text(plugin_id)}">'
                              f'<input type="hidden" name="sha256" value="{_text(proposal.get("sha256"))}">'
                              '<button name="action" value="plugin-approve">Aprobar versión</button>')
            message = (activity or {}).get(plugin_id)
            if message:
                html += f'<p role="status">{_text(message)}</p>'
            cards.append(html + '</article>')
    except (OSError, ValueError, WorkflowError) as exc:
        cards.append(f'<p class="warning">No se pudieron leer los plugins: {_text(exc)}</p>')
    return ('<section class="plugins" aria-label="Plugins"><h2>Plugins</h2><div class="grid">'
            + "".join(cards) + '</div></section>') if cards else ""


def render_vault(state: dict, jobs_dir: Path, state_dir: Path, *, token: str | None = None,
                 activity: dict | None = None, invocation: str = "${name}",
                 harness_label: str = "tu agente de código", workflow_error: str = "",
                 config: Config | None = None) -> str:
    """Render the vault. ``invocation`` is the harness format, e.g. "/{name}" or "${name}"."""
    cards: list[tuple[str, str]] = []
    opened = False
    pending = 0
    entries = [(key, record) for key, record in state.items()
               if isinstance(key, str) and isinstance(record, dict) and "/" not in key and "\\" not in key]
    entries.sort(key=lambda entry: (_card_date(entry[1], jobs_dir / card_id(entry[0])), entry[0]), reverse=True)
    for key, record in entries:
        item_id = card_id(key)
        result_path = jobs_dir / item_id / "result.json"
        result = {}
        if result_path.is_file():
            try:
                result = json.loads(result_path.read_text(encoding="utf-8"))
                if not isinstance(result, dict):
                    result = {}
            except (OSError, ValueError):
                pass
        title = _text(result.get("title") or record.get("filename") or key)
        activated = (jobs_dir / item_id / "activation.json").exists()
        activation: dict = {}
        if activated:
            with contextlib.suppress(WorkflowError, OSError):
                activation = read_activation(jobs_dir / item_id)
        lifecycle = effective_lifecycle(record, installed=activated)
        installed_now = lifecycle == "active"
        draft_path = record.get("draft_path", "")
        current_hash = (skill_revision(Path(draft_path)) if draft_path and Path(draft_path).is_file() else "")
        version = version_of(activation.get("version"), record.get("version"))
        pending_version = bool(installed_now and record.get("status") == "draft" and current_hash
                               and activation.get("revision") != current_hash)
        edited: list[Path] = []
        if installed_now:
            try:
                edited = local_edits(activation)
            except WorkflowError:  # unexpected paths in activation.json: show it as not ours
                edited = [Path(str(value)) for value in _list(activation.get("installed"))]
        if lifecycle in LIFECYCLE_LABELS:
            status = LIFECYCLE_LABELS[lifecycle] + (f" · v{version}" if installed_now else "")
            if pending_version:
                status += " · nueva versión por revisar"
        else:
            status = _text(STATUS_LABELS.get(str(record.get("status")), "Pendiente"))
        needs_user = pending_version or (lifecycle == "review" and record.get("status") in {"draft", "needs_review"})
        pending += 1 if needs_user else 0
        description = result.get("description") or record.get("error") or "En proceso o pendiente de revisión."
        draft_name = result.get("slug", "")
        classification = {}
        if draft_path and Path(draft_path).is_file():
            with contextlib.suppress(OSError, ValueError):
                draft_metadata = json.loads((Path(draft_path).parent / "metadata.json").read_text(encoding="utf-8"))
                draft_name = draft_metadata.get("slug", draft_name)
                classification = _dict(draft_metadata.get("classification"))
        installed_name = activation.get("name") or Path(activation.get("approved", "")).parent.name
        skill_name = installed_name if activated else draft_name
        if not isinstance(skill_name, str) or not re.fullmatch(r"[a-z0-9]+(?:-[a-z0-9]+)*", skill_name):
            skill_name = ""
        link = ""
        source_map = result.get("source_map")
        if isinstance(source_map, dict) and source_map.get("thesis"):
            link += f'<p><strong>El video enseña:</strong> {_text(source_map["thesis"])}</p>'
        if installed_now and skill_name:
            link += (f'<p class="hint"><strong>Para usarla en {_text(harness_label)}:</strong> '
                     f'<code>{_text(invocation.replace("{name}", skill_name))}</code></p>')
        if record.get("task_intent"):
            link += f'<p class="meta"><strong>Intención:</strong> {_text(record["task_intent"])}</p>'
        if classification.get("category"):
            confidence = classification.get("confidence")
            confidence_text = f" · confianza {confidence:.0%}" if isinstance(confidence, (int, float)) else ""
            link += f'<p class="meta"><strong>Categoría:</strong> {_text(classification["category"] + confidence_text)}</p>'
        activity_text = (activity or {}).get(item_id)
        if activity_text:
            link += f'<p class="meta">{_text(activity_text)}</p>'
        if record.get("status") == "needs_review" and draft_path:
            link += '<p class="warning">La corrección no se completó. Puedes volver a pedir el cambio.</p>'
        if token and record.get("status") == "demo_processing" and draft_path:
            link += ('<p class="hint">Preparando el ejemplo. Pulsa «Actualizar progreso» en unos minutos.</p>'
                     '<details><summary>¿No avanza?</summary>'
                     f'<form method="post" action="/action"><input type="hidden" name="token" value="{_text(token)}">'
                     f'<input type="hidden" name="item_id" value="{_text(item_id)}">'
                     '<button name="action" value="demo">Reintentar ejemplo</button></form></details>')
        intent = str(record.get("task_intent") or "")
        if token and record.get("status") == "draft" and (lifecycle == "review" or pending_version):
            if pending_version:
                link += (f'<p class="hint"><strong>Nueva versión v{version + 1} lista para revisar.</strong> '
                         f'La v{version} sigue instalada hasta que apruebes esta.</p>')
            demo = read_demo(jobs_dir / item_id, current_hash) if current_hash else None
            if demo:
                kind = demo.get("proof_kind", "legacy")
                link += ('<section class="example"><h3>Ejemplo de lo que hace la skill</h3>'
                         f'<p>{_text(demo.get("scenario"))}</p>')
                if demo.get("preview_html"):
                    link += (f'<iframe src="/demo/{_text(item_id)}" title="Vista de ejemplo de {_text(title)}" '
                             'sandbox="" loading="lazy" style="width:100%;border:1px solid #aaa;border-radius:8px;background:white"></iframe>'
                             '<p class="meta">Ejemplo generado para esta revisión.</p>')
                elif demo.get("sample_output_md"):
                    link += f'<pre>{_text(demo.get("sample_output_md"))}</pre>'
                else:
                    link += '<p class="warning">Este ejemplo no tiene una muestra visible.</p>'
                judgment = _dict(demo.get("judgment"))
                for check in _list(judgment.get("checks")):
                    if isinstance(check, dict):
                        mark = "✓" if check.get("passed") else "✗"
                        link += (f'<div class="meta">{mark} {_text(check.get("lesson_id"))} · '
                                 f'{_text(check.get("reason"))}</div>')
                shots = _list(demo.get("motion_screenshots"))
                stages = _list(demo.get("motion_stages"))
                if kind == "interface_motion":
                    if shots and token:
                        link += '<h4>Momentos del movimiento</h4><div class="motion-frames">'
                        for index, name in enumerate(shots[:3]):
                            if re.fullmatch(r"motion-[a-f0-9]{16}-[0-2]\.png", str(name)):
                                label = stages[index] if index < len(stages) else f"Estado {index + 1}"
                                link += (f'<figure><img src="/motion/{_text(item_id)}/{index}" alt="Estado {index + 1} de la demostración">'
                                         f'<figcaption>{_text(label)}</figcaption></figure>')
                        link += '</div>'
                    else:
                        link += '<p class="warning">El movimiento aún no tiene imágenes comprobables.</p>'
                link += '</section>'
            else:
                if record.get("demo_error"):
                    link += f'<p class="warning">No se pudo preparar la demostración: {_text(record["demo_error"])}</p>'
                link += (f'<form method="post" action="/action"><input type="hidden" name="token" value="{_text(token)}">'
                         f'<input type="hidden" name="item_id" value="{_text(item_id)}">'
                         '<button name="action" value="demo">Crear ejemplo</button></form>')
            report_dir = jobs_dir / item_id / "evaluations"
            reports = sorted(report_dir.glob("*/report.json")) if report_dir.is_dir() else []
            manual_review = None
            manual_note = ""
            if reports:
                try:
                    report = json.loads(reports[-1].read_text(encoding="utf-8"))
                    if report.get("status") == "review" and report.get("revision") == current_hash:
                        manual_review = report
                        if not report.get("files"):
                            manual_note = '<p class="warning">La prueba adicional no creó archivos.</p>'
                    elif report.get("status") == "failed" and report.get("revision") == current_hash:
                        manual_note = f'<p class="warning">La prueba adicional falló: {_text(report.get("error"))}</p>'
                except (OSError, ValueError):
                    pass
            review = manual_review or demo
            if review:
                judgment = _dict(review.get("judgment"))
                verdict = judgment.get("verdict")
                motion = requires_motion(result.get("source_map", {}))
                motion_proven = motion_evidence_ready(jobs_dir / item_id, demo)
                passed = verdict == "pass" and (not motion or motion_proven)
                if pending_version:
                    label = (f"Aprobar e instalar v{version + 1}" if passed
                             else f"Aprobar con vacíos e instalar v{version + 1}")
                else:
                    label = ("Aprobar e instalar" if passed else "Aprobar con vacíos e instalar")
                caution = '' if passed and not edited else ' class="caution"'
                link += '<section class="actions"><h3>Evaluación</h3>'
                fidelity = result.get("fidelity_review")
                if isinstance(fidelity, dict) and fidelity.get("summary"):
                    link += f'<p><strong>Relación con el video:</strong> {_text(fidelity["summary"])}</p>'
                link += (f'<p class="{"hint" if passed else "warning"}"><strong>'
                         f'{"El ejemplo cumple este caso." if passed else "Hay puntos por revisar."}</strong> '
                         f'{_text(judgment.get("summary"))}</p>')
                gaps = _list(judgment.get("gaps"))
                issues = _list(_dict(fidelity).get("issues"))
                if gaps or issues:
                    link += '<ul>' + ''.join(f'<li>{_text(value)}</li>' for value in [*issues, *gaps]) + '</ul>'
                link += manual_note
                if motion and not motion_proven:
                    link += '<p class="warning">El movimiento todavía no está demostrado; revisa los estados antes de instalar.</p>'
                if pending_version:
                    name_field = (f'<input type="hidden" name="skill_name" value="{_text(skill_name)}">'
                                  f'<p class="meta">Reemplazará <code>{_text(invocation.replace("{name}", skill_name))}</code>; '
                                  f'la v{version} se guarda en el historial.</p>')
                else:
                    name_field = (f'<label>Nombre de la skill<input name="skill_name" value="{_text(skill_name)}" '
                                  'pattern="[a-z0-9]+(-[a-z0-9]+)*" maxlength="48" required></label>'
                                  f'<p class="meta">Después podrás usarla en {_text(harness_label)} escribiendo '
                                  f'<code>{_text(invocation.replace("{name}", "nombre"))}</code>.</p>')
                link += _form(token, item_id, name_field
                              + ('' if passed else
                                 '<label class="warning"><input type="checkbox" name="accept_gaps" value="1" required> '
                                 'Revisé los puntos pendientes y acepto instalarla con esos vacíos</label>')
                              + ('' if not edited else
                                 '<label class="warning"><input type="checkbox" name="overwrite_local" value="1" required> '
                                 'Reemplazar mi edición manual del SKILL.md instalado (se guarda en el historial)</label>')
                              + f'<button{caution} name="action" value="activate">{label}</button>')
                link += '</section>'
            link += ('<details><summary>Pedir un cambio</summary>'
                     + _correct_form(token, item_id, intent, label="¿Qué falta o qué cambiarías?",
                                     button="Corregir y crear otro ejemplo") + '</details>')
        if token and record.get("status") == "needs_review" and lifecycle == "review":
            link += _correct_form(token, item_id, intent, label="Qué falta para corregir este borrador",
                                  button="Volver a pedir el cambio")
        if (token and installed_now and not pending_version and draft_path
                and record.get("status") in {"draft", "needs_review"}):
            link += ('<details><summary>Mejorar esta skill (crea una versión nueva)</summary>'
                     f'<p class="meta">La v{version} seguirá instalada hasta que apruebes la nueva.</p>'
                     + _correct_form(token, item_id, intent, label="¿Qué quieres mejorar?",
                                     button="Crear versión nueva") + '</details>')
        if installed_now:
            link += _installed_section(activation, edited)
        if installed_now and token and skill_name:
            link += (f'<details><summary>Cambiar nombre</summary>'
                     f'<form method="post" action="/action"><input type="hidden" name="token" value="{_text(token)}">'
                     f'<input type="hidden" name="item_id" value="{_text(item_id)}">'
                     f'<label>Nuevo nombre<input name="skill_name" value="{_text(skill_name)}" '
                     'pattern="[a-z0-9]+(-[a-z0-9]+)*" maxlength="48" required></label>'
                     '<button name="action" value="rename">Guardar nuevo nombre</button></form></details>')
        skill = result.get("instructions_md", "")
        if skill and (not activated or pending_version):
            summary = "Ver borrador de la nueva versión" if pending_version else "Ver instrucciones de la skill"
            link += f'<details><summary>{summary}</summary><pre>{_text(skill)}</pre></details>'
        if token:
            link += _lifecycle_controls(token, item_id, lifecycle, str(record.get("status")), bool(edited))
            link += _repair_controls(item_id, token, state_dir, activity)
        preview = ""
        visual_path = jobs_dir / item_id / "visual.json"
        if visual_path.is_file():
            try:
                visual = json.loads(visual_path.read_text(encoding="utf-8"))
                frames = visual.get("frames", []) if isinstance(visual, dict) else []
                if frames:
                    frame = Path(frames[0]["image"]).resolve()
                    if frame.is_file() and frame.is_relative_to(jobs_dir.resolve()):
                        source = (f'/frame/{item_id}' if token is not None
                                  else frame.relative_to(state_dir.resolve()).as_posix())
                        preview = f'<img src="{_text(source)}" alt="Primer frame del video">'
            except (OSError, ValueError, KeyError, TypeError):
                pass
        expanded = (record.get("status") == "draft" and (lifecycle == "review" or pending_version)
                    and not opened)
        opened = opened or expanded
        invocation_label = f' · {_text(invocation.replace("{name}", skill_name))}' if installed_now and skill_name else ""
        cards.append(("parked" if lifecycle in PARKED else "main",
                      f'<details class="card"{" open" if expanded else ""}>'
                      f'<summary><span class="badge">{status}</span><span class="card-title">{title}</span>'
                      f'<span class="meta">{_text(description)}{invocation_label}</span></summary>'
                      f'<div class="card-content">{preview}{link}</div></details>'))
    main_cards = [html for section, html in cards if section == "main"]
    parked_cards = [html for section, html in cards if section == "parked"]
    content = "\n".join(main_cards) if main_cards else "<p>Aún no hay videos procesados.</p>"
    parked = ""
    if parked_cards:
        parked = (f'<details class="parked"><summary>Descartadas y archivadas ({len(parked_cards)})</summary>'
                  '<div class="grid">' + "\n".join(parked_cards) + '</div></details>')
    counter = (f'<p class="pending" role="status">{pending} pendiente{"s" if pending != 1 else ""} de revisión</p>'
               if pending else '<p class="meta" role="status">Nada pendiente de revisión.</p>')
    help_panel = _repair_controls(WORKFLOW_ID, token, state_dir, activity) if token else ""
    if workflow_error:
        help_panel = f'<p class="warning">El flujo requiere atención: {_text(workflow_error)}</p>' + help_panel
    image_source = "'self'" if token is not None else "file:"
    return ('<!doctype html><html lang="es"><meta charset="utf-8">'
            '<meta name="viewport" content="width=device-width,initial-scale=1">'
            f'<meta http-equiv="Content-Security-Policy" content="default-src \'none\'; img-src {image_source}; frame-src \'self\'; style-src \'unsafe-inline\'; form-action \'self\'">'
            f'<title>Bóveda de skills</title><style>{STYLE}</style><main><h1>Bóveda de skills</h1>'
            f'{counter}'
             '<p>Revisa el ejemplo. Si te sirve, elige un nombre y aprueba; si falta algo, pide un cambio. '
             '<a href="/">Actualizar progreso</a>.</p>'
            f'{help_panel}{_plugin_cards(config, token, activity)}<div class="grid">{content}</div>{parked}</main></html>')


def write_vault(state: dict, jobs_dir: Path, state_dir: Path, *, config: object | None = None) -> Path:
    """Static copy of the vault (no forms), using the configured harness invocation."""
    state_dir.mkdir(parents=True, exist_ok=True)
    target = state_dir / "vault.html"
    invocation, label = presentation(config)
    atomic_write_text(target, render_vault(state, jobs_dir, state_dir, invocation=invocation, harness_label=label,
                                          config=config if isinstance(config, Config) else None))
    return target
