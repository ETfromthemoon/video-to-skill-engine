#!/usr/bin/env sh
set -eu
cd "$(dirname "$0")"

skip_model=0
prepare_only=0
skip_drive=0
autostart=1
harness=
inbox_dir=
while [ "$#" -gt 0 ]; do
    option=$1
    case "$option" in
        --prepare-only) prepare_only=1 ;;
        --skip-model-download) skip_model=1 ;;
        --skip-drive-desktop) skip_drive=1 ;;
        --no-autostart) autostart=0 ;;
        --harness) shift; harness=${1:-}; [ -n "$harness" ] || { echo 'Falta el nombre después de --harness' >&2; exit 2; } ;;
        --inbox) shift; inbox_dir=${1:-}; [ -n "$inbox_dir" ] || { echo 'Falta la ruta después de --inbox' >&2; exit 2; } ;;
        *) echo "Opción desconocida: $option" >&2; exit 2 ;;
    esac
    shift
done

install_linux_package() {
    package=$1
    if command -v apt-get >/dev/null 2>&1; then
        if [ "$(id -u)" -eq 0 ]; then
            apt-get update && apt-get install -y "$package"
        else
            sudo apt-get update && sudo apt-get install -y "$package"
        fi
    elif command -v dnf >/dev/null 2>&1; then
        if [ "$(id -u)" -eq 0 ]; then dnf install -y "$package"; else sudo dnf install -y "$package"; fi
    elif command -v pacman >/dev/null 2>&1; then
        if [ "$(id -u)" -eq 0 ]; then pacman -S --needed --noconfirm "$package"; else sudo pacman -S --needed --noconfirm "$package"; fi
    else
        echo "Instala $package con el gestor de paquetes de tu distribución y repite ./setup.sh." >&2
        exit 1
    fi
}

find_python() {
    if [ -n "${PYTHON:-}" ]; then
        printf '%s\n' "$PYTHON"
        return 0
    fi
    for candidate in python3.11 python3.12 python3; do
        if command -v "$candidate" >/dev/null 2>&1 && \
            "$candidate" -c 'import sys; assert sys.version_info[:2] in ((3, 11), (3, 12))' 2>/dev/null; then
            command -v "$candidate"
            return 0
        fi
    done
    return 1
}

if [ -n "${PYTHON:-}" ] && ! "$PYTHON" -c 'import sys; assert sys.version_info[:2] in ((3, 11), (3, 12))' 2>/dev/null; then
    echo 'PYTHON debe apuntar a Python 3.11 o 3.12.' >&2
    exit 1
fi

platform=$(uname -s)
case "$platform" in
    Darwin)
        if [ "$(uname -m)" != arm64 ]; then
            echo 'macOS requiere Apple Silicon (M1 o posterior) con Terminal nativa, sin Rosetta. Las dependencias actuales de OCR/Whisper no permiten una instalación compatible en Mac Intel. No se instaló nada.' >&2
            exit 1
        fi
        if ! command -v brew >/dev/null 2>&1; then
            echo 'Falta Homebrew. Instálalo desde https://brew.sh/ y repite ./setup.sh.' >&2
            exit 1
        fi
        if ! python_cmd=$(find_python); then
            brew install python@3.11
            python_cmd="$(brew --prefix python@3.11)/bin/python3.11"
        fi
        ;;
    Linux)
        if ! python_cmd=$(find_python); then
            install_linux_package python3.11
            python_cmd=$(find_python) || { echo 'Se requiere Python 3.11 o 3.12.' >&2; exit 1; }
        fi
        ;;
    *) echo "Sistema no soportado: $platform" >&2; exit 1 ;;
esac

"$python_cmd" -m reel_skill_factory doctor --preinstall
"$python_cmd" -c 'import shutil,sys; sys.exit(0 if shutil.disk_usage(".").free >= 3*1024**3 else 1)' || {
    echo 'Se necesitan al menos 3 GB libres para instalar Whisper y su modelo.' >&2
    exit 1
}

# ---- coding agent (harness) -------------------------------------------------------------
if [ "$prepare_only" -eq 0 ]; then
# Order: --harness flag, existing config.local.json, first CLI found, then ask.
if [ -z "$harness" ] && [ -f config.local.json ]; then
    harness=$(sed -n 's/.*"harness"[[:space:]]*:[[:space:]]*"\([a-z]*\)".*/\1/p' config.local.json | head -n 1)
fi
if [ -z "$harness" ]; then
    for candidate in codex claude opencode; do
        if command -v "$candidate" >/dev/null 2>&1; then harness=$candidate; break; fi
    done
fi
if [ -z "$harness" ]; then
    if [ ! -t 0 ]; then
        echo 'No se encontró ningún agente de código. Indica uno con --harness codex|claude|opencode|custom.' >&2
        exit 1
    fi
    echo '¿Qué agente de código usarás?  1) Codex  2) Claude Code  3) OpenCode  4) Otro (custom)'
    printf 'Elige 1-4: '
    IFS= read -r choice
    case "$choice" in
        1) harness=codex ;; 2) harness=claude ;; 3) harness=opencode ;; 4) harness=custom ;;
        *) echo 'Opción no válida.' >&2; exit 2 ;;
    esac
fi
case "$harness" in codex|claude|opencode|custom) ;; *) echo "Agente no soportado: $harness" >&2; exit 2 ;; esac
echo "Agente de código: $harness"

