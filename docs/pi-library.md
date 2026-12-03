# Biblioteca privada en la Raspberry Pi

Windows detecta la reproducción. El servicio de la Pi consulta los proveedores, conserva sus respuestas y aplica el ajuste que corresponde a la pista de esa fuente. Windows muestra la letra desde su caché cuando vuelve a oír esa pista. Un vídeo de YouTube, otro vídeo del mismo tema y Spotify tienen ajustes independientes. El modo local sigue disponible al quitar `LYRICA_LIBRARY_URL` y reiniciar Lyrica.

## Instalación y conexión

Al actualizar una instalación existente, actualiza primero el servicio de la Pi y después el cliente de Windows. El servicio puede atender durante ese intervalo las solicitudes del cliente anterior. Los registros anteriores conservan sus identificadores y ajustes.

La unidad de usuario [lyrica-library.service](../deploy/lyrica-library.service) espera la instalación bajo `~/.local/share/lyrica-library/`. Coloca allí un entorno Python 3.11 o superior en `venv/` con las dependencias de `pyproject.toml`. El enlace `current` debe apuntar a una copia del proyecto con `src/lyrica`. Crea `data/` y un archivo privado `library.env` con `LYRICA_LIBRARY_TOKEN` generado al azar. Las credenciales opcionales de proveedores se configuran en este archivo en la Pi. La opción `LYRICA_LIBRARY_VIDEO_CUTS=1` permite consultar los cortes de un ID de vídeo confirmado.

Instala la unidad bajo `~/.config/systemd/user/`, ejecuta `systemctl --user daemon-reload` y `systemctl --user enable --now lyrica-library.service`. Con persistencia de usuario habilitada, el servicio arranca también sin una sesión SSH abierta. Verifica el estado con `systemctl --user status lyrica-library.service`.

El cliente de Windows usa estos ajustes en el `.env` junto al ejecutable:

```dotenv
LYRICA_BROWSER_SOURCE=1
LYRICA_LIBRARY_URL=http://127.0.0.1:43830
LYRICA_LIBRARY_TOKEN=<mismo valor privado que en la Pi>
```

El puerto 43829 recibe las lecturas de la extensión. El puerto 43830 es el extremo local del túnel hacia la Pi. Para iniciar y reconectar el túnel se incluye [library-tunnel.ps1](../deploy/library-tunnel.ps1). Arráncalo con `-SshAlias` y el alias SSH ya configurado. En la instalación de Windows se puede usar un acceso directo en la carpeta Inicio del usuario. Si ya tenías la extensión desempaquetada, pulsa **Recargar** en su tarjeta de `chrome://extensions` y recarga las pestañas de música para activar la detección de IDs.

## Datos y recuperación

En una primera reproducción, la Pi busca la letra y la portada de catálogo en paralelo. Windows puede mostrar la primera que llegue mientras espera la otra. La letra usa el ajuste de la pista y, cuando están habilitados, los cortes del vídeo. La respuesta completa queda guardada en Windows para la siguiente reproducción. Si solo se ha actualizado uno de los dos equipos, la biblioteca sigue entregando la respuesta completa.

Si falla la conexión con el catálogo de portadas, la Pi programa un nuevo intento a partir de los 30 segundos. Las caídas consecutivas duplican la espera hasta un máximo de 30 minutos. Una búsqueda completada sin coincidencias conserva su plazo de 14 días. Los reintentos se hacen mientras se escucha la pista o cuando vuelve a reproducirse.

- **Pi.** La base principal es `data/library.sqlite3`. Guarda grabaciones, registros por fuente, resultados de letras, estados de los proveedores, portadas asociadas, ajustes y sus revisiones. Las búsquedas de catálogo y sus archivos auxiliares viven en `data/runtime/`.
- **Windows.** La copia local y la cola de ajustes están bajo `%LOCALAPPDATA%\Lyrica\library\` por defecto. El ajuste se aplica en el PC. El cliente reintenta al recuperar la conexión y conserva las dos versiones de un ajuste en conflicto hasta la siguiente edición explícita. Al poner un ajuste a cero, ese cambio también se sincroniza.
- **Identidad.** La etiqueta visible puede omitir paréntesis o un canal repetido. Para el catálogo se usan los datos originales, la duración y los calificadores de versión. Si Chrome solo confirma la plataforma, se usa una clave provisional con metadatos suficientes. Con fuente incierta el ajuste permanece sin atribuir.
- **Portadas.** La Pi devuelve la portada de catálogo que coincide con la grabación. Si falta, Windows puede enviar la miniatura publicada por el reproductor una vez confirmado el ID del vídeo o identificada una edición única en Spotify. La Pi guarda los bytes en `covers` y los vincula a esa pista y grabación en `player_covers`. Dos vídeos con los mismos créditos pueden conservar imágenes diferentes. Si el túnel está desconectado, el cliente guarda el envío pendiente en SQLite y lo reintenta al reconectar.
- **Spotify de escritorio.** Windows entrega los metadatos y la cronología por separado. Durante un cambio de canción, Lyrica muestra el título y retiene los ajustes hasta confirmar la reproducción. La Pi busca la pista por artista, título y álbum, comprueba el número cuando ambos registros lo incluyen y admite hasta un segundo de diferencia respecto de la duración guardada. Una coincidencia única recupera la letra y el ajuste existentes. Si dos ediciones encajan, el ajuste queda pendiente. La identificación funciona con datos locales.
- **Respaldo.** Copia la base activa mediante `sqlite3.Connection.backup()` y ejecuta `PRAGMA integrity_check` sobre la copia. Conserva también `library.env` en almacenamiento privado. Para revisar las decisiones de caché usa `journalctl _SYSTEMD_USER_UNIT=lyrica-library.service`.

## Importar una biblioteca de Windows

Transfiere `cache/` y el mapa `offsets` de `settings.json` a un directorio privado de importación. Desde la Pi ejecuta:

```sh
base="$HOME/.local/share/lyrica-library"
export PYTHONPATH="$base/current/src" LYRICA_CACHE_DIR="$base/data/runtime"
"$base/venv/bin/python" -m lyrica.library.migrate --root "$base/import/windows" --db "$base/data/library.sqlite3"
```

El informe predeterminado es una simulación. Repite con `--apply` para importar. El importador conserva los ajustes nuevos de la Pi y contabiliza entradas existentes o incompatibles. Para reutilizar la caché de portadas y catálogo, copia también `covers/` y `matches/` en `data/runtime/` conservando fechas y archivos existentes.

Los ajustes antiguos de Chrome conservan su clave original. Si conoces la pista de destino y ya está registrada, pasa `--assign-offset 'clave original'` y `--to-track ID` en lugar de `--root`. Revisa la simulación y añade `--apply` para asignarlo. La asignación requiere un destino sin una corrección previa.
