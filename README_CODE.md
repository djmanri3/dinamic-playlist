# 🧠 Arquitectura del código Python — `dinamic-playlists`

Documentación técnica del código: módulos, flujos, esquemas de datos y contratos entre
componentes. Para instrucciones de instalación y ejecución, ver `README.md`.

---

## 1. Visión general

El sistema es un **pipeline de 5 etapas** con dos frentes de entrada (CLI y web) que
comparten la misma lógica:

```mermaid
flowchart TD
    A[Archivos de audio\nmp3 / flac / wav / ogg] --> B[1 · Extracción\nAudioAnalyzer]
    B --> C[2 · Enriquecimiento\nGenreLookup → Deezer / iTunes]
    C --> D[3 · Clasificación\nMusicClassifier]
    D --> E[4 · Persistencia\nMusicDatabase → SQLite]
    E --> F[5 · Generación\nPlaylistGenerator → .m3u8]
    F --> G[(playlists/)]

    H[main.py\nCLI] --> B
    I[web_app.py\nFlask/Gunicorn] --> B
    J[enrich_genres.py\nreparación] --> E

    E -.caché de análisis.-> B
    E -.caché de géneros.-> C
```

**Idea clave:** todo gira alrededor de un diccionario de *features* por canción. Ese
mismo diccionario alimenta la clasificación, la base de datos y las playlists.

---

## 2. Mapa de módulos

| Módulo | Clase / función principal | Responsabilidad | ¿Se usa en el pipeline? |
|---|---|---|---|
| `main.py` | `main()` | Pipeline CLI secuencial con impresión por consola | Sí (entrada CLI) |
| `web_app.py` | `run_pipeline()`, `_run_job()` | Pipeline + API REST + progreso/log en vivo | Sí (entrada web) |
| `music_analyzer.py` | `AudioAnalyzer.analyze_file()` | Tags, nombre de archivo, audio, caché y género online | **Sí (núcleo)** |
| `audio_features.py` | `AdvancedAudioAnalyzer` | Análisis avanzado (MFCC, cromagrama, etc.) | Instanciado, **resultado no usado** |
| `classifier.py` | `MusicClassifier.classify_song()` | Reglas `min_`/`max_` sobre features | **Sí (núcleo)** |
| `playlist_generator.py` | `PlaylistGenerator.generate_all_playlists()` | Escritura de `.m3u8` por categoría | **Sí (núcleo)** |
| `database.py` | `MusicDatabase` | Esquema SQLite, serialize JSON, upserts | **Sí (núcleo)** |
| `genre_lookup.py` | `GenreLookup.lookup()` | Búsqueda online + caché de géneros | **Sí (núcleo)** |
| `enrich_genres.py` | `enrich_missing()` | Repara canciones sin género y regenera todo | Sí (modo mantenimiento) |
| `change_detector.py` | `ChangeDetector.scan_directory()` | Conteo de nuevos/modificados/borrados | Sí (solo informativo) |

### Dependencias entre módulos

```mermaid
graph LR
    web_app --> music_analyzer
    web_app --> audio_features
    web_app --> classifier
    web_app --> playlist_generator
    web_app --> change_detector
    web_app --> database
    music_analyzer --> genre_lookup
    enrich_genres --> music_analyzer
    enrich_genres --> genre_lookup
    enrich_genres --> classifier
    enrich_genres --> playlist_generator
    enrich_genres --> database
    playlist_generator --> music_analyzer
    playlist_generator --> classifier
    main --> music_analyzer
    main --> classifier
    main --> playlist_generator
    main --> database
```

> Todas las clases leen `config/config.yaml` en su `__init__` salvo `AdvancedAudioAnalyzer`
> y `ChangeDetector`, que usan valores por defecto.

---

## 3. Configuración (`config/config.yaml`)

