# Pruebas de sincronización de Lyrica para sets de DJ

Ver también los [ensayos con videos y listas reales](REAL.md).

La propuesta es conservar el video como sesión y guardar por separado cada aparición de una canción. Una lista de temas permite preparar las letras. La coincidencia acústica permite situar cada tema en su grabación original. La calibración debe actualizarse mientras avanza la mezcla. Si hay evidencia contradictoria, se puede ocultar temporalmente la letra.

## Comparación sobre la misma mezcla

La prueba de [comparación conjunta](combined.py) genera 54 segundos de audio sintético A/B/A con dos transiciones de cuatro segundos, entradas a mitad de cada grabación y velocidades de 1,04×, 0,96× y 1×. La melodía más fuerte define la referencia y el instante del empate se asigna a la entrante. Usa el cursor real de Lyrica con líneas ficticias cada 2,7 segundos. Se evalúa una vez por segundo. El reconocimiento usa los ocho segundos anteriores y proyecta la posición a velocidad normal. Este ensayo separa el efecto de elegir canción del ajuste dinámico que se prueba más abajo.

Se repite el mismo audio con marcas de cambio en los segundos (16, 39), (18, 36) y (21, 34). Los cambios reales ocurren en 18 y 36. Los resultados suman 162 observaciones del mismo audio, no tres sets independientes. Cada fila distingue cuatro resultados mutuamente excluyentes.

| Método | Línea correcta | Mismo tema, otra línea | Tema equivocado | Sin letra |
|---|---:|---:|---:|---:|
| Solo lista | 24 | 128 | 10 | 0 |
| Solo audio | 99 | 6 | 27 | 30 |
| Coincidencia de lista y audio | 96 | 5 | 6 | 55 |
| Coincidencia y ocultar ±4 s en cambios | 78 | 2 | 0 | 82 |

Para este uso elegiría la coincidencia de lista y audio. Frente al audio solo se pierden tres observaciones de línea correcta y se evitan 21 de tema equivocado. El silencio fijo sale caro en esta mezcla corta. Si falta la lista, evaluaría exigir dos reconocimientos acústicos consecutivos compatibles. Esta última variante sigue pendiente de medición.

## Qué aporta cada componente

- [Marcas de tiempo](tracklists/probe.py). Un CUE de un archivo obtuvo 3/3 temas, una lista pegada 4/6 y una descripción 4/4 con un falso positivo. Los capítulos ajenos a la música dieron dos falsos positivos más. En otra mezcla de seis minutos, con canciones desde el inicio, las marcas desplazadas −8 y +5 s acertaron el tema 347/360 s y la línea 112/360 s. Pasaron los ocho saltos. El identificador actual de YouTube produce una única clave para A/B/A. Incluir el inicio distingue las tres apariciones.
- [Reconocimiento local](fingerprints/evaluate.py). El comparador de notas dominantes acertó 70/70 ventanas con melodía predominante y rechazó 10/10 desconocidas. En 10 mezclas a igual volumen eligió una canción cuatro veces. Usa diez melodías generadas y un catálogo pequeño. Este resultado no mide Panako ni música comercial. Requiere ocho segundos de señal y el cálculo tardó unos 217 ms de mediana en la máquina de prueba.
- [Palabras](words/probe.py). Dos canciones inventadas, ventanas de 24 palabras y 30 semillas por caso. Con marcas simuladas de ±80 ms acertó tema y posición dentro de 250 ms en 238/240 casos resolubles. A ±400 ms bajó a 80/240. Rechazó los 120 casos ambiguos o desconocidos en ambas condiciones. Falta probar transcripción de canto real. Usaría esta señal para confirmar candidatos.
- **Servicios externos**. La prueba en vivo del [ejemplo público de AudD](https://docs.audd.io/) devolvió Tears For Fears, *Everybody Wants To Rule The World*, posición 00:57, en 0,528 s en una única petición. El ejemplo de [AudD Enterprise](https://docs.audd.io/enterprise/) tiene tres coincidencias empatadas en el primer fragmento. El siguiente permite conservar una candidata por continuidad. [ACRCloud](https://docs.acrcloud.com/reference/identification-api/metadata/music) muestra intervalos en la muestra y en la grabación. Solo se probaron los tiempos de los ejemplos publicados de estos dos últimos servicios. No se midió su precisión en sets ni se enviaron archivos del usuario.

## Reloj y saltos

[Ensayo de tiempos](timing.py) con 30 semillas, tres minutos por escenario y 10 consultas por segundo. Supone que la pista ya está identificada. Desde el primer instante recibe posiciones correctas con ruido uniforme de ±80 ms cada 20 segundos, sin latencia de red ni de captura. Cada porcentaje mide coincidencia de la línea activa.

| Escenario | Ajuste fijo | Dos puntos iniciales | Últimos tres puntos | Últimos tres y reinicio |
|---|---:|---:|---:|---:|
| Normal | 98,62 % | 92,77 % | 98,37 % | 98,37 % |
| +4 % | 21,50 % | 91,49 % | 96,96 % | 96,96 % |
| −4 % | 21,79 % | 91,62 % | 97,17 % | 97,17 % |
| Variación gradual de −4 % a +4 % | 60,29 % | 48,67 % | 94,94 % | 94,94 % |
| Retroceso de 16 s | 50,94 % | 49,79 % | 77,07 % | 94,52 % |

El ensayo reinicia cuando el avance observado difiere más de 2,4 s de los 20 s esperados. En producción habría que verificar que el salto es real. Una observación falsa también puede disparar el reinicio. El reloj que hoy alinea letras de dos proveedores rechaza un 4 % de variación deliberadamente. Conviene mantener ese control y usar un reloj independiente para mezclas.

## Cómo repetirlo

Desde la raíz del repositorio, con Python 3.11 o superior, las dependencias del proyecto y NumPy, ejecutar en PowerShell estos ensayos sin red.

```powershell
$env:PYTHONPATH = "src"
python -B research/dj_eval/tracklists/probe.py
python -B research/dj_eval/fingerprints/evaluate.py
python -B research/dj_eval/words/probe.py
python -B research/dj_eval/words/probe.py --jitter-ms 400
python -B research/dj_eval/timing.py
python -B research/dj_eval/combined.py
node --test browser/chrome/tests/companion.test.mjs
```

Antes de integrar el reconocimiento, repetir sobre mezclas autorizadas y anotadas a mano con temas fuera del catálogo, transiciones largas, voces aisladas y bases de otra canción. Medir por separado segundos de letra correcta, de canción equivocada, de línea fuera de tiempo y sin letra, además de latencia y coste por hora. Conservar la selección manual del tema cuando falte evidencia.
