# README de configuración — `config/config.yaml`

Documento de referencia de todos los parámetros que se pueden ajustar
en `config/config.yaml`. El sistema analiza la música de `music/`, la
clasifica (ánimo, actividad, década, género) y genera playlists `.m3u8`
en `playlists/`.

> **Nota:** la configuración se lee al iniciar el pipeline. Para cambiar
> el comportamiento hay que editar este archivo (o pasar YAML pegado por
> la interfaz web, que tiene prioridad).

## 1. Directorios y límites de playlists

| Parámetro | Valor por defecto | Descripción |
|---|---|---|
| `music_directory` | `music/` | Carpeta con la biblioteca de audio que se analiza (`.mp3`, `.flac`, `.wav`, `.ogg`). |
| `output.base_path` | `music/playlist-dinamic/` | Carpeta donde se escriben los playlists `.m3u8`. Se sobrescribe el valor de `output` completo, no se anida bajo `output`. |
| `min_songs_per_playlist` | `3` | Cant. mínima de canciones por playlist. |
| `max_songs_per_playlist` | `20` | Cant. máxima de canciones por playlist. |

## 2. Categorías (ánimo, actividad, década, género)

Son listas de cadenas que definen los filtros de clasificación. Cada
playlist se genera con las canciones que cumplen **todos** los filtros
que le corresponden.

| Parámetro | Valores por defecto | Descripción |
|---|---|---|
| `mood_categories` | `alegre, triste, melancolico, nostalgico, romantico, relajante, energetico` | Ánimos. Se usan con los umbrales de `classification_models.mood_categories`. |
| `activity_categories` | `entrenamiento, conduccion, concentracion, trabajo, descanso, fiesta` | Actividades. Se usan con los umbrales de `classification_models.activity_categories`. |
| `decade_categories` | `1980s, 1990s, 2000s, 2010s, 2020s` | Décadas. Se usan con los umbrales de `classification_models.decade_categories`. |
| `genre_combinations` | `electronica_relajante, rock_energico, pop_nostalgico, hip_hop_entrenamiento` | Combinaciones de género. Se usan con los umbrales de `classification_models.genre_combinations`. |

> Los nombres de las listas deben coincidir con las claves de
> `classification_models`, de lo contrario no se generan playlists para
> esa categoría.

## 3. Enriquecimiento de género online (`enrichment`)

Permite buscar y añadir géneros que faltan en la base de datos local usando
servicios online como Deezer.

| Parámetro | Valor por defecto | Descripción |
|---|---|---|
| `enabled` | `true` | Si es `true`, el sistema busca géneros online cuando no los encuentra localmente. |
| `source` | `deezer` | Fuente para buscar géneros: `deezer` o `itunes`. |
| `cache_file` | `genre_cache.db` | Archivo SQLite donde se guarda la caché de géneros encontrados online. |
| `cache_duration` | `2592000` | Duración de la caché en segundos (30 días). |
| `min_genre_length` | `2` | Longitud mínima del nombre del género para buscarlo online. |

El enriquecimiento se ejecuta automáticamente cuando se detectan géneros desconocidos,
o manualmente ejecutando `python3 enrich_genres.py`.

## 4. Playlists por género (`genre_playlists`)

Define qué playlists por género generar y con qué umbrales de clasificación.

| Parámetro | Valores por defecto | Descripción |
|---|---|---|
| `enabled` | `true` | Si es `true`, se generan playlists por género. |
| `genres` | `electronica, pop, rock, hip_hop, rnb_soul, latin` | Géneros para crear playlists individuales. |

Cada género genera una playlist con todas las canciones clasificadas en ese género,
respectando los límites de `min_songs_per_playlist` y `max_songs_per_playlist`.

## 5. Modelos de clasificación (`classification_models`)

Define los umbrales de confianza para clasificar canciones en cada categoría.

| Parámetro | Valores por defecto | Descripción |
|---|---|---|
| `mood_categories` | `alegre, triste, melancolico, nostalgico, romantico, relajante, energetico` | Ánimos. |
| `activity_categories` | `entrenamiento, conduccion, concentracion, trabajo, descanso, fiesta` | Actividades. |
| `decade_categories` | `1980s, 1990s, 2000s, 2010s, 2020s` | Décadas. |
| `genre_combinations` | `electronica_relajante, rock_energico, pop_nostalgico, hip_hop_entrenamiento` | Combinaciones de género. |
| `genre_playlists` | `electronica, pop, rock, hip_hop, rnb_soul, latin` | Géneros individuales. |
| `mood_threshold` | `0.6` | Umbral mínimo de confianza para clasificar por ánimo. |
| `activity_threshold` | `0.6` | Umbral mínimo de confianza para clasificar por actividad. |
| `decade_threshold` | `0.6` | Umbral mínimo de confianza para clasificar por década. |
| `genre_combinations_threshold` | `0.6` | Umbral mínimo para clasificar combinaciones de género. |
| `genre_threshold` | `0.6` | Umbral mínimo para clasificar por género individual. |

Las canciones se clasifican en cada categoría si su puntuación de confianza supera
el umbral correspondiente.

## 6. Configuración de base de datos (`database`)

| Parámetro | Valor por defecto | Descripción |
|---|---|---|
| `table_name` | `music_database` | Nombre de la tabla SQLite donde se almacenan los resultados del análisis. |
| `cache_duration` | `2592000` | Duración de la caché de análisis en segundos (30 días). |

## Ejemplos de uso

### Ajustar umbrales de clasificación

```yaml
classification_models:
  mood_threshold: 0.7          # Solo clasificar ánimos con alta confianza
  activity_threshold: 0.5      # Clasificar actividades con confianza moderada
```

### Desactivar enriquecimiento online

```yaml
enrichment:
  enabled: false               # Usar solo la base de datos local
```

### Generar solo playlists por género

```yaml
genre_playlists:
  enabled: true
  genres:
    - rock
    - pop
genre_combinations: []         # Desactivar combinaciones
```

### Cambiar directorios

```yaml
music_directory: /path/to/music
output:
  base_path: /path/to/playlists
```

## Notas y advertencias

1. **Prioridad de configuración**: La configuración se lee en este orden:
   - YAML pegado en la interfaz web (si se proporciona)
   - Archivo `config/config.yaml`
   - Valores por defecto en el código

2. **Caché de análisis**: Las canciones se analizan una vez y se guardan en SQLite.
   La caché dura `database.cache_duration` segundos. Después de ese tiempo,
   las canciones se re-analizan.

   La base de datos se crea automáticamente dentro del contenedor Docker.
   Si no se monta el volumen de la base de datos, los datos no persisten
   entre reinicios del contenedor.

3. **Enriquecimiento online**: Requiere conexión a internet. Si `enrichment.enabled`
   es `false`, los géneros desconocidos se omiten o se usan los nombres crudos.

4. **Playlists vacías**: Si una categoría no tiene suficientes canciones que superen
   el umbral, no se genera la playlist.

5. **Base de datos**: El archivo `music_database.db` se crea automáticamente en el
   directorio del proyecto. Puede ser grande con bibliotecas extensas.

6. **Concurrencia**: Solo se permite un proceso de análisis a la vez. Las
   solicitudes concurrentes reciben HTTP 409 (conflict).

7. **Formato de playlists**: Las playlists se generan en formato `.m3u8` (m3u con
   extensión .8), compatible con la mayoría de reproductores.

8. **Decodificación de caracteres**: Los nombres de archivos con acentos o espacios
   deben estar codificados en UTF-8. El sistema intenta manejar estos casos, pero
   los nombres problemáticos pueden causar errores.