"""Optional editorial data and deterministic Markdown cleanup."""

import json
import logging
import re
from dataclasses import dataclass
from pathlib import Path

LIMIT = 64 * 1024


@dataclass(frozen=True)
class Profile:
    name: str
    prompt: str
    prefixes: tuple[str, ...]
    replacements: dict[str, str]
    keep_phrases: tuple[str, ...]
    strip_hashes: bool
    strip_source_ids: bool


def _unique(pairs: list[tuple[str, object]]) -> dict:
    obj = dict(pairs)
    if len(obj) != len(pairs):
        raise ValueError("clave duplicada")
    return obj


def _parse(raw: bytes) -> Profile:
    if len(raw) > LIMIT:
        raise ValueError("supera 64 KB")
    data = json.loads(raw.decode("utf8"), object_pairs_hook=_unique)
    if (not isinstance(data, dict) or set(data) != {"schema_version", "name", "prompt", "cleanup"}
            or type(data["schema_version"]) is not int or data["schema_version"] != 1
            or not isinstance(data["name"], str) or not isinstance(data["prompt"], str)
            or len(data["prompt"]) > 8000):
        raise ValueError("se requiere perfil v1 con name y prompt de hasta 8000 caracteres")
    rules = data["cleanup"]
    if not isinstance(rules, dict) or set(rules) != {
        "remove_lines_starting_with", "replacements", "keep_phrases", "strip_hashes", "strip_source_ids"
    }:
        raise ValueError("campos de cleanup incorrectos")
    prefixes, words = rules["remove_lines_starting_with"], rules["replacements"]
    phrases = rules["keep_phrases"]
    if (not isinstance(prefixes, list) or not all(isinstance(p, str) and p.strip() for p in prefixes)
            or not isinstance(phrases, list) or not all(isinstance(p, str) and p.strip() for p in phrases)
            or not isinstance(words, dict) or not all(k and isinstance(v, str) for k, v in words.items())
            or not isinstance(rules["strip_hashes"], bool) or not isinstance(rules["strip_source_ids"], bool)):
        raise ValueError("tipos o claves de cleanup inválidos")
    json.dumps(data, ensure_ascii=False).encode("utf8")  # reject escaped lone surrogates
    return Profile(data["name"], data["prompt"], tuple(prefixes), words, tuple(phrases),
                   rules["strip_hashes"], rules["strip_source_ids"])


def read_profile(path: Path | None) -> tuple[Profile | None, str]:
    if path is None:
        return None, "sin configurar"
    try:
        if not path.is_absolute():
            raise ValueError("se requiere una ruta absoluta")
        with path.open("rb") as stream:
            profile = _parse(stream.read(LIMIT + 1))
        return profile, profile.name
    except (OSError, ValueError, RecursionError) as exc:
        reason = f"brand_profile {path}: {exc}. Se continúa sin perfil"
        logging.getLogger(__name__).warning("%s", reason)
        return None, reason


def load_profile(path: Path | None) -> Profile | None:
    return read_profile(path)[0]


_HASH = re.compile(r" *(?:\b(?:revisión|sha|hash)\b[ :=]*)?`?\b[a-f0-9]{40,64}\b`?", re.I)
_SOURCE = re.compile(r"\b(de la fuente|la fuente|fuente|reel) (`?)([a-zA-Z0-9_-]{11})\2(?![\w`-])", re.I)
_TOKEN = re.compile(r'(`+) .*? \1 | «[^»]*» | "[^"]*" | \w+', re.X)


def _source(m: re.Match[str]) -> str:
    label, ticks, key = m.groups()
    if not ticks and not (re.search(r"[\d_-]", key) or re.search("[A-Z]", key[1:])):
        return m[0]
    prefix = {"reel": "", "de la fuente": "del "}.get(label.lower(), "el ")
    return prefix + "reel de origen"


def _prose(line: str, profile: Profile) -> str:
    original = line
    if profile.strip_source_ids:
        line = _SOURCE.sub(_source, line)
    if profile.strip_hashes:
        line = _HASH.sub("", line)
    if line != original:
        line = re.sub(r" +(?=[,.;:!?])", "", line)
        line = re.sub(r",(?=[.!?])", "", line)
    if profile.replacements:
        # Look ahead so overlapping phrases such as "git pull request" stay intact.
        protected: set[int] = set()
        for phrase in profile.keep_phrases:
            pattern = rf"(?=(?<!\w){re.escape(phrase)}(?!\w))"
            for match in re.finditer(pattern, line, re.I):
                protected.update(range(match.start(), match.start() + len(phrase)))

        def replace(m: re.Match[str]) -> str:
            word = m[0]
            if m.start() not in protected and word.islower() and re.fullmatch(r"\w+", word):
                return profile.replacements.get(word, word)
            return word
        line = _TOKEN.sub(replace, line)
    return line


def clean(text: str, profile: Profile | None) -> str:
    if profile is None:
        return text
    output: list[str] = []
    fence = ""
    removed = False
    front = text.startswith(("---\n", "---\r\n"))
    for index, line in enumerate(text.splitlines(keepends=True)):
        body = line.lstrip(" ")
        if front and index and line.rstrip() == "---":
            front = False
        if fence:
            if re.fullmatch(r" {0,3}" + fence[0] + "{" + str(len(fence)) + r",}\s*", line):
                fence = ""
        elif opening := re.match(r" {0,3}(`{3,}|~{3,})", line):
            fence = opening[1]
        elif not (line.startswith("    ") or body.startswith("\t") or front and body.startswith("name:")):
            if re.sub(r"^(?:> *)+", "", body).startswith(profile.prefixes):
                removed = True
                continue
            if removed and not body.strip() and output and not output[-1].strip():
                continue
            line = line[:len(line)-len(body)] + _prose(body, profile)
        removed = False
        output.append(line)
    return "".join(output)
