"""Bancos sintéticos reproducibles. No dependen de muestras físicas."""
from __future__ import annotations

import hashlib
from pathlib import Path

import pytest

from floppybank.core.layout import (
    GEOMETRY_BY_KEY,
    META_SECTOR,
    SECTOR_SIZE,
    SLOT_BYTES,
)
from floppybank.fs.fatformat import Fat12Builder, TreeNode, format_image, vendor_label
from floppybank.ops.slots import build_max_block, build_meta_sector

G1440 = GEOMETRY_BY_KEY["1440"]
KEBA_LABEL = b"KEBA\x00.BIN\x00\x00"
KEBA_BOOT_OEM = b"BMK  3.3"


def pseudo_random(seed: str, n: int) -> bytes:
    out = bytearray()
    counter = 0
    while len(out) < n:
        out += hashlib.sha256(f"{seed}:{counter}".encode()).digest()
        counter += 1
    return bytes(out[:n])


def keba_boot() -> bytes:
    """Boot con la forma del original: sin EBPB y OEM de la máquina."""
    import struct

    s = bytearray(SECTOR_SIZE)
    s[0:3] = b"\xeb\x34\x90"
    s[3:11] = KEBA_BOOT_OEM
    struct.pack_into("<HBHBHHBHHH", s, 11, 512, 1, 1, 2, 224, 2880, 0xF0, 9, 18, 2)
    s[510:512] = b"\x55\xaa"
    return bytes(s)


def keba_image(seed: str = "a", sizes: tuple[int, ...] = (3000, 12000)) -> bytes:
    b = Fat12Builder(G1440, keba_boot(), fill=0)
    b.add_volume_label(KEBA_LABEL)
    b.add_node(TreeNode(name="INFO", data=b" 1" + b" " * 80, attr=0x03))
    for i, n in enumerate(sizes):
        b.add_node(TreeNode(name=f"FILE{i}.BIN", data=pseudo_random(f"{seed}{i}", n), attr=0x00))
    return b.finish()


def build_bank(path: Path, count: int = 5, capacity_slots: int = 12) -> Path:
    """Banco como el que deja el gestor: rejilla, metadatos, terminador y MAX BLOCK."""
    with open(path, "wb") as f:
        f.truncate(capacity_slots * SLOT_BYTES)
    with open(path, "r+b") as f:
        for slot in range(count):
            f.seek(slot * SLOT_BYTES)
            f.write(format_image(G1440, vendor_label(slot)))
            f.seek(slot * SLOT_BYTES + META_SECTOR * SECTOR_SIZE)
            meta = build_meta_sector(slot, when=1_700_000_000)
            if slot == 0:
                meta = build_max_block(meta, count)
            f.write(meta)
        # Terminador
        f.seek((count - 1) * SLOT_BYTES)
        prev = bytearray(f.read(SECTOR_SIZE))
        prev[0:3] = b"\0\0\0"
        f.seek(count * SLOT_BYTES)
        f.write(prev)
    return path


def put_image(path: Path, slot: int, image: bytes) -> None:
    with open(path, "r+b") as f:
        f.seek(slot * SLOT_BYTES)
        f.write(image)


def poke(path: Path, offset: int, data: bytes) -> None:
    with open(path, "r+b") as f:
        f.seek(offset)
        f.write(data)


@pytest.fixture
def bank_path(tmp_path: Path) -> Path:
    return build_bank(tmp_path / "bank.img")
