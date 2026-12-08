# miniAnki

[English](README.md) | [한국어](README.ko.md) | [日本語](README.ja.md) | [简体中文](README.zh-CN.md) | **Español**

**Convierte tu pequeño lector de libros electrónicos en una máquina de Anki.**

Con miniAnki puedes estudiar tus mazos de Anki en los lectores Xteink (X3, X4, X4 Classic, X4 Pro). Sincroniza una
vez con Anki en tu ordenador y estudia sin conexión todo el tiempo que quieras. Al volver a sincronizar, tus repasos
llegan a Anki exactamente como si los hubieras hecho allí.

<p align="center"><img src="docs/media/study.gif" alt="Estudiando en el X4 Pro" width="260"></p>

## Características

- **Tus propios mazos.** Elige los mazos en Anki; las tarjetas, las imágenes y el calendario de repasos vienen con ellos.
- **Funciona sin conexión.** Solo necesitas Wi-Fi o un cable USB para sincronizar.
- **El mismo planificador que Anki.** El planificador de Anki 26.09.5 (con FSRS 6.6.2) funciona en el lector.
  Los intervalos se han comprobado con el motor de Anki, y los límites diarios y el orden de las tarjetas siguen sus reglas.
- **Sincronización segura.** Los repasos se combinan con las mismas reglas que la sincronización de Anki, después de
  hacer una copia de seguridad de tu colección. La siguiente sincronización con AnkiWeb funciona con normalidad.
- **Solo lo que cambió.** Después de la primera sincronización solo se envían de nuevo al lector los mazos que
  cambiaron. El complemento guarda copias de los mazos del lector;
  `Tools > miniAnki: Restore the reader from a backup...` restaura una.

<p align="center"><img src="docs/media/sync.gif" alt="Sincronizando con Anki" width="640"></p>

## Instalación

1. **Firmware**: descarga el archivo de tu lector desde la [última versión](../../releases/latest).

   | Lector | Archivo |
   |---|---|
   | X4 Pro | `miniAnki-<version>-crosspoint<base>-x4pro.bin` |
   | X4 Classic (X4C) | `miniAnki-<version>-crosspoint<base>-x4c.bin` |
   | X4 | `miniAnki-<version>-crosspoint<base>-x4.bin` |
   | X3 | `miniAnki-<version>-crosspoint<base>-x3.bin` |

   `<base>` es la versión de CrossPoint Reader en la que se basa miniAnki. En Chrome o Edge, abre
   https://crosspointreader.com/#flash-tools, elige tu lector y selecciona el archivo en `Custom .bin`.
   Los libros de la tarjeta SD no se borran.
2. **Complemento de Anki**: haz doble clic en `minianki-<version>.ankiaddon` (o usa
   `Tools > Add-ons > Install from file...`) y reinicia Anki.
3. **Reloj**: en el lector, ve a `Settings > System > Clock`, elige tu zona horaria y pulsa `Sync Clock Now` una vez.

Usa el firmware y el complemento de la misma versión (el complemento lo comprueba al sincronizar).

## Uso

1. En el lector, abre `miniAnki` > `Menu` > `Connect to computer` (Wi-Fi o unidad USB).
2. En Anki, abre `Tools > miniAnki: Sync with the reader...`. Elige tu lector en `Device` y después Wi-Fi o la
   carpeta de la tarjeta SD. Marca los mazos que quieras llevar al lector y pulsa `Sync`.
3. Estudia en el lector. Vuelve a sincronizar cuando quieras.

### Estudiar en el lector

En la parte inferior de la pantalla de la tarjeta están `Menu · Undo · Again · Good`; sobre Again y Good aparece el
intervalo hasta el siguiente repaso.

| Acción | X4 Pro (táctil) | X3, X4, X4 Classic (botones) |
|---|---|---|
| Ver la respuesta | Cualquier botón lateral, o toca la tarjeta | Botón `Again` o `Good` |
| Again | Botón lateral izquierdo, o toca `Again` | 3.er botón inferior |
| Good | Botón lateral derecho, o toca `Good` | 4.º botón inferior |
| Deshacer | Toca `Undo` | 2.º botón inferior |
| Menú (bandera, borrar nota, salir del mazo) | Toca `Menu` | 1.er botón inferior |
| Desplazar una tarjeta larga | Desliza hacia arriba o abajo | Botón lateral superior o inferior |

Cuando no queda nada por estudiar, los botones `Again` y `Good` muestran `Exit` y vuelven a la lista de mazos.
`Menu` abre el menú (deshacer si hay algo que deshacer, salir del mazo).

<p align="center"><img src="docs/media/buttons.gif" alt="Estudiando con botones en el X4 Classic" width="260"></p>

En los lectores con botones, la lista de mazos funciona así: con los botones laterales te mueves entre los mazos, `Confirm`
abre uno, `Left` abre el menú (conectar al ordenador, fuente y tamaño de las tarjetas, orden aleatorio, borrar un mazo)
y `Back` vuelve al inicio.

### New and missed

`New and missed`, en la lista de mazos, te permite repasar otra vez las tarjetas de hoy: las que respondiste con
Again y las nuevas que estudiaste hoy, incluidas las que estudiaste en Anki antes de sincronizar. Esta práctica no cambia
la programación de ninguna tarjeta. Again mantiene la tarjeta en la ronda, Good la quita y Undo deshace cualquiera de los dos. Si lo
dejas a medias, la próxima vez continúas con las tarjetas que queden. Activa `Menu > Shuffle new & missed` para mezclar el
orden en cada ronda.

## Limitaciones

- **No se reproduce audio ni vídeo.**
- Las fórmulas (MathJax) se muestran con caracteres Unicode aproximados. No se muestran la escritura árabe ni otras escrituras
  complejas, como la devanagari (hindi), la tailandesa o la jemer.
- No se admiten mazos filtrados. Las opciones de los mazos se cambian en Anki, no en el lector.
- El lector no usa el equilibrador de carga (load balancer) de Anki, así que una fecha de repaso puede variar uno o dos
  días dentro del margen aleatorio (fuzz).
- No uses `Settings > OTA update` en el lector: sustituye miniAnki por el CrossPoint Reader original.

## Compilación

Consulta [docs/BUILD.md](docs/BUILD.md) (en inglés).

## Créditos y licencia

- El firmware (`firmware/`) es un fork de [CrossPoint Reader](https://github.com/crosspoint-reader/crosspoint-reader)
  y usa el [FreeInk SDK](https://github.com/Free-Ink/freeink-sdk) (ambos con licencia MIT).
- El planificador está portado de [Anki](https://github.com/ankitects/anki) (AGPL-3.0-or-later).
- miniAnki es un proyecto independiente, sin relación con Anki ni con Xteink.

---

Si miniAnki te ayuda a estudiar, dale una ⭐ en GitHub. Así más gente podrá encontrar el proyecto.
