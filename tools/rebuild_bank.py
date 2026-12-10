#!/usr/bin/env python3
"""Reconstruye un banco cuya FAT y raíz borró un formateo rápido, sin tocar el área de datos.

Uso: rebuild_bank.py ORIGEN.img DESTINO.img RESPALDOS ORIGINAL_SISTEMA.img INFORME.json

El destino debe ser una copia escribible del USB final; solo se escriben sus primeras
101 posiciones. Lo que no se puede saber (nombre de una carpeta sin respaldo) se deduce
con una regla fija y se anota en el informe como deducido.
"""
from __future__ import annotations

import hashlib
import json
import os
import struct
import sys

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "src"))
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

from rescue_quickformat import CLUSTERS, DATA_START, SECTOR, SLOT, analyze_slot, cluster_off, known_files  # noqa: E402

from fbsimple.bank import Bank, ImageDisk  # noqa: E402
from fbsimple.fat12 import Volume, make_entry  # noqa: E402

COUNT = 100
FAT1, FAT2, ROOT = 1, 10, 19
SYSTEM_FILES = ("INFO", "EBIAS.BIN", "KONST.BIN", "KALIB.BIN")
LABEL = b"KEBA\x00.BIN\x00\x00"


def set_fat(fat: bytearray, c: int, value: int) -> None:
    off = c + c // 2
    if c & 1:
        fat[off] = (fat[off] & 0x0F) | ((value & 0x0F) << 4)
        fat[off + 1] = (value >> 4) & 0xFF
    else:
        fat[off] = value & 0xFF
        fat[off + 1] = (fat[off + 1] & 0xF0) | ((value >> 8) & 0x0F)


def chain(fat: bytearray, start: int, count: int) -> None:
    for i in range(count):
        set_fat(fat, start + i, 0xFFF if i == count - 1 else start + i + 1)


def assemble(area: bytes, boot: bytes, root_entries: list[bytes], chains: list[tuple[int, int]]) -> bytes:
    """Imagen final: las FAT y la raíz son nuevas; todo lo demás, intacto."""
    img = bytearray(area)
    img[: SECTOR] = boot
    fat = bytearray(9 * SECTOR)
    fat[0:3] = b"\xf0\xff\xff"
    for start, count in chains:
        chain(fat, start, count)
    img[FAT1 * SECTOR : (FAT1 + 9) * SECTOR] = fat
    img[FAT2 * SECTOR : (FAT2 + 9) * SECTOR] = fat
    root = bytearray(14 * SECTOR)
    for i, e in enumerate(root_entries):
        root[i * 32 : i * 32 + 32] = e
    img[ROOT * SECTOR : (ROOT + 14) * SECTOR] = root
    return bytes(img)


def backup_names(root: str) -> dict[str, list[tuple[int, str]]]:
    """Hash de cada PARAM.BIN -> [(posición, nombre de carpeta)] en los respaldos."""
    out: dict[str, list[tuple[int, str]]] = {}
    base = os.path.join(root, "discos backup")
    for d in sorted(os.listdir(base)):
        if not d.startswith("FLOPPY"):
            continue
        pos = int(d[6:])
        for sub in sorted(os.listdir(os.path.join(base, d))):
            p = os.path.join(base, d, sub, "SGM", "PARAM.BIN")
            if os.path.isfile(p):
                with open(p, "rb") as f:
                    out.setdefault(hashlib.sha256(f.read()).hexdigest(), []).append((pos, sub))
    return out


def folder_stamp(area: bytes, cluster: int) -> tuple[int, int]:
    """Fecha de una carpeta: la de su entrada «.», o la de su primer hijo si está a cero."""
    o = cluster_off(cluster)
    for off in (o, o + 64):
        wtime, wdate = struct.unpack_from("<HH", area, off + 22)
        if wdate:
            return wtime, wdate
    return 0, 0x21  # 1980-01-01


