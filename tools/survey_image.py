#!/usr/bin/env python3
"""Exploración cruda de una imagen de dispositivo, sin suponer el formato.

Recorre cada slot de 1,5 MiB e imprime lo observado; además busca sectores de
arranque fuera de esa rejilla para detectar desplazamientos.
"""
from __future__ import annotations

import collections
import hashlib
import struct
import sys

SECTOR = 512
SLOT = 0xC00 * SECTOR


def main(path: str) -> None:
    with open(path, "rb") as f:
        f.seek(0, 2)
        size = f.seek(0, 1)
        print(f"tamano {size} B, {size // SECTOR} sectores, {size // SLOT} slots de rejilla")

        sector0 = _read(f, 0, SECTOR)
        print("Sector 0, primeros 64:", sector0[:64].hex())
        print("Tabla MBR 0x1BE:", sector0[0x1BE:0x200].hex())

        print("\n== Por slot (primeros 130) ==")
        seen: dict[str, int] = {}
        for slot in range(min(130, size // SLOT)):
            base = slot * SLOT
            s = _read(f, base, SECTOR)
            meta = _read(f, base + 0xBFF * SECTOR, SECTOR)
            bps, spc, res, nfats, root, total, media, spf, spt, heads = struct.unpack(
                "<HBHBHHBHHH", s[11:28]
            )
            ebpb = s[38]
            serial = s[39:43].hex()
            label = s[43:54]
            fstype = s[54:62]
            image = _read(f, base, 2880 * SECTOR)
            h = hashlib.sha256(image).hexdigest()[:10]
            dup = f" DUP-de-{seen[h]}" if h in seen else ""
            seen.setdefault(h, slot)
            nz = sum(1 for i in range(0, len(image), SECTOR)
                     if image[i:i + SECTOR].strip(b"\0") and image[i:i + SECTOR].strip(b"\xf6"))
            meta_txt = meta[:48].split(b"\0")[0]
            maxb = meta[0x50:0x60].split(b"\0")[0]
            print(
                f"{slot:3d} @{base:#011x} j={s[0]:02x}{s[1]:02x}{s[2]:02x} oem={s[3:11]!r} "
                f"bps={bps} spc={spc} res={res} nf={nfats} root={root} tot={total} md={media:#x} "
                f"spf={spf} spt={spt} h={heads} eb={ebpb:#x} dirty={s[37]:#x} ser={serial} "
                f"lab={label!r} fs={fstype!r} sig={s[510:512].hex()} nz={nz} sha={h}{dup}\n"
                f"      meta={meta_txt!r} max={maxb!r} tail_after_image_nz="
                f"{_nonzero_tail(f, base)}"
            )

        print("\n== Boot sectors fuera de rejilla (alineados a sector) ==")
        found = collections.Counter()
        chunk = 1024 * 1024
        pos = 0
        off_grid = []
        while pos < size:
            data = _read(f, pos, min(chunk, size - pos))
            if data.strip(b"\0"):
                for i in range(0, len(data), SECTOR):
                    sec = data[i:i + SECTOR]
                    if len(sec) == SECTOR and sec[510:512] == b"\x55\xaa" and sec[0] in (0xEB, 0xE9):
                        lba = (pos + i) // SECTOR
                        found[lba % 0xC00] += 1
                        if lba % 0xC00:
                            off_grid.append(lba)
            pos += chunk
        print("residuo LBA mod 0xC00 -> cuenta:", found.most_common(20))
        print("primeros fuera de rejilla:", off_grid[:40])

        print("\n== Regiones no nulas (fusion a 1 MiB) ==")
        pos, start = 0, None
        regions = []
        while pos < size:
            data = _read(f, pos, min(chunk, size - pos))
            nz = bool(data.strip(b"\0"))
            if nz and start is None:
                start = pos
            if not nz and start is not None:
                regions.append((start, pos))
                start = None
            pos += chunk
        if start is not None:
            regions.append((start, size))
        for a, b in regions[:50]:
            print(f"  {a:#012x} - {b:#012x}  ({(b - a) / 1e6:.1f} MB)")


def _read(f, off: int, n: int) -> bytes:
    f.seek(off)
    return f.read(n)


def _nonzero_tail(f, base: int) -> int:
    tail = _read(f, base + 2880 * SECTOR, (0xBFF - 2880) * SECTOR)
    return sum(1 for i in range(0, len(tail), SECTOR) if tail[i:i + SECTOR].strip(b"\0"))


if __name__ == "__main__":
    main(sys.argv[1])
