# Biblioteca de letras y sincronización en Raspberry Pi

**Objetivo.** Centralizar la consulta a proveedores y el almacenamiento de letras, tiempos y ajustes manuales. Al repetir una canción conocida, Lyrica debe recuperar el resultado guardado. Cada vídeo o pista conserva su ajuste de sincronización.

**Punto de partida.** Windows ya proporciona la sesión y el reloj. La extensión comprueba la página que reproduce audio y hoy envía sitio, título, artista, duración y posición. El ajuste manual está en `settings.json` bajo `aplicación|artista original|título original`. La caché de letras tiene su propia identidad y estados por proveedor. Se mantienen los criterios de compatibilidad de versiones del [contrato actual](../../song-identity-sessions-cache.md).

## Arquitectura propuesta

| Componente | Responsabilidad |
|---|---|
| Lyrica en Windows | Detecta los cambios de reproducción, cruza Chrome con la sesión de Windows, dibuja la letra y aplica el ajuste. Guarda una copia local de resultados y cambios pendientes. El reloj se calcula en el PC. |
| Túnel SSH persistente | Conecta un puerto local del PC con el servicio de la Pi. Puerto propuesto para el servicio: `43830`. El receptor de la extensión conserva `43829`. Lyrica comprueba disponibilidad fuera del hilo gráfico. |
| Servicio en la Pi | Recibe la identidad de la reproducción, consulta SQLite y llama a los proveedores cuando hace falta. Ejecuta el código de proveedores en modo servicio, independiente de Tk, Windows y Chrome. |
| SQLite en el disco de la Pi | Guarda grabaciones, pistas por fuente, letras, estados de búsqueda y ajustes. Solo el servicio abre el archivo. El cliente accede mediante la API por SSH. |

