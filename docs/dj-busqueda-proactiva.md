# Búsqueda proactiva en sets de YouTube

La extensión 1.5.0 y la rama `prototype/dj-transition` combinan listas públicas, huellas opcionales y tramos reconocidos en el equipo. La detección por lista funciona sin activar el reconocimiento de audio.

## Listas

Lyrica prioriza importaciones, capítulos y listas locales. En un set probable de al menos 20 minutos sin información suficiente, busca marcas en la descripción de YouTube, WhatsTheID y SetDigger. Las consultas a estos dos últimos sitios se ejecutan en paralelo. Si no se obtiene un título público de YouTube con el mismo ID y duración, solo se usa la copia local de SetDigger, si existe.

Para [Intercell](https://www.youtube.com/watch?v=VTfAxGkQi0o), [SetDigger](https://www.setdigger.com/setlists/funk-tribu-b2b-pegassi-at-intercell-klokgebouw-2025) devuelve una lista con el ID exacto. Se ignoran los videos relacionados. Una lista con menos de tres créditos distintos de SetDigger se descarta. La lista más completa tiene prioridad. La otra puede completar huecos si la canción empieza dentro de ellos, sin desplazar su reloj. Las marcas aisladas caducan después de tres minutos.

El [set de Ibiza](https://www.youtube.com/watch?v=a4beS2iGv_E) incluye ocho créditos publicados por [Mix Machina](https://www.mixmachina.com/set/six-sex-and-mcr-t-boiler-room-ibiza-live-from-earth-a4beS2iGv_E/) en el catálogo local. La consulta directa al sitio devolvió HTTP 429. Lyrica no automatiza consultas a ese proveedor.

## Cuando no hay lista o faltan temas

1. Abre un video de YouTube y pulsa el icono de Lyrica en esa pestaña. Cada nueva sesión de captura requiere un clic. El botón también permite detenerla. Navegar a otro video detiene la captura.
2. Chrome calcula una huella de una ventana de diez segundos y envía la huella a Shazam. Mientras espera la primera respuesta, puede tomar la muestra siguiente. Solo hay una petición de reconocimiento en vuelo. No se usa el micrófono ni se guardan audio o huellas.
3. Una coincidencia provisional permite buscar la letra y la portada en caché y en los proveedores configurados. Estos pueden recibir el artista y el título tentativos. La tarjeta no muestra el candidato ni lo añade al historial de identificaciones.
4. Dos muestras compatibles permiten mostrar el tema y ajustar el reloj de la grabación al tempo del set. Con audio limpio la primera pista puede llegar a los 10 s más la consulta y la confirmación a los 20 s más la consulta. Son estimaciones. Mezclas rápidas, saltos, silencios y remixes pueden impedir la confirmación.
5. Al volver a un tramo confirmado aparece «Audio guardado». Se conserva la posición de cada muestra y el desfase se sigue guardando por aparición. Una confirmación nueva tiene prioridad. Sin historia ni lista no es posible conocer una canción futura antes de que suene.

## Almacenamiento local

Dentro de `%LOCALAPPDATA%\Lyrica` o de `LYRICA_CACHE_DIR` si lo cambiaste, cada video puede tener los siguientes archivos.

- `dj/<id>.heard.json` contiene hasta 384 pares de marcas confirmadas, el artista, el título, la duración del video y la fecha de guardado. Se ignoran las marcas de más de 30 días. Desactiva la lectura y escritura con `LYRICA_DJ_HISTORY=0`. Para borrar el historial de un video elimina su archivo con Lyrica cerrada.
- `dj/<id>.setdigger.json` contiene una lista pública reutilizable por siete días para el mismo ID y duración. `LYRICA_DJ_PUBLIC_LISTS=0` deshabilita estas búsquedas automáticas de páginas públicas. La API de YouTube configurada por separado sigue su propia configuración.
- Las listas importadas y los archivos `.sync.json` no se sobrescriben. Las letras y portadas usan las carpetas `cache` y `covers`. Los desfases locales de los sets están en `settings.json`.

La [biblioteca de la Pi](pi-library.md) ofrece un catálogo remoto para las canciones normales. En esta versión los tramos de sets y sus ajustes siguen siendo locales. Para centralizarlos en el futuro conviene añadir al servicio operaciones de lectura y escritura por ID de video y duración, sincronizar solo evidencias confirmadas y mantener colas locales para el uso sin conexión. El servicio debe deduplicar búsquedas por grabación y repartir el trabajo entre proveedores, manteniendo la captura en el equipo reproductor.
