# Algoritmos de diagnóstico y reparación

## Procedimiento

1. **Analizar**: `scan_bank` recorre toda la capacidad física.
2. **Identificar daños**: `diagnose` produce hallazgos con gravedad, indicando si son hipótesis.
3. **Determinar qué se recupera**: comparación con copias y búsqueda de huérfanos.
4. **Informe**: `write_report` (JSON).
5. **Proponer**: `propose`. Solo se preseleccionan las reparaciones que no pierden información.
6. **Previsualizar**: `preview` cuenta los bytes y sectores reales que cambiarían.
7. **Copia de seguridad**: obligatoria en dispositivos y verificada por hash.
8. **Ejecutar**: `apply_plan`, dentro de una `WriteSession`.
9. **Verificar**: relectura sin caché y nuevo análisis; si falla, se revierte.

`trial_on_copy` hace los pasos 8 y 9 sobre una copia, y además comprueba por hash que **todo lo que queda fuera de las regiones del plan sigue igual**.

## Reconocimiento del banco

Puntuación por evidencias, para no confundir un USB normal, ni una imagen de 1,44 MB, con un banco:

| Evidencia | Puntos |
|---|---|
| `UPDATE TIME:` en el sector 0xBFF del slot 0 | 2 |
| `MAX BLOCK:` en el slot 0 | 2 |
| Terminador | 2 |
| Sectores de arranque en la rejilla (2-4 / 5 o más) | 1 / 2 |
| Etiquetas `FLPPY<n>` coherentes con su posición | 2 |

Es un banco con 3 puntos o más. Confianza: alta con 5, media con 3, baja por debajo.

## Clasificación de cada slot

| Estado | Condición |
|---|---|
| Sin datos | Sector de arranque todo `00`, `FF` o `F6` |
| Terminador | `00 00 00` + BPB válido + `55AA` |
| Desconocido | Con datos y sin BPB válido |
| Dañado | Con BPB y errores graves en la comprobación FAT |
| Usado | Comprobación correcta, con ficheros o clústeres ocupados |
| Vacío | Comprobación correcta, sin nada |

Además, cada slot se marca como dentro o fuera del alcance del gestor. Un slot **usado fuera de alcance** es un huérfano: datos que el emulador no puede seleccionar.

## Comprobación FAT

`check_volume` equivale a `fsck -n`:

- Declaración de tamaño frente a datos disponibles (`TRUNCATED`).
- Firma `55AA`, salto, bit sucio.
- Descriptor de medio del BPB frente al de la FAT.
- Igualdad de todas las copias de la FAT.
- Recorrido de directorios sin seguir bucles.
- Por cada fichero: cadena sin bucles ni clústeres libres, tamaño coherente con la cadena.
- Clústeres compartidos entre ficheros (`CROSSLINK`).
- Clústeres ocupados sin dueño (`LOST_CLUSTERS`).
- Nombres no válidos.

El tipo de FAT se decide por número de clústeres (regla oficial de Microsoft), no por el texto del BPB.

## Reparaciones

| Daño | Hallazgo | Reparación | ¿Preseleccionada? |
|---|---|---|---|
| FAT distintas | `FAT_MISMATCH` | `sync_fat` | Sí |
| Bit sucio | `DIRTY_FLAG` | `clear_dirty` | Sí |
| Falta `MAX BLOCK`, o valor imposible | `NO_MAX_BLOCK`, `MAX_BLOCK_*` | `set_max_block` | Sí |
| Falta el terminador | `NO_TERMINATOR`, `TERMINATOR_MISMATCH` | `write_terminator` | Sí |
| Sector de arranque destruido | `SLOT0_NOT_FAT`, `VENDOR_REJECTS` | `rebuild_boot` | No |
| Slot en blanco o terminador dentro de rango | `BLANK_IN_RANGE`, `TERMINATOR_IN_RANGE` | `format_slot` | No |
| Disco reconstruido, hay original | `KEBA_NO_INFO`, `KEBA_LABEL_AS_FILE` | `restore_from_orphan` | No |
| Contenido distinto de la copia | `BACKUP_DIFFERS` | `restore_from_backup` | No |

