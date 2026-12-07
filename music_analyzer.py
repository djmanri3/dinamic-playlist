#!/usr/bin/env python3
"""Módulo de análisis de audio para extraer características musicales."""

import os
import json
import hashlib
from datetime import datetime
from pathlib import Path
from typing import Dict, Optional
import numpy as np
import librosa
import mutagen


class AudioAnalyzer:
    """Clase para analizar características de audio de archivos de música."""
    
    def __init__(self, config_path: str = "config/config.yaml"):
        """Inicializa el analizador con la configuración."""
        self.config = self._load_config(config_path)
        self.db_path = self.config["database"]["path"]
        self.table_name = self.config["database"]["table_name"]
        self._genre_lookup = None
        
    def _load_config(self, config_path: str) -> dict:
        """Carga la configuración desde un archivo YAML."""
        import yaml
        with open(config_path, 'r', encoding='utf-8') as f:
            return yaml.safe_load(f)
    
    @staticmethod
    def _first(value):
        """Devuelve el primer valor si es una lista (mutagen easy devuelve listas)."""
        if isinstance(value, (list, tuple)):
            return value[0] if value else None
        return value
    
    @staticmethod
    def _as_text(value):
        """Convierte listas/dicts a texto JSON para poder guardarlos en SQLite."""
        if value is None:
            return None
        if isinstance(value, (list, tuple, dict)):
            return json.dumps(value, ensure_ascii=False)
        return value
    
    def _get_db_connection(self):
        """Obtiene conexión a la base de datos SQLite."""
        import sqlite3
        conn = sqlite3.connect(self.db_path)
        conn.row_factory = sqlite3.Row
        return conn
    
    def _create_db_tables(self, conn):
        """Crea las tablas de la base de datos si no existen y migra columnas."""
        cursor = conn.cursor()
        cursor.execute(f'''
            CREATE TABLE IF NOT EXISTS {self.table_name} (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                filepath TEXT UNIQUE NOT NULL,
                filename TEXT,
                duration REAL,
                sample_rate INTEGER,
                bit_depth INTEGER,
                channels INTEGER,
                bpm REAL,
                energy REAL,
                tempo REAL,
                tonality INTEGER,
                mode INTEGER,
                danceability REAL,
                valence REAL,
                acousticness REAL,
                instrumentalness REAL,
                liveness REAL,
                loudness REAL,
                key INTEGER,
                time_signature INTEGER,
                year INTEGER,
                genre TEXT,
                genres TEXT,
                confidence REAL,
                analysis_timestamp TEXT,
                file_hash TEXT,
                file_size INTEGER,
                mtime INTEGER,
                analyzed_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
                created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
            )
        ''')
        # Migración: añadir columnas que falten en bases de datos antiguas
        existing = {row[1] for row in cursor.execute(f"PRAGMA table_info({self.table_name})")}
        migrations = {
            'bpm': 'REAL', 'tonality': 'INTEGER', 'genres': 'TEXT',
            'genre': 'TEXT', 'file_hash': 'TEXT', 'file_size': 'INTEGER',
            'mtime': 'INTEGER', 'analyzed_at': 'TEXT',
        }
        for name, col_type in migrations.items():
            if name not in existing:
                cursor.execute(f"ALTER TABLE {self.table_name} ADD COLUMN {name} {col_type}")
        conn.commit()
    
    def _extract_metadata_from_tags(self, filepath: str) -> Dict:
        """Extrae metadatos desde las etiquetas del archivo."""
        try:
            audio = mutagen.File(filepath, easy=True)
            if audio is None:
                return {}

            metadata = {}

            def _tag(*names):
                """Busca la primera etiqueta disponible entre varios nombres."""
                tags = getattr(audio, 'tags', None) or {}
                for name in names:
                    if name in tags:
                        value = self._first(tags.get(name))
                        if value:
                            return value
                for name in names:
                    if hasattr(audio, name):
                        value = self._first(getattr(audio, name))
                        if value:
                            return value
                return None

            title = _tag('title', 'tit2')
            if title:
                metadata['title'] = str(title)

            artist = _tag('artist', 'artists', 'tpe1')
            if artist:
                metadata['artist'] = str(artist)

            album = _tag('album', 'talb')
            if album:
                metadata['album'] = str(album)

            year_val = _tag('year', 'date', 'originaldate')
            if year_val:
                try:
                    metadata['year'] = int(float(str(year_val)[:4]))
                except (ValueError, TypeError):
                    pass

            genre = _tag('genre', 'genres', 'tcon')
            if genre:
                metadata['genre'] = str(genre)

            track_val = _tag('tracknumber', 'track')
            if track_val:
                try:
                    metadata['tracknumber'] = int(float(str(track_val)))
                except (ValueError, TypeError):
                    pass

            return metadata
        except Exception as e:
            print(f"Error extrayendo metadatos: {e}")
            return {}
    
    def _extract_filename_metadata(self, filepath: str) -> Dict:
        """Extrae metadatos básicos desde el nombre y la ruta del archivo.

        Entiende nombres tipo:
          - "01 - Título.mp3"                          (artista = carpeta)
          - "Artista - Título.mp3"
          - "Canal - Artista - Título (Official Video)" (se queda con los dos últimos)
        """
        import re

        path = Path(filepath)
        stem = path.stem
        metadata = {}

        # Artista por defecto: primera carpeta bajo .../music/<artista>/...
        parts = path.parts
        if 'music' in parts:
            idx = parts.index('music')
            if len(parts) > idx + 2:
                metadata['artist'] = parts[idx + 1]

        # Año: preferir 19xx/20xx
        year_match = re.search(r'\b(19\d{2}|20\d{2})\b', stem)
        if year_match:
            metadata['year'] = int(year_match.group(1))

        # Quitar prefijo de pista ("01 - ", "01. ", etc.)
        title = re.sub(r'^\s*\d{1,3}\s*[-._)]\s*', '', stem).strip()

        # Quitar ruido de subidas no oficiales
        title = re.sub(
            r'\((?:official\s*)?(?:music\s*)?(?:video|visualizer|lyrics?|audio|'
            r'hd|hq|4k|explicit|clean)[^)]*\)',
            ' ', title, flags=re.IGNORECASE,
        )
        title = re.sub(r'\[(?:official\s*)?(?:video|visualizer|lyrics?|audio|hd|hq|4k)[^\]]*\]',
                       ' ', title, flags=re.IGNORECASE)
        # Quitar corchetes genéricos: IDs de YouTube, [Wave], etc.
        title = re.sub(r'\[[^\]]{0,40}\]', ' ', title)
        title = re.sub(r'\s*[|｜]\s*(?:official|video|lyrics?).*$', ' ', title, flags=re.IGNORECASE)

        # Separar "Artista - Título" (o "Canal - Artista - Título")
        if ' - ' in title:
            chunks = [c.strip() for c in title.split(' - ') if c.strip()]
            if len(chunks) >= 2:
                metadata['artist'] = chunks[-2]
                title = chunks[-1]

        title = re.sub(r'\s+', ' ', title).strip(' -_')
        if title:
            metadata['title'] = title

        return metadata
    
    def _extract_audio_features(self, filepath: str) -> Dict:
        """Extrae características de audio usando librosa."""
        resample_rate = self.config.get("processing", {}).get("resample_rate", 22050)
        try:
            # Cargar una muestra del audio (primeros 60 s) para el análisis
            y, sr = librosa.load(filepath, sr=resample_rate, duration=60.0, offset=0.0)
            if y.size == 0:
                raise ValueError("Audio vacío o no decodificable")

            # Energía (RMS normalizada a 0..1)
            rms = float(np.mean(librosa.feature.rms(y=y)[0]))
            energy = max(0.0, min(1.0, rms * 2.0))

            # Tempo (BPM) con varias alternativas según la versión de librosa
            tempo_val = 120.0
            for tempo_fn in (
                lambda: librosa.beat.beat_track(y=y, sr=sr)[0],
                lambda: librosa.feature.rhythm.tempo(y=y, sr=sr),
                lambda: librosa.beat.tempo(y=y, sr=sr),
            ):
                try:
                    candidate = tempo_fn()
                    candidate = float(np.atleast_1d(candidate)[0])
                    if 20.0 <= candidate <= 300.0:
                        tempo_val = candidate
                        break
                except Exception:
                    continue

            # Zero-crossing rate (proxy de ruido/percusividad)
            zcr = float(np.mean(librosa.feature.zero_crossing_rate(y)[0]))

            # Centroide espectral (proxy de brillo tonal)
            centroid = float(np.mean(librosa.feature.spectral_centroid(y=y, sr=sr)[0]))
            nyquist = (sr / 2.0) if sr else 1.0
            brightness = max(0.0, min(1.0, centroid / nyquist))

            # Heurísticas derivadas de las características extraídas
            danceability = max(0.0, min(1.0, 0.5 + (tempo_val - 100.0) / 200.0))
            valence = max(0.0, min(1.0, 0.35 + energy * 0.5 + brightness * 0.15))
            acousticness = max(0.0, min(1.0, 0.75 - energy * 0.6))
            instrumentalness = max(0.0, min(1.0, 0.85 - zcr * 2.0))
            liveness = max(0.0, min(1.0, zcr * 2.0))
            loudness = 20.0 * np.log10(max(rms, 1e-6))

            # Duración real del archivo (no solo del fragmento analizado)
            try:
                full_duration = float(mutagen.File(filepath).info.length)
            except Exception:
                full_duration = float(librosa.get_duration(y=y, sr=sr))

            return {
                'bpm': round(tempo_val, 1),
                'energy': round(energy, 3),
                'tempo': round(tempo_val, 1),
                'tonality': 0,  # Simplificado
                'mode': 1,  # Simplificado
                'danceability': round(danceability, 3),
                'valence': round(valence, 3),
                'acousticness': round(acousticness, 3),
                'instrumentalness': round(instrumentalness, 3),
                'liveness': round(liveness, 3),
                'loudness': round(float(loudness), 2),
                'duration': round(full_duration, 2),
            }
        except Exception as e:
            print(f"Error analizando audio ({os.path.basename(filepath)}): {e}")
            # Valores neutros para no romper la clasificación si falla la decodificación
            return {
                'bpm': 120.0,
                'energy': 0.5,
                'tempo': 120.0,
                'tonality': 0,
                'mode': 1,
                'danceability': 0.5,
                'valence': 0.5,
                'acousticness': 0.3,
                'instrumentalness': 0.1,
                'liveness': 0.1,
                'loudness': -10.0,
                'duration': 0.0,
            }
    
    def _get_file_info(self, filepath: str) -> Dict:
        """Obtiene información básica del archivo."""
        stat = os.stat(filepath)
        # Hash de los primeros 1 MB (suficiente para deduplicar sin leer todo)
        h = hashlib.md5()
        with open(filepath, 'rb') as f:
            h.update(f.read(1024 * 1024))
        return {
            'file_size': stat.st_size,
            'mtime': int(stat.st_mtime),
            'file_hash': h.hexdigest()[:16]
        }
    
    def analyze_file(self, filepath: str) -> Optional[Dict]:
        """Analiza un archivo de música y devuelve todas las características."""
        filepath = str(filepath)
        
        # Verificar si el archivo existe
        if not os.path.exists(filepath):
            print(f"Archivo no encontrado: {filepath}")
            return None
        
        # Verificar caché en base de datos
        conn = self._get_db_connection()
        self._create_db_tables(conn)
        
        cursor = conn.cursor()
        cursor.execute(f"SELECT * FROM {self.table_name} WHERE filepath = ?", (filepath,))
        row = cursor.fetchone()
        
        if row:
            # Verificar si la caché está válida
            mtime = row['mtime']
            file_stat = os.stat(filepath)
            current_mtime = int(file_stat.st_mtime)
            
            if mtime is not None and current_mtime == mtime:
                conn.close()
                return dict(row)
        
        # Extraer metadatos
        tags_metadata = self._extract_metadata_from_tags(filepath)
        filename_metadata = self._extract_filename_metadata(filepath)
        
        # Extraer características de audio
        audio_features = self._extract_audio_features(filepath)
        
        # Combinar todos los metadatos (las etiquetas tienen prioridad sobre el nombre)
        result = {
            'filepath': filepath,
            'filename': os.path.basename(filepath),
            'duration': 0.0,
            **filename_metadata,
            **tags_metadata,
            **audio_features,
            **self._get_file_info(filepath)
        }

        # Enriquecer el género online si no viene en las etiquetas
        if not result.get('genre') and result.get('artist') and result.get('title'):
            try:
                if self._genre_lookup is None:
                    from genre_lookup import GenreLookup
                    self._genre_lookup = GenreLookup(self.db_path, self.config)
                online_genre = self._genre_lookup.lookup(result['artist'], result['title'])
                if online_genre:
                    result['genre'] = online_genre
            except Exception as e:
                print(f"  (enriquecimiento de género omitido: {e})")
        
        # Guardar en base de datos
        cursor.execute(f'''
            INSERT OR REPLACE INTO {self.table_name} 
            (filepath, filename, duration, bpm, energy, tempo, tonality, mode,
             danceability, valence, acousticness, instrumentalness, liveness,
             loudness, year, genre, genres, file_hash, file_size, mtime, analyzed_at)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
        ''', (
            filepath, result['filename'], result.get('duration', 0.0),
            result.get('bpm', 0.0), result.get('energy', 0.0), result.get('tempo', 0.0),
            result.get('tonality', 0), result.get('mode', 0),
            result.get('danceability', 0.0), result.get('valence', 0.0),
            result.get('acousticness', 0.0), result.get('instrumentalness', 0.0),
            result.get('liveness', 0.0), result.get('loudness', 0.0),
            result.get('year'), self._as_text(result.get('genre')),
            self._as_text(result.get('genres')), result.get('file_hash', ''),
            result.get('file_size', 0), result.get('mtime', 0),
            datetime.now().isoformat()
        ))
        conn.commit()
        conn.close()
        
        return result
    


if __name__ == "__main__":
    # Ejemplo de uso
    analyzer = AudioAnalyzer()
    print("AudioAnalyzer inicializado correctamente")
    print(f"Configuración cargada desde: config/config.yaml")
