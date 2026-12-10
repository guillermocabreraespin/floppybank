# Informe de ingeniería inversa del formato de almacenamiento

Muestra analizada: USB `Generic Flash Disk`, serie `SERIE_A`, ID USB `058f:6387`, 8 242 855 936 B.
SHA-256 de la imagen forense: `71d87ff6abcb4b72346847c69b181257aa6a0060a0e30559446ca98f3bfb10e5`.

Nivel de evidencia de cada afirmación:

| Marca | Significado |
|---|---|
| **[V]** | Verificado en sectores reales de la muestra |
| **[C]** | Leído en el código descompilado del gestor; no contradicho por la muestra |
| **[M]** | Solo aparece en el manual del fabricante |
| **[H]** | Hipótesis pendiente de confirmar, normalmente en el hardware |

La muestra se adquirió con `tools/forensic_acquire.py`, que abre el dispositivo con `O_RDONLY`. La imagen se dejó sin permiso de escritura y su hash se volvió a comprobar al terminar.

> **Alteración de la muestra durante la investigación.** Antes de adquirir la imagen, se leyeron `EBIAS.BIN`, `KALIB.BIN`, `KONST.BIN` y `KEBA` a través del montaje automático, que estaba en lectura y escritura. Eso hizo que el kernel actualizara a 05/11/2026 su **fecha de último acceso** en el directorio raíz del slot 0: 2 bytes en cada una de esas 4 entradas, ya presentes en la imagen. El valor anterior no se conserva. El contenido de los ficheros, las fechas de creación y de escritura, y el resto del USB no se vieron afectados, y no se ha intentado revertirlo para no volver a escribir. Lo mismo ocurrió con los ficheros leídos en el USB `0043-D245`. Fue un error de procedimiento: las lecturas debieron hacerse siempre en crudo. La aplicación ya no usa el montaje para leer.

## 1. Resumen

El USB **no tiene tabla de particiones ni directorio de imágenes**. Es una rejilla de posiciones fijas de 1,5 MiB. Cada posición contiene un volumen FAT12 corriente, seguido de un sector de metadatos en su último sector.

```
LBA = slot × 0xC00 + sector        offset = slot × 0x180000 (1 572 864 B)

 0x000000 ┌──────────────┐  slot N
          │ Boot / BPB   │  sector 0
          │ FAT 1, FAT 2 │  sectores 1-18
          │ Directorio   │  sectores 19-32
          │ Datos        │  hasta el sector 2879 (imagen de 1,44 MB)
 0x168000 ├──────────────┤
          │ Sin usar     │  sectores 2880-3070: conserva lo que hubiera antes
 0x17FE00 ├──────────────┤
          │ Metadatos    │  sector 0xBFF (3071)
 0x180000 └──────────────┘  slot N+1
```

Por eso el PC solo ve el primer disquete: el sector 0 del USB es el sector de arranque del slot 0, y el sistema operativo lo interpreta como un disco sin particiones con un FAT12 de 1,44 MB. **Esa imagen de 1,44 MB no es la estructura del dispositivo**, sino solo su primera posición. **[V]**

## 2. Software de referencia

| Elemento | Hallazgo |
|---|---|
| Instalador | `USB_Floppy_Emulator_1.40i.exe`, Inno Setup 5.5, ipcas GmbH. Se extrajo sin ejecutarlo con `tools/re/inno_extract.py`; todos los SHA-1 coinciden |
| Gestor | `USB_Floppy_Manager_v140i.exe`, nombre interno `UFloppyManagerII`, SHA-256 `b00eaee9…7178` |
| Servicio | `QHSFDSvc.exe` (`WCHSFDService`, Copyright WCH 2012): da acceso a disco al gestor sin privilegios por memoria compartida |
| Procedencia | Software OEM de WCH / QinHeng con la marca ipcas (clave `Software\WinChipHead\ufdd`, enlaces a `wch.cn` y `qhsfd.com`) |
| Manuales | Cuatro PDF: guía de usuario EN y DE, léame, y variante *duration select* |

No se ha ejecutado ningún binario de terceros. El análisis es estático, con Ghidra 12.1.4 en modo headless (`tools/re/DumpDecomp.java`). Las direcciones citadas son las del ejecutable descompilado.

### Herramientas de `/home/workstation/Documentos/ingenieria-inversa`

