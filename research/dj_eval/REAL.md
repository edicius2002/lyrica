# Pruebas con videos reales de DJ

## Resultado

El prototipo recupera bien posiciones ya conocidas. Para identificar canciones nuevas necesita un catálogo o un proveedor y conviene verificar la versión antes de aplicar su letra. En una mezcla rápida de 50 temas, 13 de los 49 intervalos medibles duraban ocho segundos o menos. Esperar ocho segundos a partir de cada cambio dejaría esos tramos sin tiempo para mostrar la letra antes de la siguiente marca.

### Audio de dos videos

Se analizaron dos videos publicados originalmente en YouTube y distribuidos por Wikimedia Commons bajo [CC BY 3.0](https://creativecommons.org/licenses/by/3.0/). Se usaron las versiones WebM de 240p, decodificadas a PCM mono de 16 kHz con la biblioteca de VLC. El ensayo vuelve a muestrear las señales a 4096 Hz y varía la velocidad y el tono conjuntamente. No se incluyen archivos multimedia en el repositorio.

- Agencia LUSA, [DJ Set do padre Guilherme Peixoto, Parque Tejo](https://commons.wikimedia.org/wiki/File:Dj_Set_do_padre_Guilherme_Peixoto_acordou_peregrinos_no_Parque_Tejo_(1080p).webm), 89,58 s de audio. [WebM para tejo.webm](https://upload.wikimedia.org/wikipedia/commons/transcoded/2/27/Dj_Set_do_padre_Guilherme_Peixoto_acordou_peregrinos_no_Parque_Tejo_%281080p%29.webm/Dj_Set_do_padre_Guilherme_Peixoto_acordou_peregrinos_no_Parque_Tejo_%281080p%29.webm.240p.vp9.webm).
- deepbeeptv, [Sala deepbeep #1](https://commons.wikimedia.org/wiki/File:Sala_deepbeep_1_(2013).webm), 215,70 s de audio. [WebM para sala.webm](https://upload.wikimedia.org/wikipedia/commons/transcoded/3/3a/Sala_deepbeep_1_%282013%29.webm/Sala_deepbeep_1_%282013%29.webm.240p.vp9.webm).

El [ensayo local](real_video.py) separó 10 bloques de 30 segundos, tres del primer video y siete del segundo. Indexó los primeros 18 segundos de cada bloque. Por cada bloque comparó un fragmento de ocho segundos contra el catálogo a tres velocidades y otro fragmento no indexado entre los segundos 20 y 28. Un acierto exige el bloque correcto y un error inicial de hasta 250 ms. Las 30 sondas positivas corresponden a diez extractos distintos, no a 30 canciones.

| Condición | Comparador original | Con comprobación de ambas mitades |
|---|---:|---:|
| Velocidad original | 10/10 posiciones correctas | 10/10 |
| Velocidad +4 % | 10/10 | 10/10 |
| Velocidad −4 % | 10/10 | 10/10 |
| Sin referencia | 4/10 posiciones falsas | 2/10 posiciones falsas |

La mediana del error inicial fue 10 ms en cada grupo positivo. Exigir coincidencia independiente de cada mitad en el mismo bloque y posición compatible redujo los falsos positivos. Es una exploración sobre la misma muestra. Los pasajes repetidos de una misma canción también pueden provocar una posición falsa. Falta una prueba independiente con grabaciones originales distintas del video.

Para repetir, guardar ambos WebM con los nombres indicados en una carpeta y ejecutar `python -B research/dj_eval/real_video.py ruta_de_la_carpeta` con NumPy y PyAV. Para reproducir la ruta de decodificación probada, usar exportaciones WAV mono PCM de 16 bits a 16 kHz llamadas `tejo.wav` y `sala.wav` en la misma carpeta. El script da prioridad al WAV.

### Identificación y letra

Se enviaron las dos URL públicas a la [demo estándar de AudD](https://docs.audd.io/). Para Parque Tejo devolvió *Padre Guilherme — Aleluia* y 02:19 en la grabación. La [lista del evento](https://www.mixesdb.com/w/2023-08-06_-_Padre_Guilherme_%40_World_Youth_Day%2C_Parque_Tejo%2C_Lisbon) abre con un remix de *Hallelujah*. Es compatible con la identificación, sin confirmar el segundo exacto. Sala deepbeep excedió el límite de tamaño del endpoint. La descripción original acredita *Cobrastyle* en versión de Jaloo.

En las consultas a [LRCLIB](https://lrclib.net/) no hubo resultados para las dos combinaciones exactas de artista y título. Sí aparecieron letras sincronizadas de *Cobrastyle* de Teddybears y Robyn con duraciones distintas de la versión del video. No se validó sincronización vocal de extremo a extremo.

### Listas reales de otros dos sets

Se pasó el texto de las listas por [el lector del prototipo](tracklists/probe.py). No se analizó el audio de estos otros dos sets. Los intervalos se calculan entre inicios consecutivos y excluyen el último tema.

| Lista publicada | Marcas leídas | Mediana del intervalo | Intervalos de 8 s o menos |
|---|---:|---:|---:|
| [Armada Music Trance Mix, mayo 2022](https://www.mixesdb.com/w/2022-05-06_-_Unknown_Artist_-_Armada_Music_Trance_Mix_May_2022) | 17/17 | 273,5 s | 0/16 |
| [DJs From Mars, A State of Dance Music 2020](https://www.mixesdb.com/w/2021-01-13_-_DJs_From_Mars_-_1001Tracklists_A_State_Of_Dance_Music_2020_Megamashup) | 50/50 | 13 s | 13/49 |

En 64 títulos el lector incluyó el sello discográfico. Con el artista principal fijo, las cuatro búsquedas de control en LRCLIB con sello devolvieron cero resultados. Al quitarlo, *To The Light*, *Paradise* y *On My Mind* devolvieron letra sincronizada y *Sunstroke (Disco Citizens Evolution Mix)* devolvió registros instrumentales. Conviene limpiar solo etiquetas de sello conocidas y preservar la información del remix. Estas consultas se hicieron directamente al buscador de LRCLIB, sin pasar por los reintentos de los proveedores de producción.

### Repetición con el código integrado

Desde el repositorio y con los dos WAV de 16 kHz en la carpeta indicada, se puede repetir el ensayo con el módulo de producción.

```powershell
$env:PYTHONPATH = "src"
py -3.12 -B research/dj_eval/production_video.py ruta_de_la_carpeta
```

El índice local recuperó las 30 posiciones conocidas. De los diez pasajes sin referencia descartó ocho y asignó posiciones incorrectas a dos. Esta prueba evalúa las ventanas individuales, antes de exigir dos reconocimientos consecutivos para publicar el tema. En las listas publicadas, el lector integrado conservó los 67 créditos y eliminó las 64 etiquetas finales de sello. Las consultas de audio con límite de gasto y la integración vocal son opcionales. La suite sustituye las peticiones de pago por respuestas de prueba.
