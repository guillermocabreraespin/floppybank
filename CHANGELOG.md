# Historial de cambios

## 0.2.0 (2026-11-05)

- Programa sencillo nuevo, compatible con Python 3.4: formatear el USB en 100 disquetes, gestionar sus ficheros y reparar.
- Reparación de daños típicos de Windows.
- Logo e iconos.
- Instaladores: `.deb` y uno único para Windows XP SP3, 7, 8, 10 y 11.
- Un USB normal ya no se muestra como 100 disquetes dañados.
- La ventana aparece antes de abrir el USB.
- Al compilar en Wine ya no se añaden accesos directos al menú de Linux.

## 0.1.0 (2026-11-05)

Primera versión, verificada con imagen real y pruebas automáticas. Sin validar en hardware.

- Ingeniería inversa del formato: rejilla de 1,5 MiB, sector de metadatos, terminador.
- Análisis, diagnóstico y reparación con plan, previsualización, ensayo y diario de deshacer.
- Copia, restauración, comparación y búsqueda por firmas.
- Interfaz PySide6 con ocho secciones y línea de órdenes.
- Acceso a dispositivos mediante UDisks2.
- Mapa gráfico de particiones (MBR, GPT, lógicas, discos sin tabla) para USB e imágenes, sin pedir permisos.
- Los USB aparecen y desaparecen solos al conectarlos o quitarlos; botón para desmontar.
- Inicio guiado y resúmenes en lenguaje claro; «posición» en lugar de «slot» en la interfaz.