| Herramienta | Para qué sirve | Uso en este proyecto |
|---|---|---|
| Ghidra 12.1.4 y 12.2 | Descompilar binarios nativos | **Usada**: descompilación completa del gestor (498 funciones) |
| pefile, LIEF, Capstone, pyelftools, YARA | Analizar formatos ejecutables y desensamblar | **pefile usado**: secciones, importaciones, versión |
| GDB, strace, Frida, pwntools | Depuración e instrumentación | No usadas: exigirían ejecutar el programa y el proyecto no lo requiere |
| REA | CLI y servidor MCP sobre los motores anteriores | No usada: Ghidra directo bastaba |
| JADX, Apktool, Androguard | Android y Java | No aplica |
| webcrack, Playwright, Beautiful Soup, lxml | Web y JavaScript | No aplica |
| mitmproxy | Capturas HTTP | No aplica |
| WABT | WebAssembly | No aplica |
| AssetRipper, UnityPy, dnfile, GDRE | Motores de juegos y metadatos .NET | No aplica |

## 3. Estructura del dispositivo

### 3.1 Rejilla de slots

- `offset = (slot × 0xC00 + sector) × 0x200` (`0x4030a0`, `0x403130`). **[C]**
- Los 761 sectores de arranque de toda la muestra caen en múltiplos exactos de `0xC00`; ninguno queda fuera. **[V]**
- La capacidad física es de 5240 slots, pero el gestor nunca lista más de 100 (`0x40bee0`). **[C]**
- El manual dice que cada imagen ocupa «approx. 7 MB»; el código y la muestra indican 1,5 MiB. **Se toma como válido lo verificado.** **[M]** contradicho por **[V]**
- La pantalla del emulador muestra 00-99. **[M]**

### 3.2 Sector de metadatos (0xBFF)

| Offset | Contenido | Slots | Evidencia |
|---|---|---|---|
| `0x00` | `UPDATE TIME:YYYY-MM-DD HH-MM-SS` | Todos los escritos | **[V]** **[C]** `0x409ea0` |
| `0x50` | `MAX BLOCK:nnn` | Solo el slot 0 | **[V]** **[C]** `0x409fd0`, `0x409d60` |

Regla del gestor para saber cuántos slots listar (`0x409d60`, `0x40bee0`): usa `MAX BLOCK` si existe; si solo hay `UPDATE TIME`, supone 100; si no hay ninguno, 0. El resultado se limita a 100 y a la capacidad. **[C]**

Al escribir un slot, el gestor conserva el resto del sector si es el slot 0 y lo pone a cero en los demás. **[C]**

### 3.3 Terminador

Tras formatear N slots, el gestor escribe en el slot N una copia del último sector de arranque con los tres primeros bytes a cero (`0x40c420`). **[C]**

Confirmado en la muestra: el slot 100 empieza por `00 00 00`, seguido de `MSDOS5.0` y la etiqueta `FLPPY99`. **[V]**

### 3.4 Identificación y selección de disquetes

- No hay tabla, índice ni nombre: **una posición se identifica únicamente por su número.** **[V]**
- La etiqueta `FLPPY<n>` la escribe el formateo y es solo informativa. Nada obliga a que coincida: el slot 1 de la muestra se llama `KEBA` y funciona como disco válido para el gestor. **[V]**
- La selección se hace con los botones del emulador, que mostraría el número en la pantalla de dos dígitos. **[M]**
- Cómo calcula el firmware el offset no se ha podido comprobar porque no hay firmware para analizar. Que use la misma fórmula es la explicación obvia, ya que el gestor y el emulador deben coincidir. **[H]**
- Si el firmware valida `MAX BLOCK` o el terminador, o si se limita a dividir por la rejilla, es desconocido. **[H]**

### 3.5 Formatos de imagen del software original

Solo tres, identificados por el BPB (`0x4085c0`) y por número de clústeres (`0x409ce0`). **[C]**

| Tipo | Formato | Sectores | Medio | Sect/FAT | Sect/pista | Raíz | Clústeres |
|---|---|---|---|---|---|---|---|
| 1 | 1,44 MB | 2880 | `F0` | 9 | 18 | 224 | `0xB1F` |
| 2 | 1,2 MB | 2400 | `F9` | 7 | 15 | 224 | `0x942` |
| 3 | 720 KB | 1440 | `F9` | 3 | 9 | 112 | `0x592` |

El diálogo de escritura solo ofrece `*.img` y `*.*`. No hay conversión: el fichero se copia tal cual, limitado a `0x180000` B, completando el último sector con ceros (`0x4031c0`). Un `.dsk` funciona únicamente si es un volcado crudo. **[C]**

### 3.6 Formateo y validación

