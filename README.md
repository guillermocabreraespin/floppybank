# FloppyBank

![Programa](docs/capturas/programa.png)

Prepara y gestiona memorias USB para emuladores de disquete **Gotek** y compatibles (ipcas USB Floppy Emulator V2): la alternativa al `USB Floppy Emulator`, en Linux y en Windows XP, 7, 8, 10 y 11.

> **Estado:** probado con pruebas automáticas, con la imagen de un USB real y en Wine como Windows XP. **Aún no se ha probado en un Windows real, ni escribiendo en un USB físico, ni en el emulador.** Haga la primera prueba con un USB que no le importe: ver [docs/COMPATIBILIDAD.md](docs/COMPATIBILIDAD.md).

## Qué hace

- **Formatear USB:** lo deja con 100 disquetes (o menos si no cabe) de 1,44 MB, 1,2 MB o 720 KB, y guarda antes una copia de lo que va a borrar.
- **Gestionar ficheros de cada posición:** añadir desde el PC, sacar al PC, copiar, cortar y pegar entre disquetes, renombrar, borrar y crear carpetas.
- **Imágenes:** exportar e importar `.img`, `.dsk`, `.ima`, `.flp` y `.vfd` en crudo.
- **Reparar:** un disquete o el USB completo. Ver la lista de abajo.

Antes de modificar un disquete guarda cómo estaba en `FloppyBank/copias`, dentro de su carpeta personal.

## Instalación

Descargue el instalador desde [Releases](https://github.com/guillermocabreraespin/floppybank/releases).

**Ubuntu o Debian** (release *Linux*):

```bash
sudo apt install ./FloppyBank-0.2.0-Linux.deb
```

**Windows XP SP3, 7, 8, 10 y 11** (release *Windows*): `FloppyBank-0.2.0-Windows-XP-10-11-Setup.exe`, un único instalador que incluye todo lo necesario. El programa pide permisos de administrador, porque Windows los exige para acceder a un USB en crudo.

## Qué repara

| Daño | Solución |
|---|---|
| `System Volume Information`, papelera y `Thumbs.db` creados por Windows | Los elimina y libera su espacio |
| Marca de volumen en uso | La quita |
| Copias de la FAT distintas | Usa la más coherente con los ficheros |
| Sector de arranque destruido | Lo reconstruye si puede deducir el formato |
| Cadenas rotas, bucles, datos compartidos y tamaños incoherentes | Recorta el fichero y **avisa de que puede estar incompleto** |
| Clústeres sin fichero | Los libera |
| Etiqueta KEBA convertida en un fichero vacío, `INFO` sin sus atributos | Los restaura |
| Contador de posiciones o marca de fin perdidos | Los restaura sin tocar los disquetes |

**Lo que no puede hacer:** recuperar datos sobrescritos. Si Windows ha formateado el USB completo, se detecta y se avisa, pero los primeros disquetes están perdidos salvo que tenga una copia. Igualmente, un `INFO` que falta no se puede inventar: el programa lo indica para que lo restaure desde una copia.

## Límites

- Nombres de 8+3 caracteres, como en un disquete; los largos se acortan y se avisa.
- Desde esta ventana no se hacen copias completas del USB. En Linux, use la línea de órdenes (`floppybank backup`, `floppybank device-apply`).
- Solo se ven las primeras 100 posiciones. Discos más allá, como la posición 300 de la muestra, requieren la línea de órdenes.

## Herramientas avanzadas (Linux, desde el código)

```bash
./install.sh
```

Instala también `floppybank` (línea de órdenes) y `floppybank-avanzado` (análisis, ingeniería inversa y mapa de particiones). Órdenes principales: `devices`, `analyze`, `plan`, `repair`, `backup`, `verify-backup`, `workcopy`, `compare`, `device-apply`.

## Compilar los instaladores

```bash
bash packaging/build_deb.sh
```

```bash
bash packaging/build_windows.sh
```

## Precauciones con estos USB

- **No los monte en escritura** ni los inserte en Windows: Linux marca el bit sucio y hasta leer un fichero cambia su fecha de acceso; Windows crea `System Volume Information`. Linux los automonta en escritura al conectarlos: desmóntelos o desactive el automontaje.
- **No use `fsck -a`**: elimina la etiqueta original `KEBA` de los discos de la máquina. CHKDSK podría hacer lo mismo; no se ha probado.
- Una copia completa incluye los restos de usos anteriores del USB, que pueden ser documentos privados.

## Documentación

- [Informe de ingeniería inversa](docs/INFORME_INGENIERIA_INVERSA.md)
- [Arquitectura](docs/ARQUITECTURA.md)
- [Algoritmos de reparación](docs/ALGORITMOS_REPARACION.md)
- [Compatibilidad y prueba en hardware](docs/COMPATIBILIDAD.md)
- [Casos de prueba](docs/CASOS_DE_PRUEBA.md)

## Desarrollo

```bash
.venv/bin/python -m pytest
```

```bash
.venv/bin/mypy
```
