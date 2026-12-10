#!/usr/bin/env bash
# Crea el paquete de Ubuntu y Debian. No necesita privilegios.
set -euo pipefail
cd "$(dirname "$(readlink -f "$0")")/.."
VERSION=$(python3 -c "import re;print(re.search(r'__version__ = \"(.+)\"',open('src/fbsimple/__init__.py').read()).group(1))")
ROOT=build/deb/floppybank_${VERSION}_all
rm -rf build/deb dist/*.deb
mkdir -p "$ROOT/DEBIAN" "$ROOT/opt/floppybank" "$ROOT/usr/bin" "$ROOT/usr/share/applications" dist
cp -r src/fbsimple "$ROOT/opt/floppybank/"
mkdir -p "$ROOT/opt/floppybank/floppybank"
cp src/floppybank/__init__.py "$ROOT/opt/floppybank/floppybank/"
for d in core fs formats analysis ops; do cp -r "src/floppybank/$d" "$ROOT/opt/floppybank/floppybank/"; done
cp src/floppybank/cli.py "$ROOT/opt/floppybank/floppybank/"
find "$ROOT/opt" -name '__pycache__' -type d -prune -exec rm -rf {} +
for s in 32 48 64 128 256; do
    d="$ROOT/usr/share/icons/hicolor/${s}x${s}/apps"; mkdir -p "$d"
    cp "src/fbsimple/assets/logo$s.png" "$d/floppybank.png"
done
mkdir -p "$ROOT/usr/share/icons/hicolor/scalable/apps"
cp src/fbsimple/assets/logo.svg "$ROOT/usr/share/icons/hicolor/scalable/apps/floppybank.svg"
cat > "$ROOT/usr/bin/floppybank-gui" <<'WRAP'
#!/bin/sh
PYTHONPATH=/opt/floppybank exec python3 -m fbsimple "$@"
WRAP
cat > "$ROOT/usr/bin/floppybank" <<'WRAP'
#!/bin/sh
PYTHONPATH=/opt/floppybank exec python3 -m floppybank.cli "$@"
WRAP
chmod 755 "$ROOT/usr/bin/floppybank-gui" "$ROOT/usr/bin/floppybank"
cat > "$ROOT/usr/share/applications/floppybank.desktop" <<'DESK'
[Desktop Entry]
Type=Application
Name=FloppyBank
Comment=Formatear y gestionar USB para emuladores de disquete Gotek
Exec=floppybank-gui
Icon=floppybank
Terminal=false
Categories=Utility;
DESK
SIZE=$(du -sk "$ROOT" | cut -f1)
cat > "$ROOT/DEBIAN/control" <<CTRL
Package: floppybank
Version: $VERSION
Section: utils
Priority: optional
Architecture: all
Depends: python3 (>= 3.8), python3-tk, python3-jeepney, udisks2, util-linux
Installed-Size: $SIZE
Maintainer: FloppyBank <noreply@localhost>
Description: Formatea y gestiona USB para emuladores de disquete Gotek
 Prepara un USB con 100 disquetes, permite copiar y mover ficheros
 entre posiciones y repara los discos dañados al conectarlos a Windows.
CTRL
dpkg-deb --root-owner-group --build "$ROOT" dist/ >/dev/null
ls -la dist/*.deb
