# Informe de compatibilidad

## Versión 0.2.0: qué se ha probado y qué no

| Comprobación | Linux | Windows |
|---|---|---|
| Motor (62 pruebas) | Sí, Python 3.14 | Sí, Python 3.4.4 en Wine como XP |
| La ventana abre | Sí, con pruebas de cada flujo | Sí en Wine como XP; flujos sin probar con la ventana |
| El instalador se ejecuta | Paquete extraído, **sin instalar** | Sí en Wine como XP |
| Lee el USB real | Sí | **No** (Wine no tiene USB) |
| Escribe en un USB real | Sí, volcado de imagen con `device-apply`, verificado ([rescate](RESCATE_KEBA.md)); la ventana, no | **No**; el código se ha probado contra un fichero |
| Detecta USB y bloquea unidades | Detección, sí | **No** |
| Windows XP, 7, 10 u 11 real | — | **No** |
| Emulador Gotek real | **No** | **No** |

Los binarios de Windows (26) son x86 y declaran compatibilidad con XP. La disposición de 1536 KB por posición coincide con [la publicada para el Gotek SFR1M44-U100K](https://goughlui.com/?p=3246) y con la muestra real. El firmware de cada Gotek puede tener otras limitaciones: el mismo análisis indica que cambiar el formato de un banco a 1,2 MB no cambia los offsets y no funciona bien, así que conviene usar 1,44 MB.

### Primera prueba, en este orden

1. Linux o Windows, con un **USB de pruebas**: Formatear USB.
2. Añadir un fichero a la posición 3, sacar el USB y volver a conectarlo.
3. Comprobar en el Gotek que selecciona 00, 03 y 99.
4. Solo entonces, escribir sus disquetes reales.

## Análisis de la muestra (5 de noviembre de 2026)

## Estado frente al criterio de éxito

| Criterio | Estado | Evidencia |
|---|---|---|
| Se reconocen las estructuras del dispositivo | **Demostrado** | Rejilla, metadatos y terminador en la muestra real, coherentes con el código |
| Importar y exportar sin alterar el contenido | **Demostrado** | Pruebas automáticas; `ec88_28055.dsk` idéntico al slot 1 |
| Gestionar las posiciones | **Demostrado en imagen** | Pruebas y copia de trabajo |
| Detectar daños reales | **Demostrado** | Diferencias del slot 0, huérfano del slot 300, disco de otra máquina |
| Las reparaciones recuperan estructuras válidas | **Demostrado en imagen** | Candidata: 26 slots coinciden con su fuente; el resto no cambia |
| Sustituye al gestor original en las tareas habituales | **Demostrado en imagen** | Formateo, lectura, escritura, importar, exportar y copias |
| **Los dispositivos resultantes funcionan en el hardware** | **SIN DEMOSTRAR** | No hay acceso al emulador ni a la máquina: requiere la prueba de abajo |
| Escritura en un USB físico | **SIN PROBAR** | La lógica se ha probado con ficheros; nunca se ha escrito en un USB |

**El proyecto no puede darse por terminado hasta completar la prueba en hardware.**

## Dispositivos analizados

| Dispositivo | Serie | Tamaño | Estructura | Lectura en vivo |
|---|---|---|---|---|
| Generic Flash Disk `058f:6387` (`FLPPY0`) | `SERIE_A` | 8 242 855 936 B | Banco de 100 posiciones | Correcta con UDisks2 |
| Generic Flash Disk `058f:6387` (`0043-D245`) | `SERIE_B` | 8 242 855 936 B | MBR y FAT normal, sin banco | Solo se leyeron sus ficheros |

**No se dispuso de ningún USB que se sepa funcional.** La comparación entre funcional y dañado se hizo entre discos del propio banco: los originales de la máquina (slots 1 y 300) frente al reconstruido (slot 0).

## Compatibilidad con el software original

| Aspecto | Resultado |
|---|---|
| Fórmula de offset | Igual que el código |
| Sector de arranque, FAT y directorio al formatear | Mismos campos; código de arranque propio, porque el original es de terceros |
| Formato de `UPDATE TIME` y `MAX BLOCK` | Igual que el código y la muestra |
| Terminador | Igual que la muestra |
| Validación de slots | Reimplementada a partir de `0x4057a0` |

No se ha podido contrastar con el gestor en ejecución: necesita Windows y acceso a `\\.\PHYSICALDRIVE`, y ejecutar el binario se descartó por seguridad.

Diferencias respecto al gestor:

| Tema | FloppyBank | Gestor original |
|---|---|---|
| Plataforma | Linux | Windows |
| Formatos DOS arrancables (DOS 6.22 y 7.1) | No: los binarios son de Microsoft | Sí |
| Acciones en lote | Por plan de reparación; no hay «bulk format» propio | Sí |
| Abrir un disco en el explorador | Se extraen ficheros; no se pueden editar en sitio | Sí, con carpeta temporal |
| Guardar ficheros sueltos dentro de un disco | No: se reconstruye desde un árbol o se importa una imagen | Sí |
| Acceso a slots por encima de 100 | Sí | No |
| Diagnóstico, comparación, reparación, copias verificadas | Sí | No |

Estas tres carencias funcionales (arrancable, formateo en lote, editar ficheros de un disco) son las pendientes para sustituirlo por completo.

## Formatos de imagen

| Formato | Lectura | Escritura | Nota |
|---|---|---|---|
| `.dsk .img .ima .flp .vfd` crudo | Sí | Sí | Mismo contenido; la extensión no cambia nada |
| ImageDisk `.imd` | Sí | Sí | Sin pérdida; rechaza sectores ilegibles o no uniformes |
| VHD fijo | Sí | Sí | Solo añade un pie |
| CPC DSK/EDSK | Identifica | No | No es FAT de PC |
| Teledisk, CopyQM | Identifica | No | Compresión propietaria sin especificación oficial |
| SCP, HFE | Identifica | No | Datos de pista o flujo magnético |
| DMK, KryoFlux | No | No | Sin firma fiable: suelen aparecer como desconocidos o sin BPB válido, y no se aceptan como disquete sin confirmación |

Geometrías: 1,44 MB, 1,2 MB, 720 KB (las del gestor), y 360, 320, 180, 160 KB y DMF 1,68 MB (reconocidas; no consta que el firmware las sirva).

## Imagen reparada candidata

`samples/forensic/FLPPY0_reparada_candidata.img`, SHA-256 `e15fd6f090bcf2762f989e209b2835db7e5158c167cebe4bd0a910c619b87d44`.

| Posición | Contenido | Tipo |
|---|---|---|
| 0 | Copia exacta del slot 300 | Byte a byte |
| 1, 2, 3, 4, 10, 12-17, 21-23, 25-28, 30, 31, 34-36, 38, 39 | Desde las carpetas `FLOPPYnnn` | Equivalencia lógica |
| Resto | Sin cambios | |

Verificado: 26 slots modificados y ninguno más; todos los ficheros coinciden por hash con su copia; `fsck.fat -n` solo avisa de la etiqueta `KEBA\0…`, igual que en los discos originales. El análisis no da errores ni avisos de máquinas mezcladas.

El disco `EC88/28055`, que estaba en la posición 1 del USB, sigue en `samples/respaldos/ec88_28055.dsk` y en la imagen forense. El USB real no se ha modificado.

### Decisiones

- **Posición 1 (resuelto por el usuario, 05/11/2026):** se restaura `FLOPPY001`.
- **Numeración (resuelto por el usuario, 05/11/2026):** el disco de `FLOPPY004`, igual a `disco_1` de `discos.zip`, se queda en la posición 4.

## Prueba en hardware

Hágala sobre un **USB de ensayo**, de capacidad igual o mayor, no sobre el original.

### Preparación

1. Copia del USB de ensayo:
   ```bash
   .venv/bin/floppybank backup /dev/sdX ensayo.img
   ```
2. Desmontar:
   ```bash
   udisksctl unmount -b /dev/sdX
   ```
3. Volcar la candidata. La orden muestra el destino y pide escribir su número de serie. Comprueba que está desmontado, que es USB y que la copia es correcta:
   ```bash
   .venv/bin/floppybank device-apply /dev/sdX samples/forensic/FLPPY0_reparada_candidata.img --serial SERIE --size TAMAÑO --backup ensayo.img
   ```
   El tamaño debe ser exactamente el del USB, y la imagen no debe superarlo. Si el USB de ensayo es mayor, el resto se queda como estaba.
4. Comparar: `floppybank compare` entre el USB y la imagen.

### Protocolo

| # | Prueba | Resultado esperado | Si falla |
|---|---|---|---|
| 1 | Encender el emulador con el USB | Muestra `00` y arranca sin error | H3 o H4 |
| 2 | La máquina lee la posición 0 | Reconoce el disco de sistema | Probar H1 y H2 |
| 3 | Seleccionar 02, 04, 10, 35 | Cada disco se lee y corresponde | H3 |
| 4 | Cargar un programa de la posición 2 | Datos correctos | Comparar con el respaldo |
| 5 | Guardar algo desde la máquina y analizar el USB | Banco correcto; se ve qué escribió | Comparar, y documentar |
| 6 | Conectar el USB en el gestor original | Lista 100 posiciones | Revisar el formato |

**No inserte el USB en Windows ni lo monte en escritura en Linux durante la prueba**: lo alterarían (ver el informe, sección 4.5).

Si el paso 2 falla con el slot 0 exacto, H1 no es la causa; anote el mensaje de la máquina.