El servidor y el extremo local del túnel escuchan en `127.0.0.1`. El cliente de escritorio autentica sus solicitudes con una credencial de la instalación. El endpoint de la extensión sigue limitado a observaciones de Chrome. El túnel se abre una vez por conexión, con reconexión gradual. La base se respalda mediante la API de backup de SQLite y se comprueba restaurando una copia. [OpenSSH](https://man.openbsd.org/ssh#L) · [SQLite y acceso desde procesos del mismo equipo](https://sqlite.org/wal.html) · [Backup de SQLite](https://sqlite.org/backup.html)

## Identidades y datos

| Entidad | Clave y contenido |
|---|---|
| Grabación | ID interno, artista, título original, título de búsqueda, duración y calificadores de versión. Guardar los títulos originales permite distinguir una toma en vivo aunque la tarjeta oculte el lugar entre paréntesis. |
| Pista de una fuente | Fuente confirmada e ID nativo si está disponible. Índice único en `(fuente, id_externo)` para IDs presentes. Ejemplos de fuentes: `youtube`, `youtube_music`, `spotify`, `soundcloud`, `instagram`. Guardar aplicación y perfil por separado como evidencia de origen. Una grabación puede tener varias pistas de fuente. |
| Letra sincronizada | Grabación, proveedor o combinación de proveedores, revisión, letra y tiempos por línea y por palabra cuando existan. Conservar los datos de calidad, coros, idioma y procedencia que devuelve el motor actual. |
| Ajuste manual | Una fila por pista de fuente con valor firmado en milisegundos y revisión. Convertir los segundos actuales al importar. Cero es un restablecimiento explícito que también se sincroniza. El ajuste se aplica al reloj durante la reproducción, sin modificar los tiempos originales. |
| Estado de búsqueda | Identidad de consulta validada, proveedor, resultado, último intento y próximo reintento. Guardar también las consultas sin coincidencia. Un índice único por identidad y proveedor evita duplicados. |

**Reglas cuando faltan datos.** Para YouTube, extraer el ID solo de formatos reconocidos de la pestaña que coincide con la sesión. En Spotify Web, aceptar un ID de pista cuando la página identifica la pista que suena: una URL de playlist abierta por sí sola es insuficiente. En Spotify de escritorio, usar el origen nativo que expone Windows. Para SoundCloud aceptar una referencia de pista verificable cuando esté disponible. Enviar al servidor únicamente el identificador necesario, sin URL completa. Un ID obtenido al inspeccionar la página debe corresponder a la misma lectura que confirmó la reproducción.

Con fuente conocida y sin ID, crear una identidad provisional a partir de fuente, artista, título original, álbum, versión y duración fiable. Reutilizar un ajuste provisional solo ante una coincidencia única y suficiente. Con fuente desconocida, tiempos iniciales incompletos o varios candidatos, mantener el ajuste de esa reproducción en el cliente hasta poder atribuirlo. Si llega confirmación tarde, comprobar que sigue sonando la misma sesión antes de asociarlo. Si ya hay un ajuste guardado para esa pista y hay una edición pendiente, conservar ambas revisiones hasta resolver el conflicto. Un reel que solo informa «Instagram» queda sin búsqueda musical hasta contar con identidad suficiente.

**Ejemplo de control.** Un videoclip de YouTube con introducción puede necesitar `+2000 ms`; la pista de Spotify, `−250 ms`; otro vídeo de YouTube del mismo tema, `0 ms`. Son tres ajustes independientes. YouTube Music y YouTube tienen espacios separados incluso si exponen el mismo ID. Spotify Web y escritorio pueden compartir pista cuando ambos se vinculan inequívocamente al mismo ID de Spotify. La letra base solo se reutiliza si la identidad y la versión son compatibles. Una sesión en vivo con tiempos diferentes recibe su propia grabación o queda pendiente. Se conserva la corrección de cortes de vídeo existente como cálculo independiente.

## Cómo evitar consultas repetidas

1. Consultar al cambiar de pista o cuando mejora su identificación. Un cambio de posición, una pausa o un latido de la extensión no dispara una búsqueda. Un resultado tardío puede enriquecer la biblioteca, pero solo actualiza la tarjeta si todavía corresponde a la reproducción visible.
2. Mostrar el resultado vigente de la caché local cuando exista. Consultar la Pi ante un fallo de caché o una revisión que deba actualizarse. Validar revisiones de ajustes al reconectar, fuera del render. La repetición local de una pista disponible debe funcionar incluso con el túnel cerrado.
3. En la Pi, buscar primero la pista de fuente, su grabación y las letras compatibles guardadas. Reutilizar la política actual por proveedor. Un resultado completo y vigente requiere cero llamadas externas. Si la letra es parcial, consultar únicamente los proveedores pendientes que puedan mejorarla.
4. Agrupar solicitudes simultáneas de una misma identidad de búsqueda. En una transacción corta, reclamar el trabajo con vencimiento. Ejecutar las llamadas externas fuera de la transacción y guardar el resultado solo si sigue vigente la reclamación. Otros clientes reciben el mismo trabajo pendiente. Después de un reinicio se pueden recuperar trabajos abandonados.
5. Mantener la política actual de siete días para una ausencia confirmada. Un timeout o una caída del proveedor conserva su condición de error temporal y su espera progresiva. Un fallo de red no reemplaza una letra buena. En modo Pi, si se corta SSH, Windows usa sus resultados locales y difiere las consultas nuevas hasta reconectar.

## Entregas y pruebas de aceptación

### 1. Identidad de reproducción en Windows

- [ ] Ampliar `browser/chrome/worker.js`, `playback.js` y `src/lyrica/browser_source.py` con una observación versionada que admita ID opcional. Mantener compatibilidad con la extensión instalada. Entregar al cliente la fuente como dato estructurado, independiente de la etiqueta que presenta `app.py`.
- [ ] Cubrir en `browser/chrome/tests/companion.test.mjs` y `tests/test_browser_source.py` los casos de dos vídeos del mismo tema, navegación dentro de una pestaña, Spotify dentro de una playlist, origen ambiguo y confirmación que llega después de un cambio de pista.

### 2. Biblioteca y consulta central

- [ ] Crear `src/lyrica/library/store.py` para el esquema SQLite y sus migraciones, y `src/lyrica/library/server.py` para el servicio. Contrato inicial: `POST /v1/resolve` devuelve pista, revisión, letra y ajuste o un trabajo pendiente; `GET /v1/jobs/{id}` devuelve su estado; `PUT /v1/source-tracks/{id}/offset` recibe valor, revisión esperada e ID de operación.
- [ ] Adaptar la lectura y escritura en `src/lyrica/providers/__init__.py` y `providers/cache.py` para que el servicio use SQLite y el modo local siga entendiendo los JSON actuales. Reutilizar `fetch_for_candidates`, la validación de identidad y el formato de letras. Reutilizar en la Pi las consultas de catálogo y portada que hoy inicia `app.py`; usar la miniatura de Windows como respaldo local. Guardar por separado el resultado de identificación y las portadas por referencia o hash.
- [ ] En `tests/test_library_service.py`, instrumentar llamadas por proveedor. La primera consulta puede usar varios proveedores. La segunda consulta, incluso después de reiniciar el servicio, debe añadir **cero** llamadas con resultado vigente. Dos clientes simultáneos deben producir una sola ronda. Forzar ausencia, error temporal y caída durante una escritura.

### 3. Cliente, ajustes y uso sin conexión

- [ ] Crear `src/lyrica/library/client.py` y conectar `app.py` en el inicio de búsqueda, la recepción de la fuente y el guardado del ajuste. Opción propuesta `LYRICA_LIBRARY_URL`. Conservar el modo local actual cuando no esté configurada.
- [ ] Guardar en el PC la revisión aplicada y una cola persistente de ediciones con ID de operación. Reenviar de forma idempotente al reconectar. Colapsar pulsaciones consecutivas de la misma pista hasta el último valor. Ante una revisión incompatible, recuperar el valor remoto y conservar la edición local pendiente sin sobrescribirla en silencio.
- [ ] En `tests/test_library_client.py`, reproducir la secuencia YouTube A → Spotify → YouTube B → YouTube A. Recuperar exactamente los tres ajustes del ejemplo. Simular túnel caído, ajuste a cero, desconexión tras guardar en servidor pero antes de responder, y reinicio del cliente con una edición pendiente.

### 4. Migración de la biblioteca existente

- [ ] Crear `python -m lyrica.library.migrate` con simulación previa, importación idempotente e informe de entradas importadas, duplicadas, ambiguas e incompatibles. Recontar archivos y ajustes en el momento de migrar. Como referencia, en la inspección anterior había 2252 JSON de consultas y 40 ajustes, de los cuales 36 correspondían a Spotify y 4 a Chrome.
- [ ] Importar las cachés compatibles conservando procedencia, resultados parciales, ausencias y fechas. Para formatos históricos sin identidad recuperable, mantener acceso por la clave original de caché hasta que una reproducción compatible permita vincularla. El total de archivos no equivale al total de canciones.
- [ ] Importar los ajustes de Spotify con su procedencia original y sin inventar IDs. Preservar los de Chrome en un espacio de ajustes heredados sin sitio confirmado. Mantener el original en Windows y ofrecer reasignación explícita si la evidencia histórica es insuficiente. Una apertura posterior en YouTube no demuestra dónde se creó el ajuste antiguo. Verificar que repetir la importación mantiene los totales y nunca pisa un ajuste más nuevo.

### 5. Prueba en la Pi y puesta en marcha

- [ ] Durante la ejecución, comprobar por SSH el destino, arquitectura, OS, versión de Python, SQLite, espacio libre y salida a los proveedores. El proyecto requiere Python 3.11 o superior. El plan presupone una Pi Linux para un usuario. Quedan por verificar el modelo, el almacenamiento y el entorno concretos.
- [ ] Instalar el servicio con entorno aislado, directorio persistente y arranque supervisado. Probar túnel, reinicio de la Pi, copia y restauración de la base. Registrar aciertos locales, aciertos en la Pi, llamadas por proveedor y reintentos. Medir el coste de una reproducción repetida con esos contadores.
- [ ] Hacer primero una prueba con dos vídeos, una pista de Spotify y una sesión sin SSH. Cambiar el cliente habitual al modo Pi al pasar las pruebas. Para revertir, volver al modo local conservando la base, los archivos originales y las ediciones pendientes.

**Criterio de cierre.** La misma reproducción conserva letras y ajuste después de reiniciar ambos equipos. Una repetición con un resultado completo vigente genera cero llamadas a proveedores. Dos vídeos distintos retienen ajustes distintos, y perder la conexión durante una edición permite recuperarla al volver.
