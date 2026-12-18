"""Generate a small, reviewable example for each private draft."""

from __future__ import annotations

import hashlib
import json
import os
import re
import shutil
import sys
import tempfile
from datetime import datetime, UTC
from pathlib import Path

from .core import WorkflowError, _model_json, run
from .fsutil import atomic_write_json


MOTION_CUE = re.compile(r"\b(?:animaci[oó]n|animar|movimiento|transici[oó]n|motion|animated?|keyframes?|microinteracci[oó]n)\b", re.I)
FRAME_TIMES = (150, 900, 1800)


def _browser() -> Path | None:
    for name in ("msedge", "chrome", "chromium", "chromium-browser", "google-chrome"):
        found = shutil.which(name)
        if found:
            return Path(found)
    paths = ([Path(os.environ.get("PROGRAMFILES(X86)", "")) / "Microsoft/Edge/Application/msedge.exe",
              Path(os.environ.get("PROGRAMFILES", "")) / "Google/Chrome/Application/chrome.exe"]
             if sys.platform == "win32" else
             [Path("/Applications/Google Chrome.app/Contents/MacOS/Google Chrome"),
              Path("/Applications/Microsoft Edge.app/Contents/MacOS/Microsoft Edge")])
    return next((path for path in paths if path.is_file()), None)


def _capture_motion(html: str, workdir: Path) -> tuple[list[Path], str | None]:
    browser = _browser()
    if not browser:
        return [], "No hay un navegador Chromium/Edge para observar el movimiento."
    if re.search(r"animation-delay\s*:", html, re.I):
        return [], "El prototipo usa animation-delay; utiliza porcentajes de keyframes para muestrear la misma línea temporal."
    # Pause the CSS timeline at each instant; CLI virtual time does not reliably
    # advance compositor animations. Script and network remain blocked by CSP.
    csp = ("<meta http-equiv=\"Content-Security-Policy\" content=\"default-src 'none'; "
           "style-src 'unsafe-inline'; img-src data:; font-src data:\">")
    shots: list[Path] = []
    try:
        for index, milliseconds in enumerate(FRAME_TIMES):
            freeze = ("<style>*{animation-play-state:paused!important;"
                      f"animation-delay:-{milliseconds}ms!important}}</style>")
            page = workdir / f"motion-{index}.html"
            head = re.search(r"</head\s*>", html, flags=re.I)
            frozen_html = html[:head.start()] + freeze + html[head.start():] if head else html
            replacements = 1 if head else 0
            page.write_text(csp + (frozen_html if replacements else freeze + html), encoding="utf-8")
            shot = workdir / f"motion-{index}.png"
            profile = workdir / f"browser-{index}"
            run([str(browser), "--headless=new", "--force-prefers-no-reduced-motion",
                 "--no-first-run", "--no-default-browser-check",
                 "--disable-background-networking", "--disable-extensions", "--disable-gpu",
                 f"--user-data-dir={profile}", "--window-size=960,640",
                 f"--screenshot={shot}",
                 page.as_uri()], cwd=workdir, timeout=45)
            if not shot.is_file() or not 1000 <= shot.stat().st_size <= 2_000_000:
                raise WorkflowError("El navegador no produjo una captura válida")
            shots.append(shot)
    except (WorkflowError, OSError) as exc:
        return [], f"No se pudieron capturar los estados de movimiento: {exc}"
    if len({hashlib.sha256(shot.read_bytes()).digest() for shot in shots}) < 2:
        return shots, "Las capturas del inicio, desarrollo y final no muestran un cambio visual."
    return shots, None


def skill_revision(path: Path) -> str:
    return hashlib.sha256(path.read_text(encoding="utf-8").encode()).hexdigest()


def requires_motion(source_map: dict) -> bool:
    if not isinstance(source_map, dict):
        return False
    lessons = source_map.get("lessons")
    points = [str(lesson.get("point", "")) for lesson in lessons if isinstance(lesson, dict)] \
        if isinstance(lessons, list) else []
    text = " ".join([str(source_map.get("thesis", "")), *points])
    return bool(MOTION_CUE.search(text))


def read_demo(job_dir: Path, revision: str) -> dict | None:
    path = job_dir / "auto-demo.json"
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    return data if isinstance(data, dict) and data.get("revision") == revision and data.get("status") == "ready" else None


def motion_evidence_ready(job_dir: Path, demo: dict | None) -> bool:
    if not demo or demo.get("proof_kind") != "interface_motion" or demo.get("judgment", {}).get("verdict") != "pass":
        return False
    names = demo.get("motion_screenshots")
    if not isinstance(names, list) or len(names) != 3:
        return False
    try:
        shots = [job_dir / name for name in names
                 if isinstance(name, str) and re.fullmatch(r"motion-[a-f0-9]{16}-(?:file-)?[0-2]\.png", name)]
        return len(shots) == 3 and all(shot.is_file() and shot.stat().st_size <= 2_000_000 for shot in shots) \
            and len({hashlib.sha256(shot.read_bytes()).digest() for shot in shots}) >= 2
    except OSError:
        return False