| Sección | Claves principales | Consumida por |
|---|---|---|
| `music_directory` | `music/` | `main.py` |
| `output` | `base_path`, `playlist_format` | `PlaylistGenerator` |
| `min_songs_per_playlist` / `max_songs_per_playlist` | `3` / `20` | `PlaylistGenerator` |
| `mood_categories` | 7 nombres | `PlaylistGenerator` (lista de salida) |
| `activity_categories` | 6 nombres | `PlaylistGenerator` (lista de salida) |
| `decade_categories` | `"1980s"`…`"2020s"` | `PlaylistGenerator` (lista de salida) |
| `genre_combinations` | 4 nombres | `PlaylistGenerator` + `MusicClassifier` |
| `genre_playlists` | 6 géneros simples con lista de sinónimos | `MusicClassifier.classify_by_genre_playlists()` |
| `classification_models` | Umbrales por categoría | `MusicClassifier` |
| `enrichment` | `provider`, `request_delay`, `timeout`, `max_retries`, `country` | `GenreLookup` |
| `processing.resample_rate` | `22050` | `AudioAnalyzer._extract_audio_features()` |
| `database` | `path`, `table_name`, `cache_duration` | `AudioAnalyzer`, `MusicDatabase`, `GenreLookup` |

**Dos usos distintos de la configuración:**

- `classification_models.*`: **reglas** (condiciones que debe cumplir la canción).
- `mood_categories`, `activity_categories`, etc.: **nombres de carpetas** a generar.

Si una regla existe pero su nombre no está en la lista, no se crea playlist; y viceversa.

---

## 4. Modelo de datos

Base de datos SQLite: `music_database.db`. No hay claves foráneas: la integridad se mantiene
por el campo `filepath` (ruta exacta del archivo).

```mermaid
erDiagram
    audio_analysis ||--o| classifications : "filepath (lógico)"
    audio_analysis {
        TEXT filepath PK "UNIQUE"
        TEXT filename
        REAL duration
        INTEGER sample_rate
        REAL valence
        REAL energy
        REAL acousticness
        REAL danceability
        REAL tempo
        INTEGER year
        TEXT genre
        TEXT genres "JSON"
        TEXT file_hash
        INTEGER mtime
        TEXT analyzed_at
    }
    classifications ||--o{ playlists : "categoría"
    classifications {
        TEXT filepath
        TEXT mood_category "JSON array"
        TEXT activity_category "JSON array"
        TEXT decade_category "JSON array"
        TEXT genre_combination "JSON array"
        REAL confidence
    }
    playlists {
        TEXT playlist_name
        TEXT playlist_path "UNIQUE lógico"
        TEXT category
        INTEGER song_count
    }
    genre_lookup_cache {
        TEXT artist_key PK
        TEXT title_key PK
        TEXT genre
        TEXT source
        REAL confidence
        INTEGER found
        TEXT queried_at
    }
```

### 4.1 `audio_analysis`

Creada por `MusicDatabase._init_database()` y migrada también por
`AudioAnalyzer._create_db_tables()` (`ALTER TABLE ADD COLUMN` para bases antiguas).

| Grupo | Columnas | Origen |
|---|---|---|
| Identidad | `id`, `filepath` (UNIQUE), `filename` | Ruta y nombre del archivo |
| Archivo | `duration`, `sample_rate`, `bit_depth`, `channels`, `file_size`, `mtime`, `file_hash` | `mutagen` + `os.stat` + MD5 del primer MB |
| Audio | `bpm`, `energy`, `tempo`, `tonality`, `mode`, `danceability`, `valence`, `acousticness`, `instrumentalness`, `liveness`, `loudness`, `key`, `time_signature` | `librosa` / heurísticas |
| Metadata | `year`, `genre`, `genres` | Tags → nombre de archivo → online |
| Control | `confidence`, `analysis_timestamp`, `analyzed_at`, `created_at` | Fechas y confianza |

Índices: `idx_audio_filepath`, `idx_audio_filename`.

**Dos caminos de escritura:**

1. `AudioAnalyzer.analyze_file()` → `INSERT OR REPLACE` (usa caché por `mtime`).
2. `MusicDatabase.save_audio_analysis()` → `SELECT` previo + `INSERT` (devuelve el `id`
   existente si ya está). En `web_app.process_file()` se llama después del análisis;
   es un no-op seguro.

### 4.2 `classifications`

| Columna | Formato | Ejemplo |
|---|---|---|
| `mood_category` | JSON array | `["alegre", "energetico"]` |
| `activity_category` | JSON array | `["conduccion"]` |
| `decade_category` | JSON array | `["2020s"]` |
| `genre_combination` | JSON array | `["electronica", "electro"]` |
| `confidence` | float 0..1 | `0.75` |

