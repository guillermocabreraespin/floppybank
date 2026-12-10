#!/usr/bin/env bash
# Compila el instalador de Windows en Linux. Requiere Wine, msiextract y en build/dl/:
#   python-3.4.4.msi            https://www.python.org/ftp/python/3.4.4/
#   innosetup-5.6.1-unicode.exe https://files.jrsoftware.org/is/5/
set -euo pipefail
cd "$(dirname "$(readlink -f "$0")")/.."
# winemenubuilder desactivado: si no, Wine añade al menú de Linux los accesos del instalador.
export WINEPREFIX="$PWD/build/wine" WINEDEBUG=-all WINEDLLOVERRIDES="mscoree,mshtml=;winemenubuilder.exe=d"
PY=build/py34
[ -x "$PY/python.exe" ] || { mkdir -p "$PY"; msiextract --directory "$PY" build/dl/python-3.4.4.msi >/dev/null; }
ISCC="$WINEPREFIX/drive_c/inno/ISCC.exe"
[ -f "$ISCC" ] || wine build/dl/innosetup-5.6.1-unicode.exe /VERYSILENT /SUPPRESSMSGBOXES /NORESTART '/DIR=C:\inno'

rm -rf build/win dist/*Setup.exe
mkdir -p build/win/python/Lib build/win/python/DLLs dist
for f in python.exe pythonw.exe python34.dll msvcr100.dll LICENSE.txt; do cp "$PY/$f" build/win/python/; done
cp -r "$PY/Lib/." build/win/python/Lib/
for d in test idlelib lib2to3 ensurepip distutils pydoc_data turtledemo tkinter/test unittest/test ctypes/test sqlite3/test site-packages venv; do
    rm -rf "build/win/python/Lib/$d"
done
find build/win/python/Lib -name '__pycache__' -type d -prune -exec rm -rf {} +
for f in _tkinter.pyd _ctypes.pyd _socket.pyd select.pyd _bz2.pyd _lzma.pyd unicodedata.pyd pyexpat.pyd _hashlib.pyd tcl86t.dll tk86t.dll; do
    [ -f "$PY/DLLs/$f" ] && cp "$PY/DLLs/$f" build/win/python/DLLs/
done
cp -r "$PY/tcl" build/win/python/tcl
rm -rf build/win/python/tcl/tix* build/win/python/tcl/tk8.6/demos build/win/python/tcl/tcl8/*/http* || true

cp -r src/fbsimple build/win/fbsimple
find build/win/fbsimple -name '__pycache__' -type d -prune -exec rm -rf {} +
cp packaging/FloppyBank.pyw build/win/
wine build/win/python/python.exe -m compileall -q build/win/fbsimple build/win/python/Lib >/dev/null || true

(cd packaging && wine "$ISCC" /Q floppybank.iss)
ls -la dist/*Setup.exe