def _literal(text: str) -> str:
    return text.replace("\r\n", "\n").strip()


def _anchored(demo: dict, citation: dict) -> bool:
    field = citation["field"]
    quote = _literal(citation["quote"])
    if not quote:
        return False
    if field == "motion_stages":
        return any(quote in _literal(stage) for stage in demo.get(field, []))
    return field in ("scenario", "sample_input_md", "sample_output_md") and quote in _literal(demo[field])


def anchor_checks(demo: dict, judgment: dict, lessons: list) -> tuple[list[dict], list[dict], list[str]]:
    checks: list[dict] = []
    excluded: list[dict] = []
    gaps: list[str] = []
    if not lessons:
        return checks, excluded, gaps
    if demo["sample_input_md"].split() == demo["sample_output_md"].split():
        gaps.append("La salida repite la entrada del caso.")

    ids = [lesson["id"] for lesson in lessons]
    by_id: dict[str, list[dict]] = {key: [] for key in ids}
    for item in judgment.get("checks", []):
        key = item["lesson_id"]
        if key in by_id:
            by_id[key].append(item)
        else:
            gaps.append(f"Lección {key}: no figura en el mapa del vídeo.")

    outputs = {"sample_output_md"}
    if demo["proof_kind"] == "interface_motion":
        outputs.add("motion_stages")
    for key, matches in by_id.items():
        if len(matches) != 1:
            gaps.append(f"Lección {key}: veredicto duplicado." if matches else f"Lección {key}: falta el veredicto.")
            continue
        item = matches[0]
        evidence = item["evidence"]
        anchored = bool(evidence) and all(_anchored(demo, cite) for cite in evidence)
        output = any(cite["field"] in outputs for cite in evidence)
        check = {**item, "anchored": anchored, "passed": False}
        reason = item["reason"].strip()
        if not anchored:
            problem = "falta una cita literal válida en el campo indicado."
        elif not item["applicable"]:
            if reason and not item["passed"]:
                excluded.append(check)
                continue
            problem = "la exclusión requiere una razón y passed=false."
        elif not output:
            problem = "falta una cita de la salida."
        elif not item["passed"]:
            problem = reason or "la salida no demuestra la lección."
        else:
            check["passed"] = True
            problem = ""
        checks.append(check)
        if problem:
            gaps.append(f"Lección {key}: {problem}")
    if len(excluded) == len(ids):
        gaps.append("Se excluyeron todas las lecciones del vídeo.")
    return checks, excluded, gaps


def create_demo(draft_path: Path, job_dir: Path, result: dict) -> Path:
    skill = draft_path.read_text(encoding="utf-8")
    history = generate_demo(skill, job_dir, result, draft=True)
    path = job_dir / "auto-demo.json"
    atomic_write_json(path, json.loads(history.read_text(encoding="utf-8")))
    return path


