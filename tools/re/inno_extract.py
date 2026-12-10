#!/usr/bin/env python3
"""Extrae un instalador Inno Setup 5.5 sin ejecutarlo. Solo biblioteca estándar.

Uso: python3 -I tools/re/inno_extract.py INSTALADOR.exe CARPETA_SALIDA

Cada fichero se comprueba contra el SHA-1 que guarda el propio instalador. Se ha
probado con USB_Floppy_Emulator_1.40i.exe; otras versiones de Inno pueden diferir.
"""
import datetime
import hashlib
import lzma
import struct
import sys
from pathlib import Path


def raw_lzma(buf):
    b = buf[0]
    lc = b % 9
    b //= 9
    lp, pb = b % 5, b // 5
    dict_size = struct.unpack("<I", buf[1:5])[0]
    dec = lzma.LZMADecompressor(
        format=lzma.FORMAT_RAW,
        filters=[{"id": lzma.FILTER_LZMA1, "lc": lc, "lp": lp, "pb": pb, "dict_size": dict_size}],
    )
    return dec.decompress(buf[5:])


def block(d, off):
    _crc, stored, compressed = struct.unpack("<IIB", d[off : off + 9])
    pos, end, data = off + 9, off + 9 + stored, bytearray()
    while pos < end:
        n = min(4096, end - pos - 4)
        data += d[pos + 4 : pos + 4 + n]
        pos += 4 + n
    return (raw_lzma(bytes(data)) if compressed else bytes(data)), end


def undo_call_filter(data):
    """Deshace el filtro de instrucciones CALL/JMP que Inno aplica a los ejecutables."""
    b = bytearray(data)
    i, n = 0, len(b)
    while i + 4 < n:
        c = b[i]
        i += 1
        if c not in (0xE8, 0xE9):
            continue
        block_left = 0x10000 - (i % 0x10000)
        if block_left < 4:
            i += block_left
            continue
        if b[i + 3] in (0, 0xFF):
            addr = (i + 4) & 0xFFFFFF
            rel = (b[i] | b[i + 1] << 8 | b[i + 2] << 16) - addr & 0xFFFFFF
            b[i], b[i + 1], b[i + 2] = rel & 0xFF, rel >> 8 & 0xFF, rel >> 16 & 0xFF
            if rel & 0x800000:
                b[i + 3] = ~b[i + 3] & 0xFF
        i += 4
    return bytes(b)


def main(path, out_dir):
    d = Path(path).read_bytes()
    out = Path(out_dir)
    out.mkdir(parents=True, exist_ok=True)
    table = d.find(b"rDlPtS")
    v = struct.unpack("<10I", d[table + 12 : table + 52])
    offset0, offset1 = v[5], v[6]
    print(d[offset0 : offset0 + 64].split(b"\0")[0].decode())
    header, end = block(d, offset0 + 64)
    entries, _ = block(d, end)
    (out / "setup0.bin").write_bytes(header)
    if d[offset1 : offset1 + 4] != b"zlb\x1a":
        raise SystemExit("Bloque de datos no reconocido")
    solid = raw_lzma(d[offset1 + 4 : offset0])
    size = 74
    for k in range(len(entries) // size):
        rec = entries[k * size : (k + 1) * size]
        _fs, _ls, _so, sub, orig, _ccs = struct.unpack("<IIIQQQ", rec[:36])
        sha = rec[36:56]
        when = datetime.datetime(1601, 1, 1) + datetime.timedelta(microseconds=struct.unpack("<Q", rec[56:64])[0] / 10)
        data = solid[sub : sub + orig]
        state = "tal cual"
        if hashlib.sha1(data).digest() != sha:
            data = undo_call_filter(data)
            state = "filtro deshecho"
            if hashlib.sha1(data).digest() != sha:
                raise SystemExit(f"Fichero {k}: el SHA-1 no coincide")
        (out / f"file{k}.bin").write_bytes(data)
        print(f"file{k}.bin {orig} B {when.date()} SHA-1 correcto, {state}")


if __name__ == "__main__":
    main(sys.argv[1], sys.argv[2])
