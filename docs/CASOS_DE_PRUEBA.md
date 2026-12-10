# Casos de prueba reproducibles

## Automáticos

```bash
.venv/bin/python -m pytest
.venv/bin/mypy
```

Los bancos se generan en `tests/conftest.py`, con contenido pseudoaleatorio determinista. No necesitan USB ni muestras. Las pruebas de interfaz se ejecutan sin pantalla.

| Fichero | Cubre |
|---|---|
| `test_fat.py` | BPB, FAT12/16/32, cadenas, bucles, truncado, todas las geometrías; `fsck.fat` como verificador independiente |
| `test_blockio_safety.py` | **Cada barrera de seguridad**: límites, regiones, alineación, huella, rollback, destino no válido, auditoría |
| `test_bank_repair.py` | Banco → daño → diagnóstico → reparación → verificación; copia, restauración y cancelación |
| `test_formats_cli.py` | Identificación por contenido, IMD, VHD, formatos rechazados, línea de órdenes |
| `test_gui.py` | Solo lectura, confirmación, destino cambiado, muestra protegida, extracción segura |

### Daños inyectados

| Caso | Prueba |
|---|---|
| FAT 2 dañada; FAT 1 dañada; ambas igual de coherentes | `test_detecta_fat_danada_y_la_repara`, `test_elige_la_fat_correcta…`, `test_no_elige_fat_si_no_hay_evidencia` |
| Falta `MAX BLOCK` | `test_sin_max_block_propuesta_conservadora` |
| Terminador perdido o incoherente | `test_terminador_perdido`, `test_terminador_incoherente_con_max_block` |
| Slot en blanco, desconocido o parcialmente sobrescrito | `test_slot_en_blanco…`, `test_datos_desconocidos…`, `test_slot_sobrescrito_parcialmente` |
| Sector de arranque destruido | `test_rebuild_boot_desde_fat` |
| Imagen fuera de la rejilla | `test_detecta_imagen_desplazada` |
| Copia manipulada | `test_copia_manipulada_se_detecta` |
| Cadena rota, bucle, tamaño incoherente, clústeres perdidos | `test_fat.py` |
| Disco de otra máquina | `test_detecta_discos_de_otra_maquina` |
| Directorio con ruta `..` malintencionada | `test_extraccion_no_sale_de_la_carpeta` |

## Con la muestra real

Requieren `samples/forensic/FLPPY0_muestra.img`, excluida del repositorio. Se obtiene así:

```bash
sudo python3 tools/forensic_acquire.py /dev/sdb SERIE_A samples/forensic/FLPPY0_muestra.img
```

**R1. Integridad de la muestra.**
```bash
.venv/bin/floppybank verify-backup samples/forensic/FLPPY0_muestra.img
```
Esperado: `Copia correcta`.

**R2. Análisis.**
```bash
.venv/bin/floppybank analyze samples/forensic/FLPPY0_muestra.img --backup "samples/respaldos/discos backup"
```
Esperado: banco con confianza alta, `MAX BLOCK` 100, terminador en 100, huérfano en 300, aviso de máquinas mezcladas.

**R3. El slot 1 es `ec88_28055.dsk`.**
```bash
.venv/bin/floppybank export samples/forensic/FLPPY0_muestra.img 1 /tmp/slot1.dsk
```
```bash
.venv/bin/floppybank compare /tmp/slot1.dsk samples/respaldos/ec88_28055.dsk
```
Esperado: `0 bytes distintos`.

**R4. Reconstrucción de la candidata.**
```bash
.venv/bin/floppybank workcopy samples/forensic/FLPPY0_muestra.img /tmp/prueba.img
```
```bash
.venv/bin/floppybank repair /tmp/prueba.img --backup "samples/respaldos/discos backup" --select 1,3,4,5,6,7,8,9,10,11,12,13,14,15,16,17,18,19,20,21,22,23,24,25,26,27
```
```bash
.venv/bin/floppybank analyze /tmp/prueba.img --backup "samples/respaldos/discos backup"
```
Esperado: ningún error. Las fechas de `UPDATE TIME` hacen que el hash no coincida exactamente con el de la candidata publicada.

**R5. El original no cambia.** Tras R4, repetir R1.

Los respaldos están en `samples/respaldos`, copia verificada de los del USB `0043-D245`; los hashes están en `samples/respaldos.sha256`.

## Reproducir la ingeniería inversa

```bash
python3 -I tools/re/inno_extract.py USB_Floppy_Emulator_1.40i.exe salida/
```
```bash
python3 tools/survey_image.py samples/forensic/FLPPY0_muestra.img
```

Descompilación, con Ghidra del kit de herramientas:

```bash
analyzeHeadless proyecto ufm -import salida/file6.bin -scriptPath tools/re -postScript DumpDecomp.java manager.c
```

## En hardware

Ver el protocolo en `COMPATIBILIDAD.md`.