case "$platform" in
    Darwin)
        if [ "$harness" = codex ]; then command -v codex >/dev/null 2>&1 || brew install --cask codex; fi
        # Watch Skill's portable macOS download can disappear upstream.
        # Homebrew supplies ffprobe for the native Intel/Apple Silicon platform.
        if [ "$skip_drive" -eq 0 ] && [ ! -d '/Applications/Google Drive.app' ]; then
            brew install --cask google-drive
        fi
        ;;
    Linux)
        if [ "$harness" = codex ] && ! command -v codex >/dev/null 2>&1; then
            command -v curl >/dev/null 2>&1 || install_linux_package curl
            installer=$(mktemp)
            trap 'rm -f "$installer"' EXIT HUP INT TERM
            curl -fsSL https://chatgpt.com/codex/install.sh -o "$installer"
            sh "$installer"
            rm -f "$installer"
            trap - EXIT HUP INT TERM
            PATH="$HOME/.local/bin:$PATH"
            export PATH
        fi
        echo 'Linux: usa una carpeta local o configura por tu cuenta la sincronización de Drive; Google Drive para escritorio no ofrece instalador oficial para Linux.'
        ;;
esac

case "$harness" in
    codex)
        command -v codex >/dev/null 2>&1 || { echo 'Falta Codex CLI; abre otra terminal y repite ./setup.sh.' >&2; exit 1; }
        codex --version >/dev/null ;;
    claude)
        command -v claude >/dev/null 2>&1 || { echo 'Falta Claude Code. Instálalo según https://code.claude.com/docs, ejecuta claude una vez y repite ./setup.sh.' >&2; exit 1; } ;;
    opencode)
        command -v opencode >/dev/null 2>&1 || { echo 'Falta OpenCode. Instálalo según https://opencode.ai/docs, configura un proveedor y repite ./setup.sh.' >&2; exit 1; } ;;
    custom)
        echo 'Agente personalizado: define harness_command en config.local.json al terminar (ver README).' ;;
esac

fi
if [ "$platform" = Darwin ]; then
    command -v ffprobe >/dev/null 2>&1 || brew install ffmpeg
fi

if [ ! -x .venv/bin/python ]; then
    if ! "$python_cmd" -m venv .venv; then
        if [ "$platform" = Linux ] && command -v apt-get >/dev/null 2>&1; then
            python_version=$("$python_cmd" -c 'import sys; print(f"{sys.version_info.major}.{sys.version_info.minor}")')
            install_linux_package "python$python_version-venv"
            "$python_cmd" -m venv .venv
        else
            echo 'No se pudo crear .venv; revisa que Python incluya el módulo venv.' >&2
            exit 1
        fi
    fi
fi
.venv/bin/python -c 'import sys; assert sys.version_info[:2] in ((3, 11), (3, 12))' || {
    echo 'El .venv existente usa una versión incompatible de Python; revísalo antes de repetir.' >&2
    exit 1
}
if [ "$platform" = Linux ]; then
    .venv/bin/python -m pip install --disable-pip-version-check torch --index-url https://download.pytorch.org/whl/cpu
fi
.venv/bin/python -m pip install --disable-pip-version-check -r requirements.txt
.venv/bin/python -m pip check
if [ "$skip_model" -eq 1 ]; then
    .venv/bin/python scripts/prepare_runtime.py --skip-model
else
    .venv/bin/python scripts/prepare_runtime.py
fi
.venv/bin/python scripts/smoke_runtime.py
if [ "$prepare_only" -eq 1 ]; then
    echo 'Dependencias preparadas y comprobadas. No se configuraron cuentas, carpeta ni inicio automático.'
    echo 'Para completar la instalación, ejecuta sh setup.sh sin --prepare-only y sigue EMPIEZA-AQUI.md.'
    exit 0
fi
if [ -z "$inbox_dir" ] && [ -f config.local.json ]; then
    inbox_dir=$(.venv/bin/python -c 'import json; print(json.load(open("config.local.json", encoding="utf-8"))["inbox_dir"])')
fi
if [ -z "$inbox_dir" ]; then
    if [ ! -t 0 ]; then
        echo 'Indica la carpeta local sincronizada con --inbox RUTA.' >&2
        exit 1
    fi
    printf 'Ruta local de la carpeta donde llegarán los videos: '
    IFS= read -r inbox_dir
fi
.venv/bin/python -m reel_skill_factory configure --inbox "$inbox_dir" --harness "$harness"
if [ "$harness" = codex ] && ! codex login status >/dev/null 2>&1; then
    if [ ! -t 0 ]; then echo 'Inicia sesión con codex login y repite el instalador.' >&2; exit 1; fi
    echo 'Completa el inicio de sesión de Codex.'
    codex login
fi
.venv/bin/python -m reel_skill_factory doctor
if [ "$autostart" -eq 1 ]; then
    if sh scripts/install-autostart.sh; then
        echo 'Instalación terminada. El trabajador y la bóveda arrancan solos al iniciar sesión.'
    else
        echo 'Instalación terminada, pero no se pudo activar el inicio automático.'
        echo 'Inicia .venv/bin/python -m reel_skill_factory watch y .venv/bin/python -m reel_skill_factory vault --serve, o repite sh scripts/install-autostart.sh.'
    fi
else
    echo 'Instalación terminada. Para procesar videos, inicia .venv/bin/python -m reel_skill_factory watch y abre .venv/bin/python -m reel_skill_factory vault --serve en otra sesión.'
fi
