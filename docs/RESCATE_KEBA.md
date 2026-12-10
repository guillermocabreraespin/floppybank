# Rescate del USB KEBA (6 de noviembre de 2026)

| | Origen | Destino |
|---|---|---|
| USB | SanDisk Cruzer Fit, serie `SERIE_KEBA`, 15,4 GB | Flash Disk, serie `SERIE_C`, 8,2 GB |
| Antes | Banco con FAT y raíces borradas en casi todas las posiciones | FAT32 con solo `System Volume Information` |
| Copia completa | `samples/forensic/KEBA_origen.img` | `samples/forensic/FLPPY0_destino_antes.img` |

El origen no se escribió. Imagen escrita: `samples/forensic/FLPPY0_destino_restaurada.img` (SHA-256 `d326c77af8f7d5f2ff43b8c8570deabcb84c1106340014eaae91fd8f5852170f`).

## Qué pasó

Un formateo rápido sustituyó los 33 primeros sectores de las posiciones 1-99 por un disco vacío con etiqueta `FDISKnnn`. El área de datos quedó intacta. La posición 0 conservó su raíz y su FAT; la 100 tiene otra copia de la 0.

## Cómo se reconstruyó

- Las subcarpetas sobreviven en el área de datos: empiezan por `.` y `..`, y dan el primer clúster y el tamaño de cada fichero.
- Los ficheros se consideran contiguos. Se comprobó que no se solapan y, donde hay respaldo, que coinciden por hash.
- Se rehacen el sector de arranque, las dos FAT y la raíz. **El área de datos no se toca**: la reconstrucción se detiene si cambia un solo byte.
- Discos de sistema: sin subcarpetas. Su disposición se tomó de un disco original intacto, y el relleno `F6` justo detrás de cada fichero confirma los tamaños.

Herramientas: `tools/rescue_quickformat.py` y `tools/rebuild_bank.py`.

## Resultado

| Posición | Contenido |
|---|---|
| 0 | Programas (`156`), copia exacta |
| 1, 2, 3, 10-43, 81 | Programas reconstruidos |
| 5 | Solo `INFO` |
| 92, 99 | Disco de sistema, idénticos entre sí |
| 90 y las demás | Vacías; en la 90 no hay ningún dato recuperable |

58 programas en total. Todos los de `discos backup` están incluidos, y hay más que no estaban en esas copias.

## Verificación

- Comparación completa del USB con la imagen: 0 diferencias.
- 42 discos leídos del USB: área de datos idéntica a la de `KEBA`.
- Comprobación FAT sin errores en todas las posiciones, con la etiqueta como único aviso de `fsck.fat`, igual que en los discos originales.

**Sin comprobar: su funcionamiento en la máquina.**

## Incertidumbres

- **Nombres deducidos** (primer número libre): posiciones 1, 2, 11, 12, 18, 19, 20, 22, 24, 27, 29, 31, 32, 33, 37, 40, 41, 42, 43 y 81. El contenido es exacto. Los demás nombres vienen de un respaldo con el mismo `PARAM.BIN`.
- **Calibración:** en las posiciones 92 y 99, `KONST.BIN` y `KALIB.BIN` difieren de `FLOPPY000` y del disco de sistema del primer USB (348 y 2811 bytes). `EBIAS.BIN` e `INFO` coinciden. Se conservaron los de `KEBA`.
- **Numeración:** el disco de `FLOPPY004` está en la posición 1 de `KEBA`, y así queda aquí. Sustituye a la decisión anterior de dejarlo en la 4, que se refería al otro USB.
- **Fechas:** algunos ficheros y carpetas tienen fechas de hasta 2051, tal como están en los datos. La fecha de las carpetas raíz y de `INFO` se toma de la propia carpeta, salvo en los discos de sistema.
