#!/usr/bin/env bash
# Instalación local en Ubuntu. No requiere privilegios ni toca el sistema.
set -euo pipefail
cd "$(dirname "$(readlink -f "$0")")"
ROOT="$PWD"

python3 -c 'import sys; sys.exit(sys.version_info < (3, 11))' || {
    echo "Se necesita Python 3.11 o superior" >&2; exit 1; }
python3 -m venv --help >/dev/null 2>&1 || {
    echo "Falta el módulo venv: sudo apt install python3-venv" >&2; exit 1; }

python3 -m venv .venv
.venv/bin/pip install --quiet --upgrade pip
.venv/bin/pip install --quiet -e ".[gui]"

if ! /sbin/ldconfig -p 2>/dev/null | grep -q libxcb-cursor; then
    echo "Aviso: Qt necesita libxcb-cursor0. Instálelo con: sudo apt install libxcb-cursor0" >&2
fi

APPS="${XDG_DATA_HOME:-$HOME/.local/share}/applications"
mkdir -p "$APPS"
cat > "$APPS/floppybank.desktop" <<DESKTOP
[Desktop Entry]
Type=Application
Name=FloppyBank
Comment=Formatear y gestionar USB para emuladores de disquete Gotek
Exec="$ROOT/.venv/bin/floppybank-gui"
Icon=$ROOT/src/fbsimple/assets/logo256.png
Terminal=false
Categories=Utility;
DESKTOP

echo "Instalado. Ejecute: $ROOT/.venv/bin/floppybank-gui"
