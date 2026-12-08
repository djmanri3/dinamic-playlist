# syntax=docker/dockerfile:1

FROM python:3.13-slim

ARG UID=1000
ARG GID=1000

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PIP_NO_CACHE_DIR=1 \
    PIP_DISABLE_PIP_VERSION_CHECK=1

# Dependencias del sistema necesarias para decodificar audio
# (librosa/soundfile/mutagen) y comprobar el estado del contenedor.
RUN apt-get update \
    && apt-get install -y --no-install-recommends \
        ffmpeg \
        libsndfile1 \
        libgomp1 \
        curl \
    && rm -rf /var/lib/apt/lists/*

WORKDIR /app

COPY requirements.txt ./
RUN pip install --upgrade pip \
    && pip install -r requirements.txt

COPY . .

# Ejecutar como usuario no root con el mismo UID/GID que el usuario del host,
# para que pueda leer music/ y escribir en playlists/ sin problemas.
RUN groupadd --gid "${GID}" app \
    && useradd --uid "${UID}" --gid app --create-home --shell /usr/sbin/nologin app \
    && mkdir -p /app/music/playlist-dinamic /app/playlists /app/logs /tmp/uploads \
    && chown -R app:app /app/music/playlist-dinamic /app /tmp/uploads \
    && echo "Por defecto, las playlists se generarán en /app/music/playlist-dinamic/"

USER app

EXPOSE 5000

HEALTHCHECK --interval=30s --timeout=5s --start-period=20s --retries=3 \
    CMD curl -fsS http://127.0.0.1:5000/ >/dev/null || exit 1

# Un único worker: el estado de progreso de los trabajos vive en memoria.
# Los hilos permiten atender el polling del log mientras se procesa audio.
CMD ["gunicorn", \
     "--bind", "0.0.0.0:5000", \
     "--workers", "1", \
     "--threads", "8", \
     "--timeout", "0", \
     "--graceful-timeout", "30", \
     "--access-logfile", "-", \
     "--error-logfile", "-", \
     "web_app:app"]
