#!/usr/bin/env sh
# Persistent background start for macOS (launchd) and Linux (systemd --user).
# Installs two user services: the inbox worker and the local vault.
#   sh scripts/install-autostart.sh            # install and start
#   sh scripts/install-autostart.sh --uninstall
set -eu
cd "$(dirname "$0")/.."
root=$(pwd)
python="$root/.venv/bin/python"
uninstall=0
[ "${1:-}" = "--uninstall" ] && uninstall=1
[ -x "$python" ] || [ "$uninstall" -eq 1 ] || { echo "Falta $python; ejecuta setup.sh primero." >&2; exit 1; }

# launchd/systemd start with a minimal PATH; keep the one where codex/claude were found.
service_path=${PATH}

xml_escape() { printf '%s' "$1" | sed -e 's/&/\&amp;/g' -e 's/</\&lt;/g' -e 's/>/\&gt;/g'; }

install_macos() {
    agents="$HOME/Library/LaunchAgents"
    logs="$root/.local-state/logs"
    mkdir -p "$agents" "$logs"
    for service in worker vault; do
        label="com.reel-skill-factory.$service"
        plist="$agents/$label.plist"
        launchctl bootout "gui/$(id -u)" "$plist" >/dev/null 2>&1 || true
        if [ "$uninstall" -eq 1 ]; then rm -f "$plist"; continue; fi
        if [ "$service" = worker ]; then args="<string>watch</string>"; else args="<string>vault</string><string>--serve</string>"; fi
        cat > "$plist" <<PLIST
<?xml version="1.0" encoding="UTF-8"?>
<!DOCTYPE plist PUBLIC "-//Apple//DTD PLIST 1.0//EN" "http://www.apple.com/DTDs/PropertyList-1.0.dtd">
<plist version="1.0"><dict>
  <key>Label</key><string>$label</string>
  <key>ProgramArguments</key><array>
    <string>$(xml_escape "$python")</string><string>-m</string><string>reel_skill_factory</string>$args
  </array>
  <key>EnvironmentVariables</key><dict>
    <key>PATH</key><string>$(xml_escape "$service_path")</string>
  </dict>
  <key>WorkingDirectory</key><string>$(xml_escape "$root")</string>
  <key>RunAtLoad</key><true/>
  <key>KeepAlive</key><true/>
  <key>StandardOutPath</key><string>$(xml_escape "$logs/$service.log")</string>
  <key>StandardErrorPath</key><string>$(xml_escape "$logs/$service.log")</string>
</dict></plist>
PLIST
        sleep 1
        launchctl bootstrap "gui/$(id -u)" "$plist" || { sleep 2; launchctl bootstrap "gui/$(id -u)" "$plist"; }
    done
}

install_linux() {
    command -v systemctl >/dev/null 2>&1 || { echo "systemd no está disponible; inicia los comandos manualmente." >&2; exit 1; }
    units="${XDG_CONFIG_HOME:-$HOME/.config}/systemd/user"
    mkdir -p "$units"
    for service in worker vault; do
        unit="reel-skill-$service.service"
        systemctl --user disable --now "$unit" >/dev/null 2>&1 || true
        if [ "$uninstall" -eq 1 ]; then rm -f "$units/$unit"; continue; fi
        if [ "$service" = worker ]; then args="watch"; else args="vault --serve"; fi
        cat > "$units/$unit" <<UNIT
[Unit]
Description=Reel Skill Factory $service

[Service]
WorkingDirectory=$root
Environment="PATH=$service_path"
ExecStart="$python" -m reel_skill_factory $args
Restart=on-failure
RestartSec=30

[Install]
WantedBy=default.target
UNIT
    done
    systemctl --user daemon-reload
    if [ "$uninstall" -eq 0 ]; then
        systemctl --user enable --now reel-skill-worker.service reel-skill-vault.service
        echo "Para que sigan activos sin sesión abierta: loginctl enable-linger $(id -un)"
    fi
}

case "$(uname -s)" in
    Darwin) install_macos ;;
    Linux) install_linux ;;
    *) echo "Sistema no soportado por este script; en Windows usa setup.ps1." >&2; exit 1 ;;
esac
if [ "$uninstall" -eq 1 ]; then echo "Inicio automático retirado."; else echo "Inicio automático activo. Bóveda: http://127.0.0.1:8766/"; fi
