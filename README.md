# 🎵 dinamic-playlists

Sistema para analizar una biblioteca de música, clasificar canciones por ánimo,
actividad, década y género, y generar playlists `.m3u8`.

Incluye una interfaz web con **barra de progreso y log en vivo**, tema negro con
acento cyan, y enriquecimiento online de géneros (Deezer, con caché en SQLite).

---

## Requisitos

- Docker 24+ y Docker Compose v2 (`docker compose version`)
- O, si se ejecuta sin Docker: Python 3.13 y las librerías de `requirements.txt`

> La música **no se copia dentro de la imagen**: se monta como volumen. La imagen
> pesa ~1 GB por las dependencias de análisis de audio (librosa/numba/scipy).

---

## Inicio rápido con Docker Compose (recomendado)

Desde la raíz del proyecto:

```bash
# 1. Asegúrate de que existe el archivo de base de datos
touch music_database.db

# 2. Construye y arranca
docker compose up -d --build
```

Abre **http://localhost:5000**.

Para ver los logs del contenedor:

```bash
docker compose logs -f dinamic-playlists
```

Para parar:

```bash
docker compose down
```

> Si el archivo `music_database.db` no existe al hacer `docker compose up`,
> Docker podría crear un directorio con ese nombre en vez de un archivo. Por eso
> se recomienda el `touch` previo.

---

## Qué monta `docker-compose.yaml`

| Ruta del host | Ruta en el contenedor | Para qué |
|---|---|---|
| `./music` | `/app/music` | Tu biblioteca de audio (entrada) |
| `./playlists` | `/app/playlists` | Playlists `.m3u8` generadas |
| `./music_database.db` | `/app/music_database.db` | Análisis, clasificaciones y caché de géneros |
| `./config` | `/app/config` (solo lectura) | `config.yaml` |
| `./logs` | `/app/logs` | Logs |

Gracias a estos volúmenes, los datos sobreviven a `docker compose down`.

---

## Ejecutar con `docker run` (sin Compose)

```bash
cd /home/manri/gitlab/create_playlist

docker build -t dinamic-playlists:latest .

touch music_database.db

docker run -d --name dinamic-playlists -p 5000:5000 \
  -v "$PWD/music:/app/music" \
  -v "$PWD/playlists:/app/playlists" \
  -v "$PWD/music_database.db:/app/music_database.db" \
  -v "$PWD/config:/app/config:ro" \
  -v "$PWD/logs:/app/logs" \
  dinamic-playlists:latest
```

Comandos útiles:

```bash
docker logs -f dinamic-playlists
docker inspect --format='{{.State.Health.Status}}' dinamic-playlists
docker stop dinamic-playlists
docker rm dinamic-playlists
```

### Permisos (UID/GID)

La imagen crea el usuario `app` con UID/GID **1000**, que suele coincidir con
el usuario del host. Si el tuyo es distinto:

```bash
docker build --build-arg UID=1001 --build-arg GID=1001 \
  -t dinamic-playlists:latest .
```

---

## Uso de la interfaz web

1. Entra en **http://localhost:5000**.
2. Revisa las rutas:
   - **Carpeta de música**: `music/`
   - **Directorio de playlists**: `playlists/`
3. Pulsa **Cargar configuración** si quieres ver/editar el YAML.
4. Pulsa **🚀 Procesar y generar**.
5. Verás la barra de progreso, el porcentaje, el tiempo transcurrido y el log
   en tiempo real (archivo analizado, BPM, género, categorías, playlists creadas).
6. Al terminar, cada playlist tiene un enlace **Descargar**.

> Solo puede ejecutarse un proceso a la vez. Si lanzas otro mientras corre,
> la API responde `409` y la web lo mostrará en el log.

---

## API

| Método | Endpoint | Descripción |
|---|---|---|
| `GET` | `/` | Interfaz web |
| `GET` | `/api/config` | Carga `config/config.yaml` |
| `POST` | `/api/upload` | Sube un archivo de audio |
| `POST` | `/api/process_job` | Inicia el proceso en segundo plano, devuelve `job_id` |
| `GET` | `/api/job/<job_id>` | Estado, porcentaje y log del trabajo |
| `POST` | `/api/process` | Proceso síncrono (compatibilidad) |
| `GET` | `/download?path=...` | Descarga una playlist generada |

Ejemplo:

```bash
curl -X POST http://localhost:5000/api/process_job \
  -H 'Content-Type: application/json' \
  -d '{"music_dir":"music/","output_dir":"playlists/","config":""}'
```

---

## Ejecutar sin Docker

```bash
pip3 install -r requirements.txt

# Pipeline completo (análisis + clasificación + playlists)
python3 main.py

# Buscar géneros online para las canciones que no lo tienen
python3 enrich_genres.py

# Servidor web (http://localhost:5000)
./run_web.sh
```

---

## Solución de problemas

| Síntoma | Solución |
|---|---|
| El puerto 5000 está ocupado | Para el servidor local (`pkill -f 'python3 web_app.py'`) o cambia el mapeo a `-p 5001:5000` |
| `music_database.db` es un directorio | Bórralo, haz `touch music_database.db` y vuelve a arrancar |
| Permisos al escribir playlists | Reconstruye la imagen con tu UID/GID (`--build-arg`) |
| El healthcheck marca `unhealthy` | Revisa `docker logs dinamic-playlists` |
| No se generan playlists de género | Revisa `genre_lookup_cache` en la BD y ejecuta `python3 enrich_genres.py` dentro del contenedor |
| Quieres forzar un reanálisis | Borra las tablas `audio_analysis`, `classifications` y `playlists` y vuelve a procesar |

Comando para entrar al contenedor:

```bash
docker exec -it dinamic-playlists bash
```
