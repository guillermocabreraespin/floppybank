# Arquitectura

## Dos programas

`src/fbsimple` es el programa normal, con ventana Tkinter y compatible con Python 3.4, porque es la última versión que funciona en Windows XP y PySide6 no funciona ahí. No puede usar f-strings, `dataclasses` ni anotaciones de variables. Tiene su propio motor FAT12 con escritura; `tests/test_simple_cross.py` lo verifica con el parser de `floppybank` y con `fsck.fat`.

`src/floppybank` es el conjunto avanzado, solo para Linux, descrito a continuación. `fbsimple` reutiliza su detección de dispositivos en Linux.

El instalador de Windows incluye su propio Python 3.4.4 y Tcl/Tk, así que no necesita nada instalado. Ese Python ya no recibe parches, pero el programa no usa la red.

## Decisión técnica: Python y PySide6

Se mantiene la preferencia del encargo. El rendimiento no es un problema, porque el trabajo pesado es E/S de disco y un análisis completo de 8 GB tarda unos 2 s. Python además facilita tolerar datos dañados sin riesgos de memoria.

El acceso al dispositivo no requiere ejecutar la interfaz como root: se pide a UDisks2 un descriptor (`Block.OpenDevice`) y polkit se ocupa de autorizar. Probado en lectura con el USB real.

## Módulos

```
src/floppybank/
├── core/           Sin conocimiento de interfaz
│   ├── layout.py      Constantes del formato, con su procedencia
│   ├── errors.py      Jerarquía de errores
│   ├── blockio.py     BlockSource (lectura) y WriteSession (escritura protegida)
│   ├── devices.py     Detección con lsblk, UDisks2, identificación del destino
│   ├── partitions.py  Tablas MBR y GPT, zonas del disco y huecos
│   └── audit.py       Registro encadenado por hash, logs
├── fs/
│   ├── fat.py         Parser y verificador FAT12/16/32 tolerante a daños
│   └── fatformat.py   Creación de imágenes y construcción desde un árbol
├── formats/
│   └── imagefile.py   Identificación por contenido y conversión
├── analysis/          Solo lectura
│   ├── bank.py        Estructura propietaria: slots, metadatos, terminador
│   ├── diagnostics.py Hallazgos con gravedad y reparaciones posibles
│   ├── backup.py      Copias FLOPPYnnn y su comparación
│   ├── profiles.py    Perfil de máquina KEBA
│   ├── structure.py   Mapa de regiones y búsqueda por firmas
│   └── summary.py     Resúmenes en lenguaje claro
├── ops/
│   ├── slots.py       Escrituras de slot, como funciones puras
│   ├── repair.py      Plan, previsualización, aplicación, ensayo
│   └── imaging.py     Copia, restauración, clonado, comparación
├── cli.py             Línea de órdenes
└── gui/               Solo presentación
    ├── session.py     Estado y puerta única de escritura
    ├── workers.py     Hilos con progreso y cancelación
    └── pages/         Las 8 secciones
```

Las dependencias van en un solo sentido: `gui`/`cli` → `ops` → `analysis` → `fs`/`formats` → `core`.

## Principios de seguridad

**La capacidad de escribir no existe por defecto.** `BlockSource` no tiene ningún método de escritura y abre con `O_RDONLY`; una prueba lo comprueba. Solo `WriteSession` puede escribir.

**Las reparaciones son datos.** Cada una se calcula como una lista de `SectorWrite`, funciones puras sin efectos. Eso permite previsualizarla, ensayarla en una copia y derivar de ella las regiones autorizadas.

### Requisitos y dónde se cumplen

| Requisito | Implementación |
|---|---|
| Solo lectura por defecto | `BlockSource`; casilla «Solo lectura» activa al arrancar |
| Identificación inequívoca | `assert_writable_target`: serie, tamaño, USB, sin montar, no es disco del sistema |
| Advertencia explícita | `ConfirmDialog`: muestra lo que cambiará y exige escribir la serie o el nombre |
| Copia previa | `WriteSession` rechaza un dispositivo sin copia; `_require_backup` la verifica por hash |
| Espacio disponible | `check_free_space` |
| Validación de offsets y límites | `WriteSession._check`: alineación y límites |
| Sin escrituras fuera del área | Regiones derivadas del plan; todo lo demás se rechaza |
| El dispositivo no ha cambiado | `Fingerprint`: hash de 64 muestras repartidas, recomprobado al abrir la sesión |
| Registro de modificaciones | `AuditLog`, encadenado; diario con la imagen previa |
| Cancelación | `CancelToken`; una restauración cancelada se revierte |
| Primero en una copia | `trial_on_copy` y botón «Ensayar en una copia» |
| Dispositivo en uso | `O_EXCL`: el kernel rechaza un dispositivo montado |

### Verificación tras escribir

`WriteSession.verify` hace `fsync` y `POSIX_FADV_DONTNEED` antes de releer: sin eso se compararía la caché de páginas y no lo escrito en el USB. Si la relectura falla, se revierte con el diario.

### Limitaciones conocidas

- La huella es por muestreo, para que sea instantánea: un cambio pequeño entre las muestras no se detecta. La serie y el tamaño cubren el caso de sustituir el USB; el modo exclusivo cubre los cambios durante la escritura.
- Un USB sin número de serie no puede ser destino de escritura.
- Algunos USB baratos comparten número de serie entre unidades; se compara también el tamaño, y la confirmación muestra el modelo.
- Una memoria falsificada que declara más capacidad de la real no se detecta.
- Si se corta la corriente durante una escritura, lo que haya en curso queda a medias. El diario permite deshacer en imágenes; en un dispositivo se restaura la copia.

## Decisiones de diseño

| Decisión | Motivo |
|---|---|
| Parser FAT propio | Las bibliotecas fallan ante datos dañados; aquí hay que informar de cada inconsistencia y mantener los bytes crudos (la etiqueta `KEBA\0…` no es texto válido) |
| Identificar por contenido | `.dsk` puede ser crudo o de Amstrad, con otra geometría |
| No adivinar | Si dos FAT son igual de coherentes o la geometría es ambigua, se rechaza la reparación y se explica |
| Sustituciones nunca preseleccionadas | No sobrescribir datos recuperables sin decisión expresa |
| Copias dispersas | La imagen de 8 GB ocupa lo que tenga de datos no nulos |
| Sin escritura en dispositivo desde `write-slot` y `repair` | En la CLI se prepara una imagen y luego se vuelca con `device-apply` |

## Dependencias

| Paquete | Uso | Tipo |
|---|---|---|
| jeepney | D-Bus para UDisks2, Python puro | Obligatoria |
| PySide6-Essentials | Interfaz | Opcional (`[gui]`) |
| pytest, pytest-qt, mypy, ruff | Desarrollo | Opcional (`[dev]`) |

Versión del proyecto en `pyproject.toml` y `floppybank.__version__`; historial en `CHANGELOG.md`.
