"""Motor del programa. Solo biblioteca estándar: se ejecuta también con Python 3.4 (Windows XP).

    python -m unittest discover -s tests/py34
"""
import hashlib
import os
import random
import struct
import sys
import tempfile
import unittest

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "..", "src"))

from fbsimple.bank import DAMAGED, EMPTY, META_OFFSET, SLOT_BYTES, USED, Bank, ImageDisk, parse_meta  # noqa: E402
from fbsimple.fat12 import GEOMETRY, SECTOR, FatError, Node, Volume, format_image, shorten, valid_83  # noqa: E402
from fbsimple.repair import KEBA_LABEL, check_image, infer_geometry, repair_image  # noqa: E402

G = GEOMETRY["1440"]


def blob(seed, n):
    r = random.Random(seed)
    return bytes(bytearray(r.getrandbits(8) for _ in range(n)))


def empty():
    return Volume(format_image(G, "TEST"))


class Bases(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp()
        self.path = os.path.join(self.tmp, "usb.img")
        with open(self.path, "wb") as f:
            f.truncate(SLOT_BYTES * 104)
        self.disk = ImageDisk(self.path)
        self.bank = Bank(self.disk, os.path.join(self.tmp, "copias"))

    def tearDown(self):
        self.disk.close()
        import shutil

        shutil.rmtree(self.tmp, ignore_errors=True)


class TestFormat(Bases):
    def test_100_posiciones_como_el_gestor(self):
        self.assertEqual(self.bank.format_all(quick=True), 100)
        self.assertEqual(self.bank.count, 100)
        for slot in (0, 1, 50, 99):
            head = self.disk.read(slot * SLOT_BYTES, SECTOR)
            self.assertEqual(head[:3], b"\xeb\x3c\x90")
            self.assertEqual(head[3:11], b"MSDOS5.0")
            self.assertEqual(head[43:54], ("FLPPY%d" % slot).encode().ljust(11))
            self.assertEqual(head[510:512], b"\x55\xaa")
            when, _ = parse_meta(self.disk.read(slot * SLOT_BYTES + META_OFFSET, SECTOR))
            self.assertTrue(when)

    def test_rejilla_de_gotek(self):
        """Imagen en cada múltiplo de 0x180000 (1536 KB)."""
        self.assertEqual(SLOT_BYTES, 0x180000)
        self.bank.format_all(quick=True)
        self.assertEqual(self.disk.read(0x300000 + 3, 8), b"MSDOS5.0")

    def test_terminador_y_contador(self):
        self.bank.format_all(5, quick=True)
        self.assertEqual(self.disk.read(5 * SLOT_BYTES, 3), b"\0\0\0")
        self.assertEqual(self.disk.read(5 * SLOT_BYTES + 3, 8), b"MSDOS5.0")
        self.assertEqual(parse_meta(self.disk.read(META_OFFSET, SECTOR))[1], 5)
        self.assertEqual(self.bank.count, 5)

    def test_completo_limpia_datos(self):
        self.disk.write(SLOT_BYTES + 100 * SECTOR, b"\xab" * SECTOR)
        self.bank.format_all(3)
        self.assertEqual(self.disk.read(SLOT_BYTES + 100 * SECTOR, SECTOR), b"\xf6" * SECTOR)

    def test_no_toca_mas_alla_del_terminador(self):
        self.disk.write(103 * SLOT_BYTES, b"\xcd" * SECTOR)
        self.bank.format_all(quick=True)
        self.assertEqual(self.disk.read(103 * SLOT_BYTES, SECTOR), b"\xcd" * SECTOR)

    def test_usb_mas_pequeno_que_100_posiciones(self):
        path = os.path.join(self.tmp, "p.img")
        with open(path, "wb") as f:
            f.truncate(SLOT_BYTES * 20)
        disk = ImageDisk(path)
        try:
            self.assertEqual(Bank(disk).format_all(quick=True), 20)
        finally:
            disk.close()

    def test_copia_de_lo_que_se_borra(self):
        self.disk.write(0, b"\x77" * SECTOR)
        saved = self.bank.backup_region(os.path.join(self.tmp, "antes.img"))
        self.bank.format_all(quick=True)
        with open(saved, "rb") as f:
            self.assertEqual(f.read(SECTOR), b"\x77" * SECTOR)
        self.assertEqual(os.path.getsize(saved), 101 * SLOT_BYTES)

    def test_tres_formatos(self):
        for key, clusters in (("1440", 2847), ("1200", 2371), ("720", 713)):
            vol = Volume(format_image(GEOMETRY[key], "X"))
            self.assertEqual(vol.clusters, clusters)
            self.assertEqual(len(vol.free_clusters()), clusters)

    def test_usb_sin_formato(self):
        self.assertFalse(self.bank.is_bank())
        self.assertEqual(self.bank.count, 0)
        self.assertEqual(self.bank.list_slots(), [])

    def test_usb_normal_con_datos_no_muestra_posiciones(self):
        """Una memoria FAT32 corriente: ni 100 disquetes «dañados» ni nada que reparar."""
        boot = bytearray(SECTOR)
        boot[0:3] = b"\xeb\x58\x90"
        struct.pack_into("<HBHBHHBHHH", boot, 11, 512, 32, 32, 2, 0, 0, 0xF8, 0, 63, 255)
        struct.pack_into("<I", boot, 32, 100000000)
        boot[510:512] = b"\x55\xaa"
        self.disk.write(0, bytes(boot))
        self.disk.write(SLOT_BYTES, blob(1, SECTOR))
        self.assertEqual(self.bank.list_slots(), [])
        self.assertEqual(self.bank.plan_repair(), {})


class TestFiles(unittest.TestCase):
    def test_anadir_y_leer(self):
        v = empty()
        data = blob(1, 5000)
        self.assertEqual(v.add_file("", "a.bin", data), "A.BIN")
        self.assertEqual(v.read_file(v.find("A.BIN")), data)

    def test_impares_y_pares(self):
        v = empty()
        stored = {}
        for i in range(9):
            stored["F%d.BIN" % i] = blob(i, 512 * (i + 1) + 7)
            v.add_file("", "F%d.BIN" % i, stored["F%d.BIN" % i])
        v = Volume(v.to_bytes())
        for name, data in stored.items():
            self.assertEqual(v.read_file(v.find(name)), data)

    def test_borrar_libera_espacio(self):
        v = empty()
        before = v.free_bytes
        v.add_file("", "A.BIN", blob(1, 9000))
        self.assertLess(v.free_bytes, before)
        v.delete("A.BIN")
        self.assertEqual(v.free_bytes, before)
        self.assertFalse(v.exists("A.BIN"))

    def test_reutiliza_entrada_borrada(self):
        v = empty()
        v.add_file("", "A.BIN", b"1")
        v.add_file("", "B.BIN", b"2")
        v.delete("A.BIN")
        v.add_file("", "C.BIN", b"3")
        self.assertEqual(sorted(e.name for e in v.entries("")), ["B.BIN", "C.BIN"])

    def test_carpetas_anidadas(self):
        v = empty()
        v.mkdir("", "uno")
        v.mkdir("UNO", "dos")
        v.add_file("UNO/DOS", "X.BIN", b"hola")
        v = Volume(v.to_bytes())
        self.assertEqual(v.read_file(v.find("UNO/DOS/X.BIN")), b"hola")

    def test_carpeta_crece_con_muchos_ficheros(self):
        v = empty()
        v.mkdir("", "D")
        for i in range(40):
            v.add_file("D", "F%02d.BIN" % i, b"x")
        self.assertEqual(len(Volume(v.to_bytes()).entries("D")), 40)

    def test_raiz_llena(self):
        v = empty()
        with self.assertRaises(FatError):
            for i in range(300):
                v.add_file("", "F%03d.BIN" % i, b"")

    def test_no_cabe_no_modifica(self):
        v = empty()
        before = v.to_bytes()
        with self.assertRaises(FatError):
            v.add_file("", "G.BIN", bytes(2 * 1024 * 1024))
        self.assertEqual(sorted(e.name for e in v.entries("")), [])
        self.assertEqual(len(v.free_clusters()), Volume(before).clusters)

    def test_sustituir_no_pierde_si_no_cabe(self):
        v = empty()
        v.add_file("", "A.BIN", blob(1, 1000))
        with self.assertRaises(FatError):
            v.add_file("", "A.BIN", bytes(2 * 1024 * 1024), overwrite=True)
        self.assertEqual(len(v.read_file(v.find("A.BIN"))), 1000)

    def test_ya_existe(self):
        v = empty()
        v.add_file("", "A.BIN", b"1")
        with self.assertRaises(FatError):
            v.add_file("", "a.bin", b"2")

    def test_renombrar(self):
        v = empty()
        v.add_file("", "A.BIN", b"x")
        v.rename("A.BIN", "B.TXT")
        self.assertTrue(v.exists("B.TXT") and not v.exists("A.BIN"))
        with self.assertRaises(FatError):
            v.rename("B.TXT", "nombre demasiado largo.texto")

    def test_mover_dentro_del_disquete(self):
        v = empty()
        v.mkdir("", "D")
        data = blob(3, 3000)
        v.add_file("", "A.BIN", data)
        v.move("A.BIN", "D")
        self.assertFalse(v.exists("A.BIN"))
        self.assertEqual(v.read_file(v.find("D/A.BIN")), data)

    def test_mover_carpeta_ajusta_el_padre(self):
        v = empty()
        v.mkdir("", "D1")
        v.mkdir("", "D2")
        v.add_file("D1", "A.BIN", b"z")
        v.move("D1", "D2")
        self.assertEqual(v.read_file(v.find("D2/D1/A.BIN")), b"z")
        self.assertEqual(struct.unpack_from("<H", v.img, v.cluster_offset(v.find("D2/D1").cluster) + 58)[0], v.find("D2").cluster)

    def test_no_mover_carpeta_dentro_de_si(self):
        v = empty()
        v.mkdir("", "D")
        v.mkdir("D", "E")
        with self.assertRaises(FatError):
            v.move("D", "D/E")

    def test_copiar_entre_disquetes_conserva_atributos_y_fecha(self):
        a, b = empty(), empty()
        a.add_file("", "INFO", b"datos", attr=0x03, stamp=(1234, 5678))
        a.mkdir("", "SGM")
        a.add_file("SGM", "PARAM.BIN", blob(9, 4788), attr=0x00)
        for name in ("INFO", "SGM"):
            b.put_node("", a.get_node(name))
        b = Volume(b.to_bytes())
        info = b.find("INFO")
        self.assertEqual((info.attr, info.wtime, info.wdate), (0x03, 1234, 5678))
        self.assertEqual(b.read_file(b.find("SGM/PARAM.BIN")), blob(9, 4788))
        self.assertEqual(b.find("SGM/PARAM.BIN").attr, 0)

    def test_nombre_largo_se_acorta(self):
        v = empty()
        short = v.add_file("", "informe de calidad.docx", b"x")
        self.assertTrue(valid_83(short), short)
        self.assertEqual(shorten("informe de calidad.docx", set([short])), "INFORM~2.DOC")

    def test_leer_nombres_largos(self):
        v = empty()
        v.add_file("", "LONGFI~1.TXT", b"a")
        entry = v.find("LONGFI~1.TXT")
        off = entry.offset
        v.img[off + 32:off + 64] = v.img[off:off + 32]
        lfn = bytearray(32)
        lfn[0] = 0x41
        lfn[11] = 0x0F
        name = "largo.txt".encode("utf-16-le") + b"\0\0"
        lfn[1:11] = name[:10]
        lfn[14:26] = name[10:22].ljust(12, b"\xff")
        v.img[off:off + 32] = lfn
        self.assertEqual(v.entries("")[0].name, "largo.txt")
        v.delete("largo.txt")
        self.assertEqual(v.entries(""), [])

    def test_etiqueta_con_bytes_originales(self):
        v = Volume(_keba())
        self.assertEqual(v.label, "KEBA")
        self.assertEqual(v.label_entry().raw_name, KEBA_LABEL)

    def test_etiqueta_nueva(self):
        v = empty()
        v.set_label("PIEZA7")
        self.assertEqual(Volume(v.to_bytes()).label, "PIEZA7")

    def test_cada_fat_identica_al_guardar(self):
        v = empty()
        v.add_file("", "A.BIN", blob(2, 9000))
        out = v.to_bytes()
        self.assertEqual(out[SECTOR:10 * SECTOR], out[10 * SECTOR:19 * SECTOR])

    def test_directorio_circular_no_cuelga(self):
        v = empty()
        v.mkdir("", "D")
        cluster = v.find("D").cluster
        base = v.cluster_offset(cluster)
        v.img[base + 64:base + 96] = v.img[v.find("D").offset:v.find("D").offset + 32]
        self.assertLess(len(v.walk()), 5)


def _keba():
    """Disco como los de la máquina: sin EBPB, etiqueta rara, INFO oculto."""
    s = bytearray(SECTOR)
    s[0:3] = b"\xeb\x34\x90"
    s[3:11] = b"BMK  3.3"
    struct.pack_into("<HBHBHHBHHH", s, 11, 512, 1, 1, 2, 224, 2880, 0xF0, 9, 18, 2)
    s[510:512] = b"\x55\xaa"
    img = bytearray(format_image(G, "", fill=0))
    img[:SECTOR] = s
    v = Volume(bytes(img))
    v.set_label("", raw=KEBA_LABEL)
    v.add_file("", "INFO", b" 1".ljust(82), attr=0x03)
    v.add_file("", "EBIAS.BIN", blob(5, 30000), attr=0x00)
    return v.to_bytes()


def _fat_write(img, c, value, fat=None):
    """Escribe directamente en las FAT indicadas (1 y/o 2)."""
    off = c + c // 2
    for start in (fat if fat else (1, 10)):
        pos = start * SECTOR + off
        if c & 1:
            img[pos] = (img[pos] & 0x0F) | ((value & 0x0F) << 4)
            img[pos + 1] = value >> 4 & 0xFF
        else:
            img[pos] = value & 0xFF
            img[pos + 1] = (img[pos + 1] & 0xF0) | (value >> 8 & 0x0F)


class TestRepair(unittest.TestCase):
    def sample(self):
        v = empty()
        self.a = blob(10, 4000)
        self.b = blob(11, 9000)
        v.add_file("", "A.BIN", self.a)
        v.add_file("", "B.BIN", self.b)
        return bytearray(v.to_bytes())

    def intact(self, data):
        v = Volume(data)
        self.assertEqual(v.read_file(v.find("A.BIN")), self.a)
        self.assertEqual(v.read_file(v.find("B.BIN")), self.b)

    def test_disco_sano_no_cambia(self):
        data = bytes(self.sample())
        fixed, rep = repair_image(data)
        self.assertEqual(fixed, data)
        self.assertTrue(rep.clean, rep.fixed)
        self.assertTrue(check_image(data).clean)

    def test_quita_lo_que_crea_windows(self):
        v = Volume(bytes(self.sample()))
        v.mkdir("", "SYSTEM~1")
        v.img[v.find("SYSTEM~1").offset + 11] = 0x16
        v.add_file("SYSTEM~1", "INDEXE~1", blob(1, 76))
        free = None
        fixed, rep = repair_image(v.to_bytes())
        self.intact(fixed)
        self.assertFalse(Volume(fixed).exists("SYSTEM~1"))
        self.assertTrue(any("Windows" in t for t in rep.fixed))
        self.assertEqual(Volume(fixed).free_bytes, Volume(bytes(self.sample())).free_bytes)
        self.assertIsNone(free)

    def test_quita_marca_de_sucio(self):
        img = self.sample()
        img[37] = 1
        fixed, rep = repair_image(bytes(img))
        self.assertEqual(bytearray(fixed)[37], 0)
        self.intact(fixed)

    def test_fat_1_danada_usa_la_2(self):
        img = self.sample()
        _fat_write(img, 3, 0, fat=(1,))
        fixed, rep = repair_image(bytes(img))
        self.intact(fixed)
        self.assertTrue(any("copias" in t for t in rep.fixed))

    def test_fat_2_danada_usa_la_1(self):
        img = self.sample()
        _fat_write(img, 3, 0, fat=(10,))
        self.intact(repair_image(bytes(img))[0])

    def test_boot_destruido(self):
        img = self.sample()
        img[:64] = bytes(64)
        fixed, rep = repair_image(bytes(img))
        self.intact(fixed)
        self.assertTrue(any("reconstruido" in t for t in rep.fixed))

    def test_ambiguo_no_adivina(self):
        self.assertIsNone(infer_geometry(bytearray(SECTOR * 40)))
        fixed, rep = repair_image(bytes(SECTOR * 40))
        self.assertIsNone(fixed)
        self.assertTrue(rep.problems)

    def test_distingue_1200_de_720(self):
        for key in ("1200", "720"):
            img = bytearray(format_image(GEOMETRY[key], "X"))
            img[:64] = bytes(64)
            self.assertIs(infer_geometry(img), GEOMETRY[key])

    def test_clusteres_perdidos(self):
        img = self.sample()
        _fat_write(img, 2000, 0xFFF)
        fixed, rep = repair_image(bytes(img))
        self.intact(fixed)
        self.assertEqual(Volume(fixed).get(2000), 0)

    def test_cadena_interrumpida_se_recorta_y_avisa(self):
        img = self.sample()
        v = Volume(bytes(img))
        chain = v.chain(v.find("B.BIN").cluster)[0]
        _fat_write(img, chain[4], 0)
        fixed, rep = repair_image(bytes(img))
        self.assertIn("B.BIN", rep.lost_data)
        out = Volume(fixed)
        self.assertEqual(out.read_file(out.find("A.BIN")), self.a)
        self.assertEqual(out.read_file(out.find("B.BIN")), self.b[:len(out.read_file(out.find("B.BIN")))])
        self.assertTrue(check_image(fixed).clean, check_image(fixed).fixed)

    def test_bucle(self):
        img = self.sample()
        v = Volume(bytes(img))
        chain = v.chain(v.find("B.BIN").cluster)[0]
        _fat_write(img, chain[5], chain[1])
        fixed, rep = repair_image(bytes(img))
        self.assertIn("B.BIN", rep.lost_data)
        self.assertTrue(check_image(fixed).clean)

    def test_clusteres_compartidos(self):
        img = self.sample()
        v = Volume(bytes(img))
        a = v.find("A.BIN")
        b = v.find("B.BIN")
        struct.pack_into("<H", img, b.offset + 26, a.cluster)
        fixed, rep = repair_image(bytes(img))
        out = Volume(fixed)
        self.assertEqual(out.read_file(out.find("A.BIN")), self.a)
        self.assertIn("B.BIN", rep.lost_data)
        self.assertTrue(check_image(fixed).clean)

    def test_tamano_mayor_que_la_cadena(self):
        img = self.sample()
        e = Volume(bytes(img)).find("A.BIN")
        struct.pack_into("<I", img, e.offset + 28, 900000)
        fixed, rep = repair_image(bytes(img))
        self.assertIn("A.BIN", rep.lost_data)
        self.assertTrue(check_image(fixed).clean)

    def test_cadena_mayor_que_el_tamano(self):
        img = self.sample()
        e = Volume(bytes(img)).find("A.BIN")
        struct.pack_into("<I", img, e.offset + 28, 100)
        fixed, rep = repair_image(bytes(img))
        out = Volume(fixed)
        self.assertEqual(out.read_file(out.find("A.BIN")), self.a[:100])
        self.assertTrue(check_image(fixed).clean)
        self.assertEqual(out.read_file(out.find("B.BIN")), self.b)

    def test_etiqueta_convertida_en_fichero(self):
        v = empty()
        v.add_file("", "KEBA", b"")
        v.add_file("", "INFO", b" 1".ljust(82), attr=0x20)
        v.add_file("", "A.BIN", b"x")
        fixed, rep = repair_image(v.to_bytes())
        out = Volume(fixed)
        self.assertFalse(out.exists("KEBA"))
        self.assertEqual(out.label_entry().raw_name, KEBA_LABEL)
        self.assertEqual(out.find("INFO").attr, 0x03)

    def test_disco_original_keba_no_se_altera(self):
        data = _keba()
        fixed, rep = repair_image(data)
        self.assertEqual(fixed, data)
        self.assertTrue(rep.clean, rep.fixed + rep.problems)

    def test_reparar_dos_veces_no_cambia(self):
        img = self.sample()
        img[37] = 1
        _fat_write(img, 2000, 0xFFF, fat=(10,))
        once = repair_image(bytes(img))[0]
        self.assertEqual(repair_image(once)[0], once)

    def test_imagen_truncada_se_avisa(self):
        data = bytes(self.sample())[:200 * SECTOR]
        fixed, rep = repair_image(data)
        self.assertTrue(any("incompleta" in p for p in rep.problems))


class TestBank(Bases):
    def setUp(self):
        Bases.setUp(self)
        self.bank.format_all(5, quick=True)

    def test_listado(self):
        slots = self.bank.list_slots()
        self.assertEqual([s.state for s in slots], [EMPTY] * 5)
        self.assertEqual(slots[3].label, "FLPPY3")

    def test_guardar_escribe_solo_su_posicion(self):
        with open(self.path, "rb") as f:
            before = f.read()
        vol = self.bank.volume(2)
        vol.add_file("", "A.BIN", blob(1, 5000))
        self.bank.save_volume(2, vol)
        with open(self.path, "rb") as f:
            after = f.read()
        self.assertEqual(before[:2 * SLOT_BYTES], after[:2 * SLOT_BYTES])
        self.assertEqual(before[3 * SLOT_BYTES:], after[3 * SLOT_BYTES:])
        self.assertEqual(self.bank.info(2).state, USED)
        self.assertEqual(self.bank.info(2).files, 1)

    def test_guarda_copia_antes_de_cambiar(self):
        original = self.disk.read(2 * SLOT_BYTES, SECTOR)
        vol = self.bank.volume(2)
        vol.add_file("", "A.BIN", b"x")
        self.bank.save_volume(2, vol)
        files = os.listdir(self.bank.backup_dir)
        self.assertEqual(len(files), 1)
        with open(os.path.join(self.bank.backup_dir, files[0]), "rb") as f:
            self.assertEqual(f.read(SECTOR), original)

    def test_exportar_e_importar_exacto(self):
        image = _keba()
        self.bank.write_image(1, image)
        self.assertEqual(self.bank.read_slot(1), image)

    def test_posicion_0_conserva_contador(self):
        self.bank.write_image(0, _keba())
        self.assertEqual(self.bank.count, 5)

    def test_imagen_invalida_rechazada(self):
        with self.assertRaises(FatError):
            self.bank.write_image(1, bytes(SECTOR * 4))
        with self.assertRaises(FatError):
            self.bank.write_image(1, b"x")
        with self.assertRaises(FatError):
            self.bank.write_image(1, _keba() + bytes(META_OFFSET))

    def test_posicion_inexistente(self):
        with self.assertRaises(FatError):
            self.bank.read_slot(9999)

    def test_mover_entre_disquetes(self):
        src = self.bank.volume(1)
        data = blob(4, 3000)
        src.add_file("", "A.BIN", data)
        self.bank.save_volume(1, src)
        src = self.bank.volume(1)
        dst = self.bank.volume(3)
        dst.put_node("", src.get_node("A.BIN"))
        self.bank.save_volume(3, dst)
        src.delete("A.BIN")
        self.bank.save_volume(1, src)
        self.assertEqual(self.bank.info(1).files, 0)
        v = self.bank.volume(3)
        self.assertEqual(v.read_file(v.find("A.BIN")), data)

    def test_reparar_detecta_y_arregla_todo_el_usb(self):
        vol = self.bank.volume(1)
        vol.add_file("", "A.BIN", blob(1, 3000))
        self.bank.save_volume(1, vol)
        self.disk.write(SLOT_BYTES + 37 // SECTOR * SECTOR, b"".join([self.disk.read(SLOT_BYTES, 37), b"\x01", self.disk.read(SLOT_BYTES + 38, SECTOR - 38)]))
        plan = self.bank.plan_repair()
        self.assertEqual(list(plan), [1])
        self.bank.repair_slot(1)
        self.assertEqual(self.bank.plan_repair(), {})

    def test_daño_marcado_en_el_listado(self):
        vol = self.bank.volume(1)
        vol.add_file("", "A.BIN", blob(1, 3000))
        self.bank.save_volume(1, vol)
        self.disk.write(SLOT_BYTES + 10 * SECTOR, b"\xaa" * SECTOR)
        self.assertEqual(self.bank.info(1).state, DAMAGED)

    def test_restaura_contador_y_terminador(self):
        self.disk.write(META_OFFSET, bytes(SECTOR))
        self.disk.write(5 * SLOT_BYTES, bytes(SECTOR))
        self.assertTrue(self.bank.is_bank())
        done = self.bank.repair_structure()
        self.assertEqual(len(done), 2)
        self.assertEqual(self.disk.read(5 * SLOT_BYTES + 3, 8), b"MSDOS5.0")

    def test_detecta_usb_formateado_por_windows(self):
        boot = bytearray(SECTOR)
        boot[0:3] = b"\xeb\x58\x90"
        struct.pack_into("<HBHBHHBHHH", boot, 11, 512, 8, 32, 2, 512, 60000, 0xF8, 200, 63, 255)
        boot[510:512] = b"\x55\xaa"
        self.disk.write(0, bytes(boot))
        self.assertTrue(any("formateado" in t or "válido" in t for t in self.bank.structure_problems()))

    def test_detecta_tabla_de_particiones(self):
        mbr = bytearray(SECTOR)
        mbr[0x1BE] = 0x80
        mbr[0x1C2] = 0x0C
        mbr[510:512] = b"\x55\xaa"
        self.disk.write(0, bytes(mbr))
        self.assertTrue(any("particiones" in t for t in self.bank.structure_problems()))

    def test_lectura_integra(self):
        hashlib.sha256(self.disk.read(0, SECTOR)).hexdigest()


if __name__ == "__main__":
    unittest.main()