Escritura: `save_classification()` hace **DELETE + INSERT** (upsert lógico) para no
duplicar la clasificación de un mismo `filepath`.

Índices: `idx_classifications_mood`, `idx_classifications_activity`.

### 4.3 `playlists`

| Columna | Descripción |
|---|---|
| `playlist_name` | p. ej. `alegre.m3u8` |
| `playlist_path` | ruta absoluta o relativa del archivo generado |
| `category` | directorio padre (categoría) |
| `song_count` | líneas que no empiezan por `#` |

Escritura: `save_playlist()` hace **DELETE + INSERT** por `playlist_path`.
Índice: `idx_playlists_name`.

### 4.4 `genre_lookup_cache`

| Columna | Descripción |
|---|---|
| `artist_key`, `title_key` | Clave primaria compuesta, texto normalizado |
| `genre`, `source` | Género devuelto y proveedor (`deezer`/`itunes`) |
| `matched_artist`, `matched_title`, `confidence` | Candidate seleccionado y score 0..1 |
| `found` | `1` si hubo género, `0` si la búsqueda fue válida pero sin resultado |
| `queried_at` | ISO timestamp |

**Regla importante:** si todas las peticiones fallan por red/403/429, **no se guarda** en
caché (`GenreLookup.lookup()` solo llama a `_store_cache()` cuando `ok=True`). Así un
fallo temporal se puede reintentar en la siguiente ejecución.

---

## 5. El diccionario de *features* (contrato central)

`AudioAnalyzer.analyze_file()` devuelve un `dict` plano. Prioridad de fusión:

```python
result = {
    'filepath', 'filename', 'duration': 0.0,
    **filename_metadata,   # más genérico
    **tags_metadata,       # gana al nombre de archivo
    **audio_features,      # gana a ambos en campos de audio
    **file_info,           # tamaño, mtime, hash
}
```

| Campo | Tipo | Rango / formato | Consumidor |
|---|---|---|---|
| `filepath`, `filename` | str | Ruta absoluta/relativa | Clasificador, BD, playlist |
| `duration` | float | Segundos | Log, BD |
| `energy`, `valence`, `danceability`, `acousticness`, `instrumentalness`, `liveness` | float | `0.0..1.0` | Reglas de clasificación |
| `tempo`, `bpm` | float | `20..300` BPM | Reglas, log |
| `loudness` | float | dB (`20·log10(RMS)`) | BD |
| `year` | int | `19xx`/`20xx` | Reglas de década |
| `genre` | str | `"Electro, Dance"` | Reglas de género, búsqueda online |
| `file_hash`, `file_size`, `mtime` | str/int | MD5 truncado, bytes, epoch | Caché de análisis |

### Fórmulas de `AudioAnalyzer._extract_audio_features()`

Analiza **los primeros 60 s** a `22050 Hz` (`librosa.load`); la duración total se obtiene
de `mutagen` para no depender del fragmento.

| Feature | Cálculo |
|---|---|
| `energy` | `clamp(RMS_medio · 2)` |
| `tempo` | Primera de 3 APIs de librosa que devuelva `20..300` BPM |
| `brightness` | `spectral_centroid / nyquist` (interno) |
| `danceability` | `clamp(0.5 + (tempo − 100) / 200)` |
| `valence` | `clamp(0.35 + energy·0.5 + brightness·0.15)` |
| `acousticness` | `clamp(0.75 − energy·0.6)` |
| `instrumentalness` | `clamp(0.85 − ZCR·2)` |
| `liveness` | `clamp(ZCR·2)` |
| `loudness` | `20 · log10(max(RMS, 1e−6))` |

Si la decodificación falla, devuelve valores neutros (`energy=0.5`, `tempo=120`, …) para
no romper el pipeline.

### Estrategia de caché de análisis

```mermaid
flowchart LR
    A[analyze_file] --> B{¿Fila con mismo filepath?}
    B -->|Sí| C{¿mtime guardado == mtime actual?}
    C -->|Sí| D[Devolver fila cacheada\nsin leer audio]
    C -->|No| E[Extraer tags + nombre + audio]
    B -->|No| E
    E --> F{¿Sin genre y con artist+title?}
    F -->|Sí| G[GenreLookup.lookup]
    F -->|No| H[INSERT OR REPLACE]
    G --> H
    H --> I[Devolver features]
```

