#!/usr/bin/env python3
"""Reconstruye disquetes con FAT y raíz borradas por un formateo rápido. Solo lee.

Lo que sobrevive: el área de datos. Las subcarpetas se reconocen porque empiezan por
las entradas «.» y «..», y dan el primer clúster y el tamaño de cada fichero. Se supone
que cada fichero es contiguo (así los escribe el control de la máquina), y se comprueba:
dos ficheros no pueden solaparse, y donde hay respaldo, el contenido debe coincidir.

Lo que no sobrevive: los nombres de las carpetas de la raíz (estaban en la raíz) ni los
ficheros de la raíz, salvo los que se pueden identificar por su contenido, como INFO.
"""
from __future__ import annotations

import hashlib
import json
import os
import struct
import sys

SECTOR = 512
SLOT = 0xC00 * SECTOR
DATA_START = 33  # Formato de 1,44 MB
CLUSTERS = 2847


def cluster_off(c: int) -> int:
    return (DATA_START + c - 2) * SECTOR


def parse_dir(raw: bytes) -> list[dict]:
    out = []
    for i in range(0, len(raw), 32):
        e = raw[i : i + 32]
        if e[0] == 0:
            break
        if e[11] & 0x3F == 0x0F:
            continue
        name = e[:8].decode("cp850", "replace").rstrip()
        ext = e[8:11].decode("cp850", "replace").rstrip()
        out.append({
            "deleted": e[0] == 0xE5,
            "name": name + ("." + ext if ext else ""),
            "attr": e[11],
            "wtime": struct.unpack_from("<H", e, 22)[0],
            "wdate": struct.unpack_from("<H", e, 24)[0],
            "cluster": struct.unpack_from("<H", e, 26)[0],
            "size": struct.unpack_from("<I", e, 28)[0],
        })
    return out


def is_dir_cluster(sec: bytes, cluster: int) -> bool:
    return (
        sec[:11] == b".          " and sec[11] & 0x10 and struct.unpack_from("<H", sec, 26)[0] == cluster
        and sec[32:43] == b"..         " and sec[43] & 0x10
    )


def known_files(root: str) -> dict[str, list[str]]:
    out: dict[str, list[str]] = {}
    for dp, _, fs in os.walk(root):
        for n in fs:
            if n.lower().endswith((".zip", ".dsk")):
                continue
            p = os.path.join(dp, n)
            with open(p, "rb") as f:
                out.setdefault(hashlib.sha256(f.read()).hexdigest(), []).append(os.path.relpath(p, root))
    return out


def analyze_slot(area: bytes, known: dict[str, list[str]]) -> dict:
    """``area`` es la imagen de 1,44 MB de la posición."""
    dirs = {}
    for c in range(2, CLUSTERS + 2):
        o = cluster_off(c)
        if is_dir_cluster(area[o : o + SECTOR], c):
            dirs[c] = parse_dir(area[o : o + SECTOR * 4])
    files, used, overlaps = [], {}, []
    children = set()
    for c, entries in dirs.items():
        for e in entries:
            if e["name"] in (".", "..") or e["attr"] & 0x08:
                continue
            if e["attr"] & 0x10:
                children.add(e["cluster"])
                continue
            count = (e["size"] + SECTOR - 1) // SECTOR
            data = area[cluster_off(e["cluster"]) : cluster_off(e["cluster"]) + e["size"]] if e["cluster"] >= 2 else b""
            digest = hashlib.sha256(data).hexdigest()
            rec = {**e, "dir": c, "sha256": digest, "match": known.get(digest, [])[:3]}
            files.append(rec)
            if not e["deleted"]:
                for k in range(e["cluster"], e["cluster"] + count):
                    if k in used:
                        overlaps.append((e["name"], used[k]))
                    used[k] = e["name"]
    # Carpetas colgando de la raíz: su «..» apunta a 0, y no son hijas de otra carpeta.
    roots = sorted(c for c in dirs if c not in children and struct.unpack_from("<H", area, cluster_off(c) + 32 + 26)[0] == 0)
    # Ficheros sueltos de la raíz: INFO se reconoce por su forma.
    info = None
    head = area[cluster_off(2) : cluster_off(2) + 82]
    if head[:1] == b" " and 2 not in used and head[42:46] in (b"CC90", b"EC88"):
        info = head
    free_data = [c for c in range(2, CLUSTERS + 2) if c not in used and c not in dirs and area[cluster_off(c) : cluster_off(c) + SECTOR].strip(b"\0").strip(b"\xf6")]
    return {"dirs": dirs, "roots": roots, "files": files, "overlaps": overlaps, "info": info, "orphans": free_data}


def main() -> int:
    image, backups = sys.argv[1], sys.argv[2]
    known = known_files(backups)
    with open(image, "rb") as f:
        total = min(os.path.getsize(image) // SLOT, 130)
        report = []
        for s in range(total):
            f.seek(s * SLOT)
            area = f.read(2880 * SECTOR)
            r = analyze_slot(area, known)
            has = r["files"] or r["info"] or r["orphans"]
            if not has:
                continue
            live = [x for x in r["files"] if not x["deleted"]]
            matched = sum(1 for x in live if x["match"])
            srcs = {}
            for x in live:
                for m in x["match"]:
                    key = m.split("/")[1] if m.startswith("discos backup/") else m
                    srcs[key] = srcs.get(key, 0) + 1
            best = sorted(srcs.items(), key=lambda kv: -kv[1])[:3]
            print(
                f"pos {s:3d}: carpetas {len(r['dirs']):2d} raíz {len(r['roots']):2d} ficheros {len(live):3d} "
                f"bytes {sum(x['size'] for x in live):7d} coinciden {matched:3d} solapes {len(r['overlaps'])} "
                f"INFO {r['info'][:2] if r['info'] else '-'} huérfanos {len(r['orphans']):4d} {best}"
            )
            report.append({"slot": s, "roots": r["roots"], "files": [
                {k: x[k] for k in ("name", "size", "cluster", "dir", "attr", "wdate", "deleted", "sha256", "match")} for x in r["files"]
            ], "orphans": len(r["orphans"])})
    if len(sys.argv) > 3:
        with open(sys.argv[3], "w", encoding="utf-8") as out:
            json.dump(report, out, indent=1, ensure_ascii=False)
    return 0


if __name__ == "__main__":
    sys.exit(main())
