#!/usr/bin/env python3
"""Guarda los disquetes de un banco en carpetas por posición, y verifica lo escrito.

Uso: backup_by_position.py IMAGEN_BANCO DESTINO RESPALDOS_ANTERIORES INFORME.json TEXTO_ORIGEN

Cada posición con datos queda en ``Posicion_NNN_tipo/`` con la imagen exacta del disquete
y sus ficheros sueltos. Nada se sobrescribe: falla si el destino ya existe.
"""
from __future__ import annotations

import hashlib
import json
import os
import sys
import time

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "src"))

from fbsimple.app import safe_name  # noqa: E402
from fbsimple.fat12 import Volume  # noqa: E402

SECTOR = 512
SLOT = 0xC00 * SECTOR
COUNT = 100
IMAGE = 2880 * SECTOR


def to_epoch(wdate: int, wtime: int) -> float | None:
    try:
        return time.mktime((1980 + (wdate >> 9), (wdate >> 5) & 15, wdate & 31, wtime >> 11, (wtime >> 5) & 63, (wtime & 31) * 2, 0, 0, -1))
    except (OverflowError, ValueError):
        return None


def sha(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def write_synced(path: str, data: bytes) -> None:
    with open(path, "xb") as f:
        f.write(data)
        f.flush()
        os.fsync(f.fileno())


def read_uncached(path: str) -> bytes:
    """Relee desde el USB: sin esto se leería la memoria del ordenador."""
    fd = os.open(path, os.O_RDONLY)
    try:
        os.posix_fadvise(fd, 0, 0, os.POSIX_FADV_DONTNEED)
        out = bytearray()
        while True:
            chunk = os.read(fd, 1 << 20)
            if not chunk:
                return bytes(out)
            out += chunk
    finally:
        os.close(fd)


def params_of(root: str) -> dict[str, str]:
    out = {}
    for d in sorted(os.listdir(root)):
        for dp, _, fs in os.walk(os.path.join(root, d)):
            if "PARAM.BIN" in fs:
                with open(os.path.join(dp, "PARAM.BIN"), "rb") as f:
                    out[sha(f.read())] = os.path.relpath(os.path.join(dp, "PARAM.BIN"), root).split(os.sep + "SGM")[0]
    return out


def main() -> int:
    image, dest, old_root, report_path, origin = sys.argv[1:6]
    meta = {x["position"]: x for x in json.load(open(report_path, encoding="utf-8"))}
    old_params = params_of(old_root)
    os.mkdir(dest)
    rows, sums, mapping = [], [], {}
    with open(image, "rb") as src:
        for pos in range(COUNT):
            src.seek(pos * SLOT)
            data = src.read(IMAGE)
            vol = Volume(data)
            entries = vol.walk()
            if not entries:
                continue
            info = meta.get(pos, {})
            kind = info.get("kind", "programas")
            folders = [f["name"] for f in info.get("folders", [])]
            if kind == "sistema":
                label = "sistema"
            elif kind == "solo INFO":
                label = "solo_INFO"
            else:
                label = "programas_" + "-".join(sorted(folders, key=lambda n: (len(n), n)))
            name = "Posicion_%03d_%s" % (pos, label)
            folder = os.path.join(dest, name)
            os.mkdir(folder)
            img_name = "disquete_posicion_%03d.img" % pos
            write_synced(os.path.join(folder, img_name), data)
            sums.append((sha(data), name + "/" + img_name))
            stamps = []
            files_root = os.path.join(folder, "ficheros")
            os.mkdir(files_root)
            count = size = 0
            for e in entries:
                rel = [safe_name(p) for p in e.path.split("/")]
                target = os.path.join(files_root, *rel)
                if e.is_dir:
                    os.makedirs(target, exist_ok=True)
                else:
                    os.makedirs(os.path.dirname(target), exist_ok=True)
                    content = vol.read_file(e)
                    write_synced(target, content)
                    sums.append((sha(content), name + "/ficheros/" + "/".join(rel)))
                    count += 1
                    size += len(content)
                    if e.name == "PARAM.BIN" and sha(content) in old_params:
                        mapping.setdefault(old_params[sha(content)], []).append("%03d/%s" % (pos, e.path.split("/")[0]))
                when = to_epoch(e.wdate, e.wtime)
                if when is not None:
                    stamps.append((target, when))
            # Las fechas de carpetas se fijan al final: crear ficheros dentro las cambia.
            for target, when in stamps:
                try:
                    os.utime(target, (when, when))
                except OSError:
                    pass
            rows.append({
                "position": pos, "folder": name, "kind": kind, "files": count, "bytes": size,
                "folders": info.get("folders", []),
            })

    empty = [p for p in range(COUNT) if p not in {r["position"] for r in rows}]
    deduced = [r["position"] for r in rows if any(f["origin"] == "deducido" for f in r["folders"])]
    lines = [
        "DISCOS RESTAURADOS, POR POSICION",
        "",
        origin,
        "",
        "Posicion_NNN indica en que posicion del emulador estaba cada disquete.",
        "Cada carpeta contiene:",
        "  disquete_posicion_NNN.img  Imagen exacta de 1,44 MB. Es la copia buena para restaurar:",
        "                             conserva la etiqueta y los atributos ocultos.",
        "  ficheros/                  Los mismos ficheros, para consultarlos. Aqui INFO deja de estar oculto.",
        "",
        "Para restaurar uno: en FloppyBank, elija la posicion y pulse Importar imagen.",
        "",
        "Posiciones con datos: %d. Vacias, sin carpeta: %s" % (len(rows), ", ".join(str(p) for p in empty)),
        "",
        "ATENCION",
        "- Nombres de carpeta deducidos, no originales, en las posiciones: %s." % ", ".join(str(p) for p in deduced),
        "  Se perdieron con un formateo. El contenido es exacto.",
        "- Posiciones 92 y 99 (sistema): KONST.BIN y KALIB.BIN difieren de los de anteriores_FLOPPYnnn/FLOPPY000.",
        "",
        "POSICIONES",
    ]
    for r in rows:
        lines.append("  %3d  %-34s %3d ficheros  %7d B" % (r["position"], r["folder"], r["files"], r["bytes"]))
    lines += ["", "RELACION CON LAS COPIAS ANTERIORES (por contenido de PARAM.BIN)"]
    for old in sorted(old_params.values()):
        lines.append("  %-28s -> %s" % (old.replace(os.sep, "/"), ", ".join(mapping.get(old, ["no esta"]))))
    write_synced(os.path.join(dest, "LEEME.txt"), ("\r\n".join(lines) + "\r\n").encode("utf-8"))
    write_synced(os.path.join(dest, "SHA256SUMS.txt"), "".join("%s  %s\n" % s for s in sums).encode("ascii", "replace"))

    # Verificación sobre lo realmente escrito.
    bad = 0
    for digest, rel in sums:
        if sha(read_uncached(os.path.join(dest, *rel.split("/")))) != digest:
            print("MAL", rel)
            bad += 1
    print("posiciones", len(rows), "ficheros verificados", len(sums), "errores", bad)
    print("vacias", empty)
    print("deducidos", deduced)
    print("anteriores sin equivalente:", [k for k in old_params.values() if k not in mapping])
    return 1 if bad else 0


if __name__ == "__main__":
    sys.exit(main())