---

## 6. Clasificación (`classifier.py`)

### Tipos

```mermaid
classDiagram
    class CategoryType {
        <<enumeration>>
        MOOD
        ACTIVITY
        DECADE
        GENRE
        COMBINED
    }
    class SongClassification {
        +str filepath
        +str filename
        +List~str~ mood_categories
        +List~str~ activity_categories
        +List~str~ decade_categories
        +List~str~ genre_combinations
        +float confidence
        +str primary_category
    }
    class MusicClassifier {
        +dict config
        +dict classification_models
        +classify_song(features) SongClassification
        +_matches_thresholds(features, thresholds) bool
    }
    MusicClassifier --> SongClassification : crea
```

### Algoritmo de `_matches_thresholds()`

**Todos** los criterios deben cumplirse (AND lógico):

| Prefijo de clave | Condición |
|---|---|
| `min_X` | `features[X] >= umbral` (falta el campo → `False`) |
| `max_X` | `features[X] <= umbral` (falta el campo → `False`) |
| `genres` | Al menos un sinónimo debe aparecer como substring en `features["genre"]` (case-insensitive) |

> Esto corrige un bug anterior: antes se contaban criterios cumplidos y se ignoraban los
> fallidos, lo que permitía clasificar una canción simultáneamente como `relajante` y `fiesta`.

### Ejemplos de reglas

| Categoría | Tipo | Condiciones |
|---|---|---|
| `alegre` | ánimo | `valence ≥ 0.6`, `energy ≥ 0.5`, `acousticness ≤ 0.5` |
| `energetico` | ánimo | `energy ≥ 0.7`, `danceability ≥ 0.5`, `acousticness ≤ 0.4` |
| `entrenamiento` | actividad | `energy ≥ 0.7`, `tempo ≥ 120`, `danceability ≥ 0.5` |
| `2020s` | década | `2020 ≤ year ≤ 2026` |
| `electronica_relajante` | género combinado | género contiene `electronic/ambient/chillout`, `energy ≤ 0.5`, `acousticness ≥ 0.4` |
| `electronica` | género simple | género contiene cualquiera de 18 sinónimos (`house`, `techno`, `edm`, …) |

### Salida

```python
confidence = min(1.0, total_categorias / 4.0)

if confidence > 0.5:
    primary_category = "mood:alegre" | "activity:conduccion" | "decade:2020s"
else:
    primary_category = ""
```

`classify_song()` une sin duplicados (`dict.fromkeys`) las combinaciones de género con los
géneros simples: una canción `Electro` termina en `["electronica", "electronica_relajante"]`.

---

## 7. Enriquecimiento de género (`genre_lookup.py`)

```mermaid
sequenceDiagram
    participant A as AudioAnalyzer / enrich_genres
    participant G as GenreLookup
    participant C as genre_lookup_cache
    participant D as Deezer API
    participant I as iTunes API

    A->>G: lookup(artist, title)
    G->>C: SELECT por artist_key + title_key
    alt Hay caché
        C-->>G: genre / None
        G-->>A: valor cacheado
    else Sin caché
        loop variantes (artist/title, artista principal, título base)
            G->>G: throttle(request_delay)
            alt provider = deezer
                G->>D: /search?q=...&limit=10
                D-->>G: candidatos
                G->>D: /album/{id} → genres[]
            else provider = itunes
                G->>I: /search?term=...&entity=song
                I-->>G: results[].primaryGenreName
            end
            G->>G: score = 0.7·similitud_título + 0.3·similitud_artista
        end
        G->>C: INSERT OR REPLACE (solo si hubo respuesta válida)
        G-->>A: genre o None
    end
```

### Normalización y variantes

| Función | Acción |
|---|---|
| `_normalize()` | NFKD → ASCII → minúsculas → quita `(feat/remix/version…)` → solo `[a-z0-9]` |
| `_similarity()` | `1.0` si iguales, `0.95` si contención, si no `SequenceMatcher.ratio()` |
| `_primary_artist()` | Se queda con el primer artista antes de `feat / ft / & / , / / / x` |
| `_base_title()` | Quita paréntesis/corchetes (`Remix`, `HQ`, `Visualizer`) |
| `_query_variants()` | Hasta 4 pares artista/título únicos para maximizar coincidencias |

