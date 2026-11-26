# k530ctl: Redragon K530 en Linux

**English summary.** An unofficial tool to control the lights, profiles and key map of the
Redragon K530 DRACONIC RGB (non-Pro, USB `0c45:5004`) from Linux. The protocol was
reverse-engineered from the vendor's Windows configuration tool for interoperability; no
vendor files are included. It has a command line (`./k530`) and a local web interface
(`./k530 web`). Writes are planned first, backed up, read back and rolled back on mismatch.
It was tested on **one** keyboard; see [what is tested](#estado-de-las-pruebas). It needs a
USB **data** cable (Bluetooth exposes no configuration interface). Use at your own risk.

---

Herramienta **no oficial** para controlar las luces, los perfiles y el mapa de teclas del
**Redragon K530 DRACONIC RGB (versión no Pro)** desde Linux, porque el software del fabricante
solo existe para Windows y ya no se distribuye. No está afiliada a Redragon.

> **Úsala bajo tu responsabilidad.** Escribe en la memoria del teclado. Está pensada para que
> eso sea seguro (ver [Seguridad](#seguridad)), pero se probó en **una sola unidad**.

## Requisitos

- Linux, Python 3 (probado con 3.12) y `sudo`.
- Un cable USB **de datos** (muchos cables solo cargan). Por **Bluetooth no se puede
  configurar**: en ese modo el teclado no expone la interfaz de configuración.
  Si los ajustes hechos por cable se mantienen al usar el teclado por Bluetooth **no está
  probado** (se guardan en el teclado, así que es probable).
- Sin dependencias externas: solo la biblioteca estándar de Python.

## Uso rápido

```bash
git clone <esta-url> && cd k530-linux
./k530 effects               # lista los efectos de luz
./k530 show                  # estado actual
./k530 web                   # interfaz gráfica en tu navegador (pide sudo)
```

`./k530` ejecuta `sudo python3 k530ctl.py`, porque abrir el dispositivo requiere root.

### Interfaz web local

`./k530 web` muestra una dirección como `http://127.0.0.1:8530/?t=...`. Ábrela en el
navegador (si no se abre sola, copia la dirección). Tiene pestañas de **Luces**, **Teclas**,
**Perfiles** y **Respaldos**, y un **Registro** de lo que hace. Detener: `Ctrl+C`.

Solo escucha en `127.0.0.1`, exige el token de la dirección, revisa los encabezados `Host` y
`Origin` (contra DNS rebinding y peticiones de otras páginas), y después de abrir el teclado
baja a tu usuario. Las operaciones experimentales exigen marcar una casilla.

### Línea de comandos

```bash
./k530 effect static --apply            # cambia el efecto (nombre o número)
./k530 brightness 2 --apply             # brillo 0..4
./k530 speed 4 --apply                  # velocidad 0..4
./k530 brightness 1 --apply --try 6     # prueba 6 s y se deshace solo
./k530 keymap                           # mapa de teclas del perfil activo
./k530 map 105 key:a --apply --experimental
./k530 backup                           # guarda el estado completo
./k530 restore backups/ARCHIVO.json --apply --experimental
```

Sin `--apply` los comandos solo **muestran el plan** y no envían nada.

## Estado de las pruebas

| Función | Estado |
|---|---|
| Lecturas (`info`, `show`, `keymap`, `backup`) | probado en un teclado real |
| `effect` (4, 6, 10, 11, 12, 16, 17, 18) y `brightness`, `speed` | probado en un teclado real |
| `color`, `map` (cambio de una tecla), `profile`, `restore` | **experimental**: la escritura corrió en hardware solo en casos puntuales; piden `--experimental` |
| Resto de efectos (1, 2, 3, 5, 7, 8, 9, 13, 14, 15) | experimental |
| Efecto 20 ("Coastal") | no soportado |

Lo que **no** está confirmado: qué significa cada valor (por ejemplo que brillo 4 sea el
máximo o que la velocidad esté invertida) se dedujo del programa de Windows y de los valores
de fábrica. Los nombres de los efectos vienen de su archivo de idioma, traducidos por máquina.

## Lo que no se puede (todavía)

- **Fn + tecla no se puede remapear**: esas combinaciones las genera el firmware y no pasan
  por la tabla editable. Se probó con Fn+Ñ. Una alternativa desde el sistema (no desde el
  teclado) está en [`extras/`](extras/).
- Colores por tecla, macros, actualización de firmware y la tasa de reporte USB no están
  implementados.
- Efectos y ajustes con bytes cuyo significado no se conoce siguen sin exponerse.

## Seguridad

Cada operación de escritura:

1. se **planifica** primero (nada se envía sin `--apply`);
2. guarda un **respaldo** completo en `backups/` (carpeta ignorada por git: es de tu unidad);
3. **lee de vuelta** lo escrito y lo compara con lo previsto;
4. si no coincide, **devuelve** los bytes anteriores;
5. solo envía comandos que usa el programa de Windows (nunca el desconocido `0xEE`).

La estructura del dispositivo se valida (firma `55 aa ff 02` y el ID `0c45:5004`) antes de
escribir. Cualquier otro teclado con ese mismo ID USB **no está probado**.

## Pruebas automáticas

```bash
python3 -B -m unittest -v test_k530ctl test_k530web
```

Usan un teclado simulado: validan la lógica (checksums, escrituras acotadas, rollback,
seguridad de la interfaz web), **no** que un teclado real acepte cada comando.

## Cómo está hecho

El protocolo se dedujo analizando el programa de configuración de Windows. Los detalles
(formato de paquetes, tabla de comandos, mapa de bytes, qué se probó y qué es inferencia)
están en [NOTES.md](NOTES.md).

| Archivo | Contenido |
|---|---|
| `protocol.py` | paquetes de 64 bytes, codificación de teclas, bloque de luces |
| `k530ctl.py` | comandos y la tubería de seguridad |
| `k530web.py`, `web/index.html` | servidor local y página |
| `read_config.py`, `probe.py`, `fn_probe.py`, `effect_test.py` | herramientas de diagnóstico |
| `test_*.py` | pruebas con teclado simulado |
| `extras/` | regla `hwdb` de ejemplo para Fn+Ñ → play/pausa desde Linux |

## Colaborar

Si tienes otro modelo con el mismo ID USB o un resultado distinto, abre un issue con la salida
de `./k530 info` (no incluye datos personales) y qué probaste.

## Aviso legal

Redragon es una marca de su titular. Este proyecto no está afiliado ni respaldado por Redragon
y no incluye archivos del fabricante. La interoperabilidad se logró observando el
comportamiento del software y del teclado propios. Licencia: [MIT](LICENSE).