- OEM `MSDOS5.0`, firma extendida `0x29`, etiqueta `FLPPY<slot>`, tipo `FAT12   `. **[V]** **[C]**
- Formateo completo: datos rellenos con `0xF6`. Formateo rápido: solo hasta el sector 32. Las dos variantes se confirman: los slots 2-99 están rellenos con `0xF6`, y los `FDISK` antiguos se comportan como rápidos. **[V]** **[C]**
- Validación al listar (`0x4057a0`): acepta `EB xx 90` con medio `Fx`, o un MBR cuya primera entrada tenga estado `80` o `00`; rechaza el resto con `0x14`, y un BPB imposible con `0x11`. **[C]**
- Los códigos `0x90018`/`0x90020` (`FSCTL_LOCK_VOLUME`, `FSCTL_DISMOUNT_VOLUME`) se usan antes de escribir en Windows modernos (`0x403330`). **[C]**
- Si el fichero de imagen no parece un FAT12 válido, el gestor pide confirmación pero permite escribirlo (`0x40a400`). **[C]**

### 3.7 Qué pasa con imágenes dañadas o incompletas

- Una imagen más corta deja intacto lo que hubiera en el slot; solo se completa el último sector. **[C]**
- Un fichero de más de `0x180000` B se rechaza. Uno de exactamente `0x180000` B pisaría el sector de metadatos, que el gestor reescribe después. **[C]**
- Un slot con BPB inválido aparece en la lista con un estado de error, pero el gestor no ofrece reparación. **[C]**
- Cómo responde el emulador a una imagen dañada no se ha podido comprobar. **[H]**

## 4. El caso de estudio

### 4.1 Tres generaciones de datos

| Zona | Slots | Contenido | Interpretación |
|---|---|---|---|
| A | 0-99 | Banco actual del gestor, escrito el 21/10/2026 | **[V]** |
| B | 100 | Terminador | **[V]** |
| C | 101-761 | `FDISK101`…`FDISK761`, OEM `IBM  6.0`, fecha 30/07/2012, directorio vacío. Del 100 al 162 con patrones de prueba (`3614…`, `FF00…`) | **[V]** el contenido. Que sea un formateo o una prueba de fábrica es **[H]** |
| D | 300 | **Disco KEBA original intacto** (ver 4.3) | **[V]** |
| E | desde `0x7ED00000` | ~5,8 GB con firmas OLE, PDF, JPEG, PNG, ZIP y PE | **[V]** las firmas. Restos de un uso anterior como memoria normal es **[H]** |

> **Aviso de privacidad.** La zona E parece contener documentos antiguos. El formateo del gestor no la borra, así que cualquier copia completa del USB los incluye. No se ha abierto su contenido. Téngalo en cuenta antes de compartir la imagen o el USB.

Las colas de los slots 4-99 (sectores 2880-3070) conservan datos anteriores, sin efecto funcional. **[V]**

### 4.2 Relación entre los ficheros de ejemplo

| Fichero | Qué es | Relación verificada |
|---|---|---|
| `ec88_28055.dsk` | Imagen FAT12 cruda de 1,44 MB, OEM `BMK  3.3` | **Idéntica byte a byte al slot 1.** Su `INFO` dice `EC88 / 28055`: **otra máquina** |
| `discos backup/FLOPPYnnn` | Exportación en árbol del gestor (formato `%s\%c\FLOPPY%03d`) | 28 carpetas; `FLOPPY000` coincide con los ficheros del slot 0 y del slot 300 |
| `discos.zip` | 24 carpetas `disco_N` | Coinciden con `FLOPPYnnn` del mismo número, **salvo `disco_1`, que es igual a `FLOPPY004`**. `FLOPPY001` no tiene equivalente |
| `24449_1.ZIP` | Disco de sistema de 1999 | Mismo `EBIAS.BIN` que `FLOPPY000`; `KALIB`, `KONST` e `INFO` distintos; añade `TXTSPA.BIN`, `ERRSPA/` y `PUB.LNK` |
| `ejemplos.rar` | Documentos de calidad (por los nombres de su cabecera) | Sin relación; no se extrajo |
| `68c812584cf2c.zip` | El instalador | Idéntico al del proyecto |

Formato observado de `INFO` (82 B, oculto y de solo lectura, `0x03`): tipo de disco en 0-41, control en 42-61 y número de máquina en 62-81.

Posiciones sin copia: 5-9, 11, 18-20, 24, 32, 33 y 37. `FLOPPY029` y `FLOPPY040` están vacías; `FLOPPY003` solo contiene `INFO`.

### 4.3 Discos originales frente a la reconstrucción de Windows