**Criterio de aceptación:** `title_sim ≥ 0.8` y `score ≥ 0.6`. Si una variante alcanza
`title_sim ≥ 0.9`, se dejan de probar las restantes. En Deezer se consultan los géneros
del álbum de los 3 mejores candidatos.

**Límites y reintentos:** `max_retries=4`; en `403/429/503` espera `5·(intento+1)` s; en
errores de red espera `2·(intento+1)` s. `_throttle()` respeta `request_delay=0.2 s`.

### `enrich_genres.py`

| Función | Qué hace |
|---|---|
| `row_to_features(row)` | Convierte una fila SQL en el dict del clasificador |
| `_clean_pair(artist, title)` | Quita artista repetido al inicio del título y ruido entre corchetes |
| `enrich_missing(config, limit)` | Solo filas con `genre` vacío; prueba pares de tags y de nombre; actualiza `genre` y `genres` |
| `rebuild_classifications_and_playlists()` | Reclasifica **todas** las filas y regenera playlists |

```bash
python3 enrich_genres.py                  # enriquecer + regenerar
python3 enrich_genres.py --limit 20       # prueba con 20 canciones
python3 enrich_genres.py --no-enrich      # solo regenerar desde la BD
python3 enrich_genres.py --no-reclassify  # solo enriquecer
```

---

## 8. Generación de playlists (`playlist_generator.py`)

```mermaid
flowchart TD
    A[generate_all_playlists] --> B[mood_categories]
    A --> C[activity_categories]
    A --> D[decade_categories]
    A --> E[genre_combinations + genre_playlists]
    B & C & D & E --> F[generate_playlist_from_classifications\npor cada nombre]
    F --> G{¿coincidencias >= min_songs?}
    G -->|No| H[Borrar playlist obsoleta\nym return None]
    G -->|Sí| I[Ordenar por confidence DESC]
    I --> J[Recortar a max_songs]
    J --> K[_create_playlist_file\noutput/categoria/categoria.m3u8]
    K --> L[Añadir a la lista devuelta]
```

Una canción entra en una playlist si el nombre de la categoría aparece en **cualquiera** de
sus cuatro listas (`mood`, `activity`, `decade`, `genre`).

### Formato de salida

```m3u8
#EXTM3U
#EXTINF:-1,04 - Smoke.mp3
./../../../music/Skrillex/2026 - SOMA/04 - Smoke.mp3
#EXTINF:-1,05 - Noche Without You.mp3
./../../../music/Skrillex/2026 - SOMA/05 - Noche Without You.mp3
```

- Las rutas son **relativas** al directorio de la playlist (`os.path.relpath`).
- Solo se escriben entradas cuyo archivo existe (`os.path.exists`).
- Si hay menos de `min_songs`, se elimina el `.m3u8` anterior para no dejar una playlist
  obsoleta con pocas canciones.

Otros métodos: `generate_playlist_from_analyzed_files()` (clasifica datos ya analizados) y
`create_mixed_playlist()` (mezcla ordenada por confianza; no enlazada en el pipeline).

---

## 9. Aplicación web (`web_app.py`)

### Componentes internos

| Elemento | Tipo | Función |
|---|---|---|
| `JOBS` | `dict[job_id → job]` | Estado en memoria de los trabajos |
| `JOBS_LOCK` | `threading.Lock` | Acceso atómico a `JOBS` y a los logs |
| `PROCESS_LOCK` | `threading.Lock` | **Un solo pipeline a la vez**; si está ocupado → HTTP 409 |
| `GENERATED_PLAYLISTS` | `set` | Rutas autorizadas para `/download` (incluye salidas fuera del proyecto) |
| `MAX_LOG_LINES` | `4000` | Tope de líneas por trabajo |
| `MAX_KEPT_JOBS` | `10` | Trabajos terminados conservados |

### Endpoints

