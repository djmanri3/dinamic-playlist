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

    # Versión del esquema de análisis. Se incrementa cuando cambian las
    # características extraídas: las filas de caché con otra versión se
    # re-analizan automáticamente.
    # v3: proxies re-escalados (valence dominante por modo, danceability y
    #     acousticness con fórmulas más discriminatorias) tras calibrar con
    #     la biblioteca real; la v2 los comprimía en franjas estrechas.
    ANALYSIS_VERSION = 3

    # Duración máxima de audio a analizar (segundos). Las pistas más largas
    # (mezclas, DJ sets) se recortan a un segmento central para no analizar
    # una hora entera de audio.
    MAX_ANALYZED_SECONDS = 900.0

    # Perfiles tonales de Krumhansl-Schmuckler para la detección de
    # tonalidad y modo (mayor/menor).
    KEY_PROFILES = (
        # Mayor: C D E F G A B C D E F G
        (6.35, 2.23, 3.48, 2.33, 4.38, 4.09, 2.52, 5.19, 2.39, 3.66, 2.29, 2.88),
        # Menor
        (6.33, 2.68, 3.52, 5.38, 2.60, 3.53, 2.54, 4.75, 3.98, 2.69, 3.34, 3.17),
    )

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
                key_confidence REAL,
                dynamic_range REAL,
                onset_rate REAL,
                analysis_error TEXT,
                analysis_version INTEGER,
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
            'key_confidence': 'REAL', 'dynamic_range': 'REAL',
            'onset_rate': 'REAL', 'analysis_error': 'TEXT',
            'analysis_version': 'INTEGER',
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
    
    @classmethod
    def _estimate_key(cls, chroma_mean) -> tuple:
        """Estima tonalidad, modo y confianza con Krumhansl-Schmuckler.

        Correlaciona el promedio del cromagrama con los perfiles tonales
        rotados sus 12 posiciones. Devuelve ``(tonalidad 0-11, modo
        1=mayor/0=menor, confianza 0-1)``; la confianza es la correlación del
        mejor ajuste, de modo que un audio atonal o silencioso da valores
        bajos y el clasificador puede ignorar el modo.
        """
        try:
            x = np.asarray(chroma_mean, dtype=float).ravel()
            if x.size != 12 or not np.all(np.isfinite(x)) or float(np.std(x)) < 1e-9:
                return 0, 1, 0.0
            x = (x - x.mean()) / (x.std() + 1e-9)
            best_corr, best_key, best_mode = -1.0, 0, 1
            # KEY_PROFILES[0] es el perfil mayor (mode=1) y [1] el menor
            # (mode=0): se invierte el índice para respetar ese contrato.
            for profile_idx, profile in enumerate(cls.KEY_PROFILES):
                p = np.asarray(profile, dtype=float)
                p = (p - p.mean()) / (p.std() + 1e-9)
                for shift in range(12):
                    corr = float(np.dot(x, np.roll(p, shift)) / 12.0)
                    if corr > best_corr:
                        best_corr, best_key = corr, shift
                        best_mode = 1 - profile_idx
            confidence = max(0.0, min(1.0, best_corr))
            return best_key, best_mode, round(confidence, 3)
        except Exception:
            return 0, 1, 0.0

    @staticmethod
    def _estimate_tempo(y, sr, onset_env) -> tuple:
        """Estima el tempo (BPM) y devuelve ``(tempo, beat_times)``.

        Prueba primero ``beat_track`` (que además devuelve los beats), luego
        ``beat.tempo`` y, como último recurso antes de rendirse, una
        heurística sobre la mediana de los intervalos entre picos del
        envelope de onset. ``beat_times`` es ``None`` si no hay beats.
        """
        try:
            tempo_raw, beat_frames = librosa.beat.beat_track(y=y, sr=sr)
            tempo_val = float(np.atleast_1d(tempo_raw)[0])
            if 20.0 <= tempo_val <= 300.0:
                beat_times = librosa.frames_to_time(
                    np.asarray(beat_frames).ravel(), sr=sr)
                return tempo_val, beat_times
        except Exception:
            pass

        try:
            tempo_val = float(np.atleast_1d(librosa.beat.tempo(y=y, sr=sr))[0])
            if 20.0 <= tempo_val <= 300.0:
                return tempo_val, None
        except Exception:
            pass

        # Heurística final: intervalos entre onsets prominentes.
        try:
            peaks = librosa.util.peak_pick(
                onset_env, pre_max=3, post_max=3, pre_avg=3, post_avg=5,
                delta=0.5, wait=max(1, int(sr / 8)),
            )
            if len(peaks) >= 4:
                ioi = np.diff(librosa.frames_to_time(peaks, sr=sr))
                ioi = ioi[ioi > 1e-6]
                if ioi.size:
                    candidate = 60.0 / float(np.median(ioi))
                    while candidate < 60.0:
                        candidate *= 2.0
                    while candidate > 180.0:
                        candidate /= 2.0
                    if 20.0 <= candidate <= 300.0:
                        return candidate, None
        except Exception:
            pass
        return 120.0, None

    @staticmethod
    def _rhythm_regularity(beat_times, onset_env, sr) -> float:
        """Regularidad rítmica 0-1: 1 = pulsos perfectamente periódicos.

        Usa los beats estimados si existen y, si no, los picos del envelope
        de onset. Se mide el coeficiente de variación de los intervalos entre
        pulsos: una métrica real de "groove", a diferencia de derivar la
        bailabilidad solo del tempo.
        """
        try:
            if beat_times is not None and len(beat_times) >= 4:
                times = np.asarray(beat_times, dtype=float)
            else:
                peaks = librosa.util.peak_pick(
                    onset_env, pre_max=3, post_max=3, pre_avg=3, post_avg=5,
                    delta=0.5, wait=max(1, int(sr / 8)),
                )
                times = librosa.frames_to_time(peaks, sr=sr)
            if len(times) < 4:
                return 0.5
            ioi = np.diff(times)
            ioi = ioi[ioi > 1e-6]
            if ioi.size < 3:
                return 0.5
            cv = float(np.std(ioi) / (np.mean(ioi) + 1e-9))
            return max(0.0, min(1.0, 1.0 - cv / 0.5))
        except Exception:
            return 0.5

    def _extract_audio_features(self, filepath: str) -> Dict:
        """Extrae características de audio usando librosa.

        Analiza la pista completa (recortada a ``MAX_ANALYZED_SECONDS`` si
        es muy larga) en lugar de solo los primeros 60 s, para no sesgar el
        resultado con intros o pasajes atípicos.

        ``valence``, ``danceability`` y ``acousticness`` son *proxies
        documentados* combinados a partir de medidas reales (tempo,
        regularidad rítmica, modo tonal, brillo espectral, energía y
        densidad de onsets). No equivalen a las etiquetas de servicios
        comerciales, pero se recalibraron con la biblioteca real para
        repartirse por todo el rango 0-1: antes el valence tenía un suelo
        estructural (~0.34) y la danceability un techo comprimido (~0.85),
        lo que impedía discriminar categorías.
        """
        resample_rate = self.config.get("processing", {}).get("resample_rate", 22050)

        # Duración real (etiquetas), útil incluso si la decodificación falla.
        full_duration = None
        try:
            full_duration = float(mutagen.File(filepath).info.length)
        except Exception:
            pass

        try:
            load_kwargs = {"sr": resample_rate, "mono": True}
            if full_duration and full_duration > self.MAX_ANALYZED_SECONDS:
                load_kwargs["offset"] = (
                    full_duration - self.MAX_ANALYZED_SECONDS) / 2.0
                load_kwargs["duration"] = self.MAX_ANALYZED_SECONDS
            y, sr = librosa.load(filepath, **load_kwargs)
            if y.size == 0:
                raise ValueError("Audio vacío o no decodificable")
            segment_duration = float(y.size) / sr

            # --- Tempo y regularidad rítmica -----------------------------
            onset_env = librosa.onset.onset_strength(y=y, sr=sr)
            tempo_val, beat_times = self._estimate_tempo(y, sr, onset_env)
            regularity = self._rhythm_regularity(beat_times, onset_env, sr)
            # Ajuste al tempo "estándar" (120 bpm): pendiente más pronunciada
            # que en versiones anteriores para que separe mejor 100 de 140 bpm.
            tempo_fit = max(0.0, min(1.0, 1.0 - abs(tempo_val - 120.0) / 60.0))

            # --- Tonalidad y modo (Krumhansl-Schmuckler) -----------------
            chroma = librosa.feature.chroma_stft(
                y=y, sr=sr, n_fft=4096, hop_length=2048)
            tonality, mode, key_confidence = self._estimate_key(
                chroma.mean(axis=1))

            # --- Energía y rango dinámico --------------------------------
            rms = librosa.feature.rms(y=y)[0]
            rms_mean = float(np.mean(rms))
            energy = max(0.0, min(1.0, rms_mean * 2.0))
            rms_db = 20.0 * np.log10(np.maximum(rms, 1e-6))
            dynamic_range = float(
                np.percentile(rms_db, 95) - np.percentile(rms_db, 5))

            # --- Brillo y densidad rítmica -------------------------------
            centroid = float(np.mean(librosa.feature.spectral_centroid(
                y=y, sr=sr)[0]))
            nyquist = (sr / 2.0) if sr else 1.0
            brightness = max(0.0, min(1.0, centroid / nyquist))
            onset_times = librosa.onset.onset_detect(y=y, sr=sr)
            onset_rate = min(1.0, (len(onset_times) / segment_duration) / 5.0)

            # --- Zero-crossing rate (proxy de ruido/percusividad) --------
            zcr = float(np.mean(librosa.feature.zero_crossing_rate(y)[0]))

            # --- Proxies compuestos (documentados) -----------------------
            # El modo solo cuenta si la detección tonal es fiable. El menor
            # ancla el valence cerca de 0 (las baladas menores deben poder
            # llegar a ``triste``); si la detección tonal falla se usa un
            # punto medio neutro. Calibrado con la biblioteca real: sin esta
            # separación el valence tenía suelo ~0.34 y no discriminaba.
            mode_score = 0.5
            if key_confidence >= 0.35:
                mode_score = 1.0 if mode == 1 else 0.0

            # Bailabilidad: pulso constante + tempo dentro del rango bailable
            # + densidad de onsets. La música electrónica regular se puntúa
            # alta de forma honesta; el clasificador la filtra por energía.
            danceability = max(0.0, min(1.0,
                0.50 * regularity + 0.35 * tempo_fit + 0.15 * onset_rate))
            # Valence dominado por el modo tonal, matizado por brillo y
            # tempo: menor fiable → rango bajo (~0.0-0.45), mayor → alto.
            valence = max(0.0, min(1.0,
                0.55 * mode_score + 0.25 * brightness + 0.20 * tempo_fit))
            # Acústico: lo contrario de denso, percusivo y fuerte. Pista
            # electrónica a volumen alto con onsets constantes → bajo;
            # pasaje quieto, esparso y dinámico → alto.
            dyn_score = max(0.0, min(1.0, (dynamic_range - 5.0) / 12.0))
            acousticness = max(0.0, min(1.0,
                0.30 * dyn_score + 0.30 * (1.0 - energy)
                + 0.40 * (1.0 - onset_rate)))
            instrumentalness = max(0.0, min(1.0, 0.85 - zcr * 2.0))
            liveness = max(0.0, min(1.0, zcr * 2.0))
            loudness = 20.0 * np.log10(max(rms_mean, 1e-6))

            return {
                'bpm': round(tempo_val, 1),
                'energy': round(energy, 3),
                'tempo': round(tempo_val, 1),
                'tonality': tonality,
                'mode': mode,
                'key_confidence': key_confidence,
                'danceability': round(danceability, 3),
                'valence': round(valence, 3),
                'acousticness': round(acousticness, 3),
                'instrumentalness': round(instrumentalness, 3),
                'liveness': round(liveness, 3),
                'loudness': round(float(loudness), 2),
                'dynamic_range': round(dynamic_range, 2),
                'onset_rate': round(onset_rate, 3),
                'duration': round(full_duration or segment_duration, 2),
            }
        except Exception as e:
            print(f"Error analizando audio ({os.path.basename(filepath)}): {e}")
            # No se rellenan valores neutros: se marca el error y las
            # características quedan a ``None``. El clasificador ignora los
            # factores ausentes en vez de clasificar con datos inventados.
            return {
                'bpm': None,
                'energy': None,
                'tempo': None,
                'tonality': None,
                'mode': None,
                'key_confidence': None,
                'danceability': None,
                'valence': None,
                'acousticness': None,
                'instrumentalness': None,
                'liveness': None,
                'loudness': None,
                'dynamic_range': None,
                'onset_rate': None,
                'duration': round(full_duration, 2) if full_duration else 0.0,
                'analysis_error': str(e)[:200],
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
            # La caché es válida si la versión de análisis coincide y el
            # archivo no cambió: se acepta mtime idéntico O contenido
            # idéntico (hash + tamaño), para sobrevivir a copias y
            # renombres que alteran el mtime.
            file_info = self._get_file_info(filepath)
            version_ok = row['analysis_version'] == self.ANALYSIS_VERSION \
                if 'analysis_version' in row.keys() else False
            mtime_ok = row['mtime'] is not None \
                and file_info['mtime'] == row['mtime']
            content_ok = bool(row['file_hash']) \
                and row['file_hash'] == file_info['file_hash'] \
                and row['file_size'] == file_info['file_size']

            if version_ok and (mtime_ok or content_ok):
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
             loudness, key_confidence, dynamic_range, onset_rate,
             analysis_error, analysis_version, year, genre, genres,
             file_hash, file_size, mtime, analyzed_at)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?,
                    ?, ?, ?, ?, ?, ?, ?)
        ''', (
            filepath, result['filename'], result.get('duration', 0.0),
            result.get('bpm'), result.get('energy'), result.get('tempo'),
            result.get('tonality'), result.get('mode'),
            result.get('danceability'), result.get('valence'),
            result.get('acousticness'), result.get('instrumentalness'),
            result.get('liveness'), result.get('loudness'),
            result.get('key_confidence'), result.get('dynamic_range'),
            result.get('onset_rate'), result.get('analysis_error'),
            self.ANALYSIS_VERSION, result.get('year'),
            self._as_text(result.get('genre')),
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