| Rasgo | Slot 300 (original) | Slot 0 (actual) |
|---|---|---|
| OEM | `BMK  3.3` | `MSDOS5.0` |
| BPB extendido | No | Sí, firma `0x29` |
| Salto | `EB 34 90` | `EB 3C 90` |
| Etiqueta | `KEBA\0…`, atributo `0x28` | `FLPPY0`, atributo `0x08` |
| `KEBA` | Etiqueta de volumen | **Fichero normal de 0 bytes** |
| `INFO` | Presente, atributo `0x03` | **Ausente** |
| Ficheros | Atributo `0x00` | Atributo `0x20` |
| `System Volume Information` | No | **Sí, creada por Windows el 21/10/2026** |
| `EBIAS`, `KONST`, `KALIB` | Fechados el 14/11/2013 | **Mismo contenido**, fecha de 13/11/2013 |
| Bit sucio | No | **Sí** (ver 4.5) |

Los slots 1 y 300 tienen un sector de arranque idéntico byte a byte, aunque son de máquinas distintas. **[V]** Es la firma del control, no de la máquina.

### 4.4 Diagnóstico

Lo verificado: **el formateo del 21/10/2026 vació los slots 2-99**, y el slot 0 se rellenó desde Windows sin `INFO` y con la etiqueta convertida en fichero.

Sobre las causas:

- **[H] Causa del fallo en la máquina.** Lo más probable es que el control no reconozca el slot 0 porque le falta `INFO`, que identifica tipo de disco, control y máquina. Solo se confirma probándolo en la máquina.
- **[H] Conversión de la etiqueta.** Todo indica que la exportación del gestor creó el fichero `KEBA` a partir de la etiqueta, porque la copia `FLOPPY000` ya lo contiene. No está demostrado en el código.
- **[H] Pérdida de `INFO`.** Se desconoce por qué falta, dado que la copia sí lo tiene. Puede deberse a una copia manual que ignorase los ocultos.
- **[H] Origen del slot 300.** Sin sector de metadatos, no lo escribió este gestor. Quizá lo escribió una herramienta en crudo con otro cálculo de offset. No está demostrado.

### 4.5 Comportamiento del sistema anfitrión

- **Linux** pone a 1 el bit sucio (offset `0x25` del slot 0) al montar en lectura y escritura. El USB estaba automontado en este estado. **[V]**
- **Leer un fichero** en un montaje de lectura y escritura también escribe en el USB: actualiza la fecha de acceso del directorio. **[V]** en esta misma investigación.
- **Windows** crea `System Volume Information` en el slot 0 al insertar el USB. **[V]** por las fechas y el contenido de la carpeta.
- **`fsck.fat -a` y Windows CHKDSK** pueden dañar los discos originales: `fsck.fat` declara no válida la etiqueta `KEBA\0…` y su reparación automática la elimina. Sucede también con los discos originales, no es un efecto de la reconstrucción. **[V]** con `fsck.fat -n`.

**Recomendación:** no monte un banco en escritura y desactive su automontaje. La aplicación lo lee sin montarlo.

## 5. Operaciones que no pierden información

| Operación | Riesgo | Motivo |
|---|---|---|
| Analizar, exportar, comparar, copiar | Ninguno | Solo lectura |
| Escribir `MAX BLOCK` | Mínimo | Un sector de metadatos |
| Escribir el terminador | Mínimo | Un sector del primer slot libre; sobrescribe su boot, que se guarda en el diario |
| Sincronizar FAT | Bajo | Solo si una copia es demostrablemente mejor |
| Quitar el bit sucio | Mínimo | Un bit |
| Copiar un huérfano o importar una imagen | **Sustituye un slot** | Requiere selección manual |
| Formatear | **Destruye un slot** | Requiere selección manual |

## 6. Hipótesis pendientes y cómo resolverlas

| # | Hipótesis | Cómo comprobarla |
|---|---|---|
| H1 | El control exige `INFO` | Probar la imagen candidata en la máquina; ver `COMPATIBILIDAD.md` |
| H2 | El control exige la etiqueta `KEBA` u OEM `BMK` | Comparar una imagen reconstruida con una exacta |
| H3 | El firmware usa la misma rejilla | Seleccionar varias posiciones y comprobar el contenido |
| H4 | El firmware acepta posiciones sin `MAX BLOCK` | Probar en un USB de ensayo |
| H5 | Numeración: ¿`FLOPPY004` debe ir en la posición 1? | Resuelto por el usuario el 05/11/2026: se queda en la posición 4 |
| H6 | Origen de los slots 101-761 y de la zona E | No afecta al funcionamiento |