| Método | Ruta | Entrada | Salida |
|---|---|---|---|
| `GET` | `/` | — | `templates/index.html` |
| `GET` | `/api/config` | `?config=ruta` (opcional) | `{success, config}` |
| `POST` | `/api/upload` | multipart `file` | `{success, filename, filepath}` |
| `POST` | `/api/process` | `{music_dir, output_dir, config}` | Resultado final (síncrono) |
| `POST` | `/api/process_job` | Ídem | `{success, job_id}` → hilo en segundo plano |
| `GET` | `/api/job/<job_id>` | — | Estado, progreso, logs y resultado |
| `GET` | `/download?path=...` | Ruta de playlist | Archivo `.m3u8` como attachment |

### Estados del trabajo

```mermaid
stateDiagram-v2
    [*] --> queued : POST /api/process_job
    queued --> running : hilo _run_job()
    running --> done : run_pipeline() OK
    running --> error : excepción
    done --> [*]
    error --> [*]
    note right of running
        PROCESS_LOCK.acquire(blocking=False)
        → si falla, HTTP 409
    end note
```

Estructura del snapshot devuelto por `/api/job/<id>`:

```json
{
  "success": true,
  "id": "3cf853e54ef8",
  "status": "running",
  "message": "Analizando 128/509 · canción.mp3",
  "done": 128,
  "total": 512,
  "percent": 25,
  "logs": [{"time": "17:26:37", "level": "success", "message": "..."}],
  "result": null,
  "error": null,
  "started_at": "2026-12-07T17:26:00",
  "finished_at": null
}
```

### Cálculo del progreso

```python
total_steps = len(music_files) + 3   # archivos + 3 etapas finales
```

| Paso | `done` | Mensaje |
|---|---:|---|
| Archivo `i` | `i` | `Analizando i/N · nombre` |
| Guardar clasificaciones | `N+1` | `Guardando clasificaciones...` |
| Generar playlists | `N+2` | `Generando playlists...` |
| Guardar playlists en BD | `N+3` | `Playlists guardadas` |
| Fin | `total_steps` | `Completado` → `percent = 100` |

Los eventos de progreso y log se inyectan al pipeline con callbacks:

```python
run_pipeline(music_dir, output_dir, config_arg,
             log=lambda msg, level: _job_log(job, msg, level),
             progress=lambda done, total, msg: _job_progress(job, done, total, msg))
```

`/api/process` usa `print` como `log`, manteniendo compatibilidad con el modo síncrono.

### Seguridad de `/download`

1. Debe terminar en `.m3u8` o `.m3u`.
2. Se permite si está dentro de `PROJECT_ROOT` **o** si fue registrada en
   `GENERATED_PLAYLISTS` (salidas personalizadas fuera del proyecto).
3. Debe existir como archivo real.

---

## 10. Flujo completo del pipeline (`run_pipeline`)

| # | Etapa | Código | Efecto |
|---:|---|---|---|
| 1 | Cargar configuración | `_load_config()` | Texto YAML pegado > archivo indicado > `config/config.yaml` > defaults |
| 2 | Crear directorios | `os.makedirs` | `music/` y `output_dir` |
| 3 | Instanciar componentes | 6 clases | Analyzer, Advanced, Classifier, Generator, Detector, DB |
| 4 | Ajustar salida | Asignación directa | `generator.output_path`, `min_songs`, `max_songs` desde la web |
| 5 | Recolectar archivos | `_collect_music_files()` | `os.walk` filtrando 4 extensiones |
| 6 | Por archivo | `process_file()` | Analizar → guardar en BD → clasificar → log |
| 7 | Guardar clasificaciones | `save_classification()` | JSON arrays en SQLite |
| 8 | Generar playlists | `generate_all_playlists()` | Archivos `.m3u8` |
| 9 | Registrar playlists | `save_playlist()` | Conteo de canciones |
| 10 | Detectar cambios | `scan_directory()` | `new/modified/deleted` para el resultado |
| 11 | Resultado y cierre | `finally: database.close()` | JSON final |

**Resultado devuelto:**

```json
{
  "success": true,
  "files_processed": 509,
  "playlists_created": 22,
  "playlists": [{"name": "alegre.m3u8", "path": "...", "category": "..."}],
  "new_files": 0,
  "modified_files": 509,
  "deleted_files": 2
}
```

---

## 11. Interfaz web (`templates/index.html`)

HTML, CSS y JS embebidos, **sin dependencias externas** (ni Tailwind ni Chart.js).

