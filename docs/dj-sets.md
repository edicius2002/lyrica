# Sets de DJ en YouTube

La canción ocupa la primera línea. El nombre del set y el reloj de YouTube quedan debajo. **Según la lista** marca una estimación por tiempo. **Confirmada por audio** indica que dos huellas coinciden. La tarjeta se expande hacia arriba cuando hay letra sincronizada y vuelve al formato compacto para un tema sin letra. Lyrica busca en segundo plano las letras de la canción activa y de las dos siguientes. Las canciones repetidas guardan ajustes independientes.

## Prueba rápida

Haz clic en la cabecera de Lyrica y pulsa **Ctrl+D**. La demo de 22 segundos presenta una búsqueda, la tarjeta compacta de *Reparations* y una canción ficticia con letra sincronizada. Vuelve a pulsar **Ctrl+D** para salir antes. La demo no cambia la reproducción de YouTube. Con Lyrica cerrada también puedes iniciar el ejecutable con `--demo-dj`.

Para probar el reloj real abre [Boiler Room London en 1:04:24](https://www.youtube.com/watch?v=j6QqIbRPQ34&t=3864s). En esta rama la lista local sitúa *Reparations* de Yak entre 1:04:20 y 1:09:10 siguiendo [MixMachina](https://www.mixmachina.com/set/marlon-hoffstadt-b2b-malugi-boiler-room-london-club-heart-br-j6QqIbRPQ34/). Otras listas pueden discrepar. El nombre de la canción es una sugerencia hasta que se confirme por audio.

## Activación en Chrome para Windows

1. Ejecuta la versión de Lyrica que contiene estos cambios con `LYRICA_BROWSER_SOURCE=1`.
2. Carga [browser/chrome](../browser/chrome) como extensión desempaquetada. Si ya la tenías, pulsa **Recargar** en `chrome://extensions`. Abre de nuevo la pestaña del video.
3. Reproduce un set en una sola pestaña audible a velocidad normal. Los cambios de tempo que hizo el DJ dentro del audio sí se pueden compensar.
4. Si el video carece de capítulos accesibles, copia la lista con tiempos y presiona **Ctrl+V** con el panel de Lyrica enfocado. Solo se lee el portapapeles al pulsar el atajo sobre un video identificado.

La extensión 1.5.0 usa los capítulos de la sesión multimedia y las pistas de capítulos del reproductor. Si faltan créditos, busca filas con tiempos y artista en la descripción del video actual. Solo comunica las filas con marcas de tiempo a Lyrica en tu equipo. Omite enlaces, comentarios y subtítulos. Si YouTube recorta la descripción, expándela. Con `LYRICA_YOUTUBE_KEY` también se puede consultar la descripción mediante la [API de YouTube](https://developers.google.com/youtube/v3/docs/videos/list).

Lyrica reconoce señales como B2B, live at, DJ set y sesiones de radio. Para un video de título genérico de al menos 15 minutos exige tres artistas y tres temas diferentes, con al menos tres tramos de entre 30 segundos y 15 minutos. Omite títulos que indican entrevistas, tutoriales o podcasts. Las listas importadas manualmente siguen teniendo prioridad.

Esta rama incluye listas de ejemplo para Boiler Room London, Malugi en Awakenings MCR-T en Hungry4 y Six Sex con MCR-T en Ibiza. En Chrome, si falta el ID y coinciden exactamente el título y el canal y la duración difiere a lo sumo un segundo, Lyrica permite mostrar estos sets y guardar ajustes locales. Los saltos en el video requieren un ID confirmado.

En sets probables de al menos 20 minutos, si faltan los capítulos y la API no devuelve una descripción, Lyrica consulta la página pública de YouTube. Verifica el ID y la duración antes de usar la lista. Admite intervalos con inicio y fin como los de [MCR-T en Medellín](https://www.youtube.com/watch?v=ihSEfhrt_Dg). Si varios temas acreditan al artista del set a la derecha y ninguno a la izquierda, interpreta la lista en orden de tema y artista. Los huecos quedan sin identificar.

Si sigue faltando una lista utilizable, Lyrica consulta [WhatsTheID](https://whatstheid.com/) con el ID y [SetDigger](https://www.setdigger.com/) con el título público verificado de YouTube. Las consultas se ejecutan en paralelo y cada sitio recibe tu dirección IP. La lista con más temas identificados se completa con marcas de la otra fuente donde hay huecos. Para desactivar las consultas de páginas públicas usa `LYRICA_DJ_PUBLIC_LISTS=0`. Usa `LYRICA_DJ_SETS=0` para desactivar el modo DJ.

Consulta [Búsqueda proactiva](dj-busqueda-proactiva.md) para conocer la precarga, el historial de confirmaciones y sus opciones de privacidad. Para impedir la lectura y escritura del historial usa `LYRICA_DJ_HISTORY=0`.

## Reconocer canciones por audio

En Chrome 116 o posterior, recarga la extensión **Lyrica 1.5.0** y después la pestaña de YouTube. Reproduce el video a velocidad normal y pulsa **Extensiones → Lyrica**. El indicador **DJ** confirma que la escucha está activa. La primera identificación tarda unos 20 a 30 segundos si coinciden las dos primeras muestras. **OK** indica que se confirmó una canción. **!** indica un fallo. Pasa el puntero por el icono para consultar el estado.

La extensión toma ventanas de 10 segundos del audio de esa pestaña. Calcula la huella localmente con shazamio-core y consulta un servicio no oficial de Shazam. El servicio recibe la huella, su duración, la hora y la dirección IP de la conexión, y puede reconocer la canción. El audio original se procesa en memoria dentro de Chrome. No se usa el micrófono. Dos resultados consecutivos deben coincidir en artista, título y avance del tiempo. La posición estimada en la grabación sirve para sincronizar la letra. Los cortes, bucles y cambios de tempo pueden impedir la coincidencia.

Pulsa otra vez para detener la escucha. También se detiene al cerrar o recargar la pestaña, cambiar de video o iniciar el reconocimiento en otra pestaña. Si no hay coincidencia, Lyrica usa los capítulos disponibles. Una letra sincronizada depende de que algún proveedor la tenga.

## Ajuste por canción y portadas

En un set, el desfase solo aparece y se puede editar cuando la canción tiene letra sincronizada. Si la letra falta o sigue cargando, Lyrica conserva el ajuste anterior sin mostrarlo ni modificarlo.

Con Lyrica enfocada, usa las teclas **+** y **−** para adelantar o retrasar la letra en pasos de 0,25 s. También funcionan las del teclado numérico. Con **Ctrl** y los signos del teclado principal ajustas un segundo. El desfase aparece en la parte inferior derecha de la tarjeta con dos decimales y se guarda en el equipo por video y aparición de la canción, con un límite de ±30 segundos. Volver a cero borra la corrección. Las pruebas con **Ctrl+D** solo afectan a la demo.

Lyrica prepara la portada del tema actual y la del siguiente tema identificado en la lista. Al cambiar de canción, la tarjeta muestra la portada preparada junto al título. Si la descarga sigue en curso, la imagen aparece al terminar.

La tarjeta separa el origen de la identificación del estado de la letra. **Según la lista** identifica una marca publicada. **Confirmada por audio** requiere dos muestras compatibles. **Audio guardado** indica una coincidencia anterior en ese intervalo.

Si el catálogo devuelve una grabación compatible, Lyrica usa su duración y álbum para buscar la letra. La duración de la mezcla puede ser distinta. **Letra no encontrada** significa que los proveedores no devolvieron una letra compatible. **Instrumental** requiere una indicación explícita del proveedor en una coincidencia exacta. **Letra sin tiempos** identifica texto que no se puede sincronizar.

La imagen se busca por el artista y la versión del tema. Si el catálogo habitual carece de una portada válida, Lyrica envía el artista y el título a Deezer y prefiere la edición del sencillo. Si no puede verificar la coincidencia muestra una nota musical.

## Listas manuales y tiempos

La lista pegada se conserva en memoria. Para reutilizarla, guarda un archivo UTF-8 en `%LOCALAPPDATA%\Lyrica\dj\VIDEO_ID.txt`, donde `VIDEO_ID` es el identificador de once caracteres que aparece tras `watch?v=`. Si configuraste `LYRICA_CACHE_DIR`, usa la carpeta `dj` de ese directorio. También se admite `VIDEO_ID.cue` para un único archivo con PERFORMER, TITLE e INDEX 01 por pista.

```text
0:00 Mar - Viento (Club Mix) [Sello]
03:15 Sol - Bruma
06:00 ID - ID
08:45 Mar - Viento (Club Mix)
```

Los tramos sin identificar cortan la letra anterior. El lector reconoce horas, numeración y marcas entre corchetes. Trata el último bloque entre corchetes como sello salvo que indique una versión. El archivo local tiene prioridad sobre la lista generada por audio y los metadatos remotos. Vuelve a abrir el video después de modificar los archivos.

**+** y **−** corrigen el tiempo de la aparición actual. **Enter** alinea la primera línea con el momento actual dentro del límite de ajuste de Lyrica. Al hacer clic en una línea, el salto se convierte al tiempo del video y se descarta si cae fuera de la aparición. En un bucle se elige la posición válida más cercana. Sin referencias adicionales se supone que el tema empieza en su marca y avanza a velocidad normal. Un capítulo por sí solo no revela si el DJ empezó en el estribillo.

## Preparación opcional de audio con el código fuente

Usa una copia autorizada del set que tenga el mismo reloj que el video. Los ejemplos se ejecutan en PowerShell desde la raíz del proyecto con las dependencias instaladas. La herramienta no descarga videos, no escucha el micrófono y no captura el audio del sistema.

```powershell
$env:PYTHONPATH = "src"
python -m lyrica.dj_index VIDEO_ID .\set.wav --references .\referencias
```

El set y sus referencias deben ser WAV PCM de 16 bits, mono o estéreo. Cada referencia se llama `Artista - Título.wav`. Usa un catálogo reducido que contenga las versiones del set. Se indexan hasta 15 minutos por referencia. Cada cuatro segundos se analiza una ventana de ocho segundos y se contrastan sus dos mitades. Dos resultados consecutivos compatibles permiten generar un tramo en `VIDEO_ID.sync.json`. La posición se interpola entre coincidencias para compensar el tempo. Un cambio brusco reinicia la correspondencia. Una lista local puede aprovechar puntos del índice si coinciden el nombre y el intervalo.

Los fragmentos muy breves, mashups y patrones repetidos pueden producir silencios o posiciones incorrectas. En [las pruebas reales](../research/dj_eval/REAL.md), las referencias procedían del mismo audio. El resultado no garantiza el reconocimiento de una grabación comercial distinta.

### AudD con límite de gasto

Solo si tienes autorización para compartir esos fragmentos con [AudD](https://docs.audd.io/), configura `LYRICA_AUDD_TOKEN` y usa la alternativa siguiente. **Esta orden envía audio al proveedor y puede generar cargos.** El ejemplo limita el análisis a 10 solicitudes desde el comienzo del archivo. No hay envío automático al reproducir videos ni al trabajar con referencias locales.

```powershell
python -m lyrica.dj_index VIDEO_ID .\set.wav --audd-limit 10
```

Cada petición contiene ocho segundos de audio mono y las ventanas se solapan cuatro segundos. El tiempo de AudD se interpreta como una estimación del final de la muestra, con resolución de segundos. Verifica la versión y ajusta el desfase cuando sea necesario. Ambos métodos de identificación reemplazan el índice anterior del video únicamente cuando hay coincidencias confirmadas.

### Correlación vocal local

Para reforzar el reloj de un tema conocido, instala el extra opcional `dj-words` y proporciona un modelo local de faster-whisper ya descargado.

```powershell
python -m pip install ".[dj-words]"
python -m lyrica.dj_index VIDEO_ID .\set.wav --model .\modelo
```

También puedes proporcionar `VIDEO_ID.words.json` como una lista de pares `[[tiempo_video_en_segundos, "palabra"], ...]`. Lyrica busca secuencias únicas en las letras con tiempos por palabra, descarta coincidencias ambiguas y evita sustituir el reloj acústico si contradice la voz. Esta opción requiere una canción identificada. La precisión depende de la transcripción y de la versión de la letra.

Para desactivar el modo DJ en la aplicación, usa `LYRICA_DJ_SETS=0`. El resto de la reproducción mantiene su funcionamiento habitual.
