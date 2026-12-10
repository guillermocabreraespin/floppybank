#!/usr/bin/env python3
"""Adquisición forense de un dispositivo de bloques, estrictamente de solo lectura.

El dispositivo se abre con O_RDONLY: este script no contiene ninguna llamada de
escritura sobre él. Solo crea, en el destino indicado, una imagen, un JSON con
los metadatos y el hash SHA-256 de lo leído.

Uso:
    sudo python3 tools/forensic_acquire.py /dev/sdb SERIE_A salida.img

El segundo argumento (número de serie USB) es obligatorio: si no coincide con
el del dispositivo, el script se detiene sin leer nada.

Los bloques ilegibles se rellenan con ceros y quedan anotados en el JSON.
Los bloques a cero se guardan como huecos (fichero disperso) para ahorrar espacio;
el hash se calcula sobre el contenido lógico completo.
"""
from __future__ import annotations

import hashlib
import json
import os
import stat
import subprocess
import sys
import time
from pathlib import Path

CHUNK = 1024 * 1024
SECTOR = 512


def udev_props(dev: str) -> dict[str, str]:
    out = subprocess.run(
        ["udevadm", "info", "--query=property", dev],
        capture_output=True, text=True, check=True,
    ).stdout
    return dict(line.split("=", 1) for line in out.splitlines() if "=" in line)


def main() -> int:
    if len(sys.argv) != 4:
        print(__doc__)
        return 2
    dev, serial, out = sys.argv[1], sys.argv[2], Path(sys.argv[3])

    st = os.stat(dev)
    if not stat.S_ISBLK(st.st_mode):
        print(f"{dev} no es un dispositivo de bloques", file=sys.stderr)
        return 2
    props = udev_props(dev)
    real_serial = props.get("ID_SERIAL_SHORT", "")
    if real_serial != serial:
        print(f"Serie esperada {serial!r}, encontrada {real_serial!r}: abortado",
              file=sys.stderr)
        return 3
    if props.get("ID_BUS") != "usb" and props.get("ID_USB_DRIVER") != "usb-storage":
        print("El dispositivo no es USB: abortado", file=sys.stderr)
        return 3
    if out.exists():
        print(f"{out} ya existe: abortado", file=sys.stderr)
        return 4

    name = os.path.basename(os.path.realpath(dev))
    sectors = int(Path(f"/sys/block/{name}/size").read_text())
    size = sectors * SECTOR

    fd = os.open(dev, os.O_RDONLY)  # Solo lectura: nunca O_RDWR.
    bad: list[dict[str, int]] = []
    digest = hashlib.sha256()
    nonzero = 0
    started = time.time()
    zero = bytes(CHUNK)
    try:
        with open(out, "wb") as img:
            pos = 0
            while pos < size:
                want = min(CHUNK, size - pos)
                try:
                    os.lseek(fd, pos, os.SEEK_SET)
                    data = os.read(fd, want)
                    if len(data) != want:
                        raise OSError(f"lectura corta: {len(data)}/{want}")
                except OSError as exc:
                    bad.append({"offset": pos, "length": want, "error": str(exc)})  # type: ignore[dict-item]
                    data = bytes(want)
                digest.update(data)
                if data == zero[:len(data)]:
                    img.seek(len(data), os.SEEK_CUR)
                else:
                    img.write(data)
                    nonzero += len(data)
                pos += want
                if pos % (64 * CHUNK) == 0 or pos == size:
                    pct = 100 * pos / size
                    rate = pos / max(time.time() - started, 0.001) / 1e6
                    print(f"\r{pct:6.2f}%  {pos/1e9:6.2f}/{size/1e9:.2f} GB  {rate:5.1f} MB/s",
                          end="", flush=True)
            img.truncate(size)
    finally:
        os.close(fd)
    print()

    meta = {
        "device": dev,
        "serial": real_serial,
        "vendor": props.get("ID_VENDOR"),
        "model": props.get("ID_MODEL"),
        "usb_id": f"{props.get('ID_VENDOR_ID')}:{props.get('ID_MODEL_ID')}",
        "fs_type": props.get("ID_FS_TYPE"),
        "fs_label": props.get("ID_FS_LABEL"),
        "fs_uuid": props.get("ID_FS_UUID"),
        "sectors": sectors,
        "size_bytes": size,
        "sha256": digest.hexdigest(),
        "nonzero_bytes": nonzero,
        "bad_regions": bad,
        "acquired_at": time.strftime("%Y-%m-%dT%H:%M:%S%z"),
        "duration_s": round(time.time() - started, 1),
    }
    meta_path = out.with_suffix(out.suffix + ".json")
    meta_path.write_text(json.dumps(meta, indent=2, ensure_ascii=False))

    uid, gid = os.environ.get("SUDO_UID"), os.environ.get("SUDO_GID")
    if uid and gid:
        for path in (out, meta_path, out.parent):
            os.chown(path, int(uid), int(gid))
    print(f"SHA-256: {meta['sha256']}")
    print(f"Regiones ilegibles: {len(bad)}")
    print(f"Imagen: {out}\nMetadatos: {meta_path}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