| Elemento | Id | Papel |
|---|---|---|
| Panel de progreso | `progressPanel` | Visible al iniciar el trabajo |
| Barra | `barFill` | Ancho = `percent`, stripes animadas mientras corre |
| Texto de estado | `statusText` | `job.message` del servidor |
| Porcentaje | `percentText` | `job.percent` |
| Contador / tiempo | `progressCount`, `elapsed` | `done/total` y cronómetro local |
| Terminal | `logBox` | Render incremental de `job.logs`, autoscroll |
| Resultados | `results`, `resultsContent` | Stats + tarjetas de playlists con descarga |

Ciclo del JS:

```mermaid
sequenceDiagram
    participant U as Usuario
    participant JS as index.html
    participant API as Flask

    U->>JS: submit
    JS->>API: POST /api/process_job
    API-->>JS: job_id
    loop cada 500 ms
        JS->>API: GET /api/job/{id}
        API-->>JS: percent + logs nuevos
        JS->>JS: actualizar barra y appendLogs()
    end
    alt status = done
        JS->>JS: displayResults()
    else status = error
        JS->>JS: clientLog(error)
    end
```

`appendLogs()` solo dibuja desde `renderedLogs` hasta el final, respetando el autoscroll
si el usuario estaba cerca del fondo. `clientLog()` añade mensajes locales (inicio, error
de conexión) que no provienen del servidor.

---

## 12. Decisiones y limitaciones conocidas

| Punto | Detalle |
|---|---|
| **1 worker de Gunicorn** | `JOBS` vive en memoria de proceso; con varios workers el polling podría caer en otro worker. El Dockerfile fija `--workers 1 --threads 8`. |
| **Reinicio = trabajos perdidos** | `JOBS` no se persiste; tras reiniciar, `/api/job/<id>` devuelve 404. |
| **`ChangeDetector` simulado** | `scan_directory()` usa `cached_info` inventado (`size − 100`, `hash='old_hash...'`) y una lista fija de rutas borradas. Los conteos son ilustrativos, no un delta real. |
| **`AdvancedAudioAnalyzer`** | Se instancia en `main.py` y `web_app.py`, pero sus features (MFCC, cromagrama, rolloff) no se guardan ni influyen en la clasificación. |
| **`classify_directory()`** | Usa `os.path.basename` sin importar `os` en `classifier.py` → `NameError` si se llama. No se usa en el pipeline. |
| **`create_mixed_playlist()`** | Implementada pero no enlazada desde `generate_all_playlists()`. |
| **Sin FK en SQLite** | `classifications.filepath` no referencia formalmente a `audio_analysis.filepath`; se limpia con DELETE + INSERT. |
| **Deezer a nivel de álbum** | El proveedor principal devuelve géneros del álbum, no de la pista; iTunes limita fuertemente las peticiones (~20). |
| **17 canciones sin género** | Subidas no oficiales, IDs de YouTube, NCS y remixes de canales que no devuelven coincidencia válida. |
| **Config desde la web** | El texto YAML sobrescribe directorios y límites, pero los componentes siguen leyendo `CONFIG_PATH` para reglas y proveedor. |

---

## 13. Secuencia de ejecución según el entrypoint

| Entrypoint | Flujo |
|---|---|
| `python3 main.py` | `load_config` → 6 componentes → bucle de archivos con `print` → guardar clasificaciones → generar playlists → guardar playlists → detección de cambios → resumen |
| `./run_web.sh` | Crea directorios y arranca `python3 web_app.py` en `0.0.0.0:5000` (`debug=True`) |
| Gunicorn (Docker) | `web_app:app`, 1 worker × 8 hilos, `timeout=0` (el pipeline puede tardar minutos) |
| `python3 enrich_genres.py` | Ver tabla de `enrich_genres.py` en §7 |
| `docker compose up -d --build` | Construye la imagen y monta música/playlists/BD/config/logs (ver `README.md`) |

### Estado real de la instalación actual

| Tabla | Filas |
|---|---:|
| `audio_analysis` | 509 |
| `classifications` | 509 |
| `playlists` | 22 |
| `genre_lookup_cache` | 444 |

Canciones con género: **492/509 (96,7 %)**. Playlists generadas: **22**, con **352 entradas**
y **0 rutas rotas**.