### `sync_fat`: elegir la FAT correcta

Copiar siempre FAT1 sobre FAT2 propagaría el daño cuando la dañada es FAT1. Por eso se puntúa cada copia contando cuántos ficheros de los directorios quedan inconsistentes con ella, y se usa la de menos fallos.

Si las dos empatan pero difieren, **se rechaza la reparación**: no hay base para elegir y la única salida fiable es una copia.

### `rebuild_boot`: deducir la geometría

El descriptor de medio es ambiguo: `F0` vale para 1,44 MB y DMF, y `F9` para 1,2 MB y 720 KB. La segunda FAT aporta lo que falta: se acepta solo la geometría en la que los primeros bytes de la FAT se repiten en `1 + sectores_por_FAT`. Si no queda exactamente una candidata, se rechaza. Se conservan el código de arranque y la etiqueta.

### `set_max_block`: valor propuesto

Por orden: el valor declarado si es posible; la posición del terminador; el último slot con FAT dentro de los 100 primeros. No se reduce nunca por debajo de lo que hay en uso.

### `restore_from_orphan`: copia exacta

Un huérfano se propone como fuente **solo si contiene, con el mismo contenido, todos los ficheros del slot a reparar** (salvo añadidos del anfitrión y el `KEBA` vacío), y además tiene etiqueta original. Compartir nombre no basta.

Resultado: idéntico byte a byte al original.

### `restore_from_backup`: reconstrucción lógica

La copia en árbol ha perdido información, de modo que la imagen se reconstruye así:

1. Sector de arranque de un disco original del propio banco, sin cambios.
2. Etiqueta de volumen con sus bytes originales.
3. `INFO` primero, con atributo `0x03`.
4. Resto de ficheros contiguos, con atributo `0x00` como en los originales y orden `SGM_ORDER`.
5. El fichero `KEBA` vacío no se copia: es la etiqueta.

**Equivalencia lógica, no identidad byte a byte**: mismos nombres, contenido y atributos del perfil. La posición física y algunas fechas no se pueden recuperar. El programa lo indica en la propia acción.

### Imágenes desplazadas

`find_offgrid_boot_sectors` localiza sectores de arranque fuera de la rejilla. Sirve para detectar y documentar un desplazamiento y, con los offsets, volver a colocar las imágenes con `action_import_image`. Se deja como acción manual, porque un sector de arranque fuera de la rejilla también puede ser un dato cualquiera.

### Reglas entre acciones

- Dos sustituciones del mismo slot se rechazan: hay que elegir una.
- Una escritura contenida por completo en otra posterior se descarta por redundante.
- Cualquier otro solape se rechaza, porque cada acción se calculó sobre el estado anterior.
- Una escritura de `MAX BLOCK` que otra acción anularía provoca un error.

## Búsqueda de estructuras

`carve` recorre sectores alineados buscando:

- sectores de arranque con BPB válido;
- directorios (entradas 8.3 consecutivas plausibles);
- firmas de fichero (ZIP, OLE, PDF, PNG, JPEG, RAR, 7z, GZIP, PE).

Un resultado indica que ahí empieza algo con ese aspecto. No garantiza que el fichero esté completo. No reconstruye ficheros fragmentados.

## Lo que no se puede reparar

| Situación | Motivo | Qué hace la aplicación |
|---|---|---|
| Datos sobrescritos sin copia | No existen | Lo informa; extrae lo legible |
| Slots 5-9, 11, 18-20, 24, 32, 33, 37 de la muestra | No hay copia | No inventa contenido |
| Directorio destruido sin copia | No hay nombres ni tamaños | Muestra los sectores y firmas |
| Sectores físicamente ilegibles | Fallo del medio | Los anota, los trata como ceros y lo indica |
