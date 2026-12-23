# Búsqueda proactiva en sets sin lista

Propuesta para la rama `prototype/dj-transition`. Las medidas de latencia que siguen son estimaciones. Esta propuesta todavía no se ha incorporado al reconocimiento por audio.

## Cuando falta la lista en YouTube

Consultar fuentes por ID de video y contrastar la duración antes de usar los tiempos. Mantener la preferencia de listas importadas, el interruptor `LYRICA_DJ_PUBLIC_LISTS` y la etiqueta «Según la lista». Las marcas sueltas tienen que caducar para evitar extender una canción durante un hueco.

El [set de Six Sex y MCR-T en Ibiza](https://www.youtube.com/watch?v=a4beS2iGv_E) ilustra el problema. [Mix Machina](https://www.mixmachina.com/set/six-sex-and-mcr-t-boiler-room-ibiza-live-from-earth-a4beS2iGv_E/) publica ocho entradas para ese ID. Lyrica aún no consulta ese sitio. Una consulta directa durante la investigación devolvió HTTP 429. Hay que respetar el límite de peticiones y permitir que la reproducción continúe sin esa fuente. Evaluar primero si ofrece una vía estable de consulta por ID y documentar el envío del identificador al proveedor. Una sesión de nombre parecido o la [versión de SoundCloud](https://set79.com/tracklist/soundcloud.com/platform/six-sex-mcr-t-live-ibiza) puede tener otro montaje.

## Cuando tampoco hay lista externa

1. Conservar el clic manual por pestaña y video para iniciar [tabCapture](https://developer.chrome.com/docs/extensions/reference/api/tabCapture). Detener el proceso al navegar. No guardar audio ni huellas.
2. En `browser/chrome/listen.js`, procesar ventanas independientes de 10 s. Solapar la captura siguiente con la consulta de la anterior. Limitar a una petición en vuelo y descartar resultados anteriores a un salto.
3. Una primera coincidencia permite preparar el tema mientras se comprueba la segunda ventana. Hoy se sustituye por `listening`. Si se amplía el protocolo, validar el candidato en `worker.js` y `browser_source.py`, separado de una coincidencia confirmada. Empezar con la caché local para evitar enviar títulos tentativos a más servicios.
4. Promover el tema únicamente tras dos coincidencias compatibles de artista, título y avance. Usar los dos pares de tiempo del video y de la grabación en `Segment._clock`. Descartar la precarga si la segunda muestra contradice la primera. Mantener el ajuste por aparición y ocultarlo si falta letra sincronizada.
5. Para repeticiones, evaluar una caché local opcional con caducidad por video y duración. Guardar solo tramos observados, canción y tiempos. Separarla de `.sync.json` para que un índice incompleto no impida consultar listas mejores. Invalidar los datos que contradigan una nueva identificación.

Con dos ventanas limpias, la primera pista puede llegar en unos 10 s más red y la confirmación en unos 20 s más red. Un cruce largo o una remezcla puede tardar más. Sin lista ni historial, la primera identificación depende de escuchar parte del tema. La mejora consiste en preparar la interfaz mientras se confirma la coincidencia y reutilizar tramos conocidos.

## Validación antes de habilitarlo

Medir desde el cambio real de tema hasta la primera pista, la confirmación y la aparición de la portada y la letra. Comparar con la rama actual usando los mismos cortes. Incluir saltos, temas repetidos, cambios de tempo, un corte instrumental, una mezcla larga y una segunda reproducción. Comprobar que ninguna pista tentativa desplaza el tema vigente, que cambiar de pestaña o video invalida los resultados pendientes y que sin activación manual no se inicia la captura.