def rebuild_program_disk(slot: int, area: bytes, boot: bytes, names: dict, known: dict) -> tuple[bytes, dict]:
    r = analyze_slot(area, known)
    live = [f for f in r["files"] if not f["deleted"]]
    if r["overlaps"]:
        raise SystemExit(f"Posición {slot}: ficheros solapados {r['overlaps']}")

    # Los directorios deben caber en un clúster; si no, la suposición de contigüidad no basta.
    for c, entries in r["dirs"].items():
        if len(entries) >= 16:
            raise SystemExit(f"Posición {slot}: la carpeta del clúster {c} ocupa más de un clúster")

    chains = [(c, 1) for c in r["dirs"]]
    for f in live:
        if f["cluster"] >= 2 and f["size"]:
            chains.append((f["cluster"], (f["size"] + SECTOR - 1) // SECTOR))

    root_entries = [make_entry(LABEL, 0x28, 0, 0, 0, 0)]
    info_at = None
    if r["info"] is not None:
        info_at = 2
    else:
        # Sin INFO en el clúster 2: se busca en los clústeres que no pertenecen a ningún fichero.
        for c in r["orphans"]:
            head = area[cluster_off(c) : cluster_off(c) + 82]
            if head[:1] == b" " and head[42:46] in (b"CC90", b"EC88"):
                info_at = c
                break
    info_text = None
    if info_at is not None:
        info_text = area[cluster_off(info_at) : cluster_off(info_at) + 82]
        wtime, wdate = folder_stamp(area, r["roots"][0]) if r["roots"] else (0, 0x21)
        root_entries.append(make_entry(b"INFO       ", 0x03, info_at, 82, wtime, wdate))
        chains.append((info_at, 1))

    folders = []
    taken: set[str] = set()
    pending = []
    for c in r["roots"]:
        param = next((f for f in live if f["name"] == "PARAM.BIN" and _under(f["dir"], c, r)), None)
        name = None
        origin = "deducido"
        if param is not None:
            options = names.get(param["sha256"], [])
            same = [n for p, n in options if p == slot]
            pick = same or [n for _, n in options]
            for candidate in pick:
                if candidate not in taken:
                    name, origin = candidate, "respaldo"
                    break
        if name is None:
            pending.append(c)
        else:
            taken.add(name)
        folders.append({"cluster": c, "name": name, "origin": origin})
    # Regla para las demás: el número libre más bajo, en orden de escritura.
    n = 1
    for folder in folders:
        if folder["name"] is None:
            while str(n) in taken:
                n += 1
            folder["name"] = str(n)
            taken.add(str(n))

    for folder in sorted(folders, key=lambda x: x["cluster"]):
        wtime, wdate = folder_stamp(area, folder["cluster"])
        raw = folder["name"].upper().encode("ascii").ljust(8, b" ") + b"   "
        root_entries.append(make_entry(raw, 0x10, folder["cluster"], 0, wtime, wdate))

    image = assemble(area, boot, root_entries, chains)
    return image, {
        "position": slot,
        "kind": "programas" if folders else "solo INFO",
        "info": bool(info_text),
        "folders": [{"name": f["name"], "origin": f["origin"]} for f in sorted(folders, key=lambda x: x["cluster"])],
        "files": len(live),
        "files_in_backups": sum(1 for f in live if f["match"]),
        "params_not_in_backups": [f["sha256"][:12] for f in live if f["name"] == "PARAM.BIN" and not f["match"]],
    }


def _under(directory: int, root: int, r: dict) -> bool:
    """¿La carpeta ``directory`` cuelga de ``root``?"""
    seen = set()
    current = directory
    while current not in seen:
        if current == root:
            return True
        seen.add(current)
        parents = [c for c, es in r["dirs"].items() if any(e["cluster"] == current and e["attr"] & 0x10 and e["name"] not in (".", "..") for e in es)]
        if not parents:
            return False
        current = parents[0]
    return False


def rebuild_system_disk(slot: int, area: bytes, boot: bytes, original: bytes) -> tuple[bytes, dict]:
    """Disco de sistema: sin subcarpetas. Su disposición se toma del disco original intacto."""
    vol = Volume(original)
    root_entries = [make_entry(LABEL, 0x28, 0, 0, 0, 0)]
    chains = []
    identical = []
    differ = []
    for name in SYSTEM_FILES:
        e = vol.find(name)
        count = (e.size + SECTOR - 1) // SECTOR
        chains.append((e.cluster, count))
        raw = name.split(".")[0].ljust(8).encode() + (name.split(".")[1] if "." in name else "").ljust(3).encode()
        root_entries.append(make_entry(raw, e.attr, e.cluster, e.size, e.wtime, e.wdate))
        here = area[cluster_off(e.cluster) : cluster_off(e.cluster) + e.size]
        (identical if here == vol.read_file(e) else differ).append(name)
    image = assemble(area, boot, root_entries, chains)
    return image, {"position": slot, "kind": "sistema", "identical_to_original": identical, "differs_from_original": differ, "info": True, "files": 4}


def main() -> int:
    source, dest, backups, original_path, report_path = sys.argv[1:6]
    known = known_files(backups)
    names = backup_names(backups)
    with open(original_path, "rb") as f:
        f.seek(300 * SLOT)
        original = f.read(2880 * SECTOR)
    disk = ImageDisk(dest)
    bank = Bank(disk)
    report = []
    with open(source, "rb") as src:
        def area_of(s: int) -> bytes:
            src.seek(s * SLOT)
            return src.read(2880 * SECTOR)

        boot0 = bytearray(area_of(0)[:SECTOR])
        boot0[0x25] &= 0xFE  # Marca de «volumen en uso» que puso Linux al montar.
        boot = bytes(boot0)
        for s in range(COUNT):
            area = area_of(s)
            r = analyze_slot(area, known)
            head = area[cluster_off(2) : cluster_off(2) + 82]
            if s == 0:
                # Su raíz y su FAT están intactas: copia exacta.
                image = boot + area[SECTOR:]
                info = {"position": 0, "kind": "programas", "exact_copy": True, "info": True, "files": 8,
                        "folders": [{"name": "156", "origin": "raíz original"}]}
            elif head[:2] == b" 1" and not r["dirs"]:
                image, info = rebuild_system_disk(s, area, boot, original)
            elif r["dirs"] or r["info"] is not None:
                image, info = rebuild_program_disk(s, area, boot, names, known)
            else:
                bank.format_slot(s)
                report.append({"position": s, "kind": "vacío"})
                continue
            # Comprobación antes de escribir: el área de datos no ha cambiado.
            if image[DATA_START * SECTOR :] != area[DATA_START * SECTOR :]:
                raise SystemExit(f"Posición {s}: el área de datos ha cambiado")
            bank.write_image(s, image, verify=True)
            report.append(info)
        bank.write_terminator(COUNT)
        bank.write_count(COUNT)
        disk.flush()
    disk.close()
    with open(report_path, "w", encoding="utf-8") as out:
        json.dump(report, out, indent=1, ensure_ascii=False)
    print(f"Reconstruidas {sum(1 for x in report if x['kind'] != 'vacío')} posiciones; {sum(1 for x in report if x['kind'] == 'vacío')} vacías")
    print("Clústeres:", CLUSTERS)
    return 0


if __name__ == "__main__":
    sys.exit(main())