def generate_demo(skill: str, job_dir: Path, result: dict, *, draft: bool = False,
                  prior_feedback: dict | None = None) -> Path:
    revision = hashlib.sha256(skill.encode()).hexdigest()
    raw_map = result.get("source_map")
    source_map: dict = raw_map if isinstance(raw_map, dict) else {}
    payload = {"skill": skill, "description": result.get("description", ""),
               "source_map": {"thesis": source_map.get("thesis", ""), "lessons": source_map.get("lessons", [])}}
    if prior_feedback:
        payload["prior_demo_feedback"] = prior_feedback
    with tempfile.TemporaryDirectory(prefix="skill-demo-", ignore_cleanup_errors=True) as temp:
        workdir = Path(temp).resolve()
        demo = _model_json("auto_demo.md", "auto_demo_schema.json", "demo.json", workdir, payload,
                           search=False, cache=False)
        for key in ("scenario", "expected", "sample_output_md"):
            if not isinstance(demo.get(key), str) or not 20 <= len(demo[key].strip()) <= 30000:
                raise WorkflowError(f"La demostración automática no contiene {key} suficiente")
        if not isinstance(demo.get("sample_input_md"), str) or not demo["sample_input_md"].strip():
            raise WorkflowError("Falta la entrada concreta de la demostración")
        kind = demo.get("proof_kind")
        if kind not in {"document", "interface_static", "interface_motion", "code"}:
            raise WorkflowError("Tipo de demostración inválido")
        if kind != "interface_motion" and requires_motion(source_map):
            kind = demo["proof_kind"] = "interface_motion"
        html = demo.get("preview_html")
        if not isinstance(html, str) or len(html) > 60000 or (html and "<html" not in html.lower()):
            raise WorkflowError("La vista HTML de la demostración no es válida")
        if not isinstance(demo.get("limitations"), list):
            raise WorkflowError("Lista inválida en la demostración: limitations")
        if html and re.search(r"<\s*(?:script|iframe|object|embed|link|base|form)\b|\bon[a-z]+\s*=|@import\b|"
                              r"\b(?:src|href)\s*=\s*['\"]?\s*(?:https?:|//|javascript:)|"
                              r"url\s*\(\s*['\"]?\s*(?:https?:|//|javascript:)", html, re.IGNORECASE):
            demo["preview_html"] = ""
            demo.setdefault("limitations", []).append("La vista HTML incluía contenido activo o externo y se omitió.")
        stages = demo.get("motion_stages")
        if not isinstance(stages, list) or len(stages) > 3 or any(
                not isinstance(value, str) or len(value) > 500 for value in stages):
            raise WorkflowError("Lista inválida en la demostración: motion_stages")
        motion_gap = None
        screenshots: list[Path] = []
        if kind == "interface_motion":
            if len(stages) != 3 or not demo["preview_html"] or not re.search(r"@keyframes\b", html, re.I):
                motion_gap = "La prueba de movimiento necesita tres estados y un prototipo animado reproducible."
            else:
                screenshots, motion_gap = _capture_motion(demo["preview_html"], workdir)
        for key in ("checklist", "limitations"):
            if (not isinstance(demo.get(key), list) or len(demo[key]) > 30
                    or any(not isinstance(value, str) or len(value) > 500 for value in demo[key])):
                raise WorkflowError(f"Lista inválida en la demostración: {key}")
        review = _model_json("auto_demo_review.md", "auto_demo_review_schema.json", "demo-review.json",
                             workdir, {"skill": skill, "source_map": payload["source_map"], "demo": demo,
                                       "capture_times_ms": list(FRAME_TIMES) if screenshots else [],
                                       "capture_error": motion_gap},
                             image_paths=screenshots, search=False)
        if (review.get("verdict") not in {"pass", "review"} or not isinstance(review.get("summary"), str)
                or not isinstance(review.get("gaps"), list) or not isinstance(review.get("evidence"), list)):
            raise WorkflowError("El revisor de la demostración no devolvió un resultado válido")
        lessons = source_map.get("lessons") or []
        review["checks"], review["excluded"], gaps = anchor_checks(demo, review, lessons)
        review["gaps"].extend(gaps)
        if not lessons:
            review.setdefault("limitations", []).append("sin criterios del vídeo")
        if review["gaps"]:
            review["verdict"] = "review"
        if motion_gap:
            review["verdict"] = "review"
            review["gaps"].append(motion_gap)
        saved_shots = []
        for index, shot in enumerate(screenshots):
            marker = "" if draft else "file-"
            destination = job_dir / f"motion-{revision[:16]}-{marker}{index}.png"
            destination.parent.mkdir(parents=True, exist_ok=True)
            shutil.copyfile(shot, destination)
            saved_shots.append(destination.name)
    output = {"status": "ready", "mode": "generated_demo", "revision": revision,
              "generated_at": datetime.now(UTC).isoformat(), **demo,
              "motion_screenshots": saved_shots, "judgment": review}
    history = job_dir / "demos"
    history.mkdir(parents=True, exist_ok=True)
    path = history / f"{revision[:16]}.json"
    atomic_write_json(path, output)
    if (kind == "interface_motion" and screenshots and review["verdict"] == "review"
            and prior_feedback is None):
        try:
            return generate_demo(skill, job_dir, result, draft=draft, prior_feedback={
                "scenario": demo["scenario"], "summary": review["summary"],
                "gaps": review["gaps"][:8]})
        except (WorkflowError, OSError, ValueError):
            # Keep the first reviewable result if automatic repair fails.
            return path
    return path


def read_demo_history(job_dir: Path) -> list[dict]:
    entries = []
    for path in (job_dir / "demos").glob("*.json"):
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
        except (ValueError, OSError):
            continue
        if isinstance(data, dict) and data.get("status") == "ready" and path.stem == str(data.get("revision"))[:16]:
            entries.append(data)
    return sorted(entries, key=lambda entry: str(entry.get("generated_at", "")))


def demo_evidence(job: Path, data: dict) -> dict:
    review = data.get("judgment")
    review = review if isinstance(review, dict) else {}
    kind = data.get("proof_kind")
    motion = motion_evidence_ready(job, data) if review else False
    html = data.get("preview_html")
    # Static demos persist only the preview filtered by create_demo.
    missing = (kind == "interface_motion" and not motion) or (
        kind == "interface_static" and not (isinstance(html, str) and html.strip()))
    gaps = list(review["gaps"]) if isinstance(review.get("gaps"), list) else []
    if missing and "falta prueba visual" not in gaps:
        gaps.append("falta prueba visual")
    passed = review.get("verdict") == "pass" and not missing
    return dict(status="passed" if passed else "needs_review", proof_kind=kind,
                motion_evidence=motion, demo_summary=review.get("summary"), gaps=gaps,
                checks=review.get("checks") if isinstance(review.get("checks"), list) else [],
                excluded=review.get("excluded") if isinstance(review.get("excluded"), list) else [])
